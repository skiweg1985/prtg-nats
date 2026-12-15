"""Sensor maintenance on one probe: removal, endpoint profiles and variants."""

from __future__ import annotations

from typing import Any

from app.core.errors import (
    AppError,
    NotFoundError,
    ProbeCommandInterruptedError,
    ProbeProtocolError,
    ProbeUnreachableError,
    SensorRecoveryRemovedError,
    SensorRecoveryUnknownError,
)
from app.domain.enums import LogLevel
from app.domain.models import parse_sensor_list
from app.infrastructure.probe_helper import ProbeConnection, SensorRecovery
from app.workers.context import JobContext
from app.workers.handlers.deploy_sensor import (
    _deploy_endpoint_profiles,
    deploy_variant,
)

REMOVE_STEPS: tuple[str, ...] = ("check_reachable", "remove", "bookkeeping")
REMOVE_JOB_TYPE = "sensor.remove"

RECOVER_STEPS: tuple[str, ...] = ("recover", "bookkeeping")
RECOVER_JOB_TYPE = "sensor.recover"
_UNCERTAIN_RECOVERY = (
    ProbeUnreachableError,
    ProbeCommandInterruptedError,
    ProbeProtocolError,
    TimeoutError,
)
_RECOVERY_MESSAGES = {
    SensorRecovery.ALREADY_COMMITTED: "jobs.sensor.already_committed",
    SensorRecovery.NO_ACTIVE: "jobs.sensor.no_active",
    SensorRecovery.ROLLED_BACK: "jobs.sensor.rolled_back",
}

PROFILES_STEPS: tuple[str, ...] = ("check_reachable", "deploy_profiles")
PROFILES_JOB_TYPE = "sensor.deploy_profiles"

WRITE_PROFILE_STEPS: tuple[str, ...] = ("resolve_targets", "deploy")
WRITE_PROFILE_JOB_TYPE = "sensor.write_profile"

REMOVE_PROFILE_STEPS: tuple[str, ...] = ("resolve_targets", "remove")
REMOVE_PROFILE_JOB_TYPE = "sensor.remove_profile"

RESERVE_INTERFACE_STEPS: tuple[str, ...] = ("check_reachable", "reserve")
RESERVE_INTERFACE_JOB_TYPE = "sensor.reserve_interface"

RELEASE_INTERFACE_STEPS: tuple[str, ...] = ("check_reachable", "release")
RELEASE_INTERFACE_JOB_TYPE = "sensor.release_interface"


def _connection(context: JobContext, username: str) -> ProbeConnection:
    inventory = context.runtime.read_probe(username)
    return ProbeConnection.for_probe(inventory)


def forget_sensor(context: JobContext, username: str, sensor: str) -> None:
    """Correct the local bookkeeping after a sensor left a probe.

    Shared with the retirement path in probe_lifecycle, so a sensor removed
    during a cleanup leaves the same state behind as one removed on its own.
    """
    context.runtime.forget_sensor(username, sensor)
    # The helper clears the endpoint credentials along with the sensor's
    # configuration directory; the bookkeeping here has to follow, or the
    # endpoint list would name probes that hold nothing.
    try:
        definition = context.catalog.get(sensor)
    except NotFoundError:
        # A sensor the probe still carries but the catalogue no longer
        # offers. Removing it has to keep working; only the endpoint
        # bookkeeping is skipped, because no manifest is left to say whether
        # this sensor held any.
        return
    if definition.iperf_kind:
        for endpoint in context.runtime.list_iperf_endpoints():
            context.runtime.forget_iperf(username, endpoint.name)


async def remove_from_probe(
    context: JobContext, connection: ProbeConnection, username: str, sensor: str
) -> None:
    """Take one sensor off a probe, bookkeeping included."""
    await context.helper.sensor_remove(connection, sensor)
    await context.log(
        "jobs.sensor.removed", params={"probe": username, "sensor": sensor}
    )
    forget_sensor(context, username, sensor)


async def recover(context: JobContext) -> dict[str, Any]:
    username: str = context.payload["probe"]
    sensor: str = context.payload["sensor"]
    transaction: str = context.payload["transaction"]
    connection = _connection(context, username)
    params = {"probe": username, "sensor": sensor, "transaction": transaction}

    await context.step("recover")
    try:
        outcome = await context.helper.sensor_recover(connection, sensor, transaction)
    except _UNCERTAIN_RECOVERY:
        # Only this idempotent request can check the commit marker. The list
        # of installed sensors cannot tell two deployments of a version apart.
        await context.log(
            "jobs.sensor.rechecking",
            params=params,
            target=username,
            level=LogLevel.WARNING,
        )
        try:
            outcome = await context.helper.sensor_recover(
                connection, sensor, transaction
            )
        except _UNCERTAIN_RECOVERY as error:
            raise SensorRecoveryUnknownError(
                params=params,
                details=error.details if isinstance(error, AppError) else str(error),
            ) from error

    await context.step("bookkeeping")
    if outcome is SensorRecovery.ALREADY_COMMITTED:
        # Commit markers outlive sensor-remove. An old job must never undo a
        # later removal by recreating the desired-state fallback.
        installed = parse_sensor_list(await context.helper.sensor_list(connection))
        if not any(item.name == sensor for item in installed):
            raise SensorRecoveryRemovedError(params=params)
        context.runtime.remember_sensor(username, sensor)
    await context.log(_RECOVERY_MESSAGES[outcome], params=params, target=username)
    return {**params, "outcome": outcome.value}


