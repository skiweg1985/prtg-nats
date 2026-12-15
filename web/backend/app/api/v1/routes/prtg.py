"""The name a probe has in PRTG today, and the settings that let us ask.

Synchronous reads rather than jobs: each is one short request to the core,
somebody is looking at the page, and none of them changes anything - PRTG is
never written to. The probe list and the probe page do not wait for PRTG
either; the interface asks these endpoints alongside them, so a slow core
delays one column and not the page.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Request, status
from pydantic import Field
from sqlalchemy import update

from app.api.deps.common import (
    AuditDep,
    DbSession,
    PrincipalDep,
    ProbeServiceDep,
    RuntimeDep,
    SettingsDep,
    require_permission,
)
from app.api.schemas.common import ApiModel
from app.core.permissions import Permission
from app.domain.prtg_status import normalise_prtg_status
from app.infrastructure.prtg_core import PrtgCoreStore
from app.infrastructure.runtime_files import ProbeInventory, RuntimeFileStore
from app.persistence.models.inventory import ProbeRecord
from app.services.audit import AuditWriter
from app.services.probes import ProbeService, inventory_records
from app.services.prtg_names import NameState, PrtgName, PrtgNameService

router = APIRouter(prefix="/prtg", tags=["prtg"])
probe_router = APIRouter(prefix="/probes", tags=["prtg"])


def get_prtg_transport(request: Request) -> httpx.AsyncBaseTransport | None:
    """Use the same core as the worker, including in the guide demo."""
    return getattr(request.app.state, "prtg_transport", None)


def get_prtg_store(settings: SettingsDep) -> PrtgCoreStore:
    return PrtgCoreStore(settings)


def get_prtg_names(
    runtime: RuntimeDep,
    store: Annotated[PrtgCoreStore, Depends(get_prtg_store)],
    transport: Annotated[httpx.AsyncBaseTransport | None, Depends(get_prtg_transport)],
) -> PrtgNameService:
    return PrtgNameService(store, runtime, transport)


PrtgStoreDep = Annotated[PrtgCoreStore, Depends(get_prtg_store)]
PrtgNamesDep = Annotated[PrtgNameService, Depends(get_prtg_names)]


# --- Settings ---------------------------------------------------------------


class PrtgSettingsOut(ApiModel):
    core_url: str | None
    web_url: str | None
    # Whether a token is stored - never the token. There is no endpoint that
    # returns it: it is entered in PRTG's own interface and pasted here, and
    # the place to see it again is PRTG.
    token_configured: bool
    ca_bundle_configured: bool


class PrtgSettingsIn(ApiModel):
    core_url: str | None = Field(default=None, max_length=512)
    web_url: str | None = Field(default=None, max_length=512)
    # Left out or empty keeps the stored token; the form never shows it.
    token: str | None = Field(default=None, max_length=4096)
    clear_token: bool = False
    ca_bundle: str | None = Field(default=None, max_length=262144)
    clear_ca_bundle: bool = False


def _settings_out(store: PrtgCoreStore) -> PrtgSettingsOut:
    current = store.read()
    return PrtgSettingsOut(
        core_url=current.core_url,
        web_url=current.web_url,
        token_configured=current.token is not None,
        ca_bundle_configured=current.ca_bundle_path is not None,
    )


def _core_address(url: str | None) -> tuple[str | None, int]:
    parts = urlsplit(url or "")
    return parts.hostname, parts.port or 443


@router.get("/settings", response_model=PrtgSettingsOut)
async def read_prtg_settings(
    store: PrtgStoreDep,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> PrtgSettingsOut:
    return _settings_out(store)


@router.put("/settings", response_model=PrtgSettingsOut)
async def write_prtg_settings(
    payload: PrtgSettingsIn,
    store: PrtgStoreDep,
    runtime: RuntimeDep,
    db: DbSession,
    audit: AuditDep,
    _: Annotated[PrincipalDep, Depends(require_permission(Permission.SYSTEM_SETTINGS))],
) -> PrtgSettingsOut:
    before = _settings_out(store)
    link_core = before.core_url or store.link_core_url()
    store.write(
        core_url=payload.core_url
        if "core_url" in payload.model_fields_set
        else before.core_url,
        web_url=(payload.web_url or "")
        if "web_url" in payload.model_fields_set
        else None,
        token=payload.token,
        clear_token=payload.clear_token,
        ca_bundle=payload.ca_bundle,
        clear_ca_bundle=payload.clear_ca_bundle,
    )
    after = _settings_out(store)
    if before.core_url != after.core_url:
        reset = update(ProbeRecord).values(
            prtg_status=None, prtg_status_checked_at=None
        )
        # Object ids belong to one core. Keep inventory links on initial
        # setup, but never carry them over to another host or port.
        if (
            link_core
            and after.core_url
            and _core_address(link_core) != _core_address(after.core_url)
        ):
            links = {
                entry.nats_username: entry.prtg_object_id
                for entry in runtime.read_all_probes()
                if entry.prtg_object_id
            }
            for username in links:
                runtime.write_probe_prtg_object_id(username, "")
            if links:
                records = await inventory_records(db, links)
                for username, object_id in links.items():
                    _audit_link(
                        audit, "probe.prtg_unlink", records[username], object_id, None
                    )
            reset = reset.values(prtg_declined_object_ids=[])
        else:
            reset = reset.where(ProbeRecord.prtg_status.is_not(None))
        await db.execute(reset)
    # Audit URLs and flags only. The token must never enter the audit trail.
    audit.record(
        action="prtg.settings.update",
        object_type="system",
        object_label="prtg",
        before=before.model_dump(),
        after=after.model_dump(),
    )
    return after


# --- Names ------------------------------------------------------------------


class PrtgNameOut(ApiModel):
    state: NameState
    object_id: str | None
    enrollment_name: str | None
    name_in_prtg: str | None
    status_in_prtg: str | None = None
    differs: bool


class PrtgListedNameOut(ApiModel):
    nats_username: str
    object_id: str | None
    name_in_prtg: str | None
    differs: bool


class PrtgNamesOut(ApiModel):
    # One state for the whole list: a single request answers it, so either
    # every name arrived or none did, for the same reason.
    state: NameState
    names: list[PrtgListedNameOut]


def _name_out(name: PrtgName) -> PrtgNameOut:
    return PrtgNameOut(
        state=name.state,
        object_id=name.object_id,
        enrollment_name=name.enrollment_name,
        name_in_prtg=name.name_in_prtg,
        status_in_prtg=name.status_in_prtg,
        differs=name.differs,
    )


@router.get("/probe-names", response_model=PrtgNamesOut)
async def read_prtg_probe_names(
    names: PrtgNamesDep,
    runtime: RuntimeDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> PrtgNamesOut:
    state, found = await names.names_for_all(runtime.read_all_probes())
    return PrtgNamesOut(
        state=state,
        names=[
            PrtgListedNameOut(
                nats_username=username,
                object_id=name.object_id,
                name_in_prtg=name.name_in_prtg,
                differs=name.differs,
            )
            for username, name in found
        ],
    )


async def _probe(
    probe_id: str, probes: ProbeService, runtime: RuntimeFileStore
) -> tuple[ProbeRecord, ProbeInventory]:
    """The probe's record and its inventory, which holds the link."""
    record = await probes.get_record(probe_id)
    return record, runtime.read_probe(record.nats_username)


