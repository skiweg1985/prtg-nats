"""Outside CAs that probe hosts are to trust."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.api.schemas.common import ApiModel
from app.api.schemas.probes import ProbeActionIn
from app.domain.enums import CertificateStatus
from app.infrastructure.trusted_cas import MAXIMUM_TRUSTED_CAS, MAXIMUM_UPLOAD_BYTES


class TrustedCaOut(ApiModel):
    sha256: str
    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    status: CertificateStatus
    # The NATS accounts of the probes it is assigned to. Whether it arrived
    # there is on the probe's own page.
    probes: list[str] = Field(default_factory=list)
    # Assigned to every probe enrolled from now on.
    for_new_probes: bool = False


class TrustedCaUpdateIn(ApiModel):
    for_new_probes: bool


class TrustedCaUploadIn(ApiModel):
    """One file: PEM with any number of certificates, or a single DER one."""

    content_base64: str = Field(min_length=1, max_length=4 * MAXIMUM_UPLOAD_BYTES // 3)


class TrustedCaUploadOut(ApiModel):
    """What the upload changed. ``known`` was stored before, by SHA-256."""

    added: list[str]
    known: list[str]


class ProbeTrustedCasIn(ProbeActionIn):
    """Which CAs to add to, and take from, each of the selected probes.

    The rest of a probe's assignment stays as it is. With both lists empty the
    job only brings the hosts back in line with what is assigned already.
    """

    assign: list[str] = Field(default_factory=list, max_length=MAXIMUM_TRUSTED_CAS)
    # Longer than the store: a probe can still hold what was removed there.
    unassign: list[str] = Field(
        default_factory=list, max_length=2 * MAXIMUM_TRUSTED_CAS
    )