async def remove(context: JobContext) -> dict[str, Any]:
    username: str = context.payload["probe"]
    sensor: str = context.payload["sensor"]
    connection = _connection(context, username)

    await context.step("check_reachable")
    await context.helper.probe_info(connection)

    await context.step("remove")
    await context.helper.sensor_remove(connection, sensor)
    await context.log(
        "jobs.sensor.removed", params={"probe": username, "sensor": sensor}
    )

    await context.step("bookkeeping")
    forget_sensor(context, username, sensor)
    return {"probe": username, "sensor": sensor}


async def reserve_interface(context: JobContext) -> dict[str, Any]:
    """Hand one radio interface to a sensor for its tests.

    The probe decides whether it may: it refuses an interface that is not
    wireless, does not exist, or carries the host's only default route. What
    arrives here as a failed job is that refusal, with its reason.

    No bookkeeping follows. The reservation lives on the probe, and the cache
    catches up through the refresh every job gets - the file the probe writes
    is the same one it reports back in its sensor list.
    """
    username: str = context.payload["probe"]
    sensor: str = context.payload["sensor"]
    interface: str = context.payload["interface"]
    connection = _connection(context, username)

    await context.step("check_reachable")
    await context.helper.probe_info(connection)

    await context.step("reserve")
    await context.helper.reserve_interface(connection, sensor, interface)
    await context.log(
        "jobs.sensor.interface_reserved",
        params={"probe": username, "sensor": sensor, "interface": interface},
    )
    return {"probe": username, "sensor": sensor, "interface": interface}


async def release_interface(context: JobContext) -> dict[str, Any]:
    """Give one interface back to ordinary management."""
    username: str = context.payload["probe"]
    sensor: str = context.payload["sensor"]
    interface: str = context.payload["interface"]
    connection = _connection(context, username)

    await context.step("check_reachable")
    await context.helper.probe_info(connection)

    await context.step("release")
    await context.helper.release_interface(connection, sensor, interface)
    await context.log(
        "jobs.sensor.interface_released",
        params={"probe": username, "sensor": sensor, "interface": interface},
    )
    return {"probe": username, "sensor": sensor, "interface": interface}


async def deploy_profiles(context: JobContext) -> dict[str, Any]:
    """Hand the credentials of every managed endpoint to one probe.

    Used after a new endpoint is registered, so probes that already run the
    sensor learn about it without a full redeploy.
    """
    username: str = context.payload["probe"]
    sensor: str = context.payload["sensor"]
    connection = _connection(context, username)

    await context.step("check_reachable")
    await context.helper.probe_info(connection)

    await context.step("deploy_profiles")
    definition = context.catalog.get(sensor)
    # Seeding, not honouring the assignment: this job exists to widen what a
    # probe holds, so asking it to deploy only what the probe already has would
    # leave it doing nothing at all.
    await _deploy_endpoint_profiles(
        context, connection, definition, username, seed=True
    )
    return {"probe": username, "sensor": sensor}


async def write_profile(context: JobContext) -> dict[str, Any]:
    """Put one variant onto the probes it is assigned to.

    The payload names the variant, never its values: they were written to
    runtime/sensor-profiles/ by the request that created this job, and are read
    from there. That way no credential is ever stored in the job table, and a
    retry deploys the state as it stands rather than a stale copy.
    """
    sensor: str = context.payload["sensor"]
    profile: str = context.payload["profile"]
    probes: list[str] = list(context.payload["probes"])

    await context.step("resolve_targets")
    definition = context.catalog.get(sensor)
    await context.log(
        "jobs.sensor.profile_resolved",
        params={"sensor": sensor, "profile": profile, "probes": len(probes)},
    )

    await context.step("deploy")
    succeeded: list[str] = []
    failed: list[dict[str, Any]] = []
    for username in probes:
        try:
            connection = _connection(context, username)
            await deploy_variant(context, connection, definition, username, profile)
            succeeded.append(username)
        except AppError as error:
            failed.append(
                {"probe": username, "code": error.code, "params": error.params}
            )
            await context.log(
                "jobs.sensor.profile_failed",
                level=LogLevel.ERROR,
                params={"probe": username, "profile": profile, "reason": error.code},
                target=username,
                raw=error.details,
            )
    return {
        "sensor": sensor,
        "profile": profile,
        "succeeded": succeeded,
        "failed": failed,
    }


async def remove_profile(context: JobContext) -> dict[str, Any]:
    """Take one variant off the probes that hold it.

    Best effort per probe: a variant that cannot be removed from an unreachable
    probe must not stop it being removed from the reachable ones, or a rotated
    credential would stay in place wherever the first failure happened.
    """
    sensor: str = context.payload["sensor"]
    profile: str = context.payload["profile"]
    probes: list[str] = list(context.payload["probes"])

    await context.step("resolve_targets")
    await context.log(
        "jobs.sensor.profile_resolved",
        params={"sensor": sensor, "profile": profile, "probes": len(probes)},
    )

    await context.step("remove")
    succeeded: list[str] = []
    failed: list[dict[str, Any]] = []
    for username in probes:
        try:
            connection = _connection(context, username)
            await context.helper.remove_profile(connection, sensor, profile)
            await context.helper.remove_profile_files(connection, sensor, profile)
            context.runtime.unassign_profile(username, sensor, profile)
            succeeded.append(username)
            await context.log(
                "jobs.sensor.profile_removed",
                params={"probe": username, "sensor": sensor, "profile": profile},
                target=username,
            )
        except AppError as error:
            failed.append(
                {"probe": username, "code": error.code, "params": error.params}
            )
            await context.log(
                "jobs.sensor.profile_failed",
                level=LogLevel.ERROR,
                params={"probe": username, "profile": profile, "reason": error.code},
                target=username,
                raw=error.details,
            )
    return {
        "sensor": sensor,
        "profile": profile,
        "succeeded": succeeded,
        "failed": failed,
    }
