"""ADR 0011: a probe is reached by identity, not by the address it had
yesterday.

The routes come from the inventory; a probe reached over the overlay reports
the address it holds now, and that becomes the fallback - but only where the
answer leaves no doubt about it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import asyncssh
import pytest

from app.core.config import Settings
from app.core.errors import (
    ProbeCommandInterruptedError,
    ProbeRejectedError,
    ProbeUnreachableError,
)
from app.infrastructure.probe_helper.client import ProbeConnection, SshHelperTransport
from app.infrastructure.probe_helper.management_transport import (
    inventory_route_observer,
)
from app.infrastructure.probe_helper.protocol import (
    HelperCommand,
    HelperRequest,
    parse_response,
    reported_addresses,
)
from app.infrastructure.runtime_files import RuntimeFileStore


def _store(settings: Settings, **values: str) -> RuntimeFileStore:
    settings.probe_dir.mkdir(parents=True, exist_ok=True)
    lines = {
        "NATS_USERNAME": "mpp-a",
        "SSH_HOST": "198.51.100.29",
        "SSH_PORT": "22",
        **values,
    }
    (settings.probe_dir / "mpp-a.env").write_text(
        "".join(f"{key}={value}\n" for key, value in lines.items()),
        encoding="utf-8",
    )
    return RuntimeFileStore(settings)


def _with_overlay(settings: Settings) -> RuntimeFileStore:
    return _store(
        settings,
        OVERLAY_ADDRESS="10.99.0.2",
        OVERLAY_PUBLIC_KEY="cHVibGlj",
        OVERLAY_MODE="auto",
    )


def _info(addresses: str) -> tuple[str, ...]:
    """What the observer hands the store, parsed the way the protocol does."""
    return reported_addresses(
        parse_response(
            f"OK probe-info\nservice=active\naddresses={addresses}\n",
            expected=HelperCommand.PROBE_INFO,
        )
    )


def test_the_connection_verifies_the_key_against_the_probe(
    settings: Settings,
) -> None:
    connection = ProbeConnection.for_probe(_store(settings).read_probe("mpp-a"))
    assert connection.host_key_alias == "prtg-nats-probe-mpp-a"


@pytest.fixture
def ssh_transport(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> tuple[SshHelperTransport, MagicMock, Mock]:
    settings.ssh_key_path.touch()
    observe = Mock()
    transport = SshHelperTransport(
        key_path=settings.ssh_key_path,
        known_hosts_path=settings.ssh_known_hosts_path,
        connect_timeout=7,
        on_answer=observe,
    )
    connect = MagicMock()
    monkeypatch.setattr(asyncssh, "connect", connect)
    return transport, connect, observe


@pytest.mark.parametrize(
    "failure", [TimeoutError(), asyncssh.ConnectionLost("lost"), ConnectionResetError()]
)
async def test_a_failed_connection_moves_the_change_to_the_next_route(
    settings: Settings, ssh_transport, failure: Exception
) -> None:
    transport, connect, observe = ssh_transport
    connection = ProbeConnection.for_probe(_with_overlay(settings).read_probe("mpp-a"))
    request = HelperRequest(HelperCommand.ACTIVATE, ("txn-1",))
    ssh = AsyncMock()
    ssh.run.return_value = Mock(exit_status=0, stdout="OK active\n", stderr="")
    connect.return_value.__aenter__.side_effect = [failure, ssh]

    assert await transport.run(connection, request, 30) == "OK active\n"
    assert [call.args[0] for call in connect.call_args_list] == [
        connection.host,
        connection.fallback_host,
    ]
    observe.assert_called_once_with(
        connection, connection.fallback_host, request, "OK active\n"
    )
    ssh.run.assert_awaited_once_with("", input="activate\ttxn-1\n", check=False)


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(),
        asyncssh.ConnectionLost("lost"),
        ConnectionResetError(),
        Mock(exit_status=None),
        Mock(exit_status=-1),
    ],
    ids=["timeout", "lost", "reset", "no-status", "signal"],
)
async def test_a_lost_answer_never_replays_a_change(
    settings: Settings, ssh_transport, failure: object
) -> None:
    transport, connect, observe = ssh_transport
    connection = ProbeConnection.for_probe(_with_overlay(settings).read_probe("mpp-a"))
    request = HelperRequest(HelperCommand.ACTIVATE, ("txn-1",))
    ssh = connect.return_value.__aenter__.return_value
    ssh.run.side_effect = [
        failure,
        Mock(exit_status=0, stdout="OK active\n", stderr=""),
    ]

    with pytest.raises(ProbeCommandInterruptedError) as raised:
        await transport.run(connection, request, 30)
    assert raised.value.code == "probe.command_interrupted"
    assert not raised.value.retryable
    assert raised.value.params["command"] == "activate"
    assert raised.value.params["probe"] == "mpp-a"
    if isinstance(failure, TimeoutError):
        assert raised.value.params["timeout"] == 30
    assert connect.call_count == 1
    observe.assert_not_called()
    ssh.run.assert_awaited_once_with("", input="activate\ttxn-1\n", check=False)


async def test_a_helper_refusal_is_final(settings: Settings, ssh_transport) -> None:
    transport, connect, _ = ssh_transport
    connection = ProbeConnection.for_probe(_with_overlay(settings).read_probe("mpp-a"))
    ssh = connect.return_value.__aenter__.return_value
    ssh.run.return_value = Mock(exit_status=1, stdout="", stderr="refused")
    with pytest.raises(ProbeRejectedError) as raised:
        await transport.run(connection, HelperRequest(HelperCommand.STATUS), 30)
    assert raised.value.details == "refused"
    assert connect.call_count == 1


async def test_connect_timeout_uses_the_connection_budget(
    settings: Settings, ssh_transport
) -> None:
    transport, connect, _ = ssh_transport
    connection = ProbeConnection.for_probe(_store(settings).read_probe("mpp-a"))
    connect.return_value.__aenter__.side_effect = TimeoutError()
    with pytest.raises(ProbeUnreachableError) as raised:
        await transport.run(connection, HelperRequest(HelperCommand.STATUS), 30)
    assert raised.value.retryable
    assert raised.value.params["timeout"] == 7
    assert raised.value.details


def test_a_probe_reached_over_the_tunnel_brings_its_new_address(
    settings: Settings,
) -> None:
    store = _with_overlay(settings)

    adopted = store.adopt_reported_address("mpp-a", "10.99.0.2", _info("198.51.100.40"))

    assert adopted == "198.51.100.40"
    assert store.read_probe("mpp-a").ssh_host == "198.51.100.40"
    assert store.read_probe("mpp-a").overlay_mode == "auto"


def test_an_answer_over_the_site_address_keeps_it(settings: Settings) -> None:
    """Behind NAT the probe sees its private address while the platform reaches
    the public one; the route that just answered must not be replaced."""
    store = _with_overlay(settings)

    adopted = store.adopt_reported_address(
        "mpp-a", "198.51.100.29", _info("203.0.113.20")
    )

    assert adopted is None
    assert store.read_probe("mpp-a").ssh_host == "198.51.100.29"


@pytest.mark.parametrize(
    "addresses",
    ["198.51.100.41,198.51.100.42", "none", "", "not an address!"],
)
def test_an_answer_that_leaves_doubt_changes_nothing(
    settings: Settings, addresses: str
) -> None:
    store = _with_overlay(settings)

    assert store.adopt_reported_address("mpp-a", "10.99.0.2", _info(addresses)) is None
    assert store.read_probe("mpp-a").ssh_host == "198.51.100.29"


def test_a_helper_too_old_to_report_addresses_changes_nothing(
    settings: Settings,
) -> None:
    store = _with_overlay(settings)

    old_helper = reported_addresses(
        parse_response("OK probe-info\n", expected=HelperCommand.PROBE_INFO)
    )
    assert old_helper == ()
    assert store.adopt_reported_address("mpp-a", "10.99.0.2", old_helper) is None


def test_the_address_already_known_is_not_rewritten(
    settings: Settings, tmp_path: Path
) -> None:
    store = _with_overlay(settings)
    path = settings.probe_dir / "mpp-a.env"
    before = path.read_text(encoding="utf-8")

    assert (
        store.adopt_reported_address("mpp-a", "10.99.0.2", _info("198.51.100.29"))
        is None
    )
    assert path.read_text(encoding="utf-8") == before


def test_the_observer_adopts_only_from_probe_info(settings: Settings) -> None:
    """The transport reports every answer; only probe-info carries addresses,
    and an iperf endpoint on the same transport is no probe at all."""
    store = _with_overlay(settings)
    observe = inventory_route_observer(store)
    connection = ProbeConnection.for_probe(store.read_probe("mpp-a"))
    answer = "OK probe-info\naddresses=198.51.100.40\n"

    observe(connection, "10.99.0.2", HelperRequest(HelperCommand.STATUS), answer)
    assert store.read_probe("mpp-a").ssh_host == "198.51.100.29"

    class Endpoint:
        label = "iperf-berlin"
        host = "10.99.0.2"
        port = 22
        fallback_host = None

    observe(Endpoint(), "10.99.0.2", HelperRequest(HelperCommand.PROBE_INFO), answer)
    assert store.read_probe("mpp-a").ssh_host == "198.51.100.29"

    observe(connection, "10.99.0.2", HelperRequest(HelperCommand.PROBE_INFO), answer)
    assert store.read_probe("mpp-a").ssh_host == "198.51.100.40"
