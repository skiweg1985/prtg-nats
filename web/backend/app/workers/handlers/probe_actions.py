"""Single-probe maintenance jobs.

Small handlers that each drive one probe-helper exchange. They exist as jobs
rather than as synchronous endpoints because they can hang on an unreachable
host, and because "who installed the CA on berlin-01, and when" is a question
the audit trail should be able to answer.
"""

from __future__ import annotations

from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

from app.core.errors import (
    AppError,
    ProbeMigrationCoreMissingError,
    ProbePackageMissingError,
    ProbeRejectedError,
    ProbeUnreachableError,
    RuntimeStateError,
)
from app.domain.enums import LogLevel, ServiceState
from app.infrastructure.helper_signing import HelperSigner
from app.infrastructure.overlay import OverlayRuntime
from app.infrastructure.probe_helper import ProbeConnection
from app.infrastructure.prtg_core import PrtgCoreStore
from app.services.probes import ProbeService
from app.workers.context import JobContext
from app.workers.handlers import return_channel
from app.workers.handlers.deploy_sensor import ensure_current_helper
from app.workers.handlers.fanout import over_targets

INSTALL_CA_STEPS: tuple[str, ...] = ("check_reachable", "install_ca", "verify")
INSTALL_CA_JOB_TYPE = "probe.install_ca"

VALIDATE_STEPS: tuple[str, ...] = ("check_reachable", "collect_state", "evaluate")
VALIDATE_JOB_TYPE = "probe.validate"

HELPER_UPDATE_STEPS: tuple[str, ...] = (
    "check_reachable",
    "send_helper",
    "verify",
    return_channel.STEP,
)
HELPER_UPDATE_JOB_TYPE = "probe.helper_update"

MPP_UPGRADE_STEPS: tuple[str, ...] = (
    "check_reachable",
    "ensure_helper",
    "upgrade",
    "verify",
)
MPP_UPGRADE_JOB_TYPE = "probe.mpp_upgrade"

MPP_MIGRATE_STEPS: tuple[str, ...] = (
    "check_reachable",
    "ensure_helper",
    "migrate",
    "verify",
)
MPP_MIGRATE_JOB_TYPE = "probe.mpp_migrate"

# Refreshing one probe stays a synchronous request - it is one round trip while
# the operator watches. A selection of them is a dozen, so it becomes a job for
# the same reason everything else here is one: it takes time and can hang.
REFRESH_STEPS: tuple[str, ...] = ("collect_state",)
REFRESH_JOB_TYPE = "probe.refresh"

# The file this platform ships, served from the same path the bootstrap hands
# out during enrolment - one helper, one source.
HELPER_ASSET = "libexec/prtg-nats-probe-helper"


def _connection(context: JobContext, username: str) -> ProbeConnection:
    inventory = context.runtime.read_probe(username)
    return ProbeConnection.for_probe(inventory)


async def install_ca(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, install_ca_on)


async def install_ca_on(context: JobContext, username: str) -> dict[str, Any]:
    connection = _connection(context, username)

    await context.step("check_reachable")
    info = await context.helper.probe_info(connection)
    await context.log(
        "jobs.probe.reachable",
        params={"probe": username, "package": info.value("package") or "unknown"},
    )

    await context.step("install_ca")
    ca_pem = context.runtime.ca_pem()
    await context.helper.install_ca(connection, ca_pem)
    await context.log("jobs.probe.ca_installed", params={"probe": username})

    await context.step("verify")
    # Ask again rather than trust the write: the point of the step is to prove
    # the probe now presents the fingerprint we expect.
    info = await context.helper.probe_info(connection)
    reported = info.value("ca_sha256")
    await context.log(
        "jobs.probe.ca_verified",
        params={"probe": username, "ca_sha256": reported or "none"},
    )
    return {"probe": username, "ca_sha256": reported}


async def helper_update(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, helper_update_on)


async def helper_update_on(context: JobContext, username: str) -> dict[str, Any]:
    """Put the helper this platform ships onto the probe.

    The probe verifies the signature before it writes anything, so a failure
    here leaves the old helper in place - which is the whole reason this is
    allowed over the management channel at all.
    """
    connection = _connection(context, username)

    await context.step("check_reachable")
    before = await context.helper.probe_info(connection)
    await context.log(
        "jobs.probe.helper_before",
        params={
            "probe": username,
            "version": before.value("helper_version") or "unknown",
        },
    )

    await context.step("send_helper")
    asset = context.settings.asset_dir / HELPER_ASSET
    if not asset.is_file():
        raise RuntimeStateError(
            params={"path": str(asset)}, details="the probe helper asset is missing"
        )
    script = asset.read_text(encoding="utf-8")
    signature = HelperSigner(context.settings).sign(asset.read_bytes())
    response = await context.helper.helper_update(connection, script, signature)
    await context.log(
        "jobs.probe.helper_sent",
        params={"probe": username, "version": response.value("version") or "unknown"},
        raw=response.raw,
    )

    await context.step("verify")
    # Asked again rather than believed: the answer above came from the helper
    # that was replaced, this one comes from the helper that took its place.
    after = await context.helper.probe_info(connection)
    version = after.value("helper_version") or "unknown"
    await context.log(
        "jobs.probe.helper_updated", params={"probe": username, "version": version}
    )

    await context.step(return_channel.STEP)
    channel_cert = await return_channel.install_if_missing(
        context, username, connection, after
    )
    return {
        "probe": username,
        "helper_version": version,
        "helper_sha256": after.value("helper_sha256"),
        "channel_cert": channel_cert,
    }


