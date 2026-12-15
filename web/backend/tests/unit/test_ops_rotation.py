"""The recovery command must not commit what the platform would roll back."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import ops
from app.core.config import Settings
from app.core.errors import ProbeNatsUnconfirmedError
from app.infrastructure import nats
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.probe_helper import ProbeHelperClient
from tests.conftest import ScriptedTransport, write_probe_inventory


async def test_rotation_restores_the_original_password_when_nats_is_offline(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "mpp-berlin"
    write_probe_inventory(project_dir, username, probe_name="Berlin")
    runtime = NatsRuntime(settings)
    original = runtime.rotate_account(username)
    transport.responses["probe-info"] = "OK probe-info\npackage=3.10.0-1\n"
    monkeypatch.setattr(ops, "_helper_client", lambda _: ProbeHelperClient(transport))
    monkeypatch.setattr(nats, "CONNECTION_TIMEOUT", 0.02)
    monkeypatch.setattr(
        nats.NatsMonitoringClient,
        "connected_users",
        AsyncMock(return_value=frozenset()),
    )

    with pytest.raises(ProbeNatsUnconfirmedError):
        await ops._rotate(username, server_only=False)

    assert runtime.read_password(username) == original
    assert transport.commands() == [
        "probe-info",
        "write-config",
        "activate",
        "rollback",
    ]
