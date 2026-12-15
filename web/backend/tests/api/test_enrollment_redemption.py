"""An invitation, its callback report and its job must agree across requests."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import UTC, datetime, timedelta, tzinfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.services.enrollment as enrollment_module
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
    InvitationKind,
    IssuedToken,
)
from tests.api.test_enrollment import _sign_in
from tests.conftest import enable_test_overlay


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
    enable_test_overlay(settings)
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


async def test_two_sessions_redeeming_one_invitation_claim_it_once(
    invitation: IssuedToken,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as first, session_factory() as second:
        winner = EnrollmentService(first, settings)
        loser = EnrollmentService(second, settings)
        claimed = await winner.resolve(invitation.token, kind=invitation.record.kind)
        stale = await loser.resolve(invitation.token, kind=invitation.record.kind)
        await winner.redeem(claimed, source_ip="192.0.2.1", reported={"n": 1})
        await first.commit()
        with pytest.raises(EnrollmentTokenInvalidError):
            await loser.redeem(stale, source_ip="192.0.2.2", reported={"n": 2})

    async with session_factory() as db:
        record = (await db.scalars(select(EnrollmentToken))).one()
        assert record.source_ip == "192.0.2.1" and record.reported == {"n": 1}
        assert record.kind == invitation.record.kind
        assert isinstance(invitation.record.kind, InvitationKind)


# --- The reservation between the callback and the job ----------------------


async def _tunnel_invitation(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> IssuedToken:
    enable_test_overlay(settings)
    async with session_factory.begin() as db:
        return await EnrollmentService(db, settings).issue(
            EnrolmentTarget(
                PROBE,
                {"nats_username": "mpp-outpost-01", "overlay_bootstrap": True},
                expected_host=None,
                ttl_minutes=5,
            ),
            None,
        )


def _age(overlay: OverlayRuntime, token_id: str) -> None:
    # Past the settling window, as a reservation is by the time anybody
    # reports in from a console.
    written = time.time() - 600
    os.utime(overlay.pending_dir / token_id, (written, written))


async def _prune(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> tuple[str, ...]:
    async with session_factory.begin() as db:
        return await EnrollmentService(db, settings).prune_overlay_reservations()


async def _report_in(
    client: AsyncClient, invitation: IssuedToken, public_key: str
) -> str:
    response = await client.post(
        _callback(invitation),
        json={
            "hostname": "outpost.example.test",
            "host_keys": ["ssh-ed25519 example"],
            "overlay_public_key": public_key,
        },
    )
    assert response.status_code == 200, response.text
    return str(response.json()["job_id"])


@pytest.mark.parametrize(
    "outcome", [JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.SUCCESSFUL]
)
async def test_a_redeemed_reservation_is_kept_until_its_job_has_ended(
    settings: Settings,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    outcome: JobStatus,
) -> None:
    invitation = await _tunnel_invitation(settings, session_factory)
    overlay = OverlayRuntime(settings)
    peer = overlay.read_pending_peer(invitation.record.id)
    assert peer is not None
    job_id = await _report_in(client, invitation, peer.public_key)
    _age(overlay, invitation.record.id)

    # Spent, and then out of time while the job is still waiting its turn.
    async with session_factory.begin() as db:
        record = await db.get(EnrollmentToken, invitation.record.id)
        assert record is not None
        record.expires_at = datetime.now(UTC) - timedelta(minutes=10)

    for status in (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.DETACHED):
        async with session_factory.begin() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            job.status = status
        assert await _prune(settings, session_factory) == ()
        assert overlay.read_pending_peer(invitation.record.id) == peer
        assert peer.public_key in overlay.config_path.read_text(encoding="utf-8")

    # The promised address is still taken for the next invitation.
    async with session_factory.begin() as db:
        other = await EnrollmentService(db, settings).issue(
            EnrolmentTarget(
                PROBE,
                {"nats_username": "mpp-outpost-02", "overlay_bootstrap": True},
                expected_host=None,
                ttl_minutes=5,
            ),
            None,
        )
    assert other.record.payload["overlay_address"] != peer.address

    async with session_factory.begin() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.status = outcome
    assert await _prune(settings, session_factory) == (invitation.record.id,)
    assert overlay.read_pending_peer(invitation.record.id) is None
    assert peer.public_key not in overlay.config_path.read_text(encoding="utf-8")
    assert overlay.read_pending_peer(other.record.id) is not None

    # Nothing about the cleanup makes the spent token usable again.
    retried = await client.post(
        _callback(invitation),
        json={"hostname": "again.example.test", "host_keys": ["ssh-ed25519 x"]},
    )
    assert retried.status_code == 404
    async with session_factory() as db:
        record = await db.get(EnrollmentToken, invitation.record.id)
        assert record is not None
        assert record.redeemed_at is not None and record.job_id == job_id


@pytest.mark.parametrize("state", ["orphaned", "revoked", "expired"])
async def test_a_reservation_without_a_job_to_take_it_over_is_dropped(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    state: str,
) -> None:
    invitation = await _tunnel_invitation(settings, session_factory)
    overlay = OverlayRuntime(settings)
    peer = overlay.read_pending_peer(invitation.record.id)
    assert peer is not None
    async with session_factory.begin() as db:
        record = await db.get(EnrollmentToken, invitation.record.id)
        assert record is not None
        if state == "orphaned":
            # Redeemed, but the job row it names is gone.
            record.redeemed_at = datetime.now(UTC)
            record.job_id = "0" * 26
        elif state == "revoked":
            record.revoked_at = datetime.now(UTC)
        else:
            record.expires_at = datetime.now(UTC) - timedelta(minutes=10)
    _age(overlay, invitation.record.id)

    assert await _prune(settings, session_factory) == (invitation.record.id,)
    assert peer.public_key not in overlay.config_path.read_text(encoding="utf-8")


async def test_a_prune_during_the_callback_spares_the_reservation(
    settings: Settings,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The invitation runs out between the claim and its commit."""
    invitation = await _tunnel_invitation(settings, session_factory)
    overlay = OverlayRuntime(settings)
    peer = overlay.read_pending_peer(invitation.record.id)
    assert peer is not None
    _age(overlay, invitation.record.id)

    redeem = EnrollmentService.redeem
    concurrent: list[tuple[str, ...]] = []

    class AfterExpiry(datetime):
        # The invitation lives five minutes. The concurrent pass reads the
        # clock after that, while the claim is still uncommitted.
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> AfterExpiry:
            later = datetime.now(tz) + timedelta(minutes=6)
            return cls.fromtimestamp(later.timestamp(), tz)

    async def redeem_then_prune(
        self: EnrollmentService,
        record: EnrollmentToken,
        *,
        source_ip: str | None,
        reported: dict[str, object],
    ) -> None:
        await redeem(self, record, source_ip=source_ip, reported=reported)
        # A real pass in its own session: it cannot see the claim or the job
        # yet, and for it the invitation has already expired.
        with monkeypatch.context() as clock:
            clock.setattr(enrollment_module, "datetime", AfterExpiry)
            concurrent.append(await _prune(settings, session_factory))

    monkeypatch.setattr(EnrollmentService, "redeem", redeem_then_prune)
    async with asyncio.timeout(10):
        await _report_in(client, invitation, peer.public_key)

    assert concurrent == [()]
    assert overlay.read_pending_peer(invitation.record.id) == peer
    # Committed now: the queued job keeps it once the window has passed.
    _age(overlay, invitation.record.id)
    assert await _prune(settings, session_factory) == ()
    assert overlay.read_pending_peer(invitation.record.id) == peer


