"""The live view on the probe page: path, system and MPP service.

Asked when somebody opens the page and never stored. The probe is told both
targets the site knows - NATS and the core's probe adapter - and measures the
one its installed package dials, over whatever path the overlay gives it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps.common import get_probe_helper
from app.core.config import Settings
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.probe_helper.protocol import HelperCommand
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.services.probes import ProbeService
from tests.conftest import ScriptedTransport, write_probe_inventory

PROBE = "mpp-berlin-01"

# A 4.x probe whose direct path to the core is blocked, so the overlay carries
# it: the case the page exists to explain.
STATUS = (
    "OK probe-status\n"
    "overlay_mode=auto\n"
    "overlay_public_key=none\n"
    "overlay_address=198.51.100.14\n"
    "overlay_endpoint=hub.example.test:51820\n"
    "overlay_interface_up=true\n"
    "overlay_handshake_age=38\n"
    "overlay_route_active=true\n"
    "overlay_direct_ok=false\n"
    "overlay_direct_target=core\n"
    "overlay_checked=2026-12-14T13:02:10Z\n"
    "target_kind=core\n"
    "target_host=192.0.2.20\n"
    "target_port=23563\n"
    "target_protocol=quic\n"
    "addresses=192.0.2.41\n"
    "hostname=mpp-berlin-01\n"
    "os=Debian GNU/Linux 12 (bookworm)\n"
    "kernel=6.6.51\n"
    "arch=aarch64\n"
    "cpus=4\n"
    "uptime=1051200\n"
    "load=0.21 0.18 0.15\n"
    "memory_total_kb=1953000\n"
    "memory_available_kb=1531000\n"
    "disk_total_kb=30198988\n"
    "disk_used_kb=6501220\n"
    "temperature_millicelsius=48312\n"
    "time_synced=yes\n"
    "package=4.3.0\n"
    "service_state=active\n"
    "service_substate=running\n"
    "service_since_monotonic_us=792000000000\n"
    "service_restarts=0\n"
    "service_memory_bytes=90177536\n"
    "monotonic_now_us=1051200000000\n"
    "target_reachable=true\n"
    "target_rtt_ms=31\n"
    "journal\tat=1797260512\tpriority=4\tmessage=connection to core lost, reconnecting\n"
    "journal\tat=1797260551\tpriority=6\tmessage=connected to core (quic)\n"
)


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


async def test_the_probe_is_told_both_targets_and_reports_its_state(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = STATUS

    async with session_factory() as db:
        status = await service(settings, transport, db).live_status(PROBE)

    # Both from the site settings: the probe picks the one it dials.
    _, request = transport.calls[-1]
    assert request.arguments == ("192.0.2.10:23561", "192.0.2.20:23563")

    path = status.path
    assert (path.kind, path.host, path.port, path.protocol) == (
        "core",
        "192.0.2.20",
        23563,
        "quic",
    )
    assert path.reachable is True
    assert path.rtt_ms == 31
    assert path.via_hub is True
    assert path.direct_ok is False
    assert path.direct_checked_at == datetime(2026, 12, 14, 13, 2, 10, tzinfo=UTC)
    assert path.handshake_age == 38

    system = status.system
    assert system.addresses == ("192.0.2.41",)
    assert system.load == (0.21, 0.18, 0.15)
    assert system.temperature_celsius == 48.3
    assert system.time_synced is True

    # Measured on the probe's monotonic clock, so a wrong wall clock on the
    # probe does not make the service look younger or older than it is.
    assert status.service.active_seconds == (1051200 - 792000)
    assert status.service.memory_bytes == 90177536
    warning, info = status.service.journal
    assert warning.priority == 4
    assert warning.message == "connection to core lost, reconnecting"
    assert info.at > warning.at


async def test_a_site_without_a_core_sends_none(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    env = project_dir / ".env"
    env.write_text(
        env.read_text(encoding="utf-8").replace("PRTG_CORE_IP=192.0.2.20\n", ""),
        encoding="utf-8",
    )
    monkeypatch.delenv("PRTG_CORE_IP", raising=False)
    transport.responses[HelperCommand.PROBE_STATUS.value] = (
        "OK probe-status\noverlay_mode=off\ntarget_kind=nats\n"
    )

    async with session_factory() as db:
        status = await service(settings, transport, db).live_status(PROBE)

    _, request = transport.calls[-1]
    assert request.arguments == ("192.0.2.10:23561", "-")
    # An answer that says little is read as unknown, not as broken.
    assert status.path.kind == "nats"
    assert status.path.reachable is None
    assert status.path.via_hub is False
    assert status.system.load == ()
    assert status.service.journal == ()


async def test_systemd_without_memory_accounting_reports_no_figure(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = (
        "OK probe-status\nservice_memory_bytes=18446744073709551615\n"
    )

    async with session_factory() as db:
        status = await service(settings, transport, db).live_status(PROBE)

    assert status.service.memory_bytes is None


async def test_the_endpoint_answers_with_the_three_parts(
    app: Any,
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    from tests.api.test_enrollment import _sign_in

    app.dependency_overrides[get_probe_helper] = lambda: ProbeHelperClient(transport)
    write_probe_inventory(project_dir, PROBE)
    transport.responses[HelperCommand.PROBE_STATUS.value] = STATUS
    await _sign_in(client)
    probes = (await client.get("/api/v1/probes")).json()
    probe_id = next(p["id"] for p in probes if p["nats_username"] == PROBE)

    response = await client.get(f"/api/v1/probes/{probe_id}/status")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"measured_at", "path", "system", "service"}
    assert body["path"]["via_hub"] is True
    assert body["service"]["journal"][0]["priority"] == 4
