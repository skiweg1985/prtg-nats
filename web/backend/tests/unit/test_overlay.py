"""Address allocation, rendering and the guards around them.

What these pin down is the part with no second chance: an address handed to
two probes, a peer block built from a key that is not one, and an endpoint
that would route the tunnel into itself. All three are cheap to get wrong and
expensive to notice - the symptom is a probe that was fine yesterday.
"""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationFailedError
from app.infrastructure.overlay import (
    FIRST_PEER_INDEX,
    OverlayRuntime,
    OverlaySettings,
    PendingPeer,
    generate_keypair,
    public_key_for,
    validate_mode,
    validate_public_key,
)
from app.infrastructure.runtime_files import RuntimeFileStore, overlay_address_at
from tests.conftest import write_probe_inventory


def _enable(project_dir, settings=None, **overrides: object) -> None:
    """The site's own settings in .env, the overlay's in the runtime.

    They are separate on purpose: .env sits beside the checkout on the host,
    which the API container does not have, so anything kept there is something
    an administrator has to reach a shell for.
    """
    (project_dir / ".env").write_text(
        "NATS_FQDN=nats.example.test\nNATS_HOST_IP=192.0.2.10\nNATS_PORT=23561\n",
        encoding="utf-8",
    )
    if settings is None:
        return
    values: dict[str, object] = {
        "enabled": True,
        "endpoint_host": "nats.example.test",
        "subnet": "10.83.0.0/16",
        "default_mode": "auto",
    }
    values.update(overrides)
    OverlayRuntime(settings).write_settings(OverlaySettings(**values))  # type: ignore[arg-type]


def test_the_hub_is_the_first_address_of_whatever_subnet_is_configured() -> None:
    assert overlay_address_at("10.83.0.0/16", 1) == "10.83.0.1"
    assert overlay_address_at("10.9.0.0/24", 1) == "10.9.0.1"
    # The network address is not a peer, and neither is anything past the end.
    with pytest.raises(ValidationFailedError):
        overlay_address_at("10.83.0.0/16", 0)
    with pytest.raises(ValidationFailedError):
        overlay_address_at("10.9.0.0/24", 255)


def test_a_generated_key_pair_agrees_with_itself() -> None:
    private, public = generate_keypair()
    assert validate_public_key(public) == public
    assert public_key_for(private) == public


def test_a_key_that_is_not_one_never_reaches_a_peer_block() -> None:
    with pytest.raises(ValidationFailedError):
        validate_public_key("not-a-key")
    with pytest.raises(ValidationFailedError):
        # Right shape, wrong length: 42 characters plus padding.
        validate_public_key("A" * 42 + "=")


def test_only_the_three_modes_are_modes() -> None:
    for mode in ("off", "auto", "on"):
        assert validate_mode(mode) == mode
    with pytest.raises(ValidationFailedError):
        validate_mode("sometimes")


