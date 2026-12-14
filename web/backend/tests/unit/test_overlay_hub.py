"""The hub follows its image, and the overlay page follows the probe.

Both were snapshots that nothing renewed: the hub ran the image it was first
created from through every update, and a probe's "current path" kept what it
said the day it joined the overlay.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.config import Settings
from app.core.errors import OverlayDisabledError
from app.infrastructure.overlay import OverlayRuntime, OverlaySettings
from app.infrastructure.runtime_files import RuntimeFileStore
from app.services.overlay import OverlayService, record_overlay_state
from tests.conftest import write_probe_inventory


class FakeDocker:
    available = True

    def __init__(
        self, *, running: bool, hub_image: str | None, current_image: str | None
    ) -> None:
        self.running = running
        self.hub_image = hub_image
        self.current_image = current_image
        self.calls: list[str] = []

    async def overlay_hub_running(self) -> bool:
        return self.running

    async def overlay_hub_image_id(self) -> str | None:
        return self.hub_image

    async def image_id(self, image: str) -> str | None:
        return self.current_image

    async def image_exists(self, image: str) -> bool:
        return self.current_image is not None

    async def remove_overlay_hub(self) -> None:
        self.calls.append("remove")

    async def create_overlay_hub(self) -> str:
        self.calls.append("create")
        return "hub"

    async def start_container(self, container_id: str) -> None:
        self.calls.append("start")


def _service(settings: Settings, project_dir: Any, docker: FakeDocker, *, on: bool):
    (project_dir / ".env").write_text(
        "NATS_FQDN=nats.example.test\nNATS_HOST_IP=192.0.2.10\n", encoding="utf-8"
    )
    OverlayRuntime(settings).write_settings(
        OverlaySettings(
            enabled=on,
            endpoint_host="vpn.example.test",
            subnet="10.83.0.0/16",
            default_mode="auto",
        )
    )
    return OverlayService(settings, object(), docker)  # type: ignore[arg-type]


async def test_a_hub_on_an_older_image_is_replaced(
    settings: Settings, project_dir: Any
) -> None:
    docker = FakeDocker(
        running=True, hub_image="sha256:old", current_image="sha256:new"
    )
    await _service(settings, project_dir, docker, on=True).reconcile_hub()
    assert docker.calls == ["remove", "create", "start"]


async def test_a_hub_on_the_current_image_is_left_alone(
    settings: Settings, project_dir: Any
) -> None:
    docker = FakeDocker(
        running=True, hub_image="sha256:same", current_image="sha256:same"
    )
    await _service(settings, project_dir, docker, on=True).reconcile_hub()
    assert docker.calls == []


async def test_a_hub_is_not_replaced_on_a_guess(
    settings: Settings, project_dir: Any
) -> None:
    # Docker could not name one side: a working tunnel stays up.
    docker = FakeDocker(running=True, hub_image=None, current_image="sha256:new")
    await _service(settings, project_dir, docker, on=True).reconcile_hub()
    assert docker.calls == []


async def test_a_hub_that_is_not_wanted_is_stopped(
    settings: Settings, project_dir: Any
) -> None:
    docker = FakeDocker(
        running=True, hub_image="sha256:old", current_image="sha256:new"
    )
    await _service(settings, project_dir, docker, on=False).reconcile_hub()
    assert docker.calls == ["remove"]


async def test_a_new_range_replaces_a_hub_on_the_current_image(
    settings: Settings, project_dir: Any
) -> None:
    """syncconf drops Address, so only a new hub takes the new range up."""
    docker = FakeDocker(
        running=True, hub_image="sha256:same", current_image="sha256:same"
    )
    service = _service(settings, project_dir, docker, on=True)

    await service.enable(endpoint_host="vpn.example.test", subnet="10.84.0.0/16")

    assert docker.calls == ["remove", "create", "start"]


async def test_enabling_again_with_the_same_range_leaves_the_hub_alone(
    settings: Settings, project_dir: Any
) -> None:
    # The port and the key reach a running hub through syncconf; replacing it
    # for those would drop every tunnel for nothing.
    docker = FakeDocker(
        running=True, hub_image="sha256:same", current_image="sha256:same"
    )
    service = _service(settings, project_dir, docker, on=True)

    await service.enable(endpoint_host="vpn.example.test", port=51821)

    assert docker.calls == []


@pytest.mark.parametrize("mode", ["auto", "on"])
async def test_a_mode_that_needs_the_hub_is_refused_while_the_overlay_is_off(
    settings: Settings, project_dir: Any, mode: str
) -> None:
    docker = FakeDocker(running=False, hub_image=None, current_image=None)
    service = _service(settings, project_dir, docker, on=False)
    _on_overlay(settings, project_dir, "direct")

    # The helper is a bare object: reaching the probe at all would fail
    # differently, so this also proves the probe is never asked.
    with pytest.raises(OverlayDisabledError):
        await service.set_mode("mpp-berlin", mode)


async def test_a_missing_hub_that_is_wanted_is_started(
    settings: Settings, project_dir: Any
) -> None:
    docker = FakeDocker(running=False, hub_image=None, current_image="sha256:new")
    await _service(settings, project_dir, docker, on=True).reconcile_hub()
    assert docker.calls == ["remove", "create", "start"]


OBSERVED = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)

PROBE_INFO = {
    "overlay_mode": "auto",
    "overlay_interface_up": "true",
    "overlay_handshake_age": "29",
    "overlay_route_active": "false",
}


def _on_overlay(
    settings: Settings, project_dir: Any, last_state: str
) -> RuntimeFileStore:
    runtime = RuntimeFileStore(settings)
    write_probe_inventory(project_dir, "mpp-berlin")
    runtime.write_probe_overlay(
        "mpp-berlin",
        address="10.83.1.2",
        public_key="rNXdn7oTTJwIX137B93/KVqQOJqNY26TbHpqY+D7lmQ=",
        mode="auto",
        last_state=last_state,
    )
    return runtime


def test_probe_info_renews_a_stale_current_path(
    settings: Settings, project_dir: Any
) -> None:
    # pi-amsti: attached before its first handshake, then read "no handshake"
    # for five weeks with a working tunnel.
    runtime = _on_overlay(settings, project_dir, "no_handshake")
    record_overlay_state(
        runtime, runtime.read_probe("mpp-berlin"), PROBE_INFO, OBSERVED
    )
    assert runtime.read_probe("mpp-berlin").overlay_last_state == "direct"


def test_probe_info_leaves_the_rest_of_the_peer_alone(
    settings: Settings, project_dir: Any
) -> None:
    runtime = _on_overlay(settings, project_dir, "no_handshake")
    before = runtime.read_probe("mpp-berlin")
    record_overlay_state(
        runtime, before, {**PROBE_INFO, "overlay_mode": "on"}, OBSERVED
    )
    after = runtime.read_probe("mpp-berlin")
    assert (after.overlay_address, after.overlay_public_key, after.overlay_mode) == (
        before.overlay_address,
        before.overlay_public_key,
        before.overlay_mode,
    )


def test_a_helper_without_overlay_fields_changes_nothing(
    settings: Settings, project_dir: Any
) -> None:
    runtime = _on_overlay(settings, project_dir, "tunnel")
    record_overlay_state(
        runtime, runtime.read_probe("mpp-berlin"), {"helper_version": "9"}, OBSERVED
    )
    assert runtime.read_probe("mpp-berlin").overlay_last_state == "tunnel"


def test_a_probe_off_the_overlay_gets_no_state(
    settings: Settings, project_dir: Any
) -> None:
    runtime = RuntimeFileStore(settings)
    write_probe_inventory(project_dir, "mpp-berlin")
    record_overlay_state(
        runtime, runtime.read_probe("mpp-berlin"), PROBE_INFO, OBSERVED
    )
    assert runtime.read_probe("mpp-berlin").overlay_last_state is None


def test_every_answer_renews_the_time_even_when_the_state_holds(
    settings: Settings, project_dir: Any
) -> None:
    runtime = _on_overlay(settings, project_dir, "direct")
    before = runtime.read_probe("mpp-berlin")

    record_overlay_state(runtime, before, PROBE_INFO, OBSERVED)

    after = runtime.read_probe("mpp-berlin")
    assert after.overlay_last_state == "direct"
    assert after.overlay_last_state_at == OBSERVED


def test_a_peer_written_without_a_state_has_no_time_either(
    settings: Settings, project_dir: Any
) -> None:
    # A mode change writes the peer before it asks the probe; a time left
    # standing would vouch for the state of the old mode.
    runtime = _on_overlay(settings, project_dir, "tunnel")
    assert runtime.read_probe("mpp-berlin").overlay_last_state_at is not None

    runtime.write_probe_overlay(
        "mpp-berlin",
        address="10.83.1.2",
        public_key="rNXdn7oTTJwIX137B93/KVqQOJqNY26TbHpqY+D7lmQ=",
        mode="on",
    )

    after = runtime.read_probe("mpp-berlin")
    assert (after.overlay_last_state, after.overlay_last_state_at) == (None, None)


def test_taking_a_probe_off_clears_the_time(
    settings: Settings, project_dir: Any
) -> None:
    runtime = _on_overlay(settings, project_dir, "tunnel")
    runtime.clear_probe_overlay("mpp-berlin")
    assert runtime.read_probe("mpp-berlin").overlay_last_state_at is None
