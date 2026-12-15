"""The recovery command must not commit what the platform would roll back."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import ops
from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    ProbeCommandInterruptedError,
    ProbeNatsUnconfirmedError,
    ProbeRejectedError,
)
from app.domain import probe_config
from app.infrastructure import nats
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.runtime_files import RuntimeFileStore
from tests.conftest import ScriptedTransport, write_probe_inventory


async def test_rotation_restores_the_original_password_when_nats_is_offline(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "mpp-berlin"
    runtime = NatsRuntime(settings)
    original = runtime.create_account(username)
    write_probe_inventory(project_dir, username, probe_name="Berlin", password=original)
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nhelper_version=26\n"
    )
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


@pytest.mark.parametrize(
    "failure", ["write-config", "activate", "commit", "lost-reply", "success"]
)
async def test_rotation_respects_the_helpers_final_outcome(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    username = "mpp-berlin"
    transaction = "web-1111111111111111"
    runtime = NatsRuntime(settings)
    old = runtime.create_account(username)
    write_probe_inventory(project_dir, username, probe_name="Berlin", password=old)
    monkeypatch.setattr(ops, "_helper_client", lambda _: ProbeHelperClient(transport))
    monkeypatch.setattr(probe_config, "new_transaction_id", lambda: transaction)
    monkeypatch.setattr(
        nats.NatsMonitoringClient, "connected_users", AsyncMock(return_value={username})
    )
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nhelper_version=26\n"
    )
    if failure in {"lost-reply", "success"}:
        receipt = f"OK committed {transaction}"
        if failure == "lost-reply":
            transport.responses["commit"] = ProbeCommandInterruptedError()
            transport.responses["rollback"] = receipt + "\n"
        else:
            transport.responses["commit"] = receipt + "\n"
        await ops._rotate(username, server_only=False)
        assert capsys.readouterr().out.splitlines().count(receipt) == 1
        assert runtime.read_password(username) != old
        assert transport.commands().count("commit") == 1
    else:
        transport.responses[failure] = ProbeRejectedError()
        transport.responses["rollback"] = f"OK rolled-back {transaction}\n"
        with pytest.raises(ProbeRejectedError):
            await ops._rotate(username, server_only=False)
        assert "OK committed" not in capsys.readouterr().out
        assert runtime.read_password(username) == old
        assert ("rollback" in transport.commands()) == (failure != "write-config")
    assert RuntimeFileStore(settings).read_probe(username).pending_transaction is None


async def test_retry_resolves_only_the_original_transaction(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "mpp-berlin"
    runtime = NatsRuntime(settings)
    store = RuntimeFileStore(settings)
    old = runtime.create_account(username)
    write_probe_inventory(project_dir, username, probe_name="Berlin", password=old)
    monkeypatch.setattr(ops, "_helper_client", lambda _: ProbeHelperClient(transport))
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nhelper_version=26\n"
    )
    transport.responses["activate"] = ProbeCommandInterruptedError()
    transport.responses["rollback"] = ProbeCommandInterruptedError()
    for _ in range(2):
        with pytest.raises(ProbeCommandInterruptedError):
            await ops._rotate(username, server_only=False)
    assert transport.commands().count("write-config") == 1
    first = transport.calls[1][1].arguments[0]
    assert store.read_probe(username).pending_transaction == first
    assert transport.calls[-1][1].arguments == (first, "recover")
    assert runtime.read_password(username) != old
    other = runtime.create_account("other-probe")
    transport.responses["rollback"] = f"OK rolled-back {first}\n"
    transport.responses["write-config"] = ProbeRejectedError()
    with pytest.raises(ProbeRejectedError):
        await ops._rotate(username, server_only=False)
    assert runtime.read_password(username) == old
    assert runtime.read_password("other-probe") == other
    assert store.read_probe(username).pending_transaction is None
    with store.configuration_lock(username), pytest.raises(ConflictError):
        await ops._rotate(username, server_only=False)