def test_allocation_skips_addresses_already_handed_out(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    runtime = RuntimeFileStore(settings)

    write_probe_inventory(project_dir, "mpp-berlin")
    write_probe_inventory(project_dir, "mpp-hamburg", host="hamburg.example.test")

    first = overlay.allocate_address()
    assert first == overlay_address_at("10.83.0.0/16", FIRST_PEER_INDEX)

    _, public = generate_keypair()
    runtime.write_probe_overlay(
        "mpp-berlin", address=first, public_key=public, mode="auto"
    )
    assert overlay.allocate_address() != first


def test_a_freed_address_is_reused_rather_than_the_range_growing(
    settings: Settings, project_dir
) -> None:
    """An installation that adds and retires probes for years should not run
    out of a /16 because of it."""
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    runtime = RuntimeFileStore(settings)
    _, public = generate_keypair()

    for name in ("mpp-a", "mpp-b"):
        write_probe_inventory(project_dir, name)
    runtime.write_probe_overlay(
        "mpp-a", address=overlay.allocate_address(), public_key=public, mode="auto"
    )
    second = overlay.allocate_address()
    runtime.write_probe_overlay("mpp-b", address=second, public_key=public, mode="auto")

    runtime.clear_probe_overlay("mpp-a")
    assert overlay.allocate_address() == overlay_address_at(
        "10.83.0.0/16", FIRST_PEER_INDEX
    )
    assert second != overlay.allocate_address()


def test_the_rendered_hub_carries_one_peer_per_probe(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    runtime = RuntimeFileStore(settings)
    overlay.ensure_hub_key()

    _, public = generate_keypair()
    write_probe_inventory(project_dir, "mpp-berlin")
    runtime.write_probe_overlay(
        "mpp-berlin", address="10.83.1.0", public_key=public, mode="auto"
    )
    overlay.write_hub_config()

    config = overlay.config_path.read_text(encoding="utf-8")
    assert "Address = 10.83.0.1/16" in config
    assert "ListenPort = 51820" in config
    assert f"PublicKey = {public}" in config
    # A single address, not the subnet: AllowedIPs is also the inbound filter,
    # and a peer allowed to send from any overlay address could answer for
    # another probe.
    assert "AllowedIPs = 10.83.1.0/32" in config
    assert overlay.config_path.stat().st_mode & 0o777 == 0o600


def test_a_probe_switched_off_keeps_its_peer_block(
    settings: Settings, project_dir
) -> None:
    """Its tunnel is down on the probe's side. Dropping the peer here would
    mean the hub forgetting an address it has already handed out."""
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    runtime = RuntimeFileStore(settings)
    overlay.ensure_hub_key()

    _, public = generate_keypair()
    write_probe_inventory(project_dir, "mpp-berlin")
    runtime.write_probe_overlay(
        "mpp-berlin", address="10.83.1.0", public_key=public, mode="off"
    )
    assert "10.83.1.0/32" in overlay.render_hub_config()


def test_the_hub_key_is_generated_once(settings: Settings, project_dir) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    first = overlay.ensure_hub_key()
    assert overlay.ensure_hub_key() == first
    assert overlay.hub_key_path.stat().st_mode & 0o777 == 0o600


def test_an_endpoint_that_is_the_nats_address_is_refused(
    settings: Settings, project_dir
) -> None:
    """Routing NATS_HOST_IP through a tunnel whose endpoint is that address
    would put the tunnel inside itself, and the probe loses both paths."""
    _enable(project_dir, settings, endpoint_host="192.0.2.10")
    with pytest.raises(ValidationFailedError):
        OverlayRuntime(settings).check_endpoint_collision()


def test_a_full_subnet_is_a_conflict_not_a_crash(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings, subnet="10.83.0.0/30")
    overlay = OverlayRuntime(settings)
    with pytest.raises(ConflictError):
        overlay.allocate_address()


def test_the_inventory_keeps_the_peer_through_a_reconfiguration(
    settings: Settings, project_dir
) -> None:
    """write_probe_inventory rewrites the whole file. Losing the key here
    would strand a probe behind its own tunnel."""
    _enable(project_dir, settings)
    runtime = RuntimeFileStore(settings)
    _, public = generate_keypair()

    write_probe_inventory(project_dir, "mpp-berlin")
    runtime.write_probe_overlay(
        "mpp-berlin", address="10.83.1.0", public_key=public, mode="on"
    )
    runtime.write_probe_inventory(
        nats_username="mpp-berlin",
        ssh_host="new.example.test",
        probe_id="11111111-2222-3333-4444-555555555555",
        access_key="ACCESSKEY123",
        probe_name="Example Probe",
    )

    probe = runtime.read_probe("mpp-berlin")
    assert probe.ssh_host == "new.example.test"
    assert probe.overlay_address == "10.83.1.0"
    assert probe.overlay_public_key == public
    assert probe.overlay_mode == "on"


def test_the_overlay_address_is_dialled_first_but_never_alone(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    runtime = RuntimeFileStore(settings)
    _, public = generate_keypair()
    write_probe_inventory(project_dir, "mpp-berlin", host="berlin.example.test")

    plain = runtime.read_probe("mpp-berlin")
    assert plain.management_hosts == ("berlin.example.test",)

    runtime.write_probe_overlay(
        "mpp-berlin", address="10.83.1.0", public_key=public, mode="auto"
    )
    assert runtime.read_probe("mpp-berlin").management_hosts == (
        "10.83.1.0",
        "berlin.example.test",
    )

    # Off means the tunnel is not there to be dialled.
    runtime.write_probe_overlay(
        "mpp-berlin", address="10.83.1.0", public_key=public, mode="off"
    )
    assert runtime.read_probe("mpp-berlin").management_hosts == ("berlin.example.test",)


async def test_the_ordinary_address_is_tried_when_the_tunnel_does_not_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The two addresses fail independently, and a probe reachable by either
    one is not a lost probe."""
    from app.core.errors import ProbeRejectedError, ProbeUnreachableError
    from app.infrastructure.probe_helper import (
        HelperRequest,
        ProbeConnection,
        SshHelperTransport,
    )
    from app.infrastructure.probe_helper.protocol import HelperCommand

    key = tmp_path / "key"
    key.write_text("not a real key", encoding="utf-8")
    transport = SshHelperTransport(
        key_path=key, known_hosts_path=tmp_path / "known_hosts"
    )
    attempted: list[str] = []

    async def only_the_second_answers(self, connection, host, request, timeout) -> str:
        attempted.append(host)
        if host == "10.83.1.0":
            raise ProbeUnreachableError.of(connection.label, details="no route")
        return "OK probe-info\n"

    monkeypatch.setattr(SshHelperTransport, "_run_against", only_the_second_answers)
    connection = ProbeConnection(
        nats_username="mpp-berlin",
        host="10.83.1.0",
        fallback_host="berlin.example.test",
    )
    answer = await transport.run(
        connection, HelperRequest(command=HelperCommand.PROBE_INFO), 30
    )
    assert answer.startswith("OK probe-info")
    assert attempted == ["10.83.1.0", "berlin.example.test"]

    # A refusal is an answer, not a reason to send the same request twice.
    attempted.clear()

    async def refuse(self, connection, host, request, timeout) -> str:
        attempted.append(host)
        raise ProbeRejectedError(params={"probe": connection.label}, details="no")

    monkeypatch.setattr(SshHelperTransport, "_run_against", refuse)
    with pytest.raises(ProbeRejectedError):
        await transport.run(
            connection, HelperRequest(command=HelperCommand.PROBE_INFO), 30
        )
    assert attempted == ["10.83.1.0"]


def test_a_missing_tool_is_not_a_downed_interface(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, project_dir
) -> None:
    """The bug this exists for: the check named /sbin/ip outright, the API
    image did not carry iproute2, and the FileNotFoundError arrived in the
    same branch as a downed interface. A healthy hub was reported as down on
    the page, in verify and on the command line, with nothing to say why."""
    import shutil

    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert overlay.interface_up() is None
    # And it reaches the caller as the third state rather than collapsing.
    assert overlay.status().interface_up is None


def test_a_readable_interface_still_answers_yes_or_no(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, project_dir
) -> None:
    import shutil
    import subprocess

    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/sbin/ip")

    def answer(code: int):
        def run(
            *_args: object, **_kwargs: object
        ) -> subprocess.CompletedProcess[bytes]:
            return subprocess.CompletedProcess(args=[], returncode=code)

        return run

    monkeypatch.setattr(subprocess, "run", answer(0))
    assert overlay.interface_up() is True
    monkeypatch.setattr(subprocess, "run", answer(1))
    assert overlay.interface_up() is False


# --- Peers reserved for an invitation ---------------------------------------
#
# The part with no second chance here is the key: a reservation is a working
# way onto the overlay, and it outlives the invitation unless something takes
# it away. These pin down that it is rendered, that an enrolled probe replaces
# it rather than doubling it, and that pruning actually prunes.


def _reserve(
    overlay: OverlayRuntime, token_id: str, username: str, address: str
) -> PendingPeer:
    private_key, public_key = generate_keypair()
    peer = PendingPeer(
        token_id=token_id,
        nats_username=username,
        address=address,
        private_key=private_key,
        public_key=public_key,
        mode="auto",
    )
    overlay.write_pending_peer(peer)
    return peer


def test_a_reserved_peer_is_in_the_hub_before_the_probe_exists(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()

    peer = _reserve(overlay, "token-1", "mpp-aussenstelle", "10.83.1.0")
    rendered = overlay.render_hub_config()

    # The whole point: the hub knows this peer before anything has spoken.
    assert peer.public_key in rendered
    assert "10.83.1.0/32" in rendered
    assert "invitation, not yet redeemed" in rendered


def test_a_reservation_is_never_confused_with_a_probe(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()
    _reserve(overlay, "token-1", "mpp-aussenstelle", "10.83.1.0")

    # It is a peer, because the tunnel needs it to be.
    assert [peer.nats_username for peer in overlay.peers()] == ["mpp-aussenstelle"]
    # It is not a probe, and the status list says so by leaving it out.
    assert overlay.status().peers == ()


def test_an_enrolled_probe_replaces_its_own_reservation(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()
    runtime = RuntimeFileStore(settings)
    _reserve(overlay, "token-1", "mpp-aussenstelle", "10.83.1.0")

    # The callback writes the inventory before the reservation is dropped, so
    # for that moment both exist. Two peer blocks for one address is a
    # configuration wg refuses as a whole - it must be one.
    write_probe_inventory(project_dir, "mpp-aussenstelle")
    _, public_key = generate_keypair()
    runtime.write_probe_overlay(
        "mpp-aussenstelle", address="10.83.1.0", public_key=public_key, mode="auto"
    )

    peers = overlay.peers()
    assert len(peers) == 1
    assert peers[0].pending is False
    assert overlay.render_hub_config().count("[Peer]") == 1


def test_allocation_counts_a_reservation_as_taken(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    first = overlay_address_at("10.83.0.0/16", FIRST_PEER_INDEX)
    _reserve(overlay, "token-1", "mpp-aussenstelle", first)

    # Handing the same address to a second invitation would take the first
    # probe's tunnel down the moment the second one came up.
    assert overlay.allocate_address() != first


def test_pruning_keeps_the_open_ones_and_drops_the_rest(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    _reserve(overlay, "token-open", "mpp-one", "10.83.1.0")
    _reserve(overlay, "token-expired", "mpp-two", "10.83.1.1")

    dropped = overlay.prune_pending_peers({"token-open"})

    assert dropped == ("token-expired",)
    assert [peer.token_id for peer in overlay.pending_peers()] == ["token-open"]


def test_a_reservation_file_that_says_nothing_usable_is_skipped(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()
    _reserve(overlay, "token-good", "mpp-one", "10.83.1.0")
    overlay.pending_dir.mkdir(parents=True, exist_ok=True)
    (overlay.pending_dir / "token-broken").write_text(
        "NATS_USERNAME=mpp-two\nADDRESS=10.83.1.1\nPUBLIC_KEY=nonsense\n",
        encoding="utf-8",
    )

    # One unusable file must not take the whole hub configuration with it -
    # that would strand every probe already on the overlay.
    assert [peer.token_id for peer in overlay.pending_peers()] == ["token-good"]
    assert overlay.render_hub_config().count("[Peer]") == 1


def test_an_invitation_id_that_is_a_path_is_refused(
    settings: Settings, project_dir
) -> None:
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    with pytest.raises(ValidationFailedError):
        overlay.read_pending_peer("../../hub-key")


def test_retiring_a_probe_takes_its_peer_with_it(
    settings: Settings, project_dir
) -> None:
    """The one that was wrong in production.

    The hub is rendered from the inventory, so removing an entry does nothing
    to the running hub until the file is written again. Without that, a probe
    an operator retired kept a working way onto the overlay - and with it a
    route to the NATS address. Retiring has to take the network access, not
    only our ability to manage the host.
    """
    _enable(project_dir, settings)
    overlay = OverlayRuntime(settings)
    overlay.ensure_hub_key()
    runtime = RuntimeFileStore(settings)

    write_probe_inventory(project_dir, "mpp-outpost")
    _, public_key = generate_keypair()
    runtime.write_probe_overlay(
        "mpp-outpost", address="10.83.1.0", public_key=public_key, mode="on"
    )
    overlay.write_hub_config()
    assert public_key in overlay.render_hub_config()

    runtime.remove_probe("mpp-outpost")
    overlay.write_hub_config()

    # Not just absent from a fresh rendering - absent from the file the hub
    # actually reads, which is the only thing that revokes anything.
    assert public_key not in overlay.config_path.read_text(encoding="utf-8")
    assert overlay.peers() == ()


# --- A tunnel that worked and stopped ---------------------------------------


def _peer_state(**overrides: object):  # type: ignore[no-untyped-def]
    from app.services.overlay import PeerState

    values: dict[str, object] = {
        "nats_username": "mpp-berlin-01",
        "mode": "on",
        "address": "10.83.1.1",
        "public_key": None,
        "endpoint": "nats.example.test:51820",
        "interface_up": True,
        "handshake_age": 30,
        "route_active": True,
        "direct_ok": "",
    }
    values.update(overrides)
    return PeerState(**values)  # type: ignore[arg-type]


def test_a_tunnel_without_a_recent_handshake_is_not_reported_as_the_tunnel() -> None:
    # The site that prompted this: mode "on", routed into the tunnel, last
    # handshake eleven hours ago - and the list said "tunnel".
    assert _peer_state(handshake_age=40_000).summary == "stale"
    assert _peer_state(handshake_age=40_000, route_active=False).summary == "stale"
    assert _peer_state(handshake_age=30).summary == "tunnel"
    assert _peer_state(handshake_age=30, route_active=False).summary == "direct"
    assert _peer_state(handshake_age=None).summary == "no_handshake"


def test_the_hub_names_the_tunnels_that_had_a_handshake_and_lost_it() -> None:
    from app.infrastructure.overlay import OverlayPeer
    from app.services.overlay import tunnel_report

    now = 1_800_000_000
    peers = (
        OverlayPeer("site-on", "10.83.1.1", "key-on", "on"),
        OverlayPeer("site-auto", "10.83.1.2", "key-auto", "auto"),
        OverlayPeer("site-fresh", "10.83.1.3", "key-fresh", "on"),
        OverlayPeer("site-never", "10.83.1.4", "key-never", "on"),
        OverlayPeer("site-off", "10.83.1.5", "key-off", "off"),
        OverlayPeer("invited", "10.83.1.6", "key-invited", "on", pending=True),
    )
    handshakes = {
        "key-on": now - 40_000,
        "key-auto": now - 600,
        "key-fresh": now - 20,
        "key-never": 0,
        "key-off": now - 40_000,
        "key-invited": now - 40_000,
    }

    report = tunnel_report(peers, handshakes, now)

    assert [(t.nats_username, t.mode, t.age) for t in report.stale] == [
        ("site-on", "on", 40_000),
        ("site-auto", "auto", 600),
    ]
    # "Never" is not "stale", but it is not "fine" either: the sync needs the
    # difference to keep an alert through a hub replacement.
    assert report.unknown == {"site-never"}


def test_the_handshake_table_is_read_line_by_line() -> None:
    from app.infrastructure.docker import parse_handshakes

    output = "keyA=\t1800000000\r\nkeyB=\t0\r\n\r\nnot a line\n"
    assert parse_handshakes(output) == {"keyA=": 1_800_000_000, "keyB=": 0}
