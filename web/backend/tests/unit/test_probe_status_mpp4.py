"""The status badge of a probe that no longer speaks NATS.

prtgmpprobe 4.x dials the PRTG core directly. Its account on the NATS server
stays unused for good, so "not connected to NATS" was a permanent warning on
every migrated probe, even one PRTG shows as connected. Its session with the
core is what says whether it works.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.core_session import CoreSession
from app.domain.enums import (
    CaState,
    NatsConnectionState,
    ProbeStatus,
    ServiceState,
)
from app.domain.models import ObservedProbeState
from app.domain.probe_config import dials_core
from app.persistence.models.inventory import ProbeRecord
from app.services.probes import _derive_status, _nats_state

PROBE = "pi-amsti-nats"
OTHERS = frozenset({"mpp-berlin-01"})


def observed(
    package: str, core_session: CoreSession | None = None
) -> ObservedProbeState:
    return ObservedProbeState(
        nats_username=PROBE,
        observed_at=datetime.now(UTC),
        reachable=True,
        service=ServiceState.ACTIVE,
        package_version=package,
        probe_id="b33c1a0d-aed6-4e3b-b95b-17dbedbb1fab",
        core_session=core_session,
    )


def status(
    state: ObservedProbeState, connected: frozenset[str] = OTHERS
) -> ProbeStatus:
    nats = _nats_state(state, PROBE, connected)
    return _derive_status(ProbeRecord(nats_username=PROBE), state, CaState.OK, nats, 0)


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("4.3.0-1", True),
        ("1:4.3.0-1", True),
        ("10.0.0", True),
        ("3.11.0-1", False),
        (None, False),
        ("", False),
    ],
)
def test_which_versions_dial_the_core(version: str | None, expected: bool) -> None:
    assert dials_core(version) is expected


def test_a_4x_probe_is_not_held_to_nats() -> None:
    state = observed("4.3.0-1", "up")
    assert _nats_state(state, PROBE, OTHERS) is NatsConnectionState.NOT_USED
    assert status(state) is ProbeStatus.HEALTHY


@pytest.mark.parametrize("session", ["refused", "down"])
def test_a_4x_probe_without_a_core_session_is_degraded(session: CoreSession) -> None:
    assert status(observed("4.3.0-1", session)) is ProbeStatus.DEGRADED


def test_a_4x_probe_on_an_older_helper_is_not_guessed_at() -> None:
    # Helpers before 25 say nothing about the session: no news is not a fault.
    assert status(observed("4.3.0-1")) is ProbeStatus.HEALTHY


def test_a_3x_probe_still_needs_its_nats_connection() -> None:
    state = observed("3.11.0-1")
    assert _nats_state(state, PROBE, OTHERS) is NatsConnectionState.DISCONNECTED
    assert status(state) is ProbeStatus.DEGRADED
    assert status(state, OTHERS | {PROBE}) is ProbeStatus.HEALTHY
    assert _nats_state(state, PROBE, frozenset()) is NatsConnectionState.UNKNOWN
