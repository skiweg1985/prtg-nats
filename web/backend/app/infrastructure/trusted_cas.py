"""CA certificates an operator wants the probe hosts to trust.

Not the CA this platform issues for NATS: that one is made here, lives in
``runtime/certs`` and only the probe software reads it. These come from
outside - usually the root and the issuing CA of a company's own PKI - and end
up in the certificate store of the probe's host, so that a sensor checking an
internal service accepts its certificate.

Every certificate is one file under ``runtime/trusted-cas/``, named after its
SHA-256. The file is written from the parsed certificate, never from what was
uploaded: comments, key material or a file name an operator sent along have no
way into it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from app.core.config import Settings
from app.core.errors import (
    NotFoundError,
    TrustedCaExpiredError,
    TrustedCaInvalidFileError,
    TrustedCaLimitError,
    TrustedCaNotAuthorityError,
    TrustedCaPrivateKeyError,
)
from app.domain.enums import CertificateStatus
from app.infrastructure.certificates import fingerprint_sha256, format_name

# The same limits as in libexec/prtg-nats-probe-helper. Checked here first, so
# that nothing can be stored the probes would then refuse.
MAXIMUM_TRUSTED_CAS = 32
MAXIMUM_CERTIFICATE_BYTES = 8192
# Room for every certificate the store takes, with the comments openssl puts
# around them.
MAXIMUM_UPLOAD_BYTES = 524288

PAYLOAD_HEADER = "PRTG-NATS-TRUSTED-CAS-V1"

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_PEM_LABEL = re.compile(rb"-----BEGIN ([^\r\n]*?)-----")
_EXPIRY_WARNING_DAYS = 30
# An empty file beside the certificate: assign it to every probe enrolled from
# now on. One per certificate, so two people changing two of them at the same
# time cannot undo each other.
_NEW_PROBES_SUFFIX = ".new-probes"


def is_fingerprint(value: str) -> bool:
    return _FINGERPRINT.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class TrustedCa:
    sha256: str
    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    pem: str

    @property
    def expired(self) -> bool:
        return datetime.now(UTC) >= self.not_after

    @property
    def status(self) -> CertificateStatus:
        if self.expired:
            return CertificateStatus.EXPIRED
        if (self.not_after - datetime.now(UTC)).days <= _EXPIRY_WARNING_DAYS:
            return CertificateStatus.EXPIRING_SOON
        return CertificateStatus.VALID


def parse_upload(content: bytes) -> list[TrustedCa]:
    """Every CA certificate in an uploaded file, or an error naming the problem.

    All or nothing: a file with a root and a server certificate in it is more
    likely the wrong file than half a right one.
    """
    if len(content) > MAXIMUM_UPLOAD_BYTES:
        raise TrustedCaInvalidFileError(details="the file is too large")
    labels = _PEM_LABEL.findall(content)
    if any(label.endswith(b"PRIVATE KEY") for label in labels):
        raise TrustedCaPrivateKeyError()
    try:
        if labels:
            if any(label != b"CERTIFICATE" for label in labels):
                raise TrustedCaInvalidFileError(
                    details="the file holds something other than certificates"
                )
            certificates = x509.load_pem_x509_certificates(content)
            if len(certificates) != len(labels):
                raise TrustedCaInvalidFileError(
                    details="the file holds an incomplete certificate"
                )
        else:
            certificates = [x509.load_der_x509_certificate(content)]
    except ValueError as error:
        raise TrustedCaInvalidFileError(
            details="the file holds no readable certificate"
        ) from error

    # Keyed by fingerprint: a chain file that lists its root twice is common
    # and not worth refusing.
    found: dict[str, TrustedCa] = {}
    for certificate in certificates:
        entry = _checked(certificate)
        found[entry.sha256] = entry
    return list(found.values())


def _checked(certificate: x509.Certificate) -> TrustedCa:
    try:
        entry = _describe(certificate)
        constraints = certificate.extensions.get_extension_for_class(
            x509.BasicConstraints
        )
        is_authority = constraints.value.ca
    except x509.ExtensionNotFound:
        is_authority = False
    except ValueError as error:
        raise TrustedCaInvalidFileError(
            details="a certificate in the file cannot be read completely"
        ) from error
    if not is_authority:
        raise TrustedCaNotAuthorityError(params={"subject": entry.subject})
    if entry.expired:
        raise TrustedCaExpiredError(
            params={
                "subject": entry.subject,
                "not_after": entry.not_after.date().isoformat(),
            }
        )
    if len(entry.pem) > MAXIMUM_CERTIFICATE_BYTES:
        raise TrustedCaInvalidFileError(details="a certificate is too large")
    return entry


def _describe(certificate: x509.Certificate) -> TrustedCa:
    # Not every CA carries one of the names the interface shows; RFC 4514 is
    # the readable fallback that covers any of them.
    return TrustedCa(
        sha256=fingerprint_sha256(certificate.public_bytes(serialization.Encoding.DER)),
        subject=format_name(certificate.subject)
        or certificate.subject.rfc4514_string(),
        issuer=format_name(certificate.issuer) or certificate.issuer.rfc4514_string(),
        not_before=certificate.not_valid_before_utc,
        not_after=certificate.not_valid_after_utc,
        pem=certificate.public_bytes(serialization.Encoding.PEM).decode("ascii"),
    )


def render_payload(entries: Iterable[TrustedCa]) -> str:
    """The set one probe is meant to hold, as the helper reads it."""
    ordered = sorted(entries, key=lambda entry: entry.sha256)
    return f"{PAYLOAD_HEADER}\ncount={len(ordered)}\n" + "".join(
        entry.pem for entry in ordered
    )


class TrustedCaStore:
    def __init__(self, settings: Settings) -> None:
        self._directory = settings.trusted_ca_dir

    def _path(self, sha256: str) -> Path:
        # The value comes from a URL. Anything but a fingerprint is unknown
        # here, and never becomes part of a path.
        if not is_fingerprint(sha256):
            raise NotFoundError.of("trusted_ca", sha256)
        return self._directory / f"{sha256}.pem"

    def entries(self) -> list[TrustedCa]:
        """Every stored certificate, by name.

        A file somebody put there by hand under another name, or one that no
        longer parses, is left out: it could not be sent to a probe either.
        """
        entries: list[TrustedCa] = []
        for path in self._directory.glob("*.pem"):
            try:
                entry = _describe(x509.load_pem_x509_certificate(path.read_bytes()))
            except (OSError, ValueError):
                continue
            if entry.sha256 == path.stem:
                entries.append(entry)
        return sorted(entries, key=lambda entry: (entry.subject.lower(), entry.sha256))

    def by_fingerprint(self) -> dict[str, TrustedCa]:
        return {entry.sha256: entry for entry in self.entries()}

    def get(self, sha256: str) -> TrustedCa:
        path = self._path(sha256)
        entry = self.by_fingerprint().get(path.stem)
        if entry is None:
            raise NotFoundError.of("trusted_ca", sha256)
        return entry

    def add(self, entries: Iterable[TrustedCa]) -> list[TrustedCa]:
        """Store what is not there yet, and return exactly that."""
        known = self.by_fingerprint()
        added = [entry for entry in entries if entry.sha256 not in known]
        if len(known) + len(added) > MAXIMUM_TRUSTED_CAS:
            raise TrustedCaLimitError(params={"limit": MAXIMUM_TRUSTED_CAS})
        # Created here rather than only by the setup: an installation from
        # before this existed has no such directory.
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for entry in added:
            path = self._path(entry.sha256)
            incoming = path.with_suffix(".new")
            incoming.write_text(entry.pem, encoding="ascii")
            incoming.chmod(0o600)
            incoming.replace(path)
        return added

    def remove(self, sha256: str) -> None:
        path = self._path(sha256)
        path.with_suffix(_NEW_PROBES_SUFFIX).unlink(missing_ok=True)
        path.unlink(missing_ok=True)

    def for_new_probes(self) -> set[str]:
        """The ones a probe is assigned when it is enrolled."""
        return {
            path.stem
            for path in self._directory.glob(f"*{_NEW_PROBES_SUFFIX}")
            if path.with_suffix(".pem").is_file()
        }

    def set_for_new_probes(self, sha256: str, enabled: bool) -> None:
        marker = self._path(sha256).with_suffix(_NEW_PROBES_SUFFIX)
        if enabled:
            marker.touch(mode=0o600)
        else:
            marker.unlink(missing_ok=True)
