"""One read covers the inventory, even before anyone has opened the list."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.infrastructure.runtime_files import RuntimeFileStore
from app.persistence.models.audit import AuditEvent
from app.persistence.models.inventory import ProbeObservedState, ProbeRecord
from app.workers.prtg_status_sync import PrtgStatusSync
from tests.api.test_probe_access_key import sign_in
from tests.api.test_prtg_name import FakePrtg, configure, prtg_item
from tests.conftest import write_probe_inventory


@pytest.fixture
def core() -> FakePrtg:
    return FakePrtg(
        [
            prtg_item("101", "Renamed"),
            prtg_item("102", "East", "PENDING_APPROVAL"),
            prtg_item("103", "South", "PROBE_DISCONNECTED"),
            prtg_item("104", "West"),
            prtg_item("105", "Central"),
            prtg_item("106", "Central"),
            prtg_item("107", "Old"),
            prtg_item("invalid", "Bad ID"),
        ]
    )


@pytest.fixture
def sync(app: Any, settings: Settings, core: FakePrtg) -> PrtgStatusSync:
    app.state.prtg_transport = httpx.MockTransport(core.handler)
    worker = PrtgStatusSync(
        settings=settings,
        runtime=RuntimeFileStore(settings),
        transport=app.state.prtg_transport,
    )
    app.state.prtg_status_sync = worker
    return worker


async def test_one_read_matches_ids_then_free_exact_names_and_audits_once(
    client: AsyncClient,
    settings: Settings,
    sync: PrtgStatusSync,
    core: FakePrtg,
    db: AsyncSession,
) -> None:
    runtime = RuntimeFileStore(settings)
    cases = [
        # username, enrolment name, stored object id, expected state
        ("north", "North", "101", "connected"),
        ("east", "East", "102", "pending_approval"),
        ("south", "South", "103", "disconnected"),
        ("west", "West", None, "connected"),
        ("centre", "Central", None, "ambiguous"),
        ("new", "New", None, "not_found"),
        ("deleted", "Old", "999", "not_found"),
        ("claimed", "Renamed", None, "not_found"),
        ("case", "old", None, "not_found"),
        ("invalid", "Bad ID", None, "not_found"),
    ]
    for username, name, stored, _ in cases:
        write_probe_inventory(settings.project_dir, username, probe_name=name)
        if stored:
            runtime.write_probe_prtg_object_id(username, stored)
    await sign_in(client)
    await configure(client)
    await sync.run_once()

    listing = (await client.get("/api/v1/probes")).json()
    rows = {row["nats_username"]: row for row in listing}
    assert len({row["prtg"]["checked_at"] for row in listing}) == 1
    for username, _, stored, expected in cases:
        status = rows[username]["prtg"]
        assert status["source"] == "api"
        assert status["state"] == expected
        assert status["last_attempt"] == "ok"
        assert status["last_attempt_at"] == status["checked_at"] is not None
        assert not status["stale"]
        object_id = "104" if username == "west" else stored
        assert (
            status["object_id"]
            == runtime.read_probe(username).prtg_object_id
            == object_id
        )
        assert status["object_url"] == (
            f"https://prtg.example.test/probe.htm?id={object_id}" if object_id else None
        )
    west = rows["west"]
    detail = (await client.get(f"/api/v1/probes/{west['id']}")).json()
    assert detail["prtg"] == detail["summary"]["prtg"] == west["prtg"]
    assert len(core.requests) == 1
    assert core.requests[0].url.path == "/api/v2/experimental/probes"

    await sync.run_once()
    assert len(core.requests) == 2
    events = await db.scalars(
        select(AuditEvent).where(AuditEvent.action == "probe.prtg_link")
    )
    event = events.one()
    assert event.actor_name == "system"
    assert event.object_id == west["id"]
    assert event.after_state == {"prtg_object_id": "104"}


async def test_an_outage_ages_the_cache_and_only_warns_on_transition(
    client: AsyncClient,
    settings: Settings,
    sync: PrtgStatusSync,
    core: FakePrtg,
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    write_probe_inventory(settings.project_dir, "west", probe_name="West")
    await sign_in(client)
    await sync.run_once()
    assert sync.last_attempt and sync.last_attempt.outcome == "not_configured"
    assert not core.requests
    await configure(client)

    async def read() -> dict[str, Any]:
        return (await client.get("/api/v1/probes")).json()[0]["prtg"]

    unknown = await read()
    assert unknown["state"] == "unknown"
    assert unknown["checked_at"] is unknown["last_attempt"] is None
    await sync.run_once()
    checked = datetime.now(UTC) - timedelta(
        seconds=3 * settings.prtg_status_interval_seconds + 1
    )
    async with session_factory.begin() as db:
        record = (await db.scalars(select(ProbeRecord))).one()
        record.prtg_status_checked_at = checked
    old = await read()
    assert old["stale"]

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with caplog.at_level(logging.WARNING):
        for failure, outcome in [
            (offline, "unreachable"),
            (lambda _: httpx.Response(403), "rejected"),
        ]:
            core.fail = failure
            for _ in range(2):
                await sync.run_once()
                status = await read()
                assert status["state"] == "connected"
                assert status["checked_at"] == old["checked_at"]
                assert status["stale"]
                assert status["last_attempt"] == outcome
                assert status["last_attempt_at"] != old["last_attempt_at"]
    assert [r.getMessage() for r in caplog.records if "prtg" in r.name] == [
        "PRTG status sync: unreachable",
        "PRTG status sync: rejected",
    ]
    core.fail = None
    await sync.run_once()
    recovered = await read()
    assert recovered["last_attempt"] == "ok"
    assert not recovered["stale"]


async def test_overview_uses_the_same_source_as_the_list(
    client: AsyncClient,
    settings: Settings,
    sync: PrtgStatusSync,
    core: FakePrtg,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    for name in ("West", "East", "South", "Central", "New", "Pending"):
        write_probe_inventory(settings.project_dir, name.lower(), probe_name=name)
    await sign_in(client)
    await configure(client)
    await sync.run_once()
    async with session_factory.begin() as db:
        for record in await db.scalars(select(ProbeRecord)):
            if record.nats_username != "pending":
                db.add(
                    ProbeObservedState(
                        probe_id=record.id,
                        observed_at=datetime.now(UTC),
                        reachable=False,
                    )
                )
            if record.nats_username != "west":
                record.prtg_registered_at = datetime.now(UTC)
                record.prtg_registered_by = "admin"

    async def count() -> int:
        return (await client.get("/api/v1/dashboard")).json()["probe_prtg_missing"]

    assert await count() == 4  # approval, disconnected, ambiguous and missing
    await client.put("/api/v1/prtg/settings", json={"clear_token": True})
    assert await count() == 1  # only West has no fallback tick
    listed = (await client.get("/api/v1/probes")).json()
    east = next(row for row in listed if row["nats_username"] == "east")
    assert east["prtg"]["source"] == "manual"
    assert east["prtg"]["state"] == "registered"
    assert east["prtg"]["registered_by"] == "admin"
    assert east["prtg"]["object_url"] is None
    await configure(client, core_url="https://other.example.test:1616")
    assert await count() == 5  # all unknown until the new core has answered
    assert len(core.requests) == 1
