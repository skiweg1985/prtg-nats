"""The PRTG core on the overlay, for prtgmpprobe 4.x.

A 4.x probe dials the core's probe adapter instead of NATS. The overlay keeps
working for it only if three places agree on one address: the probe routes
it, the hub forwards it, and the commands for a site with no way in build the
tunnel with it. These pin down that each of them takes PRTG_CORE_IP, and that
an installation without one is left exactly as it was.
"""

from __future__ import annotations

from app.core.config import Settings
from app.infrastructure.overlay import (
    CORE_ADAPTER_PORT,
    OverlayRuntime,
    OverlaySettings,
)
from app.infrastructure.probe_helper import ProbeConnection, ProbeHelperClient
from tests.conftest import ScriptedTransport

HUB_KEY = "A" * 43 + "="


def _site(project_dir, *, core: str | None) -> None:
    lines = [
        "NATS_FQDN=nats.example.test",
        "NATS_HOST_IP=192.0.2.10",
        "NATS_PORT=23561",
    ]
    if core:
        lines.append(f"PRTG_CORE_IP={core}")
    (project_dir / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _enable(settings: Settings) -> OverlayRuntime:
    overlay = OverlayRuntime(settings)
    overlay.write_settings(
        OverlaySettings(
            enabled=True,
            endpoint_host="nats.example.test",
            subnet="10.83.0.0/16",
            default_mode="auto",
        )
    )
    overlay.ensure_hub_key()
    return overlay


def test_the_hub_learns_the_core_with_every_configuration(
    settings: Settings, project_dir
) -> None:
    _site(project_dir, core="192.0.2.20")
    overlay = _enable(settings)

    overlay.write_hub_config()

    forward = overlay.core_forward_path.read_text(encoding="utf-8")
    assert "CORE_HOST_IP=192.0.2.20\n" in forward
    assert f"CORE_PORT={CORE_ADAPTER_PORT}\n" in forward
    # The hub reads it from a read-only bind and runs as root, but nothing in
    # it is secret, unlike the configuration beside it.
    assert overlay.core_forward_path.stat().st_mode & 0o777 == 0o644


def test_without_a_core_the_hub_forwards_nothing(
    settings: Settings, project_dir
) -> None:
    _site(project_dir, core=None)
    overlay = _enable(settings)

    overlay.write_hub_config()

    forward = overlay.core_forward_path.read_text(encoding="utf-8")
    assert "CORE_HOST_IP" not in forward
    assert "CORE_PORT" not in forward


def test_a_moved_core_replaces_the_forwarding(settings: Settings, project_dir) -> None:
    _site(project_dir, core="192.0.2.20")
    overlay = _enable(settings)
    overlay.write_hub_config()

    _site(project_dir, core="192.0.2.21")
    overlay.write_hub_config()

    forward = overlay.core_forward_path.read_text(encoding="utf-8")
    assert "CORE_HOST_IP=192.0.2.21\n" in forward
    assert "192.0.2.20" not in forward


async def test_the_probe_is_told_the_core_only_when_there_is_one() -> None:
    transport = ScriptedTransport(
        {"overlay-configure": "OK overlay-configured\noverlay_public_key=x\n"}
    )
    helper = ProbeHelperClient(transport)
    connection = ProbeConnection(nats_username="mpp-a", host="probe.example.test")
    common = {
        "mode": "auto",
        "hub_public_key": HUB_KEY,
        "endpoint": "nats.example.test:51820",
        "address": "10.83.1.0",
        "subnet": "10.83.0.0/16",
        "nats_host_ip": "192.0.2.10",
        "nats_port": 23561,
    }

    await helper.overlay_configure(
        connection, core_host_ip="192.0.2.20", core_port=CORE_ADAPTER_PORT, **common
    )
    await helper.overlay_configure(connection, core_host_ip=None, **common)

    with_core, without = (request.payload or "" for _, request in transport.calls)
    assert "CORE_HOST_IP=192.0.2.20\n" in with_core
    assert f"CORE_PORT={CORE_ADAPTER_PORT}\n" in with_core
    # A helper from before 4.x reads the same request it always did.
    assert "CORE_" not in without
    assert "NATS_HOST_IP=192.0.2.10\n" in without


def test_a_core_that_is_not_an_address_is_left_out_not_sent(
    settings: Settings, project_dir
) -> None:
    """PRTG_CORE_IP used to be documentation, so a name in it was harmless.

    The helper refuses a whole overlay request over a core it cannot route,
    which would take NATS-only probes down with it. Left out, the overlay
    carries NATS exactly as before.
    """
    overlay = _enable(settings)
    for value in ("prtg-core.example.test", "2001:db8::20", "192.0.2.300"):
        _site(project_dir, core=value)
        assert overlay.core_host_ip() is None
        overlay.write_hub_config()
        assert "CORE_HOST_IP" not in overlay.core_forward_path.read_text(
            encoding="utf-8"
        )
    # And nothing half-written is left beside it.
    assert [
        path.name for path in overlay.directory.iterdir() if "tmp" in path.name
    ] == []
