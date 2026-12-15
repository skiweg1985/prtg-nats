"""Cancellation competes with the worker on another SQLite connection."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import ConflictError, NotFoundError
from app.domain.enums import JobStatus, JobStepStatus
from app.persistence.models.inventory import Deployment, DeploymentTarget
from app.persistence.models.jobs import Job, JobEvent, ResourceLock
from app.services import job_secrets
from app.services.events import EventBroadcaster, StreamEvent, job_topic
from app.services.jobs import JobRequest, JobService, ResourceRef


@asynccontextmanager
async def on_update(session: AsyncSession) -> AsyncIterator[asyncio.Event]:
    """An event set as soon as ``session`` sends an UPDATE to SQLite.

    Set before the statement runs, so it may still be waiting for the write
    lock. The listener goes again on exit; a pooled connection outlives the
    test and would keep it otherwise.
    """
    updating = asyncio.Event()
    connection = (await session.connection()).sync_connection

    def before_execute(_conn: Any, statement: Any, *_: Any) -> None:
        if getattr(statement, "is_update", False):
            updating.set()

    event.listen(connection, "before_execute", before_execute)
    try:
        yield updating
    finally:
        event.remove(connection, "before_execute", before_execute)


@asynccontextmanager
async def commit_during_update(
    writer: AsyncSession, contender: AsyncSession
) -> AsyncIterator[None]:
    """Let the contender read the previous state before the writer commits."""
    async with on_update(contender) as updating:

        async def commit() -> None:
            async with asyncio.timeout(5):
                await updating.wait()
            await writer.commit()

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(commit())
            yield


def drain(queue: asyncio.Queue[StreamEvent]) -> list[StreamEvent]:
    received = []
    while not queue.empty():
        received.append(queue.get_nowait())
    return received


async def test_cancel_during_claim_leaves_the_job_with_the_worker(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    events = EventBroadcaster()
    async with session_factory() as worker, session_factory() as api:
        jobs = JobService(worker, events)
        job = await jobs.create(
            JobRequest(
                type="probe.validate",
                steps=("check",),
                resources=(ResourceRef("probe", "probe-1"),),
            )
        )
        await worker.commit()
        job_secrets.hand(job.id, {"transient": "for-worker"})
        claimed = await jobs.claim_next_queued()
        assert claimed is not None
        assert await jobs.try_acquire_locks(claimed) is None
        queue = await events.register(job_topic(job.id))
        await jobs.mark_running(claimed)
        assert queue.get_nowait().payload["status"] == "running"

        stale = await api.get(Job, job.id)
        assert stale is not None and stale.status is JobStatus.QUEUED
        async with commit_during_update(worker, api):
            response = await JobService(api, events).request_cancel(job.id)
        await api.commit()
        assert response.status is JobStatus.RUNNING
        assert response.started_at == claimed.started_at
        assert response.finished_at is None
        assert response.cancel_requested
        assert queue.empty()
        assert job_secrets.take(job.id) == {"transient": "for-worker"}
        await worker.refresh(claimed)
        assert claimed.status is JobStatus.RUNNING and claimed.cancel_requested
        assert await worker.scalar(select(ResourceLock.job_id)) == job.id


@pytest.mark.parametrize("seen_running", [False, True])
async def test_cancel_during_finish_cannot_change_the_finished_job(
    session_factory: async_sessionmaker[AsyncSession],
    seen_running: bool,
) -> None:
    events = EventBroadcaster()
    async with session_factory() as worker, session_factory() as api:
        jobs = JobService(worker, events)
        job = await jobs.create(JobRequest(type="probe.validate", steps=("check",)))
        await worker.commit()
        await jobs.claim_next_queued()
        if seen_running:
            await worker.commit()
        stale = await api.get(Job, job.id)
        assert stale is not None
        assert stale.status is (JobStatus.RUNNING if seen_running else JobStatus.QUEUED)
        await jobs.finish(job, JobStatus.SUCCESSFUL, result={"checked": True})
        queue = await events.register(job_topic(job.id))

        async with commit_during_update(worker, api):
            with pytest.raises(ConflictError) as conflict:
                await JobService(api, events).request_cancel(job.id)
        assert conflict.value.params["status"] == "successful"
        assert queue.empty()
        stored = await api.get(Job, job.id, populate_existing=True)
        assert stored is not None and not stored.cancel_requested
        assert stored.status is JobStatus.SUCCESSFUL
        assert stored.result == {"checked": True}
        assert stored.finished_at == job.finished_at


@pytest.mark.parametrize("blocked", [False, True])
async def test_worker_cannot_claim_or_mark_a_cancelled_candidate_blocked(
    session_factory: async_sessionmaker[AsyncSession], blocked: bool
) -> None:
    events = EventBroadcaster()
    async with session_factory() as worker, session_factory() as api:
        jobs = JobService(api, events)
        request = JobRequest(
            type="probe.validate",
            steps=("check",),
            resources=(ResourceRef("probe", "probe-1"),),
        )
        if blocked:
            holder = await jobs.create(request)
            await jobs.claim_next_queued()
            assert await jobs.try_acquire_locks(holder) is None
        job = await jobs.create(request)
        await api.commit()
        queue = await events.register(job_topic(job.id))
        await jobs.request_cancel(job.id)

        async with commit_during_update(api, worker):
            assert await JobService(worker, events).claim_next_queued() is None
        await worker.commit()
        stored = await worker.get(Job, job.id, populate_existing=True)
        assert stored is not None and stored.status is JobStatus.CANCELLED
        assert stored.started_at is None and stored.finished_at is not None
        assert not stored.cancel_requested
        assert stored.blocked_reason_key is None and stored.blocked_by_job_id is None
        assert {step.status for step in stored.steps} == {JobStepStatus.SKIPPED}
        line, status = drain(queue)
        assert (line.kind, line.payload["code"]) == ("job.event", "jobs.cancelled")
        assert (status.kind, status.payload["status"]) == ("job.status", "cancelled")
        if blocked:
            assert await worker.scalar(select(ResourceLock.job_id)) == holder.id


async def test_rolled_back_cancellation_keeps_the_secret_and_stream_open(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    events = EventBroadcaster()
    async with session_factory() as api:
        jobs = JobService(api, events)
        job = await jobs.create(JobRequest(type="probe.validate", steps=("check",)))
        job_id = job.id
        await api.commit()
        job_secrets.hand(job_id, {"transient": "for-worker"})
        queue = await events.register(job_topic(job_id))
        await jobs.request_cancel(job_id)
        await api.rollback()
        assert await jobs.claim_next_queued() is not None
        await api.commit()
        assert queue.empty()
        assert job_secrets.take(job_id) == {"transient": "for-worker"}


async def test_detached_job_only_receives_a_request_and_missing_job_stays_missing(
    db: AsyncSession,
) -> None:
    events = EventBroadcaster()
    jobs = JobService(db, events)
    job = await jobs.create(JobRequest(type="stack.update", steps=("build",)))
    await jobs.detach(job)
    queue = await events.register(job_topic(job.id))
    requested = await jobs.request_cancel(job.id)
    assert requested.status is JobStatus.DETACHED and requested.cancel_requested
    assert requested.finished_at is None and queue.empty()
    with pytest.raises(NotFoundError):
        await jobs.request_cancel("missing")


async def test_two_cancellations_at_once_cancel_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    events = EventBroadcaster()
    async with session_factory() as first, session_factory() as second:
        job = await JobService(first, events).create(
            JobRequest(type="probe.validate", steps=("check",))
        )
        await first.commit()
        job_secrets.hand(job.id, {"transient": "for-worker"})
        queue = await events.register(job_topic(job.id))

        accepted = await JobService(first, events).request_cancel(job.id)
        assert accepted.status is JobStatus.CANCELLED
        # The second UPDATE is sent while the first transaction still holds
        # the write lock, and only proceeds once it has committed.
        async with commit_during_update(first, second):
            with pytest.raises(ConflictError) as conflict:
                await JobService(second, events).request_cancel(job.id)
        await second.commit()

    assert conflict.value.params["status"] == "cancelled"
    assert [entry.kind for entry in drain(queue)] == ["job.event", "job.status"]
    assert job_secrets.take(job.id) == {}
    async with session_factory() as db:
        logged = await db.scalars(
            select(JobEvent.code).where(JobEvent.job_id == job.id)
        )
        assert list(logged) == ["jobs.cancelled"]


@pytest.mark.parametrize(
    ("savepoint", "outer"),
    [("commit", "rollback"), ("rollback", "commit"), ("commit", "commit")],
)
async def test_a_cancellation_is_announced_only_when_every_level_commits(
    session_factory: async_sessionmaker[AsyncSession], savepoint: str, outer: str
) -> None:
    events = EventBroadcaster()
    async with session_factory() as api:
        jobs = JobService(api, events)
        job = await jobs.create(JobRequest(type="probe.validate", steps=("check",)))
        job_id = job.id
        await api.commit()
        job_secrets.hand(job_id, {"transient": "for-worker"})
        queue = await events.register(job_topic(job_id))

        # A real write first: pysqlite only opens the transaction a savepoint
        # can live in when it sees one.
        await jobs.create(JobRequest(type="probe.validate", steps=("other",)))
        nested = await api.begin_nested()
        await jobs.request_cancel(job_id)
        await (nested.commit() if savepoint == "commit" else nested.rollback())
        assert queue.empty()
        await (api.commit() if outer == "commit" else api.rollback())

        announced = savepoint == outer == "commit"
        assert [entry.kind for entry in drain(queue)] == (
            ["job.event", "job.status"] if announced else []
        )
        assert job_secrets.take(job_id) == (
            {} if announced else {"transient": "for-worker"}
        )
        # Nothing is left waiting on the session for a later commit to fire.
        assert not api.sync_session.info.get("prtg_nats.after_commit")
        job_secrets.hand(job_id, {"transient": "again"})
        await jobs.create(JobRequest(type="probe.validate", steps=("reuse",)))
        await api.commit()
        assert queue.empty()
        assert job_secrets.take(job_id) == {"transient": "again"}

        stored = await api.get(Job, job_id, populate_existing=True)
        assert stored is not None
        assert stored.status is (JobStatus.CANCELLED if announced else JobStatus.QUEUED)


async def test_a_stale_finish_cannot_overwrite_the_outcome(db: AsyncSession) -> None:
    events = EventBroadcaster()
    jobs = JobService(db, events)
    job = await jobs.create(JobRequest(type="probe.validate", steps=("check",)))
    assert await jobs.finish(job, JobStatus.SUCCESSFUL, result={"checked": True})
    queue = await events.register(job_topic(job.id))
    finished_at = job.finished_at

    assert not await jobs.finish(job, JobStatus.CANCELLED)
    assert queue.empty()
    assert job.status is JobStatus.SUCCESSFUL
    assert job.result == {"checked": True} and job.finished_at == finished_at


@pytest.mark.parametrize("outcome", [JobStatus.FAILED, JobStatus.CANCELLED])
async def test_an_unfinished_rollout_closes_with_its_job(
    db: AsyncSession, outcome: JobStatus
) -> None:
    """A handler that raised, or a worker that died, never finalised it."""
    jobs = JobService(db, EventBroadcaster())
    job = await jobs.create(JobRequest(type="sensor.deploy", steps=("deploy",)))
    deployment = Deployment(
        sensor_name="dns-check", sensor_version="1.0.0", job_id=job.id
    )
    db.add(deployment)
    await db.flush()
    db.add_all(
        [
            DeploymentTarget(
                deployment_id=deployment.id,
                probe_id="probe-1",
                probe_label="mpp-berlin-01",
                status=JobStatus.SUCCESSFUL,
            ),
            DeploymentTarget(
                deployment_id=deployment.id,
                probe_id="probe-2",
                probe_label="mpp-berlin-02",
            ),
        ]
    )
    await db.flush()

    await jobs.finish(job, outcome, error_code="jobs.orphaned")
    assert not await jobs.finish(job, JobStatus.SUCCESSFUL)

    await db.refresh(deployment)
    assert deployment.status is outcome
    reached, unreached = sorted(deployment.targets, key=lambda t: t.probe_id)
    assert reached.status is JobStatus.SUCCESSFUL and reached.error_code is None
    assert unreached.status is outcome and unreached.finished_at is not None
    assert unreached.error_code == (
        "jobs.orphaned" if outcome is JobStatus.FAILED else None
    )


async def test_the_claim_clears_the_blocked_reason_in_the_same_write(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    events = EventBroadcaster()
    request = JobRequest(
        type="probe.validate",
        steps=("check",),
        resources=(ResourceRef("probe", "probe-1"),),
    )
    async with session_factory() as worker, session_factory() as reader:
        jobs = JobService(worker, events)
        holder = await jobs.create(request)
        await jobs.claim_next_queued()
        assert await jobs.try_acquire_locks(holder) is None
        waiting = await jobs.create(request)
        await worker.commit()
        assert await jobs.claim_next_queued() is None
        await worker.commit()
        await jobs.release_locks(holder.id)
        await jobs.finish(holder, JobStatus.SUCCESSFUL)
        await worker.commit()

        claimed = await jobs.claim_next_queued()
        assert claimed is waiting
        assert claimed.blocked_reason_key is None and claimed.blocked_by_job_id is None
        assert await jobs.try_acquire_locks(claimed) is None
        await worker.commit()
        # Before mark_running: what any other reader sees once the claim lands.
        stored = await reader.get(Job, waiting.id)
        assert stored is not None and stored.status is JobStatus.RUNNING
        assert stored.blocked_reason_key is None and stored.blocked_by_job_id is None
