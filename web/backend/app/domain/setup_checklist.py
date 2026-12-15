"""How far the first setup of this installation has come.

The dashboard shows a short checklist from the first sign-in to the first
probe that PRTG really sees, and hides it once that milestone is reached.
Everything here is derived from state the platform already holds - the site
settings, the PRTG settings, the probe summaries - so the checklist cannot
disagree with the pages its steps link to.

The milestone is remembered, not recomputed: an installation that once had a
connected probe is set up, and a probe that drops out later is a problem for
the attention list, not a reason to show the beginner's checklist again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.domain.enums import NatsConnectionState, ProbeStatus
from app.domain.models import ProbeSummary

StepKey = Literal[
    "sign_in",
    "stack",
    "prtg_core",
    "probe_enrolled",
    "probe_connected",
    "first_sensor",
]
# "unknown" is its own answer: a step whose evidence is missing or too old is
# neither done nor something the reader has left undone.
StepState = Literal["done", "open", "unknown"]


@dataclass(frozen=True, slots=True)
class SetupStep:
    key: StepKey
    state: StepState
    optional: bool = False
    # Why the step stands where it does, as a code the interface words.
    detail: str | None = None
    # The probe the step is about, when it is about one: its page is where
    # the reader carries on.
    probe_id: str | None = None
    # PRTG's own page for that probe, when the API knows it.
    object_url: str | None = None


@dataclass(frozen=True, slots=True)
class SetupChecklist:
    steps: tuple[SetupStep, ...]
    completed_at: datetime | None

    @property
    def milestone_reached(self) -> bool:
        return any(
            step.key == "probe_connected" and step.state == "done"
            for step in self.steps
        )


@dataclass(frozen=True, slots=True)
class SetupInputs:
    site_configured: bool
    runtime_state: str
    nats_available: bool
    prtg_core_url: str | None
    prtg_api: bool
    probes: Sequence[ProbeSummary]


def evaluate_setup(
    inputs: SetupInputs, completed_at: datetime | None
) -> SetupChecklist:
    """The checklist as it stands, given when it was completed, if ever."""
    probes = list(inputs.probes)
    enrolled = [p for p in probes if p.status is not ProbeStatus.PENDING]

    connected = _connected_step(probes, enrolled, inputs.prtg_api)
    enrolled_step = _enrolled_step(probes, enrolled)
    if completed_at is not None:
        # A milestone, once reached, stays reached: the probes that got there
        # may have been replaced or may be down right now.
        if connected.state != "done":
            connected = SetupStep(key="probe_connected", state="done")
        if enrolled_step.state != "done":
            enrolled_step = SetupStep(key="probe_enrolled", state="done")

    return SetupChecklist(
        steps=(
            # Whoever reads this has signed in; the step is there so the list
            # starts where the reader stands, not with a gap.
            SetupStep(key="sign_in", state="done"),
            _stack_step(inputs),
            _prtg_core_step(inputs),
            enrolled_step,
            connected,
            SetupStep(
                key="first_sensor",
                state="done" if any(p.sensor_count for p in probes) else "open",
                optional=True,
            ),
        ),
        completed_at=completed_at,
    )


def _stack_step(inputs: SetupInputs) -> SetupStep:
    if not inputs.site_configured:
        return SetupStep(key="stack", state="open", detail="not_configured")
    if inputs.runtime_state != "complete":
        return SetupStep(key="stack", state="open", detail="runtime_incomplete")
    if not inputs.nats_available:
        return SetupStep(key="stack", state="open", detail="nats_unavailable")
    return SetupStep(key="stack", state="done")


def _prtg_core_step(inputs: SetupInputs) -> SetupStep:
    if inputs.prtg_api:
        return SetupStep(key="prtg_core", state="done", detail="api")
    if inputs.prtg_core_url:
        # Without a token the platform cannot ask PRTG. That is a supported
        # way to run it: the probe's page then asks for a confirmation by hand.
        return SetupStep(key="prtg_core", state="done", detail="manual")
    return SetupStep(key="prtg_core", state="open")


def _enrolled_step(
    probes: list[ProbeSummary], enrolled: list[ProbeSummary]
) -> SetupStep:
    if enrolled:
        return SetupStep(key="probe_enrolled", state="done", probe_id=enrolled[0].id)
    if probes:
        # Enrolled on paper, never reached: the job or the host still owes it.
        return SetupStep(
            key="probe_enrolled", state="open", detail="pending", probe_id=probes[0].id
        )
    return SetupStep(key="probe_enrolled", state="open")


def is_really_connected(probe: ProbeSummary, prtg_api: bool) -> bool:
    """Whether this probe counts as the first one PRTG really has.

    With the API, PRTG's own CONNECTED is the evidence - also when it is a
    little old, because it records that the connection existed, which is all
    a milestone needs. Without the API, the operator's confirmation that the
    probe is in PRTG stands in for it, but only together with a current
    observation of a working probe: a confirmation alone says nothing about
    whether the probe ever got through.
    """
    if prtg_api:
        return probe.prtg.source == "api" and probe.prtg.state == "connected"
    if probe.prtg.state != "registered" or probe.stale:
        return False
    return (
        probe.status is ProbeStatus.HEALTHY
        or probe.nats_connection is NatsConnectionState.CONNECTED
    )


# The order in which a probe that is not there yet is the more useful one to
# point at: the closer it is to connected, the shorter the reader's way.
_API_PROGRESS: dict[str, tuple[int, StepState, str]] = {
    "pending_approval": (0, "open", "pending_approval"),
    "disconnected": (1, "open", "disconnected"),
    "unknown": (2, "unknown", "not_checked"),
    "not_found": (3, "open", "not_found"),
    "ambiguous": (3, "open", "not_found"),
}


def _connected_step(
    probes: list[ProbeSummary], enrolled: list[ProbeSummary], prtg_api: bool
) -> SetupStep:
    for probe in probes:
        if is_really_connected(probe, prtg_api):
            return SetupStep(
                key="probe_connected",
                state="done",
                detail="api" if prtg_api else "manual",
                probe_id=probe.id,
                object_url=probe.prtg.object_url,
            )
    if not enrolled:
        return SetupStep(key="probe_connected", state="open")

    if prtg_api:
        ranked: list[tuple[int, StepState, str, ProbeSummary]] = []
        for probe in enrolled:
            if probe.prtg.object_id is None:
                ranked.append((4, "open", "not_linked", probe))
                continue
            rank, state, detail = _API_PROGRESS.get(
                probe.prtg.state, (5, "open", "disconnected")
            )
            if probe.prtg.state == "unknown" and probe.prtg.last_attempt in (
                "unreachable",
                "rejected",
            ):
                detail = "prtg_unreachable"
            elif probe.prtg.stale and state == "open":
                # PRTG's last word is old: it may well have changed since.
                state, detail = "unknown", "prtg_stale"
            ranked.append((rank, state, detail, probe))
        _, state, detail, best = min(ranked, key=lambda item: item[0])
        return SetupStep(
            key="probe_connected",
            state=state,
            detail=detail,
            probe_id=best.id,
            object_url=best.prtg.object_url,
        )

    registered = [p for p in enrolled if p.prtg.state == "registered"]
    if not registered:
        return SetupStep(
            key="probe_connected",
            state="open",
            detail="not_registered",
            probe_id=enrolled[0].id,
        )
    best = registered[0]
    if best.stale:
        return SetupStep(
            key="probe_connected", state="unknown", detail="stale", probe_id=best.id
        )
    return SetupStep(
        key="probe_connected", state="open", detail="not_working", probe_id=best.id
    )
