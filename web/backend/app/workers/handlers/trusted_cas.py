"""Bring the outside CAs a probe's host trusts in line with its assignment.

The job carries the probes and nothing else. What each host is meant to trust
is read when its turn comes, so running the job again after a failure - or an
hour later on the probe that was offline - applies what is assigned then, not
what somebody had picked when the first run was started.
"""

from __future__ import annotations

from typing import Any

from app.core.errors import AppError, ProbeProtocolError
from app.domain.enums import LogLevel
from app.infrastructure.helper_signing import HelperSigner
from app.infrastructure.probe_helper import ProbeConnection
from app.infrastructure.trusted_cas import TrustedCaStore, render_payload
from app.services.trusted_cas import trusted_ca_assignment
from app.workers.context import JobContext
from app.workers.handlers.deploy_sensor import ensure_current_helper
from app.workers.handlers.fanout import over_targets

STEPS: tuple[str, ...] = ("check_reachable", "ensure_helper", "apply", "verify")
JOB_TYPE = "probe.trusted_cas"


async def run(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, run_on)


async def run_on(context: JobContext, username: str) -> dict[str, Any]:
    connection = ProbeConnection.for_probe(context.runtime.read_probe(username))

    await context.step("check_reachable")
    info = await context.helper.probe_info(connection)
    await context.log(
        "jobs.probe.reachable",
        params={"probe": username, "package": info.value("package") or "unknown"},
    )

    await context.step("ensure_helper")
    await ensure_current_helper(context, connection, username, info)

    await context.step("apply")
    wanted = await apply_assignment(context, connection, username)

    await context.step("verify")
    # Ask again rather than trust the write, as with the platform's own CA.
    info = await context.helper.probe_info(connection)
    reported = info.value("trusted_cas") or "none"
    in_effect = set() if reported == "none" else set(reported.split(","))
    if in_effect != set(wanted):
        raise ProbeProtocolError(
            params={"command": "trusted-ca-apply"},
            details="the probe reports other trusted CAs than the ones just applied",
        )
    await context.log(
        "jobs.probe.trusted_cas_verified",
        params={"probe": username, "count": len(wanted)},
        target=username,
    )
    return {"probe": username, "trusted_cas": len(wanted)}


async def install_on_new_probe(
    context: JobContext, connection: ProbeConnection, username: str
) -> None:
    """Give a probe that is just being enrolled the CAs meant for new ones.

    Never a reason to fail the enrolment: the probe works without them, and
    the assignment stays, so what is missing shows up as a deviation.
    """
    store = TrustedCaStore(context.settings)
    known = store.by_fingerprint()
    defaults = sorted(
        sha256
        for sha256 in store.for_new_probes()
        if sha256 in known and not known[sha256].expired
    )
    if not defaults:
        return
    context.runtime.change_trusted_cas(username, assign=defaults, unassign=())
    try:
        info = await context.helper.probe_info(connection)
        await ensure_current_helper(context, connection, username, info)
        await apply_assignment(context, connection, username)
    except AppError as error:
        await context.log(
            "jobs.probe.trusted_cas_not_installed",
            level=LogLevel.WARNING,
            params={"probe": username},
            target=username,
            raw=error.details,
        )


async def apply_assignment(
    context: JobContext, connection: ProbeConnection, username: str
) -> tuple[str, ...]:
    """Send the assigned set and report what the host made of it."""
    known = TrustedCaStore(context.settings).by_fingerprint()
    assignment = trusted_ca_assignment(context.runtime, known, username)
    for sha256 in assignment.expired:
        await context.log(
            "jobs.probe.trusted_ca_expired",
            level=LogLevel.WARNING,
            params={"probe": username, "subject": known[sha256].subject},
            target=username,
        )

    payload = render_payload(known[sha256] for sha256 in assignment.wanted)
    signature = HelperSigner(context.settings).sign(payload.encode("ascii"))
    response = await context.helper.trusted_ca_apply(connection, payload, signature)
    await context.log(
        "jobs.probe.trusted_cas_applied"
        if response.header_fields.get("state") == "applied"
        else "jobs.probe.trusted_cas_unchanged",
        params={"probe": username, "count": len(assignment.wanted)},
        target=username,
    )

    # Removed here, but the host trusts it through a file of somebody else.
    # Saying nothing would leave the operator with "removed" as the last word.
    still_trusted = response.value("still_trusted") or "none"
    for sha256 in [] if still_trusted == "none" else still_trusted.split(","):
        entry = known.get(sha256)
        await context.log(
            "jobs.probe.trusted_ca_still_trusted",
            level=LogLevel.WARNING,
            params={
                "probe": username,
                "subject": entry.subject if entry else sha256[:16],
            },
            target=username,
        )
    return assignment.wanted
