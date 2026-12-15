"""The recovery command must not commit what the platform would roll back."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import ops
from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    ProbeCommandInterruptedError,
    ProbeHelperOutdatedError,
    ProbeNatsUnconfirmedError,
    ProbeProtocolError,
    ProbeRejectedError,
)
from app.domain import probe_config
from app.infrastructure import nats
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.runtime_files import RuntimeFileStore
from app.workers.handlers.probe_lifecycle import run_config_transaction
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
        "_get",
        AsyncMock(return_value=None),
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
        nats.NatsMonitoringClient,
        "_get",
        AsyncMock(side_effect=lambda *_: {"connections": [transport.nats_session()]}),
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


@pytest.mark.parametrize("recovery", ["downgrade", "no-active", "different-id"])
async def test_configure_never_guesses_the_outcome_of_a_pending_rotation(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    recovery: str,
) -> None:
    username = "mpp-berlin"
    transaction = "web-1111111111111111"
    runtime = NatsRuntime(settings)
    store = RuntimeFileStore(settings)
    original = runtime.create_account(username)
    write_probe_inventory(project_dir, username, probe_name="Berlin", password=original)
    store.set_pending_transaction(username, transaction)
    runtime.rotate_for_probe(username, transaction, "a" * 64)
    version = 25 if recovery == "downgrade" else 26
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=3.10.0-1\nhelper_version={version}\n"
    )
    transport.responses["rollback"] = (
        f"OK no-active {transaction}\n"
        if recovery == "no-active"
        else "OK rolled-back web-2222222222222222\n"
    )

    context = ops._ChannelCommand(settings, store, ProbeHelperClient(transport))
    error = ProbeHelperOutdatedError if recovery == "downgrade" else ProbeProtocolError
    with pytest.raises(error):
        await run_config_transaction(context, username, probe_name=None)
    assert store.read_probe(username).pending_transaction == transaction
    assert runtime.read_password(username) == "a" * 64
    assert "write-config" not in transport.commands()
    assert ("rollback" in transport.commands()) == (version == 26)


@pytest.mark.parametrize("helper", [25, 26])
async def test_a_second_configuration_cannot_reuse_the_first_login(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    helper: int,
) -> None:
    username = "mpp-berlin"
    write_probe_inventory(project_dir, username, probe_name="Berlin")
    store = RuntimeFileStore(settings)
    context = ops._ChannelCommand(settings, store, ProbeHelperClient(transport))
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=3.11.0-1\nhelper_version={helper}\n"
    )
    responses: list[dict] = []

    async def connz(*_: object) -> dict:
        if not responses:
            responses.append(transport.nats_session())
        return {"connections": responses}

    monkeypatch.setattr(nats.NatsMonitoringClient, "_get", connz)
    await run_config_transaction(context, username, probe_name="NewName")
    monkeypatch.setattr(nats, "CONNECTION_TIMEOUT", 0.2)
    with pytest.raises(ProbeNatsUnconfirmedError):
        await run_config_transaction(context, username, probe_name="RejectedName")
    assert transport.nats_session() != responses[0]
    assert transport.commands().count("commit") == 1
    assert transport.commands()[-1] == "rollback"
    assert store.read_probe(username).probe_name == "NewName"
    assert store.read_probe(username).pending_transaction is None


@pytest.mark.parametrize("known", [False, True])
async def test_recover_first_commit_before_staging_another_configuration(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    known: bool,
) -> None:
    username = "mpp-berlin"
    transaction = "web-1111111111111111"
    write_probe_inventory(
        project_dir, username, probe_name="", probe_id="", access_key=""
    )
    store = RuntimeFileStore(settings)
    store.set_pending_transaction(username, transaction)
    context = ops._ChannelCommand(settings, store, ProbeHelperClient(transport))
    probe_id = "12345678-2222-3333-4444-555555555555"
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=3.10.0-1\nhelper_version=26\nname=Berlin\nid={probe_id}\n"
        + ("access_key=PreviouslyAccepted\n" if known else "")
    )
    transport.responses["rollback"] = f"OK committed {transaction}\n"
    transport.responses["write-config"] = ProbeRejectedError()

    with pytest.raises(ProbeRejectedError if known else ConflictError):
        await run_config_transaction(context, username, probe_name=None)
    if not known:
        assert transport.commands() == ["probe-info", "rollback"]
        assert store.read_probe(username).pending_transaction == transaction
        return
    assert transport.commands() == ["probe-info", "rollback", "write-config"]
    inventory = store.read_probe(username)
    assert inventory.probe_id == probe_id
    assert inventory.probe_name == "Berlin"
    assert store.read_access_key(username) == "PreviouslyAccepted"
    assert inventory.pending_transaction is None


def _configuration_context(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    *,
    helper: int,
    transaction: str = "web-1111111111111111",
) -> tuple[ops._ChannelCommand, RuntimeFileStore]:
    write_probe_inventory(project_dir, "mpp-berlin", probe_name="Berlin")
    store = RuntimeFileStore(settings)
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=3.10.0-1\nhelper_version={helper}\n"
    )
    monkeypatch.setattr(probe_config, "new_transaction_id", lambda: transaction)
    monkeypatch.setattr(
        nats.NatsMonitoringClient,
        "_get",
        AsyncMock(side_effect=lambda *_: {"connections": [transport.nats_session()]}),
    )
    return ops._ChannelCommand(settings, store, ProbeHelperClient(transport)), store


@pytest.mark.parametrize("helper", [25, 26])
@pytest.mark.parametrize("answer", ["rolled-back", "no-active", "refused"])
async def test_an_interrupted_write_config_is_resolved_only_by_the_helper(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    helper: int,
    answer: str,
) -> None:
    """The helper may have staged before its answer was lost.

    Helper 26 reports ``no-active`` for an id it never staged. Older helpers
    only know an exact rollback, and their refusal leaves the outcome open.
    """
    transaction = "web-1111111111111111"
    context, store = _configuration_context(
        project_dir, settings, transport, monkeypatch, helper=helper
    )
    transport.responses["write-config"] = ProbeCommandInterruptedError()
    transport.responses["rollback"] = (
        ProbeRejectedError(details="No active configuration transaction")
        if answer == "refused"
        else f"OK {answer} {transaction}\n"
    )

    with pytest.raises(ProbeCommandInterruptedError):
        await run_config_transaction(context, "mpp-berlin", probe_name="Renamed")

    resolved = answer == "rolled-back" or (answer == "no-active" and helper >= 26)
    inventory = store.read_probe("mpp-berlin")
    assert inventory.pending_transaction == (None if resolved else transaction)
    assert inventory.probe_name == "Berlin"
    assert transport.commands() == ["probe-info", "write-config", "rollback"]
    rollback = transport.calls[-1][1]
    assert rollback.arguments[0] == transaction
    assert ("recover" in rollback.arguments) == (helper >= 26)


@pytest.mark.parametrize("failure", ["interrupted", "receipt"])
async def test_no_active_after_staging_keeps_the_pending_id(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """The helper confirmed staging; losing the id since is not a rollback."""
    transaction = "web-1111111111111111"
    context, store = _configuration_context(
        project_dir, settings, transport, monkeypatch, helper=26
    )
    transport.responses["activate"] = (
        ProbeCommandInterruptedError()
        if failure == "interrupted"
        else f"OK activated {transaction} later\n"
    )
    transport.responses["rollback"] = f"OK no-active {transaction}\n"

    with pytest.raises(
        ProbeCommandInterruptedError if failure == "interrupted" else ProbeProtocolError
    ):
        await run_config_transaction(context, "mpp-berlin", probe_name="Renamed")

    assert store.read_probe("mpp-berlin").pending_transaction == transaction
    assert store.read_probe("mpp-berlin").probe_name == "Berlin"
    assert "commit" not in transport.commands()


@pytest.mark.parametrize("first_helper", [25, 26])
async def test_no_active_never_resolves_an_id_from_an_earlier_attempt(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    first_helper: int,
) -> None:
    """A later attempt or a restarted worker cannot know what the probe did.

    The earlier attempt had the id staged. Helper 26 may not know it - it was
    upgraded since, or lost the record - so only an exact receipt releases it.
    """
    username = "mpp-berlin"
    transaction = "web-1111111111111111"
    write_probe_inventory(
        project_dir, username, probe_name="Berlin", probe_id="", access_key=""
    )
    store = RuntimeFileStore(settings)
    context = ops._ChannelCommand(settings, store, ProbeHelperClient(transport))
    monkeypatch.setattr(probe_config, "new_transaction_id", lambda: transaction)

    def helper(version: int) -> None:
        transport.responses["probe-info"] = (
            f"OK probe-info\npackage=3.10.0-1\nhelper_version={version}\n"
        )

    helper(first_helper)
    transport.responses["activate"] = ProbeCommandInterruptedError()
    transport.responses["rollback"] = (
        f"OK no-active {transaction}\n"
        if first_helper >= 26
        else ProbeRejectedError(details="No active configuration transaction")
    )
    with pytest.raises(ProbeCommandInterruptedError):
        await run_config_transaction(context, username, probe_name=None)
    assert store.read_probe(username).pending_transaction == transaction

    helper(26)
    transport.responses["rollback"] = f"OK no-active {transaction}\n"
    for _ in range(2):
        before = len(transport.calls)
        with pytest.raises(ProbeProtocolError):
            await run_config_transaction(context, username, probe_name=None)
        assert transport.commands()[before:] == ["probe-info", "rollback"]
        assert transport.calls[-1][1].arguments == (transaction, "recover")
        inventory = store.read_probe(username)
        assert inventory.pending_transaction == transaction
        assert inventory.probe_id is None
        assert store.read_access_key(username) is None

    # The exact rollback receipt still releases the id.
    transport.responses["rollback"] = f"OK rolled-back {transaction}\n"
    transport.responses["write-config"] = ProbeRejectedError()
    before = len(transport.calls)
    with pytest.raises(ProbeRejectedError):
        await run_config_transaction(context, username, probe_name=None)
    assert transport.commands()[before:] == ["probe-info", "rollback", "write-config"]
    assert store.read_probe(username).pending_transaction is None
    assert store.read_probe(username).probe_id is None


@pytest.mark.parametrize("helper", [25, 26])
@pytest.mark.parametrize(
    ("command", "receipt"),
    [
        ("write-config", "OK staged-config web-2222222222222222"),
        ("write-config", "OK write-config"),
        ("activate", "OK activated web-2222222222222222"),
        ("activate", "OK"),
        ("commit", "OK committed web-2222222222222222"),
        ("commit", "OK commit"),
    ],
)
async def test_an_unexpected_receipt_is_never_taken_for_success(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    helper: int,
    command: str,
    receipt: str,
) -> None:
    transaction = "web-1111111111111111"
    context, store = _configuration_context(
        project_dir, settings, transport, monkeypatch, helper=helper
    )
    transport.responses[command] = receipt + "\n"

    with pytest.raises(ProbeProtocolError):
        await run_config_transaction(context, "mpp-berlin", probe_name="Renamed")

    # Only the exact rollback receipt of this id releases it.
    assert transport.commands()[-1] == "rollback"
    assert transport.calls[-1][1].arguments[0] == transaction
    assert store.read_probe("mpp-berlin").pending_transaction is None
    assert store.read_probe("mpp-berlin").probe_name == "Berlin"


@pytest.mark.parametrize("command", ["write-config", "activate", "commit"])
async def test_an_unexpected_rollback_receipt_keeps_the_pending_id(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    transaction = "web-1111111111111111"
    context, store = _configuration_context(
        project_dir, settings, transport, monkeypatch, helper=25
    )
    transport.responses[command] = "OK\n"
    transport.responses["rollback"] = f"OK no-active {transaction}\n"

    with pytest.raises(ProbeProtocolError):
        await run_config_transaction(context, "mpp-berlin", probe_name="Renamed")

    # Helper 25 never sends no-active, so the answer proves nothing.
    assert store.read_probe("mpp-berlin").pending_transaction == transaction


async def test_a_legacy_toml_probe_cannot_confirm_a_platform_commit(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
) -> None:
    """write-config refuses while config.toml is active, so a platform commit
    cannot have produced it. The inventory no longer describes the probe."""
    username = "mpp-berlin"
    transaction = "web-1111111111111111"
    write_probe_inventory(project_dir, username, probe_name="Berlin")
    store = RuntimeFileStore(settings)
    store.set_pending_transaction(username, transaction)
    context = ops._ChannelCommand(settings, store, ProbeHelperClient(transport))
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nhelper_version=26\n"
        "config=/etc/paessler/mpprobe/config.toml\n"
    )
    transport.responses["rollback"] = f"OK committed {transaction}\n"

    with pytest.raises(ConflictError):
        await run_config_transaction(context, username, probe_name=None)

    assert transport.commands() == ["probe-info", "rollback"]
    inventory = store.read_probe(username)
    assert inventory.pending_transaction == transaction
    assert inventory.probe_id == "11111111-2222-3333-4444-555555555555"
    assert inventory.probe_name == "Berlin"
    assert store.read_access_key(username) == "ACCESSKEY123"


async def test_access_key_none_is_not_a_recovered_identity(
    project_dir: Path,
    settings: Settings,
    transport: ScriptedTransport,
) -> None:
    username = "mpp-berlin"
    transaction = "web-1111111111111111"
    write_probe_inventory(project_dir, username, probe_name="Berlin", access_key="")
    store = RuntimeFileStore(settings)
    store.set_pending_transaction(username, transaction)
    context = ops._ChannelCommand(settings, store, ProbeHelperClient(transport))
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nhelper_version=26\nname=Berlin\n"
        "id=11111111-2222-3333-4444-555555555555\naccess_key=none\n"
    )
    transport.responses["rollback"] = f"OK committed {transaction}\n"

    with pytest.raises(ConflictError):
        await run_config_transaction(context, username, probe_name=None)

    assert store.read_probe(username).pending_transaction == transaction
    assert store.read_access_key(username) is None
