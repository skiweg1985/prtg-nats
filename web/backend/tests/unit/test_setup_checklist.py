"""The first-setup checklist: when a probe counts as really in PRTG.

The rules are the ones the dashboard's checklist hides itself by, so each
edge the task named has a case here: the API and the manual way, 3.x and
4.x, a missing or old observation, and the milestone surviving an outage.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import CaState, NatsConnectionState, ProbeStatus, ServiceState
from app.domain.models import ProbeSummary
from app.domain.prtg_status import PrtgStatus
from app.domain.setup_checklist import (
    SetupChecklist,
    SetupInputs,
    SetupStep,
    evaluate_setup,
)
from app.persistence.models.inventory import Setting
from app.services.setup_checklist import SETTING_KEY, setup_checklist

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


def probe(
    probe_id: str = "p1",
    *,
    status: ProbeStatus = ProbeStatus.HEALTHY,
    nats: NatsConnectionState = NatsConnectionState.CONNECTED,
    package: str | None = "3.11.0-1",
    stale: bool = False,
    sensors: int = 0,
    **prtg: Any,
) -> ProbeSummary:
    prtg.setdefault("source", "api")
    prtg.setdefault("state", "connected")
    prtg.setdefault("object_id", "101")
    return ProbeSummary(
        id=probe_id,
        nats_username=f"mpp-{probe_id}",
        display_name=None,
        host=f"{probe_id}.example.test",
        probe_name=None,
        status=status,
        service=ServiceState.ACTIVE,
        package_version=package,
        ca_state=CaState.OK,
        nats_connection=nats,
        sensor_count=sensors,
        deviation_count=0,
        observed_at=None if status is ProbeStatus.PENDING else NOW,
        stale=stale,
        prtg=PrtgStatus(**prtg),
    )


def inputs(*probes: ProbeSummary, api: bool = True, **overrides: Any) -> SetupInputs:
    base = SetupInputs(
        site_configured=True,
        runtime_state="complete",
        nats_available=True,
        prtg_core_url="https://prtg.example.test:1616",
        prtg_api=api,
        probes=probes,
    )
    return replace(base, **overrides)


def step(checklist: SetupChecklist, key: str) -> SetupStep:
    return next(s for s in checklist.steps if s.key == key)


def test_a_fresh_installation_starts_after_the_sign_in() -> None:
    checklist = evaluate_setup(inputs(prtg_core_url=None, api=False), None)

    assert [(s.key, s.state) for s in checklist.steps] == [
        ("sign_in", "done"),
        ("stack", "done"),
        ("prtg_core", "open"),
        ("probe_enrolled", "open"),
        ("probe_connected", "open"),
        ("first_sensor", "open"),
    ]
    assert step(checklist, "first_sensor").optional
    assert not checklist.milestone_reached


def test_the_stack_step_names_what_is_missing() -> None:
    assert (
        step(evaluate_setup(inputs(site_configured=False), None), "stack").detail
        == "not_configured"
    )
    assert (
        step(evaluate_setup(inputs(runtime_state="partial"), None), "stack").detail
        == "runtime_incomplete"
    )
    assert (
        step(evaluate_setup(inputs(nats_available=False), None), "stack").detail
        == "nats_unavailable"
    )


def test_a_core_without_token_is_the_manual_way_not_an_open_step() -> None:
    checklist = evaluate_setup(inputs(api=False), None)

    assert step(checklist, "prtg_core").state == "done"
    assert step(checklist, "prtg_core").detail == "manual"


def test_prtg_connected_through_the_api_is_the_milestone() -> None:
    checklist = evaluate_setup(
        inputs(probe(object_url="https://prtg.example.test/probe.htm?id=101")), None
    )

    connected = step(checklist, "probe_connected")
    assert connected.state == "done"
    assert connected.probe_id == "p1"
    assert connected.object_url == "https://prtg.example.test/probe.htm?id=101"
    assert checklist.milestone_reached


def test_an_old_connected_answer_still_proves_the_connection_existed() -> None:
    # Old on either side: the probe's own report, or PRTG's last answer.
    assert evaluate_setup(inputs(probe(stale=True)), None).milestone_reached
    old_answer = probe()
    old_answer = replace(old_answer, prtg=replace(old_answer.prtg, stale=True))
    assert evaluate_setup(inputs(old_answer), None).milestone_reached


def test_a_4x_probe_counts_by_prtg_not_by_nats() -> None:
    mpp4 = probe(package="4.0.2-1", nats=NatsConnectionState.NOT_USED)

    assert evaluate_setup(inputs(mpp4), None).milestone_reached


def test_a_probe_awaiting_approval_points_at_its_page_in_prtg() -> None:
    waiting = probe(
        state="pending_approval",
        status=ProbeStatus.DEGRADED,
        object_url="https://prtg.example.test/probe.htm?id=101",
    )

    connected = step(evaluate_setup(inputs(waiting), None), "probe_connected")
    assert (connected.state, connected.detail) == ("open", "pending_approval")
    assert connected.object_url is not None


def test_the_closest_probe_is_the_one_pointed_at() -> None:
    far = probe("far", object_id=None, state="unknown")
    near = probe("near", state="pending_approval")

    connected = step(evaluate_setup(inputs(far, near), None), "probe_connected")
    assert connected.probe_id == "near"


def test_a_core_that_never_answered_is_unknown_not_open() -> None:
    unchecked = probe(state="unknown", status=ProbeStatus.HEALTHY)
    refused = probe(state="unknown", last_attempt="unreachable")

    assert step(evaluate_setup(inputs(unchecked), None), "probe_connected").state == (
        "unknown"
    )
    blocked = step(evaluate_setup(inputs(refused), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("unknown", "prtg_unreachable")


def test_an_old_disconnected_answer_is_unknown() -> None:
    old = probe(state="disconnected", stale=False, status=ProbeStatus.DEGRADED)
    old = replace(old, prtg=replace(old.prtg, stale=True))

    blocked = step(evaluate_setup(inputs(old), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("unknown", "prtg_stale")


def test_an_unlinked_probe_asks_for_the_link_only_once_prtg_answered() -> None:
    def unlinked(**kwargs: Any) -> ProbeSummary:
        return probe(object_id=None, status=ProbeStatus.HEALTHY, **kwargs)

    def detail(summary: ProbeSummary) -> tuple[str, str | None]:
        found = step(evaluate_setup(inputs(summary), None), "probe_connected")
        return found.state, found.detail

    assert detail(unlinked(state="not_found")) == ("open", "not_linked")
    assert detail(unlinked(state="ambiguous")) == ("open", "ambiguous")
    # Before the first answer, or without one, there is nothing to link yet.
    assert detail(unlinked(state="unknown")) == ("unknown", "not_checked")
    assert detail(unlinked(state="unknown", last_attempt="rejected")) == (
        "unknown",
        "prtg_unreachable",
    )
    # Not found by name long ago: PRTG may know the probe by now.
    lost = unlinked(state="not_found")
    lost = replace(lost, prtg=replace(lost.prtg, stale=True))
    assert detail(lost) == ("unknown", "prtg_stale")


def test_a_linked_object_prtg_lost_is_not_found() -> None:
    gone = probe(state="not_found", status=ProbeStatus.DEGRADED)

    blocked = step(evaluate_setup(inputs(gone), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("open", "not_found")


def test_without_the_api_a_confirmation_needs_a_working_probe() -> None:
    def manual(**kwargs: Any) -> ProbeSummary:
        return probe(source="manual", object_id=None, **kwargs)

    confirmed = manual(state="registered", registered_at=NOW)
    assert evaluate_setup(inputs(confirmed, api=False), None).milestone_reached

    unconfirmed = manual(state="not_registered")
    blocked = step(
        evaluate_setup(inputs(unconfirmed, api=False), None), "probe_connected"
    )
    assert (blocked.state, blocked.detail) == ("open", "not_registered")

    broken = manual(
        state="registered",
        status=ProbeStatus.DEGRADED,
        nats=NatsConnectionState.DISCONNECTED,
    )
    blocked = step(evaluate_setup(inputs(broken, api=False), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("open", "not_working")

    old = manual(state="registered", stale=True)
    blocked = step(evaluate_setup(inputs(old, api=False), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("unknown", "connection_unknown")

    # NATS monitoring did not answer: the badge stays healthy, but nothing
    # shows the probe got through.
    unseen = manual(state="registered", nats=NatsConnectionState.UNKNOWN)
    assert not evaluate_setup(inputs(unseen, api=False), None).milestone_reached
    blocked = step(evaluate_setup(inputs(unseen, api=False), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("unknown", "connection_unknown")


def test_without_the_api_the_closest_probe_is_pointed_at() -> None:
    def manual(probe_id: str, **kwargs: Any) -> ProbeSummary:
        return probe(probe_id, source="manual", object_id=None, **kwargs)

    old = manual("old", state="registered", stale=True)
    broken = manual("broken", state="registered", nats=NatsConnectionState.DISCONNECTED)
    unconfirmed = manual("unconfirmed", state="not_registered")

    blocked = step(
        evaluate_setup(inputs(unconfirmed, old, broken, api=False), None),
        "probe_connected",
    )
    assert (blocked.probe_id, blocked.detail) == ("broken", "not_working")


def test_a_manual_4x_probe_counts_by_its_session_with_the_core() -> None:
    mpp4 = replace(
        probe(
            source="manual",
            state="registered",
            object_id=None,
            package="4.0.2-1",
            nats=NatsConnectionState.NOT_USED,
        ),
        core_session="up",
    )
    assert evaluate_setup(inputs(mpp4, api=False), None).milestone_reached

    refused = replace(mpp4, core_session="refused", status=ProbeStatus.DEGRADED)
    blocked = step(evaluate_setup(inputs(refused, api=False), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("open", "not_working")

    # A helper too old to report the session keeps the badge healthy, but
    # proves nothing.
    silent = replace(mpp4, core_session=None)
    blocked = step(evaluate_setup(inputs(silent, api=False), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("unknown", "connection_unknown")

    # "none" is the helper saying it has no session to report on.
    idle = replace(mpp4, core_session="none")
    found = step(evaluate_setup(inputs(idle, api=False), None), "probe_connected")
    assert (found.state, found.detail) == ("unknown", "connection_unknown")

    down = replace(mpp4, core_session="down", status=ProbeStatus.DEGRADED)
    blocked = step(evaluate_setup(inputs(down, api=False), None), "probe_connected")
    assert (blocked.state, blocked.detail) == ("open", "not_working")


def test_a_probe_without_its_prtg_identity_is_not_enrolled_yet() -> None:
    half = probe(status=ProbeStatus.ENROLLED, state="unknown")

    enrolled = step(evaluate_setup(inputs(half), None), "probe_enrolled")
    assert (enrolled.state, enrolled.detail) == ("open", "pending")


def test_prtg_having_the_probe_settles_its_enrollment() -> None:
    half = probe(status=ProbeStatus.ENROLLED)

    checklist = evaluate_setup(inputs(half), None)
    assert step(checklist, "probe_connected").state == "done"
    assert step(checklist, "probe_enrolled").state == "done"


def test_a_token_removed_later_changes_the_mode_not_the_milestone() -> None:
    linked = probe(state="connected")
    manual_now = probe(source="manual", state="not_registered", object_id=None)

    assert evaluate_setup(inputs(linked), None).milestone_reached
    before = evaluate_setup(inputs(manual_now, api=False), None)
    assert not before.milestone_reached
    after = evaluate_setup(inputs(manual_now, api=False), NOW)
    assert after.milestone_reached
    assert step(after, "prtg_core").detail == "manual"


def test_an_enrollment_that_never_reached_the_host_is_still_open() -> None:
    pending = probe(status=ProbeStatus.PENDING, state="unknown")

    checklist = evaluate_setup(inputs(pending), None)
    enrolled = step(checklist, "probe_enrolled")
    assert (enrolled.state, enrolled.detail, enrolled.probe_id) == (
        "open",
        "pending",
        "p1",
    )
    assert step(checklist, "probe_connected").state == "open"


def test_the_milestone_survives_a_later_outage() -> None:
    down = probe(state="disconnected", status=ProbeStatus.UNREACHABLE)

    checklist = evaluate_setup(inputs(down), NOW)
    assert step(checklist, "probe_connected").state == "done"
    assert step(checklist, "probe_enrolled").state == "done"
    # Without a single probe left, the milestone still stands.
    assert evaluate_setup(inputs(), NOW).milestone_reached


def test_the_first_sensor_is_optional_and_follows_the_count() -> None:
    checklist = evaluate_setup(inputs(probe(sensors=2)), None)
    assert step(checklist, "first_sensor").state == "done"


async def test_the_milestone_is_recorded_once(db: AsyncSession) -> None:
    first = await setup_checklist(db, inputs(probe()))
    assert first.completed_at is not None
    await db.commit()

    # The probe is gone; the record is not, and keeps its first time.
    later = await setup_checklist(db, inputs())
    assert later.completed_at == first.completed_at
    assert step(later, "probe_connected").state == "done"


async def test_nothing_is_recorded_before_the_milestone(db: AsyncSession) -> None:
    checklist = await setup_checklist(db, inputs(probe(state="pending_approval")))

    assert checklist.completed_at is None
    assert await db.get(Setting, SETTING_KEY) is None


@pytest.mark.parametrize(
    "value",
    [{"completed_at": "not a date"}, {"completed_at": 17}, {"other": "x"}],
)
async def test_an_unreadable_record_is_replaced(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    value: dict[str, Any],
) -> None:
    db.add(Setting(key=SETTING_KEY, value=value))
    await db.commit()

    assert (await setup_checklist(db, inputs())).completed_at is None
    await db.commit()
    recorded = await setup_checklist(db, inputs(probe()))
    assert recorded.completed_at is not None
    async with session_factory() as fresh:
        row = await fresh.get(Setting, SETTING_KEY)
        assert row is not None
        assert row.value["completed_at"] == recorded.completed_at.isoformat()


async def test_a_naive_time_is_read_as_utc(db: AsyncSession) -> None:
    db.add(Setting(key=SETTING_KEY, value={"completed_at": "2026-12-01T08:00:00"}))
    await db.commit()

    checklist = await setup_checklist(db, inputs())
    assert checklist.completed_at == datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


async def test_concurrent_loads_agree_on_one_time(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def load() -> datetime | None:
        async with session_factory() as db:
            # Each request has read before it writes, as the dashboard has.
            await db.get(Setting, SETTING_KEY)
            return (await setup_checklist(db, inputs(probe()))).completed_at

    times = await asyncio.gather(*(load() for _ in range(5)))
    assert len(set(times)) == 1
    assert times[0] is not None
