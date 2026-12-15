"""A 4.x probe's session with the PRTG core, and what follows from it.

The tick "registered in PRTG" stood for what the platform could not see: the
access token entered in PRTG and the probe approved there. A 4.x probe logs
whether the core let it in, the helper reads that from the journal, and a
probe with a session is ticked without anybody having to.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.domain.core_session import mask_access_tokens
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.probe_helper.protocol import (
    CURRENT_HELPER_VERSION,
    HelperCommand,
)
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.services.probes import ProbeService
from tests.conftest import SETUP_CODE, ScriptedTransport, write_probe_inventory

PROBE = "mpp-berlin-01"
# Made up, in the shape prtgmpprobe 4.x logs: probe id, key, a trailing "~".
TOKEN = "11111111-2222-3333-4444-555555555555:" + "K" * 52 + "~"


def service(
    settings: Settings, transport: ScriptedTransport, db: AsyncSession
) -> ProbeService:
    return ProbeService(
        db,
        settings,
        RuntimeFileStore(settings),
        ProbeHelperClient(transport),
        SensorCatalog(settings.sensor_source_dir),
    )


def status(session: str | None, *journal: str) -> str:
    lines = ["OK probe-status", "package=4.3.0-1", "service_state=active"]
    if session is not None:
        lines += [f"core_session={session}", "core_session_at=1797280702"]
    lines += [f"journal\tat=1797260512\tpriority=6\tmessage={m}" for m in journal]
    return "\n".join(lines) + "\n"


def info(session: str | None, identity: str | None = None) -> str:
    lines = [
        "OK probe-info",
        "package=4.3.0-1",
        "service=active",
        f"helper_version={CURRENT_HELPER_VERSION}",
    ]
    if session is not None:
        lines += [f"core_session={session}", "core_session_at=1797280702"]
    if identity is not None:
        lines.append(f"prtg_identity={identity}")
    return "\n".join(lines) + "\n"


async def test_a_session_ticks_the_probe_as_registered(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = status("up")

    async with session_factory() as db:
        probes = service(settings, transport, db)
        record = await probes.ensure_record(PROBE)
        live = await probes.live_status(PROBE)
        await db.commit()

    assert live.service.core_session == "up"
    assert live.service.core_session_at == datetime.fromtimestamp(1797280702, UTC)
    assert record.prtg_registered_at is not None
    # Nobody ticked it: the probe showed it, and the page says so.
    assert record.prtg_registered_by is None


async def test_a_refused_probe_stays_unticked(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = status("refused")

    async with session_factory() as db:
        probes = service(settings, transport, db)
        record = await probes.ensure_record(PROBE)
        live = await probes.live_status(PROBE)

    assert live.service.core_session == "refused"
    assert record.prtg_registered_at is None


async def test_a_tick_by_hand_is_left_as_it_is(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = status("up")
    ticked = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    async with session_factory() as db:
        probes = service(settings, transport, db)
        record = await probes.ensure_record(PROBE)
        record.prtg_registered_at = ticked
        record.prtg_registered_by = "admin"
        await probes.live_status(PROBE)

    assert record.prtg_registered_at == ticked
    assert record.prtg_registered_by == "admin"


async def test_a_3x_probe_says_nothing_and_is_not_ticked(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = status(None)

    async with session_factory() as db:
        probes = service(settings, transport, db)
        record = await probes.ensure_record(PROBE)
        live = await probes.live_status(PROBE)

    assert live.service.core_session is None
    assert live.service.core_session_at is None
    assert record.prtg_registered_at is None


async def test_the_refresh_ticks_and_remembers_the_session(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_INFO.value] = info("up")

    async with session_factory() as db:
        probes = service(settings, transport, db)
        observed = await probes.refresh_observed_state(PROBE)
        record = await probes.get_record_by_username(PROBE)

    assert observed.core_session == "up"
    assert observed.core_session_at == "2026-12-14T20:38:22+00:00"
    assert observed.to_document()["core_session"] == "up"
    assert record.prtg_registered_at is not None


async def test_an_older_helper_does_not_leak_the_access_token(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = status(
        None,
        f"Probe identity loaded from /var/lib/x.key. Access token: {TOKEN}",
    )

    async with session_factory() as db:
        live = await service(settings, transport, db).live_status(PROBE)

    (line,) = live.service.journal
    assert "KKKK" not in line.message
    assert line.message.endswith("11111111-2222-3333-4444-555555555555:***")


def test_masking_leaves_text_without_a_token_alone() -> None:
    text = "QUIC probe auth handshake failed: i/o: connection lost"
    assert mask_access_tokens(text) == text


async def test_the_probe_page_shows_the_access_token_to_enter_in_prtg(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
    client: AsyncClient,
) -> None:
    """Long after the migration job: the token is what PRTG still lacks.

    It is the probe id and the public half of the key, so it is stored and
    sent as it is - unlike the 3.x access key, nothing here may mask it.
    """
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_INFO.value] = info("refused", TOKEN)

    async with session_factory() as db:
        probes = service(settings, transport, db)
        observed = await probes.refresh_observed_state(PROBE)
        record = await probes.get_record_by_username(PROBE)
        await db.commit()

    assert observed.prtg_identity == TOKEN
    assert observed.to_document()["prtg_identity"] == TOKEN

    setup = await client.post(
        "/api/v1/auth/setup",
        json={
            "setup_code": SETUP_CODE,
            "username": "admin",
            "password": "correct-horse-battery",
        },
    )
    assert setup.status_code == 201, setup.text
    detail = await client.get(f"/api/v1/probes/{record.id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["observed"]["prtg_identity"] == TOKEN


async def test_a_probe_without_a_token_reports_none(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_INFO.value] = info(None, "none")

    async with session_factory() as db:
        observed = await service(settings, transport, db).refresh_observed_state(PROBE)

    assert observed.prtg_identity is None
