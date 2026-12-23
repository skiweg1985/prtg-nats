"""Which outside CAs a probe's host should trust, against which it does.

The certificates are in ``runtime/trusted-cas/``, the assignment is a list of
fingerprints beside the probe's inventory, and what is in effect comes from
the probe itself. This module puts the three together.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from app.domain.enums import TrustedCaState
from app.domain.models import ObservedProbeState, TrustedCaAssignment
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.trusted_cas import TrustedCa


@dataclass(frozen=True, slots=True)
class ProbeTrustedCa:
    """One outside CA on one probe. ``subject`` is None for a certificate the
    platform no longer has, which only the probe still reports."""

    sha256: str
    state: TrustedCaState
    subject: str | None = None
    not_after: datetime | None = None


def trusted_ca_assignment(
    runtime: RuntimeFileStore, known: Mapping[str, TrustedCa], nats_username: str
) -> TrustedCaAssignment:
    """What one probe's host is meant to trust, from the runtime files.

    An assigned fingerprint without a certificate behind it is left out: there
    is nothing that could be rolled out for it.
    """
    assigned = [
        known[sha256]
        for sha256 in runtime.assigned_trusted_cas(nats_username)
        if sha256 in known
    ]
    return TrustedCaAssignment(
        wanted=tuple(entry.sha256 for entry in assigned if not entry.expired),
        expired=tuple(entry.sha256 for entry in assigned if entry.expired),
    )


def probe_trusted_cas(
    assignment: TrustedCaAssignment,
    known: Mapping[str, TrustedCa],
    observed: ObservedProbeState | None,
) -> tuple[ProbeTrustedCa, ...]:
    """The rows of the probe page: what should be there and what is."""
    states: dict[str, TrustedCaState] = {}
    silent = observed is None or (
        observed.trusted_cas is None and not observed.reachable
    )
    missing = () if observed is None else assignment.missing_on(observed)
    for sha256 in assignment.wanted:
        if silent:
            states[sha256] = TrustedCaState.UNKNOWN
        elif sha256 in missing:
            states[sha256] = TrustedCaState.MISSING
        else:
            states[sha256] = TrustedCaState.INSTALLED
    for sha256 in assignment.expired:
        states[sha256] = TrustedCaState.EXPIRED
    if observed is not None:
        for sha256 in assignment.unexpected_on(observed):
            states[sha256] = TrustedCaState.UNEXPECTED
    rows = [
        ProbeTrustedCa(
            sha256=sha256,
            state=state,
            subject=entry.subject if (entry := known.get(sha256)) else None,
            not_after=entry.not_after if entry else None,
        )
        for sha256, state in states.items()
    ]
    # The ones without a name last: they are leftovers, not part of the set.
    return tuple(
        sorted(
            rows, key=lambda row: (row.subject is None, row.subject or "", row.sha256)
        )
    )
