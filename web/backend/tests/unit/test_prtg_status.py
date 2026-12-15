"""The last observation and the last attempt answer different questions."""

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.prtg_status import (
    PrtgAttempt,
    derive_prtg_status,
    normalise_prtg_status,
)

NOW = datetime(2026, 12, 15, tzinfo=UTC)


@pytest.mark.parametrize("age, stale", [(30, False), (60, False), (61, True)])
def test_a_failed_read_does_not_replace_the_observation_with_a_tick(
    age: int, stale: bool
) -> None:
    checked = NOW - timedelta(seconds=age)
    status = derive_prtg_status(
        api_configured=True,
        web_url="https://prtg.example.test",
        object_id="42",
        observation="disconnected",
        checked_at=checked,
        attempt=PrtgAttempt("rejected", NOW, "https://prtg.example.test:1616"),
        registered_at=NOW,
        registered_by="admin",
        now=NOW,
        interval_seconds=20,
    )
    assert status.source == "api"
    assert status.state == "disconnected"
    assert status.needs_attention
    assert status.checked_at == checked
    assert status.stale is stale
    assert status.last_attempt == "rejected"
    assert status.last_attempt_at == NOW
    assert status.object_url == "https://prtg.example.test/probe.htm?id=42"


@pytest.mark.parametrize("registered", [True, False])
def test_manual_registration_ignores_the_cache_and_has_no_web_link(
    registered: bool,
) -> None:
    status = derive_prtg_status(
        api_configured=False,
        web_url="https://prtg.example.test",
        object_id="42",
        observation="connected",
        checked_at=NOW - timedelta(days=1),
        attempt=PrtgAttempt("not_configured", NOW, None),
        registered_at=NOW if registered else None,
        registered_by="admin" if registered else None,
        now=NOW,
        interval_seconds=60,
    )
    assert status.source == "manual"
    assert status.state == ("registered" if registered else "not_registered")
    assert status.needs_attention is not registered
    assert status.object_url is status.checked_at is status.last_attempt is None
    assert not status.stale


@pytest.mark.parametrize("raw", [None, "PROBE_DISCONNECTED", "NOT_CONNECTED", "up"])
def test_unknown_states_are_not_confirmation(raw: str | None) -> None:
    assert normalise_prtg_status(raw) == "disconnected"
