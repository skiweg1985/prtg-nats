"""An invitation, its callback report and its job must agree across requests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import EnrollmentTokenInvalidError
from app.domain.enums import JobStatus
from app.infrastructure.overlay import OverlayRuntime
from app.persistence.models import AuditEvent, EnrollmentToken, Job
from app.services.enrollment import (
    IPERF,
    PROBE,
    EnrollmentService,
    EnrolmentTarget,
    IssuedToken,
)
from tests.api.test_enrollment import _enable_overlay, _sign_in


@pytest.fixture(params=[PROBE, IPERF])
async def invitation(
    request: pytest.FixtureRequest,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> IssuedToken:
    payload = (
        {"nats_username": "mpp-berlin"}
        if request.param == PROBE
        else {"name": "berlin"}
    )
    async with session_factory.begin() as db:
        return await EnrollmentService(db, settings).issue(
            EnrolmentTarget(request.param, payload, expected_host=None, ttl_minutes=5),
            None,
        )


def _callback(invitation: IssuedToken) -> str:
    route = "callback" if invitation.record.kind == PROBE else "iperf-callback"
    return f"/api/v1/enroll/{invitation.token}/{route}"


async def test_concurrent_callbacks_start_exactly_one_job(
    invitation: IssuedToken,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both anonymous requests must have read the open invitation in their own
    # sessions before either writes. A signed-in session can serialise the reads.
    barrier = asyncio.Barrier(2)
    resolve = EnrollmentService.resolve

    async def resolve_together(
        self: EnrollmentService, token: str, *, kind: str | None = None
    ) -> EnrollmentToken:
        record = await resolve(self, token, kind=kind)
        await barrier.wait()
        return record

    monkeypatch.setattr(EnrollmentService, "resolve", resolve_together)
    reports = [
        {"hostname": f"{name}.example.test", "host_keys": [f"ssh-ed25519 {name}"]}
        for name in ("first", "second")
    ]
    async with asyncio.timeout(10):
        responses = await asyncio.gather(
            *(client.post(_callback(invitation), json=report) for report in reports)
        )

    statuses = [response.status_code for response in responses]
    assert sorted(statuses) == [200, 404]
    refused = responses[statuses.index(404)]
    assert refused.json()["error"]["code"] == "enrollment.token_invalid"
    winner = statuses.index(200)
    job_id = responses[winner].json()["job_id"]
    async with session_factory() as db:
        record = (await db.scalars(select(EnrollmentToken))).one()
        job = (await db.scalars(select(Job))).one()
        audit = (await db.scalars(select(AuditEvent))).one()
        assert record.job_id == job.id == audit.job_id == job_id
        assert record.redeemed_at is not None and record.revoked_at is None
        assert record.source_ip == job.payload["host"]
        assert record.reported["hostname"] == reports[winner]["hostname"]
        assert job.payload["host_keys"] == reports[winner]["host_keys"]
        assert audit.action == "enrollment.token_redeem"
        assert audit.object_id == record.id


@pytest.mark.parametrize("reason", ["revoked", "expired"])
async def test_an_invitation_can_become_invalid_after_lookup(
    invitation: IssuedToken,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    reason: str,
) -> None:
    async with session_factory() as db:
        service = EnrollmentService(db, settings)
        record = await service.resolve(invitation.token)
        async with session_factory.begin() as other:
            operator = EnrollmentService(other, settings)
            if reason == "revoked":
                await operator.revoke(record.id)
            else:
                (await operator.get(record.id)).expires_at = datetime.now(UTC)

        with pytest.raises(EnrollmentTokenInvalidError):
            await service.redeem(record, source_ip="192.0.2.1", reported={})


async def test_only_the_matching_revoke_route_can_withdraw_an_invitation(
    invitation: IssuedToken,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _sign_in(client)
    probe = f"/api/v1/probes/enrollment/tokens/{invitation.record.id}"
    iperf = f"/api/v1/iperf-endpoints/enrollment/tokens/{invitation.record.id}"
    correct, wrong = (
        (probe, iperf) if invitation.record.kind == PROBE else (iperf, probe)
    )
    assert (await client.delete(wrong)).status_code == 404
    assert (await client.delete(correct)).status_code == 204
    assert (await client.delete(correct)).status_code == 204

    async with session_factory() as db:
        audit = await db.scalars(
            select(AuditEvent).where(AuditEvent.object_id == invitation.record.id)
        )
        assert audit.one().action == "enrollment.token_revoke"


async def test_a_late_revocation_leaves_the_reserved_peer_for_the_job(
    settings: Settings,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _enable_overlay(settings)
    overlay = OverlayRuntime(settings)
    async with session_factory.begin() as db:
        invitation = await EnrollmentService(db, settings).issue(
            EnrolmentTarget(
                PROBE,
                {"nats_username": "mpp-berlin", "overlay_bootstrap": True},
                expected_host=None,
                ttl_minutes=5,
            ),
            None,
        )
    peer = overlay.read_pending_peer(invitation.record.id)
    assert peer is not None
    async with session_factory.begin() as db:
        operator = EnrollmentService(db, settings)
        stale = await operator.get(invitation.record.id)
        response = await client.post(
            _callback(invitation),
            json={
                "hostname": "probe.example.test",
                "host_keys": ["ssh-ed25519 example"],
                "overlay_public_key": peer.public_key,
            },
        )
        assert response.status_code == 200, response.text
        await operator.revoke(stale.id)

    async with session_factory() as db:
        record = (await db.scalars(select(EnrollmentToken))).one()
        assert record.revoked_at is None
        assert record.job_id == response.json()["job_id"]
        assert overlay.read_pending_peer(record.id) == peer


async def test_a_failed_job_insert_leaves_the_invitation_retryable(
    invitation: IssuedToken,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # JobService refuses new work after flushing it while a restore is pending.
    async with session_factory.begin() as db:
        db.add(Job(type="system.restore", status=JobStatus.DETACHED))
    report = {"hostname": "host.example.test", "host_keys": ["ssh-ed25519 example"]}
    refused = await client.post(_callback(invitation), json=report)
    assert refused.status_code == 409, refused.text

    async with session_factory.begin() as db:
        record = (await db.scalars(select(EnrollmentToken))).one()
        assert record.redeemed_at is None and record.job_id is None
        assert record.source_ip is None and record.reported is None
        assert await db.scalar(select(AuditEvent.id)) is None
        restore = (await db.scalars(select(Job))).one()
        assert restore.type == "system.restore"
        restore.status = JobStatus.FAILED

    retried = await client.post(_callback(invitation), json=report)
    assert retried.status_code == 200, retried.text