@pytest.mark.parametrize(
    "outcome", [JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.SUCCESSFUL]
)
async def test_a_redeemed_address_without_a_reservation_file_stays_taken(
    settings: Settings,
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    outcome: JobStatus,
) -> None:
    """An ordinary invitation on an overlay installation has no pending file."""
    enable_test_overlay(settings)
    overlay = OverlayRuntime(settings)

    async def issue(username: str) -> IssuedToken:
        async with session_factory.begin() as db:
            return await EnrollmentService(db, settings).issue(
                EnrolmentTarget(
                    PROBE, {"nats_username": username}, None, ttl_minutes=5
                ),
                None,
            )

    first = await issue("mpp-first")
    address = first.record.payload["overlay_address"]
    assert overlay.read_pending_peer(first.record.id) is None
    response = await client.post(
        _callback(first),
        json={"hostname": "first.example.test", "host_keys": ["ssh-ed25519 a"]},
    )
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    async with session_factory.begin() as db:
        record = await db.get(EnrollmentToken, first.record.id)
        assert record is not None
        record.expires_at = datetime.now(UTC) - timedelta(minutes=10)

    taken = {address}
    for status in (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.DETACHED):
        async with session_factory.begin() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            job.status = status
        other = await issue(f"mpp-{status.value}")
        assert other.record.payload["overlay_address"] not in taken
        taken.add(other.record.payload["overlay_address"])

    async with session_factory.begin() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.status = outcome
    # Nothing of the probe is in the inventory here, so the address is the
    # lowest free one again once the job no longer holds it.
    freed = await issue("mpp-freed")
    assert freed.record.payload["overlay_address"] == address
