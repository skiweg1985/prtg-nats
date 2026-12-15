"""Moving a probe from prtgmpprobe 3.x to 4.x.

4.x no longer speaks NATS and needs a configuration of its own. The platform
tells the probe where the PRTG core is and which CA to trust; the probe checks
the connection before it touches the package, keeps its probe id, and hands
back the access token that has to go into PRTG.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.domain.enums import JobStatus
from app.infrastructure.prtg_core import PrtgCoreStore
from app.infrastructure.runtime_files import RuntimeFileStore
from app.persistence.models.jobs import Job, JobEvent
from tests.api.test_probe_mpp_upgrade import build_runner, drain, probe_info, sign_in
from tests.api.test_prtg_name import self_signed_pem
from tests.conftest import ScriptedTransport, enable_test_overlay, write_probe_inventory

PROBE = "mpp-berlin-01"
TOKEN = "b33c1a0d-aed6-4e3b-b95b-17dbedbb1fab:EXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMPLEPUBLIC~"
CA = self_signed_pem()

MIGRATED = (
    "OK mpp-migrated from=3.11.0-1 to=4.3.0-1 state=migrated protocol=quic "
    "via=direct service=active\n"
    f"access_token={TOKEN}\n"
)


async def migrate(
    client: AsyncClient,
    settings: Settings,
    transport: ScriptedTransport,
    **options: bool,
) -> str:
    listing = await client.get("/api/v1/probes")
    probe_id = listing.json()[0]["id"]
    accepted = await client.post(
        "/api/v1/probes/actions/mpp-migrate",
        json={"probe_ids": [probe_id], **options},
    )
    assert accepted.status_code == 202, accepted.text
    await drain(build_runner(settings, transport))
    return str(accepted.json()["job_id"])


def configure_core(settings: Settings, *, with_ca: bool = True) -> None:
    PrtgCoreStore(settings).write(
        core_url="https://prtg.example.test", ca_bundle=CA if with_ca else None
    )


async def events(
    session_factory: async_sessionmaker[AsyncSession], job_id: str
) -> list[JobEvent]:
    async with session_factory() as db:
        rows = await db.scalars(
            select(JobEvent)
            .where(JobEvent.job_id == job_id)
            .order_by(JobEvent.sequence)
        )
        return list(rows)


async def test_the_probe_is_moved_and_the_token_is_shown(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    configure_core(settings)
    await sign_in(client)
    transport.responses["probe-info"] = [
        probe_info("3.11.0-1"),
        *[probe_info("4.3.0-1")] * 4,
    ]
    transport.responses["mpp-migrate"] = MIGRATED

    job_id = await migrate(client, settings, transport)

    _, request = next(
        call for call in transport.calls if call[1].command.value == "mpp-migrate"
    )
    # The overlay's core address, verified against the name in the core URL:
    # the adapter certificate names hosts, not addresses.
    assert request.arguments == ("192.0.2.20", "prtg.example.test")
    assert request.payload == CA
    async with session_factory() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        assert job.status is JobStatus.SUCCESSFUL, job.error_code
        assert [step.name for step in job.steps] == [
            "check_reachable",
            "ensure_helper",
            "migrate",
            "verify",
        ]
        assert job.result is not None
        assert job.result["identity"] == TOKEN
    # In the log as it is, not masked: it is the one thing to copy into PRTG.
    shown = [
        e
        for e in await events(session_factory, job_id)
        if e.code.endswith("mpp_identity")
    ]
    assert shown[0].params["identity"] == TOKEN
    row = (await client.get("/api/v1/probes")).json()[0]
    assert row["package_version"] == "4.3.0-1"


async def test_the_check_changes_nothing_and_says_so(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    configure_core(settings)
    await sign_in(client)
    transport.responses["probe-info"] = probe_info("3.11.0-1")
    transport.responses["mpp-migrate"] = (
        "OK mpp-migrate-checked from=3.11.0-1 to=4.3.0-1 state=checked "
        "protocol=tcp via=tunnel\n"
    )

    job_id = await migrate(client, settings, transport, check_only=True)

    _, request = next(
        call for call in transport.calls if call[1].command.value == "mpp-migrate"
    )
    assert request.arguments == ("192.0.2.20", "prtg.example.test", "check")
    async with session_factory() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        assert job.status is JobStatus.SUCCESSFUL, job.error_code
        assert job.result is not None
        assert job.result["state"] == "checked"
        assert job.result["via"] == "tunnel"
    codes = [e.code for e in await events(session_factory, job_id)]
    assert "jobs.probe.mpp_migrate_checked" in codes
    assert "jobs.probe.mpp_identity" not in codes


@pytest.mark.parametrize("mode", ["on", "auto", "off"])
@pytest.mark.parametrize("check_only", [True, False])
async def test_migration_of_an_old_overlay_uses_the_hub_core_only_for_active_peers(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
    mode: str,
    check_only: bool,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    configure_core(settings)
    enable_test_overlay(settings)
    RuntimeFileStore(settings).write_probe_overlay(
        PROBE, address="10.83.1.1", public_key="example", mode=mode
    )
    await sign_in(client)
    transport.responses["probe-info"] = [
        probe_info("3.11.0-1", helper=28),
        probe_info("3.11.0-1"),
        *[probe_info("4.3.0-1")] * 4,
    ]
    transport.responses["mpp-migrate"] = (
        "OK mpp-migrate-checked from=3.11.0-1 to=4.3.0-1 state=checked "
        "protocol=quic via=tunnel\n"
        if check_only
        else MIGRATED
    )
    await migrate(client, settings, transport, check_only=check_only)
    request = next(r for _, r in transport.calls if r.command.value == "mpp-migrate")
    assert "helper-update" in transport.commands()
    assert "overlay-configure" not in transport.commands()
    if mode == "off":
        assert "overlay" not in request.arguments
    else:
        assert request.arguments[2:] == ("check" if check_only else "apply", "overlay")


async def test_without_a_stored_ca_the_probe_trusts_its_system_store(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    configure_core(settings, with_ca=False)
    await sign_in(client)
    transport.responses["probe-info"] = probe_info("3.11.0-1")
    transport.responses["mpp-migrate"] = MIGRATED

    await migrate(client, settings, transport)

    _, request = next(
        call for call in transport.calls if call[1].command.value == "mpp-migrate"
    )
    assert request.payload == "system\n"


async def test_a_site_without_a_core_is_refused_before_the_probe_is_asked(
    client: AsyncClient,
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
    await sign_in(client)
    transport.responses["probe-info"] = probe_info("3.11.0-1")

    job_id = await migrate(client, settings, transport)

    assert "mpp-migrate" not in transport.commands()
    async with session_factory() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        assert job.status is JobStatus.FAILED
        assert job.error_code == "probe.migration_core_missing"


async def test_tunnel_only_with_url_but_no_core_ip_stops_before_touching_probe(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    configure_core(settings)
    enable_test_overlay(settings)
    RuntimeFileStore(settings).write_probe_overlay(
        PROBE, address="10.83.1.1", public_key="example", mode="on"
    )
    env = project_dir / ".env"
    env.write_text(env.read_text().replace("PRTG_CORE_IP=192.0.2.20\n", ""))
    monkeypatch.delenv("PRTG_CORE_IP", raising=False)
    await sign_in(client)
    job_id = await migrate(client, settings, transport, check_only=True)
    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["error_code"] == "probe.tunnel_core_missing"
    assert "mpp-migrate" not in transport.commands()
    assert "helper-update" not in transport.commands()


async def test_a_probe_waiting_for_its_token_is_not_a_failure(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    write_probe_inventory(project_dir, PROBE)
    configure_core(settings)
    await sign_in(client)
    transport.responses["probe-info"] = [
        probe_info("3.11.0-1"),
        *[probe_info("4.3.0-1", service="inactive")] * 4,
    ]
    transport.responses["mpp-migrate"] = MIGRATED.replace(
        "service=active", "service=inactive"
    )

    job_id = await migrate(client, settings, transport)

    async with session_factory() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        assert job.status is JobStatus.SUCCESSFUL, job.error_code
    codes = [e.code for e in await events(session_factory, job_id)]
    assert "jobs.probe.mpp_waiting_for_token" in codes
