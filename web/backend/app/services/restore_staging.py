"""Inspect exactly the files that will be installed, in a private volume directory."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import os
import re
import shutil
import sqlite3
import tarfile
import time
import uuid
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic.script import ScriptDirectory
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    RestoreChecksumError,
    RestoreInvalidError,
    RestoreJetStreamError,
    RestoreTooLargeError,
    RestoreUnsupportedError,
    ValidationFailedError,
)
from app.domain.enums import CertificateKind
from app.infrastructure.certificates import read_certificate
from app.persistence.schema import SCRIPT_LOCATION
from app.services.runtime_export import (
    DATABASE,
    EXCLUDED,
    FORMAT_VERSION,
    MANIFEST,
    Manifest,
    ca_fingerprint,
    inventory,
)

MAX_AGE = 3600
UPLOAD_ID = r"^[0-9a-f]{32}$"
REQUIRED = (
    "certs/ca.pem",
    "private/ca-key.pem",
    "certs/server.pem",
    "certs/server-key.pem",
    "conf/nats-server.conf",
)


class Preview(Manifest):
    archive: str
    sha256: str
    ca_differs: bool | None


class StagedRestore(BaseModel):
    upload_id: str
    preview: Preview


@contextmanager
def exclusive(directory: Path) -> Iterator[None]:
    """The API and the offline CLI share this volume, even in different containers."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConflictError(
                params={"resource": "restore"}, details="runtime is busy"
            ) from exc
        yield
    finally:
        os.close(fd)


class _BoundedGzip(gzip.GzipFile):
    """Also bound tar metadata: PAX and GNU headers are read before iteration."""

    limit: int

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0 or size > 1 << 20 or self.tell() > self.limit:
            raise RestoreTooLargeError()
        return super().read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == os.SEEK_CUR and not offset:  # GzipFile.tell()
            return super().seek(offset, whence)
        if whence or offset < 0 or offset > self.limit:
            raise RestoreTooLargeError()
        return super().seek(offset)


