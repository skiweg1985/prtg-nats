"""The inventory sync must not hold the write lock while it waits for a probe.

SQLite allows one writer. The sync talks SSH to every stale probe, and an
unreachable one takes the connect timeout to answer. A transaction held across
that call locks out every other writer in the process - the job workers
claiming work, and every API request, which writes its session's last_seen_at.
The visible result was jobs failing with "database is locked" and never
leaving the queue after a probe was unenrolled.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ProbeUnreachableError
from app.infrastructure.docker import DockerAdapter
from app.infrastructure.nats import NatsMonitoringClient
from app.infrastructure.overlay import OverlayRuntime, PendingPeer, generate_keypair
from app.infrastructure.probe_helper import (
    HelperRequest,
    HelperTransport,
    ProbeConnection,
    ProbeHelperClient,
)
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.persistence.models.inventory import EnrollmentToken, ProbeObservedState
from app.services import probes as probes_module
from app.services.probes import ProbeService
from app.workers.inventory_sync import InventorySync
from tests.conftest import ScriptedTransport, write_probe_inventory

PROBE = "mpp-berlin-01"
# Long enough to measure against, short enough not to slow the suite down.
HELPER_DELAY = 2.0


class SlowTransport:
    """A probe that takes its time, the way an unreachable one does."""

    def __init__(self, delay: float, *, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail

    async def run(
        self, connection: ProbeConnection, request: HelperRequest, timeout: int
    ) -> str:
        await asyncio.sleep(self.delay)
        if self.fail:
            raise ProbeUnreachableError.of(connection.nats_username)
        return f"OK {request.command.value}\n"


def build_sync(settings: Settings, transport: HelperTransport) -> InventorySync:
    return InventorySync(
        settings=settings,
        runtime=RuntimeFileStore(settings),
        helper=ProbeHelperClient(transport),
        catalog=SensorCatalog(settings.sensor_source_dir),
        nats=NatsMonitoringClient(settings.nats_monitoring_url),
        docker=DockerAdapter(settings.docker_socket),
    )


async def write_lock_is_free(database: Path) -> bool:
    """Whether another writer could get in right now."""
    connection = await aiosqlite.connect(str(database))
    try:
        # Short on purpose: this asks "is it free", not "wait until it is".
        await connection.execute("PRAGMA busy_timeout=300")
        try:
            await connection.execute("BEGIN IMMEDIATE")
            await connection.execute("ROLLBACK")
            return True
        except Exception:
            return False
    finally:
        await connection.close()


async def test_a_pass_leaves_the_write_lock_alone_while_it_waits(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    database = project_dir / "test.db"
    write_probe_inventory(project_dir, PROBE)
    sync = build_sync(settings, SlowTransport(HELPER_DELAY))

    pass_task = asyncio.create_task(sync.run_once())
    # Far enough in that the bookkeeping is done and the pass is sitting in
    # the helper call, which is where a real one spends its time.
    await asyncio.sleep(HELPER_DELAY / 2)
    free_during_the_wait = await write_lock_is_free(database)
    await pass_task

    assert free_during_the_wait, (
        "the pass held SQLite's write lock while waiting for a probe; "
        "every job worker would fail with 'database is locked'"
    )


async def test_an_unreachable_probe_does_not_block_the_writers_either(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The case that produced the incident: a probe that never answers."""
    database = project_dir / "test.db"
    write_probe_inventory(project_dir, PROBE)
    sync = build_sync(settings, SlowTransport(HELPER_DELAY, fail=True))

    pass_task = asyncio.create_task(sync.run_once())
    await asyncio.sleep(HELPER_DELAY / 2)
    free_during_the_wait = await write_lock_is_free(database)
    await pass_task

    assert free_during_the_wait

    # The failure still has to be recorded, or the table shows an empty cell
    # instead of "unreachable since".
    async with session_factory() as db:
        observed = await db.scalar(select_observed())
        assert observed is not None
        assert not observed.reachable


def select_observed():  # type: ignore[no-untyped-def]
    from sqlalchemy import select

    return select(ProbeObservedState)


