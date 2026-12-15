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
from app.domain.enums import JobStatus
from app.persistence.models.jobs import Job, ResourceLock
from app.services import job_secrets
from app.services.events import EventBroadcaster, job_topic
from app.services.jobs import JobRequest, JobService, ResourceRef


@asynccontextmanager
async def commit_during_update(
    writer: AsyncSession, contender: AsyncSession
) -> AsyncIterator[None]:
    """Let the contender read the previous state before the writer commits."""
    updating = asyncio.Event()
    connection = await contender.connection()

    @event.listens_for(connection.sync_connection, "before_execute")
    def before_execute(_conn: Any, statement: Any, *_: Any) -> None:
        if statement.is_update:
            updating.set()

    async def commit() -> None:
        async with asyncio.timeout(5):
            await updating.wait()
        await writer.commit()

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(commit())
        yield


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
        assert queue.get_nowait().payload["status"] == "cancelled"
        assert queue.empty()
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