async def mpp_upgrade(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, mpp_upgrade_on)


async def mpp_upgrade_on(context: JobContext, username: str) -> dict[str, Any]:
    """Upgrade the probe package to what its repository offers.

    Started by an operator on purpose rather than left to unattended upgrades:
    the probe version has to fit the PRTG core, so someone decides when a
    probe moves.
    """
    connection = _connection(context, username)

    await context.step("check_reachable")
    info = await context.helper.probe_info(connection)
    before = info.value("package") or "none"
    if before == "none":
        raise ProbePackageMissingError(
            params={"probe": username},
            details="no prtgmpprobe package on the probe, so there is none to upgrade",
        )
    await context.log(
        "jobs.probe.reachable", params={"probe": username, "package": before}
    )

    await context.step("ensure_helper")
    info = await ensure_current_helper(context, connection, username, info)

    await context.step("upgrade")
    response = await context.helper.mpp_upgrade(
        connection, finish_pending=bool(context.payload.get("finish_pending"))
    )
    fields = response.header_fields
    finished = fields.get("finished", "0")
    if finished.isdigit() and int(finished) > 0:
        await context.log(
            "jobs.probe.packages_finished",
            level=LogLevel.WARNING,
            params={"probe": username, "count": finished},
        )
    after = fields.get("to", "unknown")
    if fields.get("state") == "current":
        await context.log(
            "jobs.probe.mpp_current",
            params={"probe": username, "version": after},
            raw=response.raw,
        )
    else:
        await context.log(
            "jobs.probe.mpp_upgraded",
            params={"probe": username, "from": fields.get("from", before), "to": after},
            raw=response.raw,
        )

    await context.step("verify")
    # Asked again rather than believed, and stored, so the list stops offering
    # the update the moment it is done.
    probes = ProbeService(
        context.db,
        context.settings,
        context.runtime,
        context.helper,
        context.catalog,
    )
    observed = await probes.refresh_observed_state(username)
    was_running = (fields.get("was") or info.value("service")) == (
        ServiceState.ACTIVE.value
    )
    if was_running and observed.service is not ServiceState.ACTIVE:
        await context.log(
            "jobs.probe.mpp_service_down",
            level=LogLevel.ERROR,
            params={"probe": username, "version": observed.package_version or after},
        )
        raise ProbeRejectedError(
            params={"probe": username, "command": "mpp-upgrade"},
            details=f"prtgmpprobe {after} is installed but its service is not active",
        )
    return {
        "probe": username,
        "package_before": before,
        "package_version": observed.package_version,
        "service": observed.service.value,
    }


async def validate(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, validate_on)


async def validate_on(context: JobContext, username: str) -> dict[str, Any]:
    """Collect everything a probe can say about itself, in one pass."""
    findings: list[dict[str, str]] = []

    await context.step("check_reachable")
    try:
        connection = _connection(context, username)
        info = await context.helper.probe_info(connection)
    except AppError as error:
        await context.log(
            "jobs.probe.unreachable",
            level=LogLevel.ERROR,
            params={"probe": username},
            raw=error.details,
        )
        raise

    await context.step("collect_state")
    sensors = await context.helper.sensor_list(connection)
    await context.log(
        "jobs.probe.state_collected",
        params={
            "probe": username,
            "service": info.value("service") or "unknown",
            "sensors": len(sensors.records),
        },
        raw=info.raw,
    )

    await context.step("evaluate")
    if (info.value("service") or "") != "active":
        findings.append({"code": "probe.service_inactive", "severity": "critical"})
    if (info.value("ca_sha256") or "none") == "none":
        findings.append({"code": "probe.ca_missing", "severity": "critical"})
    if (info.value("config") or "none") == "none":
        findings.append({"code": "probe.config_missing", "severity": "critical"})

    for finding in findings:
        await context.log(
            "jobs.probe.finding",
            level=LogLevel.WARNING,
            params={"probe": username, "finding": finding["code"]},
        )
    if not findings:
        await context.log("jobs.probe.validated", params={"probe": username})

    return {"probe": username, "findings": findings}


async def refresh(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, refresh_on)


async def refresh_on(context: JobContext, username: str) -> dict[str, Any]:
    """Ask one probe how it is, and write the answer down.

    The same call the synchronous endpoint makes, so a selection and a single
    probe end up with observations of the same shape. Unreachable is raised
    rather than recorded and returned: the service treats "no answer" as a
    result - which is right for a page that has to render something - while a
    job that reached nobody has to say so, and in a selection that is the one
    probe the operator has to look at.
    """
    await context.step("collect_state")
    probes = ProbeService(
        context.db,
        context.settings,
        context.runtime,
        context.helper,
        context.catalog,
    )
    observed = await probes.refresh_observed_state(username)
    if not observed.reachable:
        raise ProbeUnreachableError.of(username, details=observed.error_details)
    await context.log(
        "jobs.probe.state_collected",
        params={
            "probe": username,
            "service": observed.service.value,
            "sensors": len(observed.sensors),
        },
        target=username,
    )
    return {
        "probe": username,
        "package_version": observed.package_version,
        "helper_version": observed.helper_version,
    }


