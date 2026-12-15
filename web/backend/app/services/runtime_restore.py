"""One offline transaction for both API startup and the recovery CLI.

The API hands a DETACHED job to its next process. Only that process, before
opening SQLite or starting workers, exports the last committed state and stops
NATS. A volume lock excludes an offline CLI while the API owns the database.
The marker and the old files survive outside both databases: a restored DB
cannot know about the job that installed it. Recreate that job under the same
id and commit its result and audit event together before discarding the old DB.

Renames are atomic per entry, not per volume. Until `installing` exists only
old entries have moved. Afterwards the live directory contains only new ones.
This makes rollback repeatable even if the host dies between two renames.
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    DockerUnavailableError,
    RestoreFailedError,
    RestoreInvalidError,
    ValidationFailedError,
    technical_details,
)
from app.core.logging import get_logger
from app.core.permissions import RoleName
from app.domain.enums import AuditResult, JobStatus, JobStepStatus, LogLevel
from app.infrastructure.docker import DockerAdapter, StackContainer
from app.persistence.models.identity import Session
from app.persistence.models.jobs import Job, JobStep, ResourceLock
from app.persistence.models.updates import StackUpdate
from app.persistence.schema import ensure_schema
from app.persistence.session import create_engine, session_scope
from app.services.audit import AuditContext, AuditWriter
from app.services.auth import Principal
from app.services.events import get_broadcaster
from app.services.jobs import JobRequest, JobService, ResourceRef
from app.services.provisioning import ProvisioningService
from app.services.restore_staging import (
    ACTIVE_ADMIN,
    Preview,
    RestoreStaging,
    exclusive,
)
from app.services.runtime_export import DATABASE, EXCLUDED
from app.services.setup_code import SetupCodeStore

logger = get_logger(__name__)
RESTORE = "system.restore"
ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.DETACHED)
STEPS = ("backup", "restore")


class Pending(BaseModel):
    preview: Preview
    actor: str
    actor_id: str | None = None
    source_ip: str | None = None
    setup: bool = False
    job_id: str | None = None
    correlation_id: str | None = None
    started_at: datetime


class RuntimeRestore:
    def __init__(self, settings: Settings, docker: DockerAdapter) -> None:
        self.settings = settings
        self.docker = docker
        self.provisioning = ProvisioningService(settings, docker)
        self.staging = RestoreStaging(settings)
        self.pending = self.staging.pending
        self.previous = self.pending / "previous"
        self.installing = self.pending / "installing"
        self.code = SetupCodeStore(settings)

    def _check_environment(self) -> None:
        if not self.docker.available:
            raise DockerUnavailableError()
        if (
            self.settings.effective_database_url
            != f"sqlite+aiosqlite:///{self.settings.runtime_dir / DATABASE}"
        ):
            raise ConflictError(
                params={"resource": "database"},
                details="restore requires runtime/web.db",
            )

    def prepare(self, upload_id: str, record: Pending) -> None:
        self._check_environment()
        path = self.staging.root / upload_id
        (path / "request.json").write_text(record.model_dump_json(), encoding="utf-8")
        path.rename(self.pending)

    async def request(
        self,
        db: AsyncSession,
        jobs: JobService,
        upload_id: str,
        confirmation: str,
        principal: Principal | None,
        source_ip: str | None,
    ) -> Job:
        with exclusive(self.staging.root):
            if self.pending.exists():
                raise ConflictError(params={"resource": "jobs"})
            preview = self.staging.lookup(upload_id)
            if confirmation != preview.archive:
                raise ValidationFailedError(fields=["confirmation"])
            if not preview.web_user_count:
                raise RestoreInvalidError(
                    details="web restore requires an administrator"
                )
            job = await jobs.create(
                JobRequest(
                    type=RESTORE,
                    steps=STEPS,
                    target_type="system",
                    target_label=preview.archive,
                    resources=(
                        ResourceRef("runtime", "export"),
                        ResourceRef("stack", "installation"),
                        ResourceRef("nats", "server"),
                    ),
                ),
                principal if principal and not principal.is_development else None,
            )
            # create() flushed the insert: SQLite now serialises this check
            # with a competing export or update in the same transaction.
            busy = await db.scalar(
                select(Job.id).where(Job.id != job.id, Job.status.in_(ACTIVE)).limit(1)
            )
            if busy or await jobs.try_acquire_locks(job):
                raise ConflictError(params={"resource": "jobs"})
            job.started_at = datetime.now(UTC)
            record = Pending(
                preview=preview,
                actor=principal.username if principal else "setup",
                actor_id=job.requested_by_id,
                source_ip=source_ip,
                setup=principal is None,
                job_id=job.id,
                started_at=job.started_at,
                correlation_id=job.correlation_id,
            )
            await jobs.detach(job)
            self.prepare(upload_id, record)
            try:
                await db.commit()
            except BaseException:
                self.pending.rename(self.staging.root / upload_id)
                raise
            return job

    async def restart(self) -> None:
        try:
            await self.docker.restart_web_api()
        except Exception as exc:
            logger.exception("could not restart the API for restore")
            record = self._record()
            async with session_scope() as db:
                await self._report(db, record, error=exc)
            if record.setup:
                self.code.release()
            self._clear()

    def _record(self) -> Pending:
        return Pending.model_validate_json((self.pending / "request.json").read_bytes())

    def _accepted(self, job_id: str) -> bool:
        # A crash between publishing the directory and committing the request
        # must not turn a rolled-back request into a restore on next startup.
        database = self.settings.runtime_dir / DATABASE
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
            return (
                db.execute(
                    "SELECT 1 FROM job WHERE id=? AND type=? AND status=?",
                    (job_id, RESTORE, JobStatus.DETACHED.value),
                ).fetchone()
                is not None
            )

    def _clear(self) -> None:
        # One rename is the commit point. An interruption during deletion
        # must not turn a completed restore into a partial rollback.
        garbage = self.pending.with_name("completed")
        self.pending.rename(garbage)
        shutil.rmtree(garbage, ignore_errors=True)

    async def settle(self) -> bool:
        """Called under the runtime lock before the application's init_engine."""
        self.staging.cleanup()
        if not self.pending.exists():
            return False
        record = self._record()
        safety = self.pending / "safety"
        try:
            if self.previous.exists():
                raise RestoreFailedError(details="restore interrupted during swap")
            if record.job_id and not self._accepted(record.job_id):
                if record.setup:
                    self.code.release()
                self._clear()
                return False
            self._check_environment()
            backup = await asyncio.to_thread(self.provisioning.export_runtime)
            safety.write_text(Path(backup.archive).name, encoding="utf-8")
            proxy = await self.docker.inspect(StackContainer.WEB_PROXY)
            if proxy.exists:
                (self.pending / "proxy").touch()
            self.previous.mkdir(mode=0o700)
            await self._stop()
            self._move(self.settings.runtime_dir, self.previous)
            self.installing.touch()
            self._move(self.pending / "runtime", self.settings.runtime_dir)
            await self._activate(record)
        except Exception as exc:
            logger.exception(
                "runtime restore failed; reverting", extra={"job": record.job_id}
            )
            if self.previous.exists():
                if self.installing.exists():
                    await self._stop()
                    failed = self.pending / "failed"
                    failed.mkdir(exist_ok=True)
                    self._move(self.settings.runtime_dir, failed)
                    self.installing.unlink()
                self._move(self.previous, self.settings.runtime_dir)
            if record.setup:
                self.code.release()
            try:
                if record.job_id:
                    engine = create_engine(self.settings)
                    try:
                        async with async_sessionmaker(engine).begin() as db:
                            await self._report(db, record, error=exc)
                    finally:
                        await engine.dispose()
            finally:
                if self.previous.exists():
                    # The original configuration may itself be broken. Keep
                    # the API available to diagnose it and try another export.
                    try:
                        await self._start()
                    except Exception:
                        logger.exception("could not start services after rollback")
            self._clear()
            if record.job_id is None:
                raise RestoreFailedError(details=technical_details(exc)) from exc
            return False
        self._clear()
        return True

    @staticmethod
    def _move(source: Path, destination: Path) -> None:
        for entry in list(source.iterdir()):
            if entry.name not in EXCLUDED:
                entry.rename(destination / entry.name)

    async def _stop(self) -> None:
        # Stop unconditionally: inspect() also returns absent on a socket error.
        await self.docker.stop(StackContainer.NATS)
        if (self.pending / "proxy").exists():
            await self.docker.stop(StackContainer.WEB_PROXY)

    async def _start(self) -> None:
        try:
            await self.docker.start(StackContainer.NATS)
            state = await self.docker.wait_healthy(StackContainer.NATS)
            if not state.running or state.health not in (None, "healthy"):
                raise RestoreFailedError(details="NATS did not become healthy")
        finally:
            if (self.pending / "proxy").exists():
                await self.docker.start(StackContainer.WEB_PROXY)

    async def _activate(self, record: Pending) -> None:
        # A missing snapshot after preview must never become an empty database
        # through ensure_schema. Only pre-manifest console recovery can start
        # without one, and only if there was none at preview either.
        database = self.settings.runtime_dir / DATABASE
        legacy = (
            record.job_id is None
            and not record.setup
            and record.preview.format_version is None
            and record.preview.web_user_count is None
        )
        if legacy:
            database.touch(mode=0o600, exist_ok=False)
        elif not database.is_file() or not database.stat().st_size:
            raise RestoreInvalidError(details="missing web.db after preview")
        engine = create_engine(self.settings)
        try:
            await ensure_schema(engine)
            self.provisioning.ensure_web_certificate()
            self.provisioning.ensure_probe_ca()
            self.provisioning.publish_public_material()
            # Never reactivate an archived setup code or a logged-out session.
            self.code.consume()
            async with async_sessionmaker(engine).begin() as db:
                await db.execute(delete(Session))
                # The export itself can be in flight in this snapshot. No
                # queued work, container ids or leases belong to this host.
                await db.execute(delete(ResourceLock))
                await db.execute(update(StackUpdate).values(settled=True))
                await db.execute(
                    update(Job)
                    .where(Job.status.in_(ACTIVE))
                    .values(status=JobStatus.CANCELLED, finished_at=datetime.now(UTC))
                )
                await self._start()
                await self._report(db, record)
                # Check the final state as well: migrations and cleanup have
                # now run, and the previous installation can still be recovered.
                await db.flush()
                if not legacy and not await db.scalar(
                    text(ACTIVE_ADMIN), {"role": RoleName.ADMINISTRATOR.value}
                ):
                    raise RestoreInvalidError(
                        details="web.db has no active administrator"
                    )
        finally:
            await engine.dispose()
        if legacy:
            logger.warning(
                "This legacy export has no web accounts. Run 'sudo ./prtg-nats "
                "setup-code' on the host to create the first administrator."
            )

    async def _report(
        self, db: AsyncSession, record: Pending, error: Exception | None = None
    ) -> None:
        jobs = JobService(db, get_broadcaster())
        preview = record.preview
        summary = preview.model_dump(mode="json")
        safety = self.pending / "safety"
        if safety.is_file():
            summary["safety_backup"] = safety.read_text(encoding="utf-8")
        if record.job_id:
            job = await db.get(Job, record.job_id)
            if job is None:
                job = Job(
                    id=record.job_id,
                    type=RESTORE,
                    status=JobStatus.DETACHED,
                    target_type="system",
                    target_label=preview.archive,
                    requested_by_name=record.actor,
                    correlation_id=record.correlation_id,
                    started_at=record.started_at,
                    created_at=record.started_at,
                    steps=[
                        JobStep(name=name, position=i) for i, name in enumerate(STEPS)
                    ],
                )
                db.add(job)
                await db.flush()
            if job.type != RESTORE:
                raise RestoreFailedError(details="job id collision")
            if job.status.is_terminal:
                return
            if safety.is_file():
                await jobs.log(
                    job,
                    "jobs.stack.backup_taken",
                    step="backup",
                    params={"archive": summary["safety_backup"]},
                )
            for step in job.steps:
                failed = error and (step.name != "backup" or not safety.is_file())
                await jobs.finish_step(
                    job,
                    step.name,
                    JobStepStatus.FAILED if failed else JobStepStatus.SUCCEEDED,
                )
            await jobs.log(
                job,
                "jobs.failed" if error else "jobs.system.restored",
                level=LogLevel.ERROR if error else LogLevel.INFO,
                params={"reason": RestoreFailedError.code, "archive": preview.archive},
                raw=technical_details(error) if error else None,
            )
            await jobs.finish(
                job,
                JobStatus.FAILED if error else JobStatus.SUCCESSFUL,
                result=summary,
                error_code=RestoreFailedError.code if error else None,
                error_details=technical_details(error) if error else None,
            )
            await jobs.release_locks(job.id)
        event = AuditWriter(db, AuditContext(None, record.source_ip)).record(
            action=RESTORE,
            object_type="backup",
            object_label=preview.archive,
            job_id=record.job_id,
            actor_name=record.actor,
            actor_id=record.actor_id,
            result=AuditResult.FAILURE if error else AuditResult.SUCCESS,
            error_code=RestoreFailedError.code if error else None,
            after=summary,
        )
        event.correlation_id = record.correlation_id
        logger.info(
            RESTORE,
            extra={
                "result": event.result.value,
                "actor": record.actor,
                "job": record.job_id,
                "preview": summary,
            },
        )