class RestoreStaging:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.runtime_dir / "restore-staging"
        self.pending = self.root / "pending"

    def cleanup(self) -> None:
        # A pending transaction owns its rollback copy until settlement.
        if self.root.is_symlink():
            raise RestoreInvalidError(details="invalid staging directory")
        if self.root.exists():
            for entry in self.root.iterdir():
                if entry.is_dir() and entry != self.pending:
                    shutil.rmtree(entry)

    @contextmanager
    def workspace(self) -> Iterator[Path]:
        if self.pending.exists():
            raise ConflictError(params={"resource": "restore"})
        self.cleanup()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        work = self.root / uuid.uuid4().hex
        work.mkdir(mode=0o700)
        try:
            yield work
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    def inspect(
        self,
        path: Path,
        work: Path,
        name: str | None = None,
        expected: str | None = None,
    ) -> StagedRestore:
        name = path.name if name is None else name
        if (
            not name
            or len(name) > 255
            or name.startswith(".")
            or not name.isprintable()
            or "/" in name
            or "\\" in name
        ):
            raise ValidationFailedError(fields=["file"], details="invalid archive name")
        try:
            sidecar = Path(f"{path}.sha256")
            if sidecar.exists():
                if (
                    sidecar.is_symlink()
                    or not sidecar.is_file()
                    or sidecar.stat().st_size > 4096
                ):
                    raise RestoreChecksumError()
                fields = sidecar.read_bytes().split()
                if not fields or not re.fullmatch(rb"[a-fA-F0-9]{64}", fields[0]):
                    raise RestoreChecksumError()
                expected = fields[0].decode("ascii")
            with path.open("rb") as source:
                checksum = hashlib.file_digest(source, "sha256").hexdigest()
                mismatch = expected is not None and checksum != expected.lower()
                source.seek(0)
                with _BoundedGzip(fileobj=source, mode="rb") as stream:
                    stream.limit = (
                        self.settings.restore_max_uncompressed_bytes
                        + self.settings.restore_max_members * 4096
                        + 10240
                    )
                    try:
                        manifest = self._extract(stream, work, mismatch=mismatch)
                    except RestoreJetStreamError:
                        if mismatch:
                            # Before checksums described downloads, only JetStream
                            # used the uncompressed Docker tar stream. Never accept
                            # that alternate digest for a runtime export.
                            stream.seek(0)
                            digest = hashlib.sha256()
                            while chunk := stream.read(65536):
                                digest.update(chunk)
                            if not expected or digest.hexdigest() != expected.lower():
                                raise RestoreChecksumError() from None
                        raise
            staged = self.settings.model_copy(
                update={"runtime_dir_override": work / "runtime"}
            )
            self._validate(staged, manifest)
        except (
            tarfile.TarError,
            OSError,
            EOFError,
            zlib.error,
            ValueError,
            sqlite3.Error,
            RecursionError,
            OverflowError,
        ) as exc:
            raise RestoreInvalidError(details="cannot read the runtime export") from exc
        current = ca_fingerprint(self.settings)
        preview = Preview(
            **manifest.model_dump(),
            archive=name,
            sha256=checksum,
            ca_differs=current != manifest.ca_sha256 if current else None,
        )
        (work / "preview.json").write_text(preview.model_dump_json(), encoding="utf-8")
        return StagedRestore(upload_id=work.name, preview=preview)

    def lookup(self, upload_id: str) -> Preview:
        record = self.root / upload_id / "preview.json"
        if not re.fullmatch(UPLOAD_ID, upload_id) or not record.is_file():
            raise NotFoundError.of("restore", upload_id)
        if time.time() - record.stat().st_mtime > MAX_AGE:
            shutil.rmtree(record.parent)
            raise NotFoundError.of("restore", upload_id)
        return Preview.model_validate_json(record.read_bytes())

    def _extract(
        self, stream: gzip.GzipFile, work: Path, *, mismatch: bool
    ) -> Manifest:
        # Stream from gzip rather than tarfile's r|gz: the latter can inflate an
        # entire chunk before a caller sees a header and does not check the CRC.
        seen: set[str] = set()
        total = 0
        manifest = Manifest(format_version=None)
        with tarfile.open(fileobj=stream, mode="r:") as bundle:
            for member in bundle:
                if not seen:
                    # The Docker volume archive starts at '.' or jetstream/;
                    # its name on the operator's disk is not a type guarantee.
                    if member.name == "." or member.name.removeprefix("./").split(
                        "/", 1
                    )[0] in {"jetstream", "source", "$G"}:
                        raise RestoreJetStreamError(
                            details="a JetStream volume backup is not a runtime export"
                        )
                    if mismatch:
                        raise RestoreChecksumError()
                total += member.size
                if (
                    len(seen) >= self.settings.restore_max_members
                    or total > self.settings.restore_max_uncompressed_bytes
                ):
                    raise RestoreTooLargeError()
                parts = member.name.split("/")
                if (
                    member.name in seen
                    or not (
                        member.isdir()
                        or member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    )
                    or member.issparse()
                    or member.size < 0
                    or (member.isdir() and member.size != 0)
                    or "\\" in member.name
                    or any(part in ("", ".", "..") for part in parts)
                    or len(parts) > 64
                ):
                    raise RestoreInvalidError(details="unsafe or duplicate tar member")
                seen.add(member.name)
                if member.name == MANIFEST:
                    if member.isdir() or member.size > 64 * 1024:
                        raise RestoreInvalidError(details="invalid manifest")
                    data = bundle.extractfile(member)
                    if data is None:
                        raise RestoreInvalidError()
                    manifest = Manifest.model_validate_json(data.read())
                    if manifest.format_version != FORMAT_VERSION:
                        raise RestoreUnsupportedError()
                    continue
                if (
                    parts[0] != "runtime"
                    or len(parts) < 2
                    or parts[1].casefold() in EXCLUDED
                ):
                    raise RestoreInvalidError(details="unexpected tar member")
                # Only ordinary files and directories get created. Never apply
                # the archive's uid, gid, special bits or group write access.
                target = work.joinpath(*parts)
                if member.isdir():
                    target.mkdir(mode=0o700, parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                data = bundle.extractfile(member)
                if data is None:
                    raise RestoreInvalidError()
                with target.open("xb") as output:
                    shutil.copyfileobj(data, output)
                target.chmod(0o600 | (member.mode & 0o144))
        # Read through gzip's trailer. Bound padding as well as file contents.
        while chunk := stream.read(65536):
            if (
                stream.tell()
                > self.settings.restore_max_uncompressed_bytes
                + len(seen) * 4096
                + 10240
            ):
                raise RestoreTooLargeError()
            if chunk.strip(b"\0"):
                raise RestoreInvalidError(details="unexpected data after the archive")
        return manifest

    def _validate(self, staged: Settings, manifest: Manifest) -> None:
        root = staged.runtime_dir
        for name in REQUIRED:
            path = root / name
            if (
                not path.is_file()
                or not path.stat().st_size
                or path.stat().st_size > 16 * 1024 * 1024
            ):
                raise RestoreInvalidError(details=f"missing or invalid {name}")
        for kind, cert, key in (
            (CertificateKind.CA, "certs/ca.pem", "private/ca-key.pem"),
            (CertificateKind.SERVER, "certs/server.pem", "certs/server-key.pem"),
        ):
            if not read_certificate(root / cert, kind, key_path=root / key).key_matches:
                raise RestoreInvalidError(details=f"invalid certificate pair: {cert}")
        for name in ("conf", "certs", "public", "web-certs"):
            (root / name).mkdir(exist_ok=True)
            (root / name).chmod(0o755)
        for name in ("private", "credentials", "auth-users", "overlay"):
            if (root / name).exists():
                (root / name).chmod(0o700)
        # A WAL may contain committed pages in an old export. Its shared-memory
        # index is disposable and must be rebuilt from the WAL on this host.
        (root / "web.db-shm").unlink(missing_ok=True)
        declared = manifest.schema_revision
        inventory(staged, root / DATABASE, manifest)
        known = {
            revision.revision
            for revision in ScriptDirectory(str(SCRIPT_LOCATION)).walk_revisions()
        }
        if any(
            revision and revision not in known
            for revision in (declared, manifest.schema_revision)
        ):
            raise RestoreUnsupportedError()
        if not manifest.ca_sha256:
            raise RestoreInvalidError(details="cannot read CA fingerprint")