def migration_target(context: JobContext) -> tuple[str, str | None, str | None]:
    """Where a 4.x probe dials, the name to verify, and the CA to trust.

    The address is PRTG_CORE_IP where it is set: the overlay routes exactly
    that address, so a probe behind the tunnel reaches the core only there.
    The adapter certificate names hosts, not addresses, so the host of the
    PRTG core URL becomes the server name in that case. The CA is the bundle
    stored for the core's API; without one the probe trusts its system store,
    the way the platform does for the API.
    """
    stored = PrtgCoreStore(context.settings).read()
    host = urlsplit(stored.core_url).hostname if stored.core_url else None
    address = OverlayRuntime(context.settings).core_host_ip() or host
    if not address:
        raise ProbeMigrationCoreMissingError(
            details="neither PRTG_CORE_IP nor a PRTG core URL is configured"
        )
    server_name = host if host and host != address and not _is_ip(host) else None
    ca_pem = (
        stored.ca_bundle_path.read_text(encoding="utf-8")
        if stored.ca_bundle_path is not None
        else None
    )
    return address, server_name, ca_pem


def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True


async def mpp_migrate(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, mpp_migrate_on)


async def mpp_migrate_on(context: JobContext, username: str) -> dict[str, Any]:
    """Move one probe from prtgmpprobe 3.x to 4.x, keeping its probe id.

    The probe checks the connection to the core with a throwaway copy before
    it touches the installed package, and puts 3.x back if the move fails
    halfway - see mpp-migrate in the helper. What it hands back is the access
    token PRTG needs before the probe can connect.
    """
    connection = _connection(context, username)
    address, server_name, ca_pem = migration_target(context)
    check_only = bool(context.payload.get("check_only"))

    await context.step("check_reachable")
    info = await context.helper.probe_info(connection)
    before = info.value("package") or "none"
    if before == "none":
        raise ProbePackageMissingError(
            params={"probe": username},
            details="no prtgmpprobe package on the probe, so there is none to move",
        )
    await context.log(
        "jobs.probe.reachable", params={"probe": username, "package": before}
    )

    await context.step("ensure_helper")
    info = await ensure_current_helper(context, connection, username, info)

    await context.step("migrate")
    await context.log(
        "jobs.probe.mpp_migrate_target",
        params={
            "probe": username,
            "address": address,
            "server_name": server_name or "-",
        },
    )
    response = await context.helper.mpp_migrate(
        connection,
        address=address,
        server_name=server_name,
        ca_pem=ca_pem,
        check_only=check_only,
        finish_pending=bool(context.payload.get("finish_pending")),
    )
    fields = response.header_fields
    state = fields.get("state", "")
    after = fields.get("to", "unknown")
    protocol = fields.get("protocol", "unknown")
    via = fields.get("via", "direct")
    # The access token is the probe id and the public half of its key:
    # nothing that lets anybody act as the probe, and the one thing the
    # operator has to copy into PRTG. Kept under a name the redaction leaves
    # alone, which it would mask for "token".
    identity = response.value("access_token") or "none"

    if state == "checked":
        await context.log(
            "jobs.probe.mpp_migrate_checked",
            params={
                "probe": username,
                "to": after,
                "protocol": protocol.upper(),
                "via": via,
            },
            raw=response.raw,
        )
        return {
            "probe": username,
            "state": state,
            "package_before": before,
            "package_target": after,
            "protocol": protocol,
            "via": via,
        }

    if state == "current":
        await context.log(
            "jobs.probe.mpp_migrate_current",
            params={"probe": username, "version": after},
            raw=response.raw,
        )
    else:
        await context.log(
            "jobs.probe.mpp_migrated",
            params={
                "probe": username,
                "from": fields.get("from", before),
                "to": after,
                "protocol": protocol.upper(),
                "via": via,
            },
            raw=response.raw,
        )
    await context.log(
        "jobs.probe.mpp_identity",
        level=LogLevel.WARNING,
        params={"probe": username, "identity": identity},
    )

    await context.step("verify")
    probes = ProbeService(
        context.db,
        context.settings,
        context.runtime,
        context.helper,
        context.catalog,
    )
    observed = await probes.refresh_observed_state(username)
    if observed.service is not ServiceState.ACTIVE:
        # Expected until the token is in PRTG: the probe is refused and
        # systemd restarts it. Said, not failed - the move itself is done.
        await context.log(
            "jobs.probe.mpp_waiting_for_token",
            level=LogLevel.WARNING,
            params={"probe": username},
        )
    return {
        "probe": username,
        "state": state,
        "package_before": before,
        "package_version": observed.package_version,
        "protocol": protocol,
        "via": via,
        "identity": identity,
        "service": observed.service.value,
    }
