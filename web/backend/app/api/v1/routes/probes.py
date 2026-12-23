"""Probe listing, detail, desired state and per-probe actions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.api.deps.common import (
    AuditDep,
    DbSession,
    DockerDep,
    JobServiceDep,
    NatsDep,
    PrincipalDep,
    ProbeServiceDep,
    RuntimeDep,
    SettingsDep,
    require_permission,
)
from app.api.schemas.common import JobAccepted
from app.api.schemas.probes import (
    AccessKeyOut,
    DesiredSensorIn,
    DesiredStateIn,
    DesiredStateOut,
    DeviationOut,
    LiveStatusOut,
    ManagementRouteOut,
    MppMigrateIn,
    MppUpgradeIn,
    ObservedStateOut,
    PlannedActionOut,
    ProbeActionIn,
    ProbeDetailOut,
    ProbeInventoryOut,
    ProbeSummaryOut,
    ProbeTrustedCaOut,
    ProbeUpdateIn,
    ReconciliationPlanOut,
    ReturnChannelOut,
    SensorRecoveryIn,
    SensorStateOut,
)
from app.api.schemas.system import SensorJobOut, WirelessInterfaceOut
from app.api.schemas.trusted_cas import ProbeTrustedCasIn
from app.core.errors import (
    NotFoundError,
    PermissionDeniedError,
    TrustedCaExpiredError,
    ValidationFailedError,
)
from app.core.permissions import Permission
from app.domain.models import DesiredProbeState, DesiredSensor, ProbeSummary
from app.infrastructure.nats import TrafficCounter
from app.infrastructure.runtime_files import NAME_PATTERN
from app.infrastructure.trusted_cas import TrustedCaStore, is_fingerprint
from app.persistence.models.inventory import ProbeDesiredState, ProbeRecord
from app.services.audit import AuditWriter
from app.services.auth import Principal
from app.services.jobs import JobRequest, JobService, ResourceRef
from app.services.probes import ProbeDetail, ProbeService
from app.services.sensor_logs import SENSOR_NAME_PATTERN
from app.services.system import SystemService
from app.workers.handlers import (
    channel_repair,
    probe_actions,
    probe_lifecycle,
    sensor_actions,
    trusted_cas,
)

router = APIRouter(prefix="/probes", tags=["probes"])


def get_system_service(
    db: DbSession,
    settings: SettingsDep,
    runtime: RuntimeDep,
    nats: NatsDep,
    docker: DockerDep,
) -> SystemService:
    return SystemService(db, settings, runtime, nats, docker)


SystemServiceDep = Annotated[SystemService, Depends(get_system_service)]


def _summary_out(summary: ProbeSummary) -> ProbeSummaryOut:
    return ProbeSummaryOut.model_validate(summary, from_attributes=True)


def _detail_out(detail: ProbeDetail) -> ProbeDetailOut:
    return ProbeDetailOut(
        summary=_summary_out(detail.summary),
        prtg=detail.summary.prtg,
        inventory=ProbeInventoryOut(
            ssh_host=detail.inventory.ssh_host,
            ssh_port=detail.inventory.ssh_port,
            probe_id=detail.inventory.probe_id,
            probe_name=detail.inventory.probe_name,
            access_key_present=detail.inventory.access_key_present,
            pending_transaction=detail.inventory.pending_transaction,
            assigned_sensors=list(detail.inventory.assigned_sensors),
            known_iperf_endpoints=list(detail.inventory.known_iperf_endpoints),
            prtg_object_id=detail.inventory.prtg_object_id,
        ),
        observed=(
            None
            if detail.observed is None
            else ObservedStateOut(
                observed_at=detail.observed.observed_at,
                reachable=detail.observed.reachable,
                service=detail.observed.service,
                package_version=detail.observed.package_version,
                hostname=detail.observed.hostname,
                ca_sha256=detail.observed.ca_sha256,
                config_path=detail.observed.config_path,
                probe_id=detail.observed.probe_id,
                probe_name=detail.observed.probe_name,
                helper_version=detail.observed.helper_version,
                helper_sha256=detail.observed.helper_sha256,
                platform=detail.observed.platform,
                helper_outdated=detail.observed.helper_outdated,
                prtg_identity=detail.observed.prtg_identity,
                error_code=detail.observed.error_code,
                error_details=detail.observed.error_details,
            )
        ),
        sensors=[
            SensorStateOut(
                name=entry.name,
                status=entry.status,
                desired_version=entry.desired_version,
                installed_version=entry.installed_version,
                installed_sha256=entry.installed_sha256,
                expected_sha256=entry.expected_sha256,
                interfaces=list(entry.interfaces),
                helper_state=entry.helper_state,
                installed_helper_sha256=entry.installed_helper_sha256,
                expected_helper_sha256=entry.expected_helper_sha256,
                tool_name=entry.tool_name,
                installed_tool_version=entry.installed_tool_version,
                expected_tool_version=entry.expected_tool_version,
                tool_platform=entry.tool_platform,
                installed_tool_sha256=entry.installed_tool_sha256,
                expected_tool_sha256=entry.expected_tool_sha256,
                tool_supported=entry.tool_supported,
                tool_source=entry.tool_source,
                tool_path=entry.tool_path,
                tool_compatible=entry.tool_compatible,
            )
            for entry in detail.sensors
        ],
        deviations=[
            DeviationOut.model_validate(entry, from_attributes=True)
            for entry in detail.deviations
        ],
        notes=detail.record.notes,
        labels=detail.record.labels,
        prtg_registered_at=detail.record.prtg_registered_at,
        prtg_registered_by=detail.record.prtg_registered_by,
        management_route=(
            None
            if detail.management_route is None
            else ManagementRouteOut(
                host=detail.management_route.host,
                via="tunnel" if detail.management_route.over_overlay else "site",
                observed_at=detail.management_route.observed_at,
                stale=detail.management_route.stale,
            )
        ),
        nats_route=detail.nats_route,
        return_channel=(
            None
            if detail.return_channel is None
            else ReturnChannelOut.model_validate(
                detail.return_channel, from_attributes=True
            )
        ),
        trusted_cas=[
            ProbeTrustedCaOut.model_validate(entry, from_attributes=True)
            for entry in detail.trusted_cas
        ],
    )


@router.get("", response_model=list[ProbeSummaryOut])
async def list_probes(
    probes: ProbeServiceDep,
    system: SystemServiceDep,
    nats: NatsDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> list[ProbeSummaryOut]:
    """The probe table, from cached state.

    Deliberately does not contact any probe: an unreachable host must not make
    the list slow, and the freshness of each row is reported per row.
    """
    connected = await nats.connected_users()
    summaries = await probes.list_summaries(
        connected, expected_ca_sha256=system.expected_ca_fingerprint()
    )
    return [_summary_out(summary) for summary in summaries]


@router.get("/traffic", response_model=list[TrafficCounter])
async def probe_traffic(
    runtime: RuntimeDep,
    nats: NatsDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> list[TrafficCounter]:
    """Directional broker counters for enrolled probe accounts only."""
    return await nats.probe_traffic(set(runtime.list_probe_usernames()))


# --- Actions on a selection -------------------------------------------------
#
# Every route here is registered before the "/{probe_id}/..." ones below, and
# that is load-bearing rather than tidy: FastAPI serves the first route whose
# path matches, so with the single-probe routes first, "/probes/actions/refresh"
# would be read as a refresh of the probe named "actions".
#
# The job they create is the one a rollout already uses: a single job holding
# one lock per probe, so a selection of twelve queues behind whatever else is
# working on those twelve instead of racing it.


async def _selected_records(
    probes: ProbeService, payload: ProbeActionIn
) -> list[ProbeRecord]:
    """Resolve every id before any job exists.

    One unknown id fails the request with 404 and nothing has run. Resolving
    them inside the job would leave a half-applied action and a job to read.
    """
    return [await probes.get_record(probe_id) for probe_id in payload.probe_ids]


async def _fleet_job(
    records: list[ProbeRecord],
    jobs: JobService,
    audit: AuditWriter,
    principal: Principal,
    *,
    job_type: str,
    steps: tuple[str, ...],
    action: str,
    extra_payload: dict[str, object] | None = None,
    audit_after: dict[str, object] | None = None,
) -> JobAccepted:
    """One action, one job, however many probes were selected."""
    single = records[0] if len(records) == 1 else None
    job = await jobs.create(
        JobRequest(
            type=job_type,
            steps=steps,
            resources=tuple(ResourceRef("probe", record.id) for record in records),
            # A selection has no one target: naming twelve probes in the label
            # would fill the job list with a paragraph, and "jobs for this
            # probe" would then answer with a job that is mostly about others.
            # The per-probe outcome is in the job log, where it belongs.
            target_type="probe" if single else None,
            target_id=single.id if single else None,
            target_label=(
                single.nats_username if single else f"{len(records)} probe(s)"
            ),
            payload={
                "probes": [record.nats_username for record in records],
                **(extra_payload or {}),
            },
        ),
        principal,
    )
    # One entry per probe, not one per request: "who installed the CA on
    # berlin-01" has to be answerable whether it was pressed on a detail page
    # or came out of a selection of twelve.
    for record in records:
        audit.record(
            action=action,
            object_type="probe",
            object_id=record.id,
            object_label=record.nats_username,
            after=audit_after,
            job_id=job.id,
        )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/actions/refresh",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def refresh_selected_probes(
    payload: ProbeActionIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_READ))
    ],
) -> JobAccepted:
    """Ask a selection of probes for their state.

    A job where the single-probe route is a synchronous call: one round trip
    is worth waiting for, a dozen over SSH is not.
    """
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_actions.REFRESH_JOB_TYPE,
        steps=probe_actions.REFRESH_STEPS,
        action="probe.refresh",
    )


@router.post(
    "/actions/validate",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def validate_selected_probes(
    payload: ProbeActionIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_READ))
    ],
) -> JobAccepted:
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_actions.VALIDATE_JOB_TYPE,
        steps=probe_actions.VALIDATE_STEPS,
        action="probe.validate",
    )


@router.post(
    "/actions/install-ca",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def install_ca_on_selected_probes(
    payload: ProbeActionIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_actions.INSTALL_CA_JOB_TYPE,
        steps=probe_actions.INSTALL_CA_STEPS,
        action="probe.install_ca",
    )


@router.post(
    "/actions/trusted-cas",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def change_trusted_cas_on_selected_probes(
    payload: ProbeTrustedCasIn,
    probes: ProbeServiceDep,
    settings: SettingsDep,
    runtime: RuntimeDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    """Change which outside CAs the hosts of a selection trust.

    Not install-ca: that one renews this platform's own CA for NATS.

    The assignment is written with the request and the job brings the hosts
    in line with it. A probe that is offline therefore keeps its new
    assignment, shows up as a deviation, and is served by running the job
    again.
    """
    records = await _selected_records(probes, payload)
    store = TrustedCaStore(settings)
    known = store.by_fingerprint()
    if set(payload.assign) & set(payload.unassign) or not all(
        is_fingerprint(sha256) for sha256 in payload.unassign
    ):
        raise ValidationFailedError(fields=["assign", "unassign"])
    for sha256 in payload.assign:
        if store.get(sha256).expired:
            raise TrustedCaExpiredError(
                params={
                    "subject": known[sha256].subject,
                    "not_after": known[sha256].not_after.date().isoformat(),
                }
            )

    def described(fingerprints: list[str]) -> list[dict[str, str]]:
        return [
            {
                "sha256": sha256,
                "subject": known[sha256].subject if sha256 in known else "",
            }
            for sha256 in fingerprints
        ]

    accepted = await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=trusted_cas.JOB_TYPE,
        steps=trusted_cas.STEPS,
        action="probe.trusted_cas",
        audit_after={
            "assigned": described(payload.assign),
            "unassigned": described(payload.unassign),
        },
    )
    # After the job was accepted, so that a refused request changes nothing.
    # The job cannot overtake this: it becomes visible when the request ends.
    for record in records:
        runtime.change_trusted_cas(
            record.nats_username, assign=payload.assign, unassign=payload.unassign
        )
    return accepted


@router.post(
    "/actions/helper-update",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def update_helper_on_selected_probes(
    payload: ProbeActionIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    """Renew the helper on a selection.

    The probe list already knows which rows need it - helper_outdated is a
    column - and this is what turns that column into one action instead of one
    visit per row.
    """
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_actions.HELPER_UPDATE_JOB_TYPE,
        steps=probe_actions.HELPER_UPDATE_STEPS,
        action="probe.helper_update",
    )


@router.post(
    "/actions/mpp-upgrade",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upgrade_mpp_on_selected_probes(
    payload: MppUpgradeIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    """Upgrade the probe package on a selection, one probe after another."""
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_actions.MPP_UPGRADE_JOB_TYPE,
        steps=probe_actions.MPP_UPGRADE_STEPS,
        action="probe.mpp_upgrade",
        extra_payload={"finish_pending": payload.finish_pending},
    )


@router.post(
    "/actions/mpp-migrate",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def migrate_mpp_on_selected_probes(
    payload: MppMigrateIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    """Move a selection to prtgmpprobe 4.x, one probe after another."""
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_actions.MPP_MIGRATE_JOB_TYPE,
        steps=probe_actions.MPP_MIGRATE_STEPS,
        action="probe.mpp_migrate_check" if payload.check_only else "probe.mpp_migrate",
        extra_payload={
            "check_only": payload.check_only,
            "finish_pending": payload.finish_pending,
        },
    )


@router.post(
    "/actions/configure",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def configure_selected_probes(
    payload: ProbeActionIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_lifecycle.CONFIGURE_JOB_TYPE,
        steps=probe_lifecycle.CONFIGURE_STEPS,
        action="probe.configure",
    )


@router.post(
    "/actions/reconcile",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reconcile_selected_probes(
    payload: ProbeActionIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_RECONCILE))
    ],
) -> JobAccepted:
    """Execute the plan on a selection - never a preview.

    The dry run stays on the single-probe route: a preview is something an
    operator reads, and twelve of them at once is not a thing to read.
    """
    records = await _selected_records(probes, payload)
    return await _fleet_job(
        records,
        jobs,
        audit,
        principal,
        job_type=probe_lifecycle.RECONCILE_JOB_TYPE,
        steps=probe_lifecycle.RECONCILE_STEPS,
        action="probe.reconcile",
        # Each probe plans against its own desired state; there is no such
        # thing as one desired state for a selection.
        extra_payload={
            "desired_by_probe": {
                record.nats_username: await probes.desired_document(record)
                for record in records
            }
        },
    )


@router.get("/{probe_id}", response_model=ProbeDetailOut)
async def get_probe(
    probe_id: str,
    probes: ProbeServiceDep,
    system: SystemServiceDep,
    nats: NatsDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> ProbeDetailOut:
    connected = await nats.connected_users()
    detail = await probes.get_detail(
        probe_id,
        connected_users=connected,
        expected_ca_sha256=system.expected_ca_fingerprint(),
    )
    return _detail_out(detail)


@router.post("/{probe_id}/refresh", response_model=ObservedStateOut)
async def refresh_probe(
    probe_id: str,
    probes: ProbeServiceDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> ObservedStateOut:
    """Ask this one probe for its state now.

    Synchronous rather than a job: it is one short round trip, the operator is
    looking at the page, and a job for a read would be ceremony.
    """
    record = await probes.get_record(probe_id)
    observed = await probes.refresh_observed_state(record.nats_username)
    return ObservedStateOut(
        observed_at=observed.observed_at,
        reachable=observed.reachable,
        service=observed.service,
        package_version=observed.package_version,
        hostname=observed.hostname,
        ca_sha256=observed.ca_sha256,
        config_path=observed.config_path,
        probe_id=observed.probe_id,
        probe_name=observed.probe_name,
        helper_version=observed.helper_version,
        helper_sha256=observed.helper_sha256,
        helper_outdated=observed.helper_outdated,
        prtg_identity=observed.prtg_identity,
        error_code=observed.error_code,
        error_details=observed.error_details,
    )


@router.post(
    "/{probe_id}/return-channel/repair",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def repair_return_channel(
    probe_id: str,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> JobAccepted:
    """Reinstall the probe's return channel service, and issue a new
    certificate where the old one is missing, expired or suspect.

    The same job the inventory sync starts when the channel falls silent.
    """
    record = await probes.get_record(probe_id)
    return await _fleet_job(
        [record],
        jobs,
        audit,
        principal,
        job_type=channel_repair.JOB_TYPE,
        steps=channel_repair.STEPS,
        action="probe.channel_repair",
    )


@router.patch("/{probe_id}", response_model=ProbeDetailOut)
async def update_probe(
    probe_id: str,
    payload: ProbeUpdateIn,
    probes: ProbeServiceDep,
    system: SystemServiceDep,
    nats: NatsDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> ProbeDetailOut:
    """Edit only what the web platform owns: label, notes, tags.

    Host, identity and credentials live in runtime/ and are changed by the
    workflows that own them, never by a form.
    """
    record = await probes.get_record(probe_id)
    before = {
        "display_name": record.display_name,
        "notes": record.notes,
        "labels": dict(record.labels),
        "prtg_registered": record.prtg_registered_at is not None,
    }
    if payload.display_name is not None:
        record.display_name = payload.display_name
    if payload.notes is not None:
        record.notes = payload.notes
    if payload.labels is not None:
        record.labels = payload.labels
    # Keep the fallback even while the PRTG API supplies the status.
    if payload.prtg_registered is True:
        record.prtg_registered_at = datetime.now(UTC)
        record.prtg_registered_by = principal.username
    elif payload.prtg_registered is False:
        record.prtg_registered_at = None
        record.prtg_registered_by = None

    audit.record(
        action="probe.update",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        before=before,
        after={
            "display_name": record.display_name,
            "notes": record.notes,
            "labels": dict(record.labels),
            "prtg_registered": record.prtg_registered_at is not None,
        },
    )
    connected = await nats.connected_users()
    detail = await probes.get_detail(
        probe_id,
        connected_users=connected,
        expected_ca_sha256=system.expected_ca_fingerprint(),
    )
    return _detail_out(detail)


# --- Desired state ----------------------------------------------------------


@router.get("/{probe_id}/desired-state", response_model=DesiredStateOut)
async def get_desired_state(
    probe_id: str,
    probes: ProbeServiceDep,
    db: DbSession,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> DesiredStateOut:
    record = await probes.get_record(probe_id)
    row = await db.scalar(
        select(ProbeDesiredState).where(
            ProbeDesiredState.probe_id == record.id,
            ProbeDesiredState.is_current.is_(True),
        )
    )
    if row is None:
        # No explicit intent yet; report what the shell tooling recorded so the
        # form opens on something true rather than empty.
        inventory = probes.inventory_for(record.nats_username)
        return DesiredStateOut(
            version=0,
            sensors=[DesiredSensorIn(name=name) for name in inventory.assigned_sensors],
            probe_name=inventory.probe_name,
            ca_required=True,
        )
    desired = DesiredProbeState.from_document(row.document)
    return DesiredStateOut(
        version=row.version,
        sensors=[
            DesiredSensorIn(
                name=sensor.name,
                version=sensor.version,
                profiles=list(sensor.profiles),
                interfaces=list(sensor.interfaces),
            )
            for sensor in desired.sensors
        ],
        probe_name=desired.probe_name,
        ca_required=desired.ca_required,
        updated_at=row.updated_at,
        author_name=row.author_name,
    )


@router.put("/{probe_id}/desired-state", response_model=DesiredStateOut)
async def set_desired_state(
    probe_id: str,
    payload: DesiredStateIn,
    probes: ProbeServiceDep,
    db: DbSession,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_UPDATE))
    ],
) -> DesiredStateOut:
    """Record what should be true. Applying it is a separate, explicit step."""
    record = await probes.get_record(probe_id)
    current = await db.scalar(
        select(ProbeDesiredState).where(
            ProbeDesiredState.probe_id == record.id,
            ProbeDesiredState.is_current.is_(True),
        )
    )
    document = DesiredProbeState(
        sensors=tuple(
            DesiredSensor(
                name=sensor.name,
                version=sensor.version,
                profiles=tuple(sensor.profiles),
                interfaces=tuple(sensor.interfaces),
            )
            for sensor in payload.sensors
        ),
        probe_name=payload.probe_name,
        ca_required=payload.ca_required,
    ).to_document()

    version = (current.version + 1) if current is not None else 1
    if current is not None:
        current.is_current = False
    row = ProbeDesiredState(
        probe_id=record.id,
        version=version,
        is_current=True,
        document=document,
        author_id=principal.user_id,
        author_name=principal.username,
    )
    db.add(row)
    await db.flush()

    audit.record(
        action="probe.set_desired_state",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        before=None if current is None else current.document,
        after=document,
    )
    return DesiredStateOut(
        version=version,
        sensors=payload.sensors,
        probe_name=payload.probe_name,
        ca_required=payload.ca_required,
        updated_at=row.updated_at,
        author_name=principal.username,
    )


@router.post("/{probe_id}/reconcile", response_model=None)
async def reconcile(
    probe_id: str,
    probes: ProbeServiceDep,
    system: SystemServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_RECONCILE))
    ],
    dry_run: Annotated[bool, Query()] = True,
) -> ReconciliationPlanOut | JSONResponse:
    """Preview with ``dry_run=true`` (the default), execute without it.

    The preview costs nothing and changes nothing. The execution is a job that
    replans from fresh observation first - the probe may have changed since
    the operator looked at the preview.
    """
    if dry_run:
        plan = await probes.plan_reconciliation(
            probe_id, expected_ca_sha256=system.expected_ca_fingerprint()
        )
        return ReconciliationPlanOut(
            probe_username=plan.probe_username,
            deviations=[
                DeviationOut.model_validate(entry, from_attributes=True)
                for entry in plan.deviations
            ],
            actions=[
                PlannedActionOut.model_validate(action, from_attributes=True)
                for action in plan.actions
            ],
            restarts_service=plan.restarts_service,
            is_empty=plan.is_empty,
        )

    record = await probes.get_record(probe_id)
    desired = await probes.desired_document(record)
    job = await jobs.create(
        JobRequest(
            type=probe_lifecycle.RECONCILE_JOB_TYPE,
            steps=probe_lifecycle.RECONCILE_STEPS,
            resources=(ResourceRef("probe", record.id),),
            target_type="probe",
            target_id=record.id,
            target_label=record.nats_username,
            payload={"probe": record.nats_username, "desired": desired},
        ),
        principal,
    )
    audit.record(
        action="probe.reconcile",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        job_id=job.id,
    )
    accepted = JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )
    return JSONResponse(status_code=202, content=accepted.model_dump())


@router.delete(
    "/{probe_id}", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def unenroll_probe(
    probe_id: str,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    settings: SettingsDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.PROBE_DELETE))
    ],
    remove_sensors: Annotated[
        bool,
        Query(description="Remove every sensor from the probe before retiring it"),
    ] = False,
    uninstall_mpp: Annotated[
        bool,
        Query(description="Uninstall the probe software, its config and the CA"),
    ] = False,
) -> JobAccepted:
    """Retire a probe, optionally clearing everything this platform put on it.

    Bare, this removes the management access and the inventory; the probe
    keeps running and stays connected. Each option is a separate decision
    with its own permission, because each destroys something the plain
    unenroll deliberately leaves alone.

    The lock means this waits for any job still working on the probe instead
    of pulling the access out from under it.
    """
    record = await probes.get_record(probe_id)
    if remove_sensors and not principal.has(Permission.SENSOR_REMOVE):
        raise PermissionDeniedError.of(Permission.SENSOR_REMOVE.value)
    if uninstall_mpp and not principal.has(Permission.PROBE_UPDATE):
        raise PermissionDeniedError.of(Permission.PROBE_UPDATE.value)
    # The NATS account goes with the probe, unconditionally. It was created
    # by the enrolment, so retiring the probe retires it - no separate
    # permission, no checkbox. The one exception, the last remaining account,
    # is handled inside the job: it is kept with a warning rather than
    # failing a retirement that has already revoked the probe's access.

    job = await jobs.create(
        JobRequest(
            type=probe_lifecycle.UNENROLL_JOB_TYPE,
            steps=probe_lifecycle.unenroll_steps(
                remove_sensors=remove_sensors,
                uninstall_mpp=uninstall_mpp,
            ),
            resources=(ResourceRef("probe", record.id),),
            target_type="probe",
            target_id=record.id,
            target_label=record.nats_username,
            payload={
                "probe": record.nats_username,
                "remove_sensors": remove_sensors,
                "uninstall_mpp": uninstall_mpp,
            },
        ),
        principal,
    )
    audit.record(
        action="probe.delete",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        job_id=job.id,
        after={
            "remove_sensors": remove_sensors,
            "uninstall_mpp": uninstall_mpp,
        },
    )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.get("/{probe_id}/status", response_model=LiveStatusOut)
async def read_live_status(
    probe_id: str,
    probes: ProbeServiceDep,
    _: Annotated[object, Depends(require_permission(Permission.PROBE_READ))],
) -> LiveStatusOut:
    """Path to the hub and the core, system figures and the MPP service.

    Synchronous like the refresh: one short round trip, read while somebody
    looks at the page. Nothing is stored, so there is nothing to audit.
    """
    record = await probes.get_record(probe_id)
    return LiveStatusOut.model_validate(await probes.live_status(record.nats_username))


@router.get(
    "/{probe_id}/wireless-interfaces",
    response_model=list[WirelessInterfaceOut],
)
async def list_wireless_interfaces(
    probe_id: str,
    probes: ProbeServiceDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_READ))
    ],
) -> list[WirelessInterfaceOut]:
    """The radio interfaces of one probe, asked live.

    Reserving one takes it away from whatever it is doing, so the choice is
    made against the current state and not against a cached one.
    """
    record = await probes.get_record(probe_id)
    interfaces = await probes.wireless_interfaces(record.nats_username)
    return [WirelessInterfaceOut.model_validate(entry) for entry in interfaces]


@router.get(
    "/{probe_id}/sensors/{sensor_name}/jobs",
    response_model=list[SensorJobOut],
)
async def list_sensor_jobs(
    probe_id: str,
    sensor_name: Annotated[str, Path(pattern=SENSOR_NAME_PATTERN.pattern)],
    probes: ProbeServiceDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_READ))
    ],
) -> list[SensorJobOut]:
    """What a sensor's own helper on the probe is measuring, asked live.

    Only a sensor that schedules its own work answers - wlan-auth. Every
    configuration a sensor in PRTG asked for is a job of its own, and one
    nobody asks for any more goes idle before it expires.
    """
    record = await probes.get_record(probe_id)
    jobs = await probes.sensor_jobs(record.nats_username, sensor_name)
    return [SensorJobOut.model_validate(entry) for entry in jobs]


@router.delete(
    "/{probe_id}/sensors/{sensor_name}/jobs/{label}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def forget_sensor_job(
    probe_id: str,
    sensor_name: Annotated[str, Path(pattern=SENSOR_NAME_PATTERN.pattern)],
    label: Annotated[str, Path(pattern=r"^[0-9a-f]{12}$")],
    probes: ProbeServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_CONFIGURE))
    ],
) -> None:
    """Remove a leftover job from a sensor's helper on the probe.

    Immediate rather than a job: it is one request to a running service and
    takes nothing from the probe that its sensor could not register again by
    asking.
    """
    record = await probes.get_record(probe_id)
    removed = await probes.forget_sensor_job(record.nats_username, sensor_name, label)
    audit.record(
        action="sensor.forget_job",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        before={"sensor": sensor_name, "job": label, "removed": removed},
    )


@router.post(
    "/{probe_id}/sensors/{sensor_name}/interfaces/{interface}/reserve",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reserve_probe_interface(
    probe_id: str,
    sensor_name: str,
    interface: str,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_CONFIGURE))
    ],
) -> JobAccepted:
    return await _interface_job(
        probes,
        jobs,
        audit,
        principal,
        probe_id=probe_id,
        sensor_name=sensor_name,
        interface=interface,
        job_type=sensor_actions.RESERVE_INTERFACE_JOB_TYPE,
        steps=sensor_actions.RESERVE_INTERFACE_STEPS,
        action="sensor.reserve_interface",
    )


@router.post(
    "/{probe_id}/sensors/{sensor_name}/interfaces/{interface}/release",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def release_probe_interface(
    probe_id: str,
    sensor_name: str,
    interface: str,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_CONFIGURE))
    ],
) -> JobAccepted:
    return await _interface_job(
        probes,
        jobs,
        audit,
        principal,
        probe_id=probe_id,
        sensor_name=sensor_name,
        interface=interface,
        job_type=sensor_actions.RELEASE_INTERFACE_JOB_TYPE,
        steps=sensor_actions.RELEASE_INTERFACE_STEPS,
        action="sensor.release_interface",
    )


async def _interface_job(
    probes: ProbeService,
    jobs: JobService,
    audit: AuditWriter,
    principal: Principal,
    *,
    probe_id: str,
    sensor_name: str,
    interface: str,
    job_type: str,
    steps: tuple[str, ...],
    action: str,
) -> JobAccepted:
    """Reserving and releasing differ in one helper call and nothing else."""
    record = await probes.get_record(probe_id)
    job = await jobs.create(
        JobRequest(
            type=job_type,
            steps=steps,
            resources=(ResourceRef("probe", record.id),),
            target_type="probe",
            target_id=record.id,
            target_label=f"{interface} @ {record.nats_username}",
            payload={
                "probe": record.nats_username,
                "sensor": sensor_name,
                "interface": interface,
            },
        ),
        principal,
    )
    audit.record(
        action=action,
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        after={"sensor": sensor_name, "interface": interface},
        job_id=job.id,
    )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/{probe_id}/sensors/{sensor_name}/recover",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def recover_sensor_on_probe(
    probe_id: str,
    sensor_name: Annotated[str, Path(pattern=NAME_PATTERN.pattern)],
    payload: SensorRecoveryIn,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_DEPLOY))
    ],
) -> JobAccepted:
    record = await probes.get_record(probe_id)
    recovery = {"sensor": sensor_name, "transaction": payload.transaction}
    job = await jobs.create(
        JobRequest(
            type=sensor_actions.RECOVER_JOB_TYPE,
            steps=sensor_actions.RECOVER_STEPS,
            resources=(ResourceRef("probe", record.id),),
            target_type="probe",
            target_id=record.id,
            target_label=f"{sensor_name} @ {record.nats_username}",
            payload={"probe": record.nats_username, **recovery},
        ),
        principal,
    )
    audit.record(
        action="sensor.recover",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        after=recovery,
        job_id=job.id,
    )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/{probe_id}/sensors/{sensor_name}/remove",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def remove_sensor_from_probe(
    probe_id: str,
    sensor_name: str,
    probes: ProbeServiceDep,
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SENSOR_REMOVE))
    ],
) -> JobAccepted:
    record = await probes.get_record(probe_id)
    job = await jobs.create(
        JobRequest(
            type=sensor_actions.REMOVE_JOB_TYPE,
            steps=sensor_actions.REMOVE_STEPS,
            resources=(ResourceRef("probe", record.id),),
            target_type="probe",
            target_id=record.id,
            target_label=f"{sensor_name} @ {record.nats_username}",
            payload={"probe": record.nats_username, "sensor": sensor_name},
        ),
        principal,
    )
    audit.record(
        action="sensor.remove",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        after={"sensor": sensor_name},
        job_id=job.id,
    )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


# --- Actions ----------------------------------------------------------------


@router.get("/{probe_id}/access-key", response_model=AccessKeyOut)
async def reveal_access_key(
    probe_id: str,
    probes: ProbeServiceDep,
    runtime: RuntimeDep,
    audit: AuditDep,
    _: Annotated[object, Depends(require_permission(Permission.CREDENTIAL_READ))],
) -> AccessKeyOut:
    """Show the PRTG access key.

    A deliberate, audited disclosure: an operator needs the value to paste into
    PRTG, and every reveal leaves a record of who looked.
    """
    record = await probes.get_record(probe_id)
    access_key = runtime.read_access_key(record.nats_username)
    if access_key is None:
        raise NotFoundError.of("access_key", record.nats_username)
    audit.record(
        action="credential.reveal",
        object_type="probe",
        object_id=record.id,
        object_label=record.nats_username,
        comment="PRTG access key revealed",
    )
    return AccessKeyOut(nats_username=record.nats_username, access_key=access_key)
