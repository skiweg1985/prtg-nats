"""Enrolling a new probe directly on prtgmpprobe 4.x.

4.x connects to the PRTG core's probe adapter and never to NATS. A new probe
therefore gets no NATS account and no config.yaml: the bootstrap registers
the Paessler repository only, and the enrolment job has the helper check a
4.x release against the core, install exactly that one and provision it - the
same steps the move from 3.x takes. What the operator gets back is the access
token for PRTG.

What these tests hold: 3.x stays the default and keeps working as before,
4.x is offered as the default only where the platform has seen the adapter
and the overlay carries the core, a host that already runs a 3.x probe is
never given a second identity, and nothing is left in the inventory when the
host cannot take 4.x.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.permissions import RoleName
from app.domain.enums import JobStatus
from app.infrastructure.nats import NatsMonitoringClient
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.overlay import OverlayRuntime, OverlaySettings
from app.infrastructure.probe_helper import CURRENT_HELPER_VERSION
from app.infrastructure.prtg_core import PrtgCoreStore
from app.infrastructure.runtime_files import RuntimeFileStore
from app.persistence.models.jobs import Job, JobEvent
from app.services import mpp4
from app.services.mpp4 import AdapterCheck, AdapterState, CoreTarget
from app.workers.handlers import probe_enrollment
from tests.api.test_enrollment import (
    _build_runner,
    _drain,
    _initialise,
    _invite,
    _sign_in,
)
from tests.api.test_prtg_name import self_signed_pem
from tests.conftest import ScriptedTransport, enable_test_overlay

PROBE_ID = "b33c1a0d-aed6-4e3b-b95b-17dbedbb1fab"
TOKEN = f"{PROBE_ID}:EXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMPLEPUBLIC~"
CA = self_signed_pem()

PROVISIONED = (
    "OK mpp-provisioned from=none to=4.3.0-1 state=provisioned protocol=quic "
    "via=direct service=active\n"
    f"access_token={TOKEN}\n"
)
HOST_KEYS = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"]


@pytest.fixture(autouse=True)
def _nats_accepts_the_probe(
    monkeypatch: pytest.MonkeyPatch, transport: ScriptedTransport
) -> None:
    # A 3.x enrolment waits for the session its staged configuration opens,
    # as in test_enrollment. A 4.x enrolment stages none, so NATS never shows
    # it - and the job must not wait for it.
    def connz(_client: object, path: str) -> dict[str, object]:
        if "write-config" not in transport.commands():
            return {"connections": []}
        return {"connections": [transport.nats_session()]}

    monkeypatch.setattr(NatsMonitoringClient, "_get", AsyncMock(side_effect=connz))


async def job_events(
    session_factory: async_sessionmaker[AsyncSession], job_id: str
) -> list[JobEvent]:
    async with session_factory() as db:
        rows = await db.scalars(
            select(JobEvent)
            .where(JobEvent.job_id == job_id)
            .order_by(JobEvent.sequence)
        )
        return list(rows)


def configure_core(settings: Settings, *, with_ca: bool = True) -> None:
    PrtgCoreStore(settings).write(
        core_url="https://prtg.example.test", ca_bundle=CA if with_ca else None
    )


def drop_core_address(project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = project_dir / ".env"
    env.write_text(
        env.read_text(encoding="utf-8").replace("PRTG_CORE_IP=192.0.2.20\n", ""),
        encoding="utf-8",
    )
    monkeypatch.delenv("PRTG_CORE_IP", raising=False)


async def report_in(client: AsyncClient, token: str, **reported: Any) -> str:
    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": HOST_KEYS,
            "access_installed": True,
            "package_installed": False,
        }
        | reported,
    )
    assert callback.status_code == 200, callback.text
    return str(callback.json()["job_id"])


def provision_request(transport: ScriptedTransport) -> Any:
    calls = [
        request
        for _, request in transport.calls
        if request.command.value == "mpp-provision"
    ]
    assert len(calls) == 1, transport.commands()
    return calls[0]


# --- The invitation ---------------------------------------------------------


async def test_an_invitation_stays_on_3x_unless_4x_is_asked_for(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)

    issued = await _invite(client)

    assert issued["mpp_major"] == 3
    script = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")
    assert script.status_code == 200, script.text
    assert 'MPP_MAJOR="3"' in script.text


async def test_a_4x_invitation_hands_the_bootstrap_the_repository_only(
    client: AsyncClient, settings: Settings, project_dir: Path
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)

    issued = await _invite(client, mpp_major=4)

    assert issued["mpp_major"] == 4
    listed = (await client.get("/api/v1/probes/enrollment/tokens")).json()
    assert [entry["mpp_major"] for entry in listed] == [4]
    script = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")
    assert 'MPP_MAJOR="4"' in script.text
    assert "@@" not in script.text


async def test_a_4x_invitation_without_a_core_is_refused(
    client: AsyncClient,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drop_core_address(project_dir, monkeypatch)
    await _sign_in(client)
    await _initialise(project_dir)

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-berlin", "mpp_major": 4},
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "probe.migration_core_missing"
    assert (await client.get("/api/v1/probes/enrollment/tokens")).json() == []


@pytest.mark.parametrize("bootstrap", [False, True])
async def test_tunnel_only_needs_core_ip_even_with_a_core_url(
    client: AsyncClient,
    app: Any,
    settings: Settings,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    bootstrap: bool,
) -> None:
    drop_core_address(project_dir, monkeypatch)
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    OverlayRuntime(settings).write_settings(
        OverlaySettings(
            enabled=True,
            endpoint_host="vpn.example.test",
            default_mode="auto" if bootstrap else "on",
        )
    )
    seen = stub_checker(app, AdapterState.READY)
    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()
    assert body["adapter"] == ("ready" if bootstrap else "tunnel_unconfigured")
    assert body["overlay_routes_core"] is False
    assert body["recommended_major"] == 3
    assert bool(seen) == bootstrap
    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={
            "nats_username": "mpp-berlin",
            "mpp_major": 4,
            "overlay_bootstrap": bootstrap,
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "probe.tunnel_core_missing"
    assert (await client.get("/api/v1/probes/enrollment/tokens")).json() == []


async def test_only_3_and_4_are_generations(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-berlin", "mpp_major": 5},
    )

    assert response.status_code == 422


# --- Whether 4.x is the default ---------------------------------------------


def stub_checker(app: Any, state: AdapterState) -> list[CoreTarget]:
    seen: list[CoreTarget] = []

    async def checker(target: CoreTarget) -> AdapterCheck:
        seen.append(target)
        return AdapterCheck(state, None if state is AdapterState.READY else "why")

    app.state.mpp4_adapter_checker = checker
    return seen


async def test_4x_is_recommended_where_the_adapter_answers_and_the_overlay_carries_it(
    client: AsyncClient, app: Any, settings: Settings
) -> None:
    await _sign_in(client)
    configure_core(settings)
    enable_test_overlay(settings)
    seen = stub_checker(app, AdapterState.READY)

    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()

    assert body["adapter"] == "ready"
    assert body["overlay_routes_core"] is True
    assert body["recommended_major"] == 4
    assert body["core_address"] == "192.0.2.20"
    assert body["server_name"] == "prtg.example.test"
    assert body["trust"] == "ca_bundle"
    # Checked with exactly what a probe would be given.
    assert seen == [
        CoreTarget(address="192.0.2.20", server_name="prtg.example.test", ca_pem=CA)
    ]


async def test_without_the_overlay_the_path_from_a_probe_is_not_confirmed(
    client: AsyncClient, app: Any, settings: Settings
) -> None:
    await _sign_in(client)
    configure_core(settings, with_ca=False)
    stub_checker(app, AdapterState.READY)

    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()

    assert body["adapter"] == "ready"
    assert body["overlay_routes_core"] is False
    assert body["recommended_major"] == 3
    assert body["trust"] == "system"


@pytest.mark.parametrize(
    "state",
    [AdapterState.UNREACHABLE, AdapterState.UNTRUSTED, AdapterState.UNCONFIRMED],
)
async def test_an_adapter_that_does_not_verify_keeps_3x_the_default(
    client: AsyncClient, app: Any, settings: Settings, state: AdapterState
) -> None:
    await _sign_in(client)
    configure_core(settings)
    enable_test_overlay(settings)
    stub_checker(app, state)

    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()

    assert body["adapter"] == state.value
    assert body["adapter_details"] == "why"
    assert body["recommended_major"] == 3


async def test_without_a_core_nothing_is_tried(
    client: AsyncClient,
    app: Any,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drop_core_address(project_dir, monkeypatch)
    await _sign_in(client)
    seen = stub_checker(app, AdapterState.READY)

    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()

    assert body["adapter"] == "not_configured"
    assert body["core_address"] is None
    assert body["recommended_major"] == 3
    assert seen == []


async def test_the_core_address_alone_decides_whether_4x_can_be_invited(
    client: AsyncClient,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The state the end-to-end test runs in: setup insists on PRTG_CORE_IP,
    so there is a core, and nothing answers on its adapter port. The address
    is enough to invite a 4.x probe, never enough to recommend 4.x - and with
    the address gone from .env both refusals hold at once, without a restart.
    """
    env = project_dir / ".env"
    env.write_text(
        env.read_text(encoding="utf-8").replace(
            "PRTG_CORE_IP=192.0.2.20\n", "PRTG_CORE_IP=127.0.0.1\n"
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("PRTG_CORE_IP", raising=False)
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    monkeypatch.setattr(mpp4, "CORE_ADAPTER_PORT", port)
    await _sign_in(client)
    await _initialise(project_dir)

    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()
    assert (body["adapter"], body["recommended_major"]) == ("unreachable", 3)
    invited = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-berlin", "mpp_major": 4},
    )
    assert invited.status_code == 201, invited.text

    env.write_text(
        env.read_text(encoding="utf-8").replace("PRTG_CORE_IP=127.0.0.1\n", ""),
        encoding="utf-8",
    )

    body = (await client.get("/api/v1/probes/enrollment/mpp4")).json()
    assert (body["adapter"], body["recommended_major"]) == ("not_configured", 3)
    refused = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-hamburg", "mpp_major": 4},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "probe.migration_core_missing"


async def test_only_who_may_invite_may_ask(
    client: AsyncClient, app: Any, settings: Settings
) -> None:
    await _sign_in(client, RoleName.VIEWER)
    seen = stub_checker(app, AdapterState.READY)

    response = await client.get("/api/v1/probes/enrollment/mpp4")

    assert response.status_code == 403
    assert seen == []


# --- The enrolment job ------------------------------------------------------


@pytest.mark.parametrize("retry_legacy_job", [False, True])
async def test_a_4x_probe_is_provisioned_and_hands_back_its_token(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    retry_legacy_job: bool,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    transport.responses["probe-info"] = [
        # Before: the repository only, no package.
        f"OK probe-info\npackage=none\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n",
        # After: 4.x, configured by probe-admin-tool, no config.yaml.
        f"OK probe-info\npackage=4.3.0-1\nservice=active\nhelper_version={CURRENT_HELPER_VERSION}\n"
        f"prtg_identity={TOKEN}\nconfig=none\n",
    ]
    transport.responses["mpp-provision"] = PROVISIONED

    if retry_legacy_job:
        # Older jobs persisted the 3.x order even for a 4.x invitation.
        with monkeypatch.context() as legacy:
            legacy.setattr(
                probe_enrollment, "MPP4_ENROLL_STEPS", probe_enrollment.ENROLL_STEPS
            )
            original_id = await report_in(client, token)
        async with session_factory() as db:
            original = await db.get(Job, original_id)
            assert original is not None
            original.status = JobStatus.FAILED
            original.current_step = "install_return_channel"
            await db.commit()
        retry = await client.post(f"/api/v1/jobs/{original_id}/retry")
        assert retry.status_code == 202, retry.text
        job_id = retry.json()["job_id"]
    else:
        job_id = await report_in(client, token)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    # The return channel needs the service user created by the 4.x package.
    commands = transport.commands()
    assert commands.index("mpp-provision") < commands.index("channel-csr")
    assert commands.index("channel-csr") < commands.index("channel-install")
    assert [step["name"] for step in job["steps"]] == [
        "pin_host_key",
        "ensure_account",
        "verify_access",
        "write_inventory",
        "install_ca",
        "configure",
        "install_return_channel",
    ]
    request = provision_request(transport)
    # The overlay's core address, the name in the core URL, the probe name.
    assert request.arguments == ("192.0.2.20", "prtg.example.test", "Berlin")
    assert request.payload == CA
    assert "write-config" not in commands
    assert "stage" not in commands
    assert job["result"]["mpp_major"] == 4
    assert job["result"]["identity"] == TOKEN
    # No NATS account for a probe that never connects to NATS.
    assert not NatsRuntime(settings).account_exists("mpp-berlin")
    # The id PRTG lists is the one probe-admin-tool chose. Written when the
    # probe is configured, as on 3.x, together with the name it was given.
    inventory = RuntimeFileStore(settings).read_probe("mpp-berlin")
    assert inventory.probe_id == PROBE_ID
    assert inventory.probe_name == "Berlin"
    # 4.x has an access token, not a key: none is made up for PRTG.
    assert RuntimeFileStore(settings).read_access_key("mpp-berlin") is None
    assert not inventory.pending_transaction
    assert job["result"]["probe_name"] == "Berlin"

    events = await job_events(session_factory, job_id)
    codes = [event.code for event in events]
    assert "jobs.probe.account_not_needed" in codes
    assert "jobs.probe.mpp_provisioned" in codes
    written = [e for e in events if e.code == "jobs.probe.inventory_written"]
    assert written[0].params["probe_name"] == "Berlin"
    shown = [e for e in events if e.code == "jobs.probe.mpp_identity"]
    # In the log as it is: the one thing to copy into PRTG.
    assert shown[0].params["identity"] == TOKEN

    row = (await client.get("/api/v1/probes")).json()[0]
    assert row["package_version"] == "4.3.0-1"
    detail = (await client.get(f"/api/v1/probes/{row['id']}")).json()
    assert detail["observed"]["prtg_identity"] == TOKEN
    # Read from the token, since a 4.x probe has no config.yaml to read it from.
    assert detail["observed"]["probe_id"] == PROBE_ID
    assert detail["summary"]["nats_connection"] == "not_used"


async def test_a_4x_probe_without_a_service_is_waiting_for_its_token(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    transport.responses["probe-info"] = [
        f"OK probe-info\npackage=none\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n",
        f"OK probe-info\npackage=4.3.0-1\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n"
        f"prtg_identity={TOKEN}\n",
    ]
    transport.responses["mpp-provision"] = PROVISIONED.replace(
        "service=active", "service=inactive"
    )

    job_id = await report_in(client, token)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    # Not a failure: the probe is refused until the token is in PRTG.
    assert job["status"] == "successful", job.get("error_details")
    codes = [e.code for e in await job_events(session_factory, job_id)]
    assert "jobs.probe.mpp_waiting_for_token" in codes


@pytest.mark.parametrize(
    "probe_id",
    ["id=11111111-2222-3333-4444-555555555555\n", "id=none\n"],
    ids=["with-id", "config-without-id"],
)
async def test_a_host_running_a_3x_probe_keeps_its_identity(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
    probe_id: str,
) -> None:
    """Provisioning it afresh would orphan the probe PRTG knows.

    A config.yaml alone is enough: the helper refuses on it, and refusing
    here first leaves no inventory behind.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=3.11.0-1\nservice=active\nhelper_version={CURRENT_HELPER_VERSION}\n"
        "config=/etc/paessler/mpprobe/config.yaml\n" + probe_id
    )

    job_id = await report_in(client, token, package_installed=True)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert job["error_code"] == "probe.runs_mpp3"
    assert "mpp-provision" not in transport.commands()
    assert (await client.get("/api/v1/probes")).json() == []
    assert not NatsRuntime(settings).account_exists("mpp-berlin")


@pytest.mark.parametrize(
    "package", ["4.3.0-1", "none"], ids=["unconfigured-4x", "no-package"]
)
async def test_a_3x_configuration_left_on_the_host_keeps_its_identity(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
    package: str,
) -> None:
    """4.x installed without its configuration, or no package at all, beside
    the config.yaml of a 3.x probe: the id in it may be one PRTG lists, and
    only the move takes it over."""
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage={package}\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n"
        "prtg_identity=none\nconfig=/etc/paessler/mpprobe/config.yaml\n"
        "id=11111111-2222-3333-4444-555555555555\n"
    )

    job_id = await report_in(client, token)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert job["error_code"] == "probe.mpp3_config_left"
    assert "mpp-provision" not in transport.commands()
    assert (await client.get("/api/v1/probes")).json() == []


async def test_a_reenrolled_4x_probe_gets_one_name_everywhere(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """Resolved the way the 3.x configuration step resolves it: the name the
    invitation asks for wins over the one in the inventory, and the same name
    goes to probe-admin-tool and into the inventory."""
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    RuntimeFileStore(settings).write_probe_inventory(
        nats_username="mpp-berlin",
        ssh_host="probe.example.test",
        probe_id="",
        access_key="",
        probe_name="Altname",
    )
    transport.responses["probe-info"] = [
        f"OK probe-info\npackage=none\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n",
        f"OK probe-info\npackage=4.3.0-1\nservice=active\nhelper_version={CURRENT_HELPER_VERSION}\n"
        f"prtg_identity={TOKEN}\nconfig=none\n",
    ]
    transport.responses["mpp-provision"] = PROVISIONED

    job_id = await report_in(client, token)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    assert provision_request(transport).arguments[2] == "Berlin"
    assert RuntimeFileStore(settings).read_probe("mpp-berlin").probe_name == "Berlin"
    assert job["result"]["probe_name"] == "Berlin"


async def test_a_probe_already_on_4x_keeps_the_name_it_has(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The helper leaves a configured 4.x probe as it is, name included, so
    the inventory takes the name the probe reports rather than the one the
    invitation asked for."""
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    moved = (
        f"OK probe-info\npackage=4.3.0-1\nservice=active\nhelper_version={CURRENT_HELPER_VERSION}\n"
        f"prtg_identity={TOKEN}\nconfig=/etc/paessler/mpprobe/config.yaml\n"
        f"id={PROBE_ID}\nname=Hamburg\n"
    )
    transport.responses["probe-info"] = [moved, moved]
    transport.responses["mpp-provision"] = (
        "OK mpp-provisioned from=4.3.0-1 to=4.3.0-1 state=current protocol=quic "
        f"via=none service=active\naccess_token={TOKEN}\n"
    )

    job_id = await report_in(client, token)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    inventory = RuntimeFileStore(settings).read_probe("mpp-berlin")
    assert inventory.probe_name == "Hamburg"
    assert inventory.probe_id == PROBE_ID
    assert job["result"]["probe_name"] == "Hamburg"


async def test_a_host_the_repository_could_not_reach_is_turned_away(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=none\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n"
    )

    job_id = await report_in(
        client,
        token,
        package_error="ERROR: prtgmpprobe 4.x is set up through apt only",
    )
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert job["error_code"] == "probe.package_missing"
    assert "apt only" in (job["error_details"] or "")
    assert "mpp-provision" not in transport.commands()
    assert (await client.get("/api/v1/probes")).json() == []


async def test_a_refused_provisioning_leaves_the_probe_to_retry(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """What the helper says about the core reaches the job as it is."""
    from app.core.errors import ProbeRejectedError

    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client, mpp_major=4))["token"]
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=none\nservice=inactive\nhelper_version={CURRENT_HELPER_VERSION}\n"
    )
    transport.responses["mpp-provision"] = ProbeRejectedError(
        params={"probe": "mpp-berlin", "command": "mpp-provision"},
        details=(
            "The check against the PRTG core at 192.0.2.20:23563 failed over "
            "QUIC and TCP: timed out"
        ),
    )

    job_id = await report_in(client, token)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert job["current_step"] == "configure"
    assert "23563" in (job["error_details"] or "")
    assert "channel-csr" not in transport.commands()


async def test_a_3x_invitation_still_enrols_over_nats(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The mixed fleet: 4.x beside 3.x, and 3.x exactly as before."""
    await _sign_in(client)
    await _initialise(project_dir)
    configure_core(settings)
    token = (await _invite(client))["token"]
    transport.responses["probe-info"] = (
        f"OK probe-info\npackage=3.11.0-1\nservice=active\nhelper_version={CURRENT_HELPER_VERSION}\n"
    )

    job_id = await report_in(client, token, package_installed=True)
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    assert job["result"]["mpp_major"] == 3
    assert "write-config" in transport.commands()
    assert "mpp-provision" not in transport.commands()
    assert NatsRuntime(settings).account_exists("mpp-berlin")