async def test_a_pass_still_records_what_the_probe_reported(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """Splitting the transactions must not lose the result of the pass."""
    write_probe_inventory(project_dir, PROBE)
    sync = build_sync(settings, SlowTransport(0.0))

    await sync.run_once()

    async with session_factory() as db:
        observed = await db.scalar(select_observed())
        assert observed is not None
        assert observed.observed_at is not None


async def test_the_lock_is_measurably_free_for_the_whole_wait(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """Not just at one sampled moment - for the length of the helper call."""
    database = project_dir / "test.db"
    write_probe_inventory(project_dir, PROBE)
    sync = build_sync(settings, SlowTransport(HELPER_DELAY))

    pass_task = asyncio.create_task(sync.run_once())
    blocked_for = 0.0
    started = time.monotonic()
    while not pass_task.done() and time.monotonic() - started < HELPER_DELAY:
        if not await write_lock_is_free(database):
            blocked_for += 0.3
        await asyncio.sleep(0.1)
    await pass_task

    # The short writes at either end of the pass are fine; a wait-length hold
    # is not.
    assert blocked_for < HELPER_DELAY / 2, (
        f"the write lock was unavailable for {blocked_for:.1f}s during a "
        f"{HELPER_DELAY:.1f}s pass"
    )


# --- What a job asks the sync to look at ------------------------------------
#
# A job that changed a probe it could not then ask marks the cached state
# instead of overwriting it. Age alone would leave that probe out of the next
# few passes, which is the bug the job was trying not to cause.


async def seed_observed_state(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    transport: ScriptedTransport,
) -> None:
    """A cached answer as fresh as one a pass has just written."""
    async with session_factory() as db:
        probes = ProbeService(
            db,
            settings,
            RuntimeFileStore(settings),
            ProbeHelperClient(transport),
            SensorCatalog(settings.sensor_source_dir),
        )
        await probes.refresh_observed_state(PROBE)
        await db.commit()


async def test_a_probe_marked_for_refresh_is_asked_before_it_goes_stale(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport = ScriptedTransport()
    await seed_observed_state(settings, session_factory, transport)

    async with session_factory() as db:
        row = await db.scalar(select_observed())
        assert row is not None
        row.refresh_due = True
        await db.commit()

    asked_before = len(transport.calls)
    await build_sync(settings, transport).run_once()

    assert len(transport.calls) > asked_before, (
        "a probe a job could not ask was left waiting for the staleness window"
    )
    async with session_factory() as db:
        row = await db.scalar(select_observed())
        assert row is not None
        assert not row.refresh_due, "the mark outlived the answer it asked for"


async def test_a_fresh_probe_nobody_flagged_is_left_alone(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The control: the flag is what changed the decision, not the seeding."""
    write_probe_inventory(project_dir, PROBE)
    transport = ScriptedTransport()
    await seed_observed_state(settings, session_factory, transport)

    asked_before = len(transport.calls)
    await build_sync(settings, transport).run_once()

    assert len(transport.calls) == asked_before


# --- The hub's view of the tunnels ------------------------------------------

OVERLAY_KEY = "A" * 43 + "="


def _put_on_overlay(project_dir: Path, settings: Settings, mode: str) -> None:
    from app.infrastructure.overlay import OverlayRuntime, OverlaySettings

    write_probe_inventory(project_dir, PROBE)
    inventory = project_dir / "runtime" / "probes" / f"{PROBE}.env"
    with inventory.open("a", encoding="utf-8") as handle:
        handle.write(
            f"OVERLAY_ADDRESS=10.83.1.1\nOVERLAY_PUBLIC_KEY={OVERLAY_KEY}\n"
            f"OVERLAY_MODE={mode}\n"
        )
    OverlayRuntime(settings).write_settings(
        OverlaySettings(
            enabled=True,
            endpoint_host="nats.example.test",
            subnet="10.83.0.0/16",
            default_mode="auto",
        )
    )


async def _tunnel_alerts(
    session_factory: async_sessionmaker[AsyncSession],
) -> list[tuple[str, str]]:
    from sqlalchemy import select

    from app.persistence.models.inventory import Alert

    async with session_factory() as db:
        return [
            (alert.object_ref, alert.severity.value)
            for alert in await db.scalars(select(Alert))
            if alert.kind == "overlay.tunnel_stale"
        ]


async def test_a_tunnel_that_stopped_handshaking_raises_an_alert_from_the_hub(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    """The probe is unreachable exactly when this matters, so the hub tells."""
    _put_on_overlay(project_dir, settings, "on")
    answer: dict[str, dict[str, int] | None] = {
        "table": {OVERLAY_KEY: int(time.time()) - 40_000}
    }

    async def handshakes(self: DockerAdapter) -> dict[str, int] | None:
        return answer["table"]

    monkeypatch.setattr(DockerAdapter, "overlay_handshakes", handshakes)
    sync = build_sync(settings, SlowTransport(0.0, fail=True))

    await sync.run_once()
    assert await _tunnel_alerts(session_factory) == [(PROBE, "critical")]

    # A hub that cannot be asked for a moment has not fixed the tunnel.
    answer["table"] = None
    await sync.run_once()
    assert await _tunnel_alerts(session_factory) == [(PROBE, "critical")]

    # A fresh handshake clears it.
    answer["table"] = {OVERLAY_KEY: int(time.time()) - 10}
    await sync.run_once()
    assert await _tunnel_alerts(session_factory) == []


async def test_a_hub_replacement_does_not_clear_a_dead_tunnel_alert(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    """A new hub reads "never" for every peer, and a dead tunnel stays there.

    Clearing on that answer lost the alert for good: the tunnel that died
    before the replacement never handshakes with the new hub, so nothing
    would ever raise it again.
    """
    _put_on_overlay(project_dir, settings, "on")
    answer: dict[str, dict[str, int]] = {
        "table": {OVERLAY_KEY: int(time.time()) - 40_000}
    }

    async def handshakes(self: DockerAdapter) -> dict[str, int] | None:
        return answer["table"]

    monkeypatch.setattr(DockerAdapter, "overlay_handshakes", handshakes)
    sync = build_sync(settings, SlowTransport(0.0, fail=True))

    await sync.run_once()
    assert await _tunnel_alerts(session_factory) == [(PROBE, "critical")]

    answer["table"] = {OVERLAY_KEY: 0}
    await sync.run_once()
    assert await _tunnel_alerts(session_factory) == [(PROBE, "critical")]

    answer["table"] = {OVERLAY_KEY: int(time.time()) - 10}
    await sync.run_once()
    assert await _tunnel_alerts(session_factory) == []


async def test_a_peer_that_never_handshaked_raises_nothing(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    """Right after the hub starts every peer reads "never"; that is no alarm."""
    _put_on_overlay(project_dir, settings, "on")

    async def handshakes(self: DockerAdapter) -> dict[str, int] | None:
        return {OVERLAY_KEY: 0}

    monkeypatch.setattr(DockerAdapter, "overlay_handshakes", handshakes)

    await build_sync(settings, SlowTransport(0.0)).run_once()

    assert await _tunnel_alerts(session_factory) == []


async def test_in_auto_a_dead_tunnel_is_a_warning_not_an_outage(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    _put_on_overlay(project_dir, settings, "auto")

    async def handshakes(self: DockerAdapter) -> dict[str, int] | None:
        return {OVERLAY_KEY: int(time.time()) - 600}

    monkeypatch.setattr(DockerAdapter, "overlay_handshakes", handshakes)

    await build_sync(settings, SlowTransport(0.0)).run_once()

    assert await _tunnel_alerts(session_factory) == [(PROBE, "warning")]


# --- What a pass must not get wrong on the side ------------------------------


async def test_a_probe_that_answered_stays_reachable_when_its_state_cannot_be_noted(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    """Writing the overlay state is bookkeeping; the probe did answer."""

    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(probes_module, "record_overlay_state", broken)
    write_probe_inventory(project_dir, PROBE)

    async with session_factory() as db:
        observed = await ProbeService(
            db,
            settings,
            RuntimeFileStore(settings),
            ProbeHelperClient(ScriptedTransport()),
            SensorCatalog(settings.sensor_source_dir),
        ).refresh_observed_state(PROBE)

    assert observed.reachable, observed.error_details


async def test_an_expired_invitation_loses_its_overlay_key_on_the_next_pass(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """ADR 0010: the key lives as long as the invitation, not until a restart."""
    _put_on_overlay(project_dir, settings, "auto")
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()
    async with session_factory() as db:
        expired = EnrollmentToken(
            kind="probe",
            token_hash="0" * 64,
            payload={"nats_username": "mpp-outpost-01"},
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
        db.add(expired)
        await db.commit()
        token_id = expired.id
    private_key, public_key = generate_keypair()
    overlay.write_pending_peer(
        PendingPeer(
            token_id=token_id,
            nats_username="mpp-outpost-01",
            address="10.83.1.9",
            private_key=private_key,
            public_key=public_key,
            mode="on",
        )
    )
    # Issued long enough ago to be past the settling window.
    written = time.time() - 600
    os.utime(overlay.pending_dir / token_id, (written, written))
    overlay.write_hub_config()
    assert public_key in overlay.config_path.read_text(encoding="utf-8")

    await build_sync(settings, SlowTransport(0.0)).run_once()

    assert overlay.pending_peers() == ()
    assert public_key not in overlay.config_path.read_text(encoding="utf-8")


async def test_a_reservation_whose_invitation_is_still_being_written_is_kept(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The file is there before the issuing request commits its invitation."""
    _put_on_overlay(project_dir, settings, "auto")
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()
    private_key, public_key = generate_keypair()
    overlay.write_pending_peer(
        PendingPeer(
            token_id="not-committed-yet",
            nats_username="mpp-outpost-02",
            address="10.83.1.10",
            private_key=private_key,
            public_key=public_key,
            mode="on",
        )
    )

    await build_sync(settings, SlowTransport(0.0)).run_once()

    assert [peer.token_id for peer in overlay.pending_peers()] == ["not-committed-yet"]