@probe_router.get("/{probe_id}/prtg-name", response_model=PrtgNameOut)
async def read_prtg_name(
    probe_id: str,
    probes: ProbeServiceDep,
    runtime: RuntimeDep,
    names: PrtgNamesDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> PrtgNameOut:
    _record, inventory = await _probe(probe_id, probes, runtime)
    return _name_out(await names.name_for(inventory))


# --- Linking ----------------------------------------------------------------


class PrtgCandidateOut(ApiModel):
    object_id: str
    name: str
    status: str | None


class PrtgCandidatesOut(ApiModel):
    suggested_object_id: str | None
    candidates: list[PrtgCandidateOut]


class PrtgLinkIn(ApiModel):
    # A string, not an int: PRTG returns ids as strings, and the shape check
    # in the PRTG client gives one error for "abc" and "../1" alike.
    object_id: str = Field(min_length=1, max_length=16)


def _audit_link(
    audit: AuditWriter,
    action: str,
    record: ProbeRecord,
    before: str | None,
    after: str | None,
) -> None:
    audit.record(
        action=action,
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        before={"prtg_object_id": before},
        after={"prtg_object_id": after},
    )


@probe_router.get("/{probe_id}/prtg-link/candidates", response_model=PrtgCandidatesOut)
async def read_prtg_link_candidates(
    probe_id: str,
    probes: ProbeServiceDep,
    runtime: RuntimeDep,
    names: PrtgNamesDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_UPDATE))],
) -> PrtgCandidatesOut:
    _record, inventory = await _probe(probe_id, probes, runtime)
    offered = await names.candidates(inventory)
    return PrtgCandidatesOut(
        suggested_object_id=offered.suggested_object_id,
        candidates=[
            PrtgCandidateOut(
                object_id=probe.object_id, name=probe.name, status=probe.status
            )
            for probe in offered.candidates
        ],
    )


@probe_router.put("/{probe_id}/prtg-link", response_model=PrtgNameOut)
async def link_prtg_object(
    probe_id: str,
    payload: PrtgLinkIn,
    probes: ProbeServiceDep,
    runtime: RuntimeDep,
    names: PrtgNamesDep,
    audit: AuditDep,
    _: Annotated[PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))],
) -> PrtgNameOut:
    """Link the probe to its PRTG object, after PRTG confirmed the id."""
    record, inventory = await _probe(probe_id, probes, runtime)
    linked = await names.link(inventory, payload.object_id)
    record.prtg_declined_object_ids = [
        oid for oid in record.prtg_declined_object_ids if oid != linked.object_id
    ]
    record.prtg_status = normalise_prtg_status(linked.status_in_prtg)
    record.prtg_status_checked_at = datetime.now(UTC)
    _audit_link(
        audit, "probe.prtg_link", record, inventory.prtg_object_id, linked.object_id
    )
    return _name_out(linked)


@probe_router.delete("/{probe_id}/prtg-link", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_prtg_object(
    probe_id: str,
    probes: ProbeServiceDep,
    runtime: RuntimeDep,
    names: PrtgNamesDep,
    audit: AuditDep,
    _: Annotated[PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))],
) -> None:
    record, inventory = await _probe(probe_id, probes, runtime)
    if not inventory.prtg_object_id:
        return  # A repeated DELETE must not forget a previous unlink.
    names.unlink(inventory)
    if inventory.prtg_object_id not in record.prtg_declined_object_ids:
        record.prtg_declined_object_ids = [
            *record.prtg_declined_object_ids,
            inventory.prtg_object_id,
        ]
    record.prtg_status = None
    record.prtg_status_checked_at = None
    _audit_link(audit, "probe.prtg_unlink", record, inventory.prtg_object_id, None)
