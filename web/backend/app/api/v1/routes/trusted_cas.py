"""The outside CAs this installation can roll out to probe hosts.

Only the list itself lives here. Putting entries onto probes and taking them
off again is an action on a selection of probes, so it is
``POST /probes/actions/trusted-cas`` beside the other ones.
"""

from __future__ import annotations

import base64
import binascii
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.deps.common import (
    AuditDep,
    PrincipalDep,
    RuntimeDep,
    SettingsDep,
    require_permission,
)
from app.api.schemas.trusted_cas import (
    TrustedCaOut,
    TrustedCaUploadIn,
    TrustedCaUploadOut,
)
from app.core.errors import TrustedCaInUseError, TrustedCaInvalidFileError
from app.core.permissions import Permission
from app.infrastructure.trusted_cas import TrustedCaStore, parse_upload

router = APIRouter(prefix="/trusted-cas", tags=["trusted-cas"])


@router.get("", response_model=list[TrustedCaOut])
async def list_trusted_cas(
    settings: SettingsDep,
    runtime: RuntimeDep,
    _: Annotated[object, Depends(require_permission(Permission.CERTIFICATE_READ))],
) -> list[TrustedCaOut]:
    holders = runtime.trusted_ca_holders()
    return [
        TrustedCaOut(
            sha256=entry.sha256,
            subject=entry.subject,
            issuer=entry.issuer,
            not_before=entry.not_before,
            not_after=entry.not_after,
            status=entry.status,
            probes=holders.get(entry.sha256, []),
        )
        for entry in TrustedCaStore(settings).entries()
    ]


@router.post("", response_model=TrustedCaUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_trusted_cas(
    payload: TrustedCaUploadIn,
    settings: SettingsDep,
    audit: AuditDep,
    _: Annotated[
        PrincipalDep, Depends(require_permission(Permission.CERTIFICATE_TRUST))
    ],
) -> TrustedCaUploadOut:
    """Admit the CAs in one file. No probe trusts them before a rollout.

    Base64 in JSON for the same reason as a variant's certificate: it is
    kilobytes, and one representation is easier to check than two.
    """
    try:
        content = base64.b64decode(payload.content_base64, validate=True)
    except (ValueError, binascii.Error) as error:
        raise TrustedCaInvalidFileError(
            details="the content is not valid base64"
        ) from error

    entries = parse_upload(content)
    added = TrustedCaStore(settings).add(entries)
    for entry in added:
        audit.record(
            action="trusted_ca.add",
            object_type="trusted_ca",
            object_id=entry.sha256,
            object_label=entry.subject,
            after={
                "sha256": entry.sha256,
                "subject": entry.subject,
                "issuer": entry.issuer,
                "not_after": entry.not_after.isoformat(),
            },
        )
    new = {entry.sha256 for entry in added}
    return TrustedCaUploadOut(
        added=[entry.sha256 for entry in entries if entry.sha256 in new],
        known=[entry.sha256 for entry in entries if entry.sha256 not in new],
    )


@router.delete("/{sha256}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_trusted_ca(
    sha256: str,
    settings: SettingsDep,
    runtime: RuntimeDep,
    audit: AuditDep,
    _: Annotated[
        PrincipalDep, Depends(require_permission(Permission.CERTIFICATE_TRUST))
    ],
) -> None:
    """Forget a CA no probe is assigned to any more.

    Refused while one still is. Removing it here would not take it off that
    host, and the list is where somebody looks to see what the hosts trust.
    """
    store = TrustedCaStore(settings)
    entry = store.get(sha256)
    holders = runtime.trusted_ca_holders().get(entry.sha256, [])
    if holders:
        raise TrustedCaInUseError(
            params={"subject": entry.subject, "count": len(holders)}
        )
    store.remove(entry.sha256)
    audit.record(
        action="trusted_ca.remove",
        object_type="trusted_ca",
        object_id=entry.sha256,
        object_label=entry.subject,
        before={"sha256": entry.sha256, "subject": entry.subject},
    )
