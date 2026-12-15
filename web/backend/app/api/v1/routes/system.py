"""System status, dashboard and capabilities."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select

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
from app.api.schemas.system import (
    AlertOut,
    AuditEventOut,
    BackupFileOut,
    CapabilitiesOut,
    CertificateOut,
    ContainerStateOut,
    DashboardOut,
    JetStreamOut,
    JobSummaryOut,
    NatsStateOut,
    SetupChecklistOut,
    SetupStepOut,
    SiteSettingsOut,
    StackChannelRequest,
    StackCommitOut,
    StackReleaseNoteOut,
    StackUpdateRequest,
    StackVersionOut,
    SystemStatusOut,
)
from app.core.errors import (
    ConflictError,
    StackUpdateBlockedError,
    StackUpdateUnavailableError,
)
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.domain.enums import JobStatus
from app.domain.setup_checklist import SetupInputs
from app.infrastructure.certificates import CertificateInfo
from app.infrastructure.nats import NatsServerState
from app.infrastructure.prtg_core import PrtgCoreStore
from app.persistence.models.jobs import Job
from app.services.auth import Principal
from app.services.jobs import JobRequest, ResourceRef
from app.services.provisioning import ProvisioningService
from app.services.setup_checklist import setup_checklist
from app.services.stack_update import (
    StackUpdateService,
    installed_release_note,
    installed_version,
    release_notes,
)
from app.services.system import SystemService, SystemStatus
from app.workers.handlers import stack_update as stack_update_handler
from app.workers.handlers import system_actions

logger = get_logger(__name__)

router = APIRouter(tags=["system"])


def get_system_service(
    db: DbSession,
    settings: SettingsDep,
    runtime: RuntimeDep,
    nats: NatsDep,
    docker: DockerDep,
) -> SystemService:
    return SystemService(db, settings, runtime, nats, docker)


SystemServiceDep = Annotated[SystemService, Depends(get_system_service)]


def _certificate_out(info: CertificateInfo) -> CertificateOut:
    return CertificateOut(
        kind=info.kind,
        path=info.path,
        status=info.status,
        subject=info.subject,
        issuer=info.issuer,
        not_after=info.not_after,
        days_remaining=info.days_remaining,
        sha256=info.sha256,
        subject_alt_names=list(info.subject_alt_names),
        key_matches=info.key_matches,
    )


def _nats_out(state: NatsServerState) -> NatsStateOut:
    return NatsStateOut(
        available=state.available,
        healthy=state.healthy,
        server_name=state.server_name,
        version=state.version,
        uptime=state.uptime,
        connections=state.connections,
        slow_consumers=state.slow_consumers,
        jetstream=(
            None
            if state.jetstream is None
            else JetStreamOut(
                enabled=state.jetstream.enabled,
                streams=state.jetstream.streams,
                consumers=state.jetstream.consumers,
                messages=state.jetstream.messages,
                bytes_used=state.jetstream.bytes_used,
                store_used=state.jetstream.store_used,
                store_limit=state.jetstream.store_limit,
                store_usage_ratio=state.jetstream.store_usage_ratio,
            )
        ),
        connected_user_count=len(state.connected_users),
        error_details=state.error_details,
    )


def _status_out(status_data: SystemStatus, dev_auth: bool) -> SystemStatusOut:
    site = status_data.site
    return SystemStatusOut(
        site=SiteSettingsOut(
            nats_fqdn=site.nats_fqdn,
            nats_port=site.nats_port,
            nats_host_ip=site.nats_host_ip,
            ca_http_port=site.ca_http_port,
            ca_organization=site.ca_organization,
            prtg_core_ip=site.prtg_core_ip,
            nats_endpoint=site.nats_endpoint,
            is_configured=site.is_configured,
        ),
        nats=_nats_out(status_data.nats),
        containers=[
            ContainerStateOut(
                name=state.name,
                exists=state.exists,
                running=state.running,
                status=state.status,
                health=state.health,
                image=state.image,
                restart_count=state.restart_count,
            )
            for state in status_data.containers.values()
        ],
        certificates=[_certificate_out(c) for c in status_data.certificates],
        capabilities=CapabilitiesOut(
            docker=status_data.docker_available,
            runtime_state=status_data.runtime_state,
            dev_auth=dev_auth,
        ),
        runtime_missing=list(status_data.runtime_missing),
    )


@router.get("/system", response_model=SystemStatusOut)
async def system_status(
    service: SystemServiceDep,
    settings: SettingsDep,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> SystemStatusOut:
    return _status_out(await service.status(), settings.dev_auth_enabled)


@router.get("/system/capabilities", response_model=CapabilitiesOut)
async def capabilities(
    docker: DockerDep, runtime: RuntimeDep, settings: SettingsDep, _: PrincipalDep
) -> CapabilitiesOut:
    """What this installation supports. Read by the interface on every load.

    Deliberately cheap: this is fetched on every page load, and the update
    readiness it used to carry cost up to three Docker calls for a field the
    interface never read - /system/update answers that question when asked.
    """
    return CapabilitiesOut(
        docker=docker.available,
        runtime_state=runtime.health().state,
        dev_auth=settings.dev_auth_enabled,
    )


@router.get("/dashboard", response_model=DashboardOut)
async def dashboard(
    service: SystemServiceDep,
    probes: ProbeServiceDep,
    nats: NatsDep,
    settings: SettingsDep,
    db: DbSession,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> DashboardOut:
    connected = await nats.connected_users()
    summaries = await probes.list_summaries(
        connected, expected_ca_sha256=service.expected_ca_fingerprint()
    )
    data = await service.dashboard(summaries)
    core = PrtgCoreStore(settings).read()
    setup = await setup_checklist(
        db,
        SetupInputs(
            site_configured=data.system.site.is_configured,
            runtime_state=data.system.runtime_state,
            nats_available=data.system.nats.available,
            prtg_core_url=core.core_url,
            prtg_api=core.usable,
            probes=summaries,
        ),
    )
    return DashboardOut(
        system=_status_out(data.system, settings.dev_auth_enabled),
        probe_total=data.probe_total,
        probe_healthy=data.probe_healthy,
        probe_degraded=data.probe_degraded,
        probe_unreachable=data.probe_unreachable,
        probe_pending=data.probe_pending,
        probe_prtg_missing=data.probe_prtg_missing,
        probes_with_deviations=data.probes_with_deviations,
        failed_jobs_24h=data.failed_jobs_24h,
        running_jobs=data.running_jobs,
        expiring_certificates=[_certificate_out(c) for c in data.expiring_certificates],
        alerts=[AlertOut.model_validate(alert) for alert in data.alerts],
        recent_jobs=[JobSummaryOut.model_validate(job) for job in data.recent_jobs],
        recent_audit=[
            AuditEventOut.model_validate(event) for event in data.recent_audit
        ],
        setup=SetupChecklistOut(
            completed_at=setup.completed_at,
            steps=[
                SetupStepOut(
                    key=step.key,
                    state=step.state,
                    optional=step.optional,
                    detail=step.detail,
                    probe_id=step.probe_id,
                    object_url=step.object_url,
                )
                for step in setup.steps
            ],
        ),
    )


@router.get("/certificates", response_model=list[CertificateOut])
async def certificates(
    service: SystemServiceDep,
    _: Annotated[object, Depends(require_permission(Permission.CERTIFICATE_READ))],
) -> list[CertificateOut]:
    return [_certificate_out(info) for info in service.certificates()]


@router.post(
    "/certificates/server/renew",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def renew_server_certificate(
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        object, Depends(require_permission(Permission.CERTIFICATE_RENEW))
    ],
) -> JobAccepted:
    """Renew and activate the NATS server certificate.

    Restarts the container, so every probe reconnects. The interface asks for
    confirmation before it gets here.
    """
    job = await jobs.create(
        JobRequest(
            type=system_actions.RENEW_CERTIFICATE_JOB_TYPE,
            steps=system_actions.RENEW_CERTIFICATE_STEPS,
            resources=(
                ResourceRef("certificate", "server"),
                ResourceRef("nats", "server"),
            ),
            target_type="certificate",
            target_id="server",
            target_label="server certificate",
        ),
        principal,  # type: ignore[arg-type]
    )
    audit.record(
        action="certificate.renew",
        object_type="certificate",
        object_id="server",
        job_id=job.id,
    )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/system/setup", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def setup_stack(
    jobs: JobServiceDep,
    runtime: RuntimeDep,
    audit: AuditDep,
    principal: Annotated[
        PrincipalDep, Depends(require_permission(Permission.SYSTEM_SETTINGS))
    ],
) -> JobAccepted:
    """Initialise the runtime: CA, server certificate, management key, shared
    account and server configuration - as a job with a live log.

    Only offered while runtime/ is incomplete; an existing installation is
    protected by the same refusal the retired shell setup had.
    """
    if runtime.health().state == "complete":
        raise ConflictError(
            params={"resource": "runtime"},
            details="the runtime is already initialised",
        )
    job = await jobs.create(
        JobRequest(
            type=system_actions.SETUP_JOB_TYPE,
            steps=system_actions.SETUP_STEPS,
            resources=(
                ResourceRef("nats", "server"),
                ResourceRef("certificate", "ca"),
            ),
            target_type="system",
            target_label="stack setup",
        ),
        principal,
    )
    audit.record(action="system.setup", object_type="system", job_id=job.id)
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/system/verify", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def verify_system(
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> JobAccepted:
    job = await jobs.create(
        JobRequest(
            type=system_actions.VERIFY_JOB_TYPE,
            steps=system_actions.VERIFY_STEPS,
            target_type="system",
            target_label="stack verification",
        ),
        principal,  # type: ignore[arg-type]
    )
    audit.record(action="system.verify", object_type="system", job_id=job.id)
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/system/backup", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def create_backup(
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        object, Depends(require_permission(Permission.SYSTEM_RESTART))
    ],
) -> JobAccepted:
    job = await jobs.create(
        JobRequest(
            type=system_actions.BACKUP_JOB_TYPE,
            steps=system_actions.BACKUP_STEPS,
            resources=(ResourceRef("nats", "server"),),
            target_type="system",
            target_label="JetStream backup",
        ),
        principal,  # type: ignore[arg-type]
    )
    audit.record(action="system.backup", object_type="system", job_id=job.id)
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post(
    "/system/export", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def export_runtime(
    jobs: JobServiceDep,
    audit: AuditDep,
    principal: Annotated[
        object, Depends(require_permission(Permission.SYSTEM_RESTART))
    ],
) -> JobAccepted:
    """Archive runtime/ - the CA key, the accounts, the inventory, the database.

    Distinct from the JetStream backup, which covers message data. This is the
    one that decides whether an installation can come back at all, and it is
    why the runtime volume is not a one-way door.
    """
    job = await jobs.create(
        JobRequest(
            type=system_actions.EXPORT_JOB_TYPE,
            steps=system_actions.EXPORT_STEPS,
            resources=(ResourceRef("runtime", "export"),),
            target_type="system",
            target_label="runtime export",
        ),
        principal,  # type: ignore[arg-type]
    )
    audit.record(action="system.export", object_type="system", job_id=job.id)
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.get("/system/backups", response_model=list[BackupFileOut])
async def list_backups(
    settings: SettingsDep,
    docker: DockerDep,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> list[BackupFileOut]:
    provisioning = ProvisioningService(settings, docker)
    return [
        BackupFileOut(
            name=item.name,
            kind=item.kind,
            size_bytes=item.size_bytes,
            created_at=item.created_at,
            sha256=item.sha256,
            download_url=f"/api/v1/system/backups/{item.name}",
        )
        for item in provisioning.list_backups()
    ]


@router.get("/system/backups/{name}")
async def download_backup(
    name: str,
    settings: SettingsDep,
    docker: DockerDep,
    audit: AuditDep,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_RESTART))],
) -> FileResponse:
    """Hand the archive out.

    Behind system.restart rather than system.read: a runtime export contains
    the CA key and every NATS password, so downloading one is the same kind of
    disclosure as revealing a credential - and it is audited like one.
    """
    provisioning = ProvisioningService(settings, docker)
    path = provisioning.backup_path(name)
    audit.record(
        action="system.backup_download",
        object_type="backup",
        object_id=name,
        object_label=name,
        comment="backup archive downloaded",
    )
    return FileResponse(
        path,
        media_type="application/gzip",
        filename=name,
        content_disposition_type="attachment",
    )


@router.post(
    "/system/restart", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def restart_nats(
    jobs: JobServiceDep,
    docker: DockerDep,
    audit: AuditDep,
    principal: Annotated[
        object, Depends(require_permission(Permission.SYSTEM_RESTART))
    ],
) -> JobAccepted:
    """Restart the NATS container. Every probe and the core reconnect."""
    if not docker.available:
        from app.core.errors import DockerUnavailableError

        raise DockerUnavailableError()
    job = await jobs.create(
        JobRequest(
            type=system_actions.RESTART_JOB_TYPE,
            steps=system_actions.RESTART_STEPS,
            resources=(ResourceRef("nats", "server"),),
            target_type="system",
            target_label="prtg-nats",
        ),
        principal,  # type: ignore[arg-type]
    )
    audit.record(action="system.restart", object_type="system", job_id=job.id)
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.get("/system/update", response_model=StackVersionOut)
async def stack_version(
    db: DbSession,
    docker: DockerDep,
    settings: SettingsDep,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> StackVersionOut:
    """Which version is installed, and whether the channel has moved on.

    Reads the cached answer rather than asking the repository. Asking means
    starting a container, which is fine on a timer and far too slow on a page
    load - and a page that takes four seconds to say "up to date" gets read as
    broken. The background check keeps the cache current; POST below forces
    one when somebody wants to know now.
    """
    service = StackUpdateService(settings, docker)
    readiness = await service.readiness()
    project = await service.project() if readiness.available else None
    cached = await service.cached(db)

    # The last one that got there. Ordered by when it finished rather than
    # when it started: a job that ran for twenty minutes and one that ran for
    # two can overlap, and what is being asked is when this installation
    # changed, not when somebody pressed the button.
    last_update = await db.scalar(
        select(Job)
        .where(
            Job.type == stack_update_handler.JOB_TYPE,
            Job.status == JobStatus.SUCCESSFUL,
        )
        .order_by(Job.finished_at.desc())
        .limit(1)
    )
    last_commit = ""
    if last_update is not None and isinstance(last_update.result, dict):
        last_commit = str(last_update.result.get("commit") or "")

    running = service.running_commit()
    checkout = cached.checkout_commit if cached else ""
    remote = cached.remote_commit if cached else ""
    reachable = cached.reachable if cached else False
    # A reading taken before the channel last changed says nothing about the
    # new one. Shown as nothing to install rather than as an update from the
    # old channel until the next check - which a change triggers right away
    # whenever it can.
    channel = await service.channel(db)
    stale = bool(cached and channel and cached.channel != channel.value)
    relation = cached.remote_relation if cached else ""
    if stale:
        remote, relation = "", ""
    state = service.state(
        running=running,
        checkout=checkout,
        remote=remote,
        reachable=reachable,
        relation=relation,
    )
    installed = installed_version(settings.git_version) or (
        cached.checkout_version if cached else ""
    )
    changelog = cached.changelog if cached else ""
    # Only while there is something to install. A rebuild counts: the checkout
    # it builds is the branch tip, so the stored changelog is its changelog.
    notes = (
        release_notes(changelog, installed=installed)
        if state in ("update_available", "rebuild_pending")
        else []
    )
    # From the branch tip's changelog too, which still has the section as
    # long as that history does. A release that merged the test versions away
    # leaves nothing to show, and the page then shows nothing.
    installed_note = installed_release_note(changelog, installed=installed)

    return StackVersionOut(
        running_commit=running,
        running_version=settings.git_version,
        checkout_commit=checkout,
        checkout_dirty=cached.checkout_dirty if cached else False,
        remote_commit=remote,
        channel=(channel.value if channel else "")
        or (cached.channel if cached else ""),
        branch="" if stale or not cached else cached.branch,
        remote_version="" if stale or not cached else cached.remote_version,
        state=state,
        reachable=reachable,
        error=cached.error if cached else "",
        commits=[
            StackCommitOut(
                sha=str(entry.get("sha", "")),
                subject=str(entry.get("subject", "")),
                date=str(entry.get("date", "")),
            )
            for entry in (cached.commits if cached and not stale else [])
        ],
        release_notes=[
            StackReleaseNoteOut(version=note.version, title=note.title, body=note.body)
            for note in notes
        ],
        installed_release_note=(
            StackReleaseNoteOut(
                version=installed_note.version,
                title=installed_note.title,
                body=installed_note.body,
            )
            if installed_note
            else None
        ),
        checked_at=cached.checked_at if cached else None,
        last_update_at=last_update.finished_at if last_update else None,
        last_update_commit=last_commit,
        last_update_job_id=last_update.id if last_update else "",
        checkout_dir=str(project.working_dir) if project else None,
        available=readiness.available,
        unavailable_reason=readiness.reason,
    )


@router.post("/system/update/check", response_model=StackVersionOut)
async def check_for_update(
    db: DbSession,
    docker: DockerDep,
    settings: SettingsDep,
    _: Annotated[object, Depends(require_permission(Permission.SYSTEM_READ))],
) -> StackVersionOut:
    """Ask the repository now instead of waiting for the next pass.

    It never moves the checkout - the branch tip is fetched into a private
    ref at most, for its release notes - which is what makes this safe to
    leave behind a plain read permission.
    """
    service = StackUpdateService(settings, docker)
    readiness = await service.readiness()
    if not readiness.available:
        raise StackUpdateUnavailableError(params={"reason": readiness.reason or ""})

    result = await service.probe(channel=await service.channel(db))
    await service.record(db, result)
    return await stack_version(db, docker, settings, None)


@router.put("/system/update/channel", response_model=StackVersionOut)
async def set_update_channel(
    body: StackChannelRequest,
    db: DbSession,
    docker: DockerDep,
    settings: SettingsDep,
    audit: AuditDep,
    principal: Annotated[
        Principal, Depends(require_permission(Permission.SYSTEM_UPDATE))
    ],
) -> StackVersionOut:
    """Choose which versions this installation takes.

    Behind the update permission rather than the settings one: the channel
    decides which code the next update runs as root on this host, which is
    the same decision as pressing the button.

    Nothing is installed here. The channel is saved and, when the updater can
    run, checked at once, so the page shows what the new channel offers
    instead of a reading taken for the old one.
    """
    service = StackUpdateService(settings, docker)
    before = await service.channel(db)
    await service.set_channel(db, body.channel, user_id=principal.user_id)
    audit.record(
        action="system.update_channel",
        object_type="system",
        before={"channel": before.value if before else None},
        after={"channel": body.channel.value},
    )

    readiness = await service.readiness()
    if readiness.available:
        try:
            result = await service.probe(channel=body.channel)
        except Exception:
            # The choice is saved either way. A check that fails now is
            # repeated by the timer, and failing the request would read as
            # the channel not having been changed.
            logger.exception("update check after a channel change failed")
        else:
            await service.record(db, result)
    return await stack_version(db, docker, settings, None)


@router.post(
    "/system/update", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def start_update(
    db: DbSession,
    jobs: JobServiceDep,
    docker: DockerDep,
    settings: SettingsDep,
    audit: AuditDep,
    principal: Annotated[object, Depends(require_permission(Permission.SYSTEM_UPDATE))],
    body: StackUpdateRequest | None = None,
) -> JobAccepted:
    """Update the installation to the tip of its branch, or rebuild in place.

    The rebuild is the same machinery with two steps left out, for the state
    where somebody pulled on the host and never built: the checkout already
    holds the code, and nothing about fixing that needs a console.

    Administrator only. Whoever can do this decides which code runs as root on
    this host - the updater holds the Docker socket - so it sits behind its own
    permission rather than alongside the other system actions.

    Refused while any other job is running or waiting. A rollout that is halfway
    through a probe when the API is replaced comes back looking like a failure
    with no way to tell where it stopped, and waiting a minute is cheaper than
    that. This is checked here rather than only in the handler so the interface
    can say so before anything is created.
    """
    service = StackUpdateService(settings, docker)
    readiness = await service.readiness()
    if not readiness.available:
        raise StackUpdateUnavailableError(params={"reason": readiness.reason or ""})

    # The branch this installation actually follows, for the job's label. The
    # setting can be empty, and "update to " reads like a bug.
    cached = await service.cached(db)
    branch_label = (
        (cached.remote_version or cached.branch) if cached else ""
    ) or "HEAD"

    busy = await db.scalar(
        select(func.count())
        .select_from(Job)
        .where(
            Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.DETACHED])
        )
    )
    if busy:
        raise StackUpdateBlockedError(params={"reason": "jobs_running"})

    mode = body.mode if body else "update"
    job = await jobs.create(
        JobRequest(
            type=stack_update_handler.JOB_TYPE,
            steps=stack_update_handler.STEPS,
            payload={"mode": mode},
            # One resource, and deliberately not nats:server. A handover leaves
            # the lock held by a job no worker is carrying, and the lease then
            # keeps the backup and the restart out for half an hour over an
            # update that has long finished.
            resources=(ResourceRef("stack", "installation"),),
            target_type="system",
            target_label=branch_label,
        ),
        principal,  # type: ignore[arg-type]
    )
    audit.record(
        action="system.update" if mode == "update" else "system.rebuild",
        object_type="system",
        job_id=job.id,
    )
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )
