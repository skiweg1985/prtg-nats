"""One answer to whether a probe is registered with the PRTG core."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

PrtgObservation = Literal[
    "connected", "pending_approval", "disconnected", "not_found", "ambiguous"
]
PrtgAttemptResult = Literal["ok", "unreachable", "rejected"]


@dataclass(frozen=True, slots=True)
class PrtgAttempt:
    outcome: PrtgAttemptResult | Literal["not_configured"]
    at: datetime
    core_url: str | None


@dataclass(frozen=True, slots=True)
class PrtgStatus:
    source: Literal["api", "manual"]
    state: PrtgObservation | Literal["unknown", "registered", "not_registered"]
    object_id: str | None
    object_url: str | None = None
    checked_at: datetime | None = None
    stale: bool = False
    last_attempt: PrtgAttemptResult | None = None
    last_attempt_at: datetime | None = None
    registered_at: datetime | None = None
    registered_by: str | None = None

    @property
    def needs_attention(self) -> bool:
        return self.state not in ("connected", "registered", "unknown")


def normalise_prtg_status(raw: str | None) -> PrtgObservation:
    if raw == "CONNECTED":
        return "connected"
    if raw == "PENDING_APPROVAL":
        return "pending_approval"
    # Only an explicit CONNECTED is evidence of a working connection.
    return "disconnected"


def derive_prtg_status(
    *,
    api_configured: bool,
    web_url: str | None,
    object_id: str | None,
    observation: PrtgObservation | None,
    checked_at: datetime | None,
    attempt: PrtgAttempt | None,
    registered_at: datetime | None,
    registered_by: str | None,
    now: datetime,
    interval_seconds: int,
) -> PrtgStatus:
    """An outage ages the observation; it never switches back to the tick."""
    if not api_configured:
        return PrtgStatus(
            source="manual",
            state="registered" if registered_at is not None else "not_registered",
            object_id=object_id,
            registered_at=registered_at,
            registered_by=registered_by,
        )

    return PrtgStatus(
        source="api",
        state=observation or "unknown",
        object_id=object_id,
        object_url=(
            f"{web_url}/probe.htm?id={object_id}" if object_id and web_url else None
        ),
        checked_at=checked_at,
        stale=checked_at is not None
        and now - checked_at > timedelta(seconds=3 * interval_seconds),
        last_attempt=(
            attempt.outcome if attempt and attempt.outcome != "not_configured" else None
        ),
        last_attempt_at=(
            attempt.at if attempt and attempt.outcome != "not_configured" else None
        ),
    )
