"""Setting up an iperf endpoint by reaching out to it.

The other way in, and the one that fits the usual topology. An endpoint never
needs to know this platform - it only has to answer the probes - but it does
have to be reachable from here, because that is what the management channel is.
A measurement endpoint on a public address frequently cannot reach an
installation that sits on an internal network, and the bootstrap ceremony would
demand exactly that.

So the platform signs in once as an administrator, installs the restricted
access itself, and drops the credentials it used. Everything after that is the
same as the bootstrap path, down to the same function.

Removal and rotation live here too. Both are the same channel used twice more,
and keeping them next to the run that created it means the three states of an
endpoint - set up, renewed, taken back - are read in one file.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Any

from app.core.errors import (
    AppError,
    ConflictError,
    IperfAccessUnverifiedError,
    RuntimeStateError,
    technical_details,
)
from app.core.redaction import MASK, is_secret_key, redact_text
from app.domain.enums import LogLevel
from app.infrastructure import known_hosts
from app.infrastructure.iperf_helper import EndpointConnection
from app.infrastructure.probe_helper import ProbeConnection
from app.infrastructure.runtime_files import ProbeInventory, RuntimeFileStore
from app.infrastructure.ssh_provisioning import (
    AdminCredentials,
    StagedTools,
    install_access,
)
from app.infrastructure.tool_catalog import ToolCatalog
from app.services.enrollment import IPERF_ASSETS, EnrollmentService
from app.workers.context import JobContext
from app.workers.handlers import deploy_sensor
from app.workers.handlers.deploy_sensor import (
    endpoint_profile_content,
    sync_default_profile,
)
from app.workers.handlers.iperf_enrollment import PASSWORD_BYTES, finish_setup

PROVISION_STEPS: tuple[str, ...] = (
    "pin_host_key",
    "install_access",
    "verify_access",
    "setup_endpoint",
    "write_record",
)
PROVISION_JOB_TYPE = "iperf.provision"
ADOPT_JOB_TYPE = "iperf.adopt"
ADOPT_STEPS = ("verify_access", "write_record")
REINSTALL_STEPS = ("pin_host_key", "install_access", *ADOPT_STEPS)

REMOVE_STEPS: tuple[str, ...] = (
    "revoke_profiles",
    "remove_endpoint",
    "remove_access",
    "forget_record",
)
REMOVE_JOB_TYPE = "iperf.remove"

ROTATE_STEPS: tuple[str, ...] = ("set_password", "update_record", "refresh_probes")
ROTATE_JOB_TYPE = "iperf.rotate"

FOREIGN_CREDENTIALS_STEPS: tuple[str, ...] = ("update_record", "refresh_probes")
FOREIGN_CREDENTIALS_JOB_TYPE = "iperf.update_foreign_credentials"

DEPLOY_STEPS: tuple[str, ...] = ("resolve_targets", "deploy_profiles")
DEPLOY_JOB_TYPE = "iperf.deploy"

REVOKE_STEPS: tuple[str, ...] = ("resolve_targets", "revoke_profiles")
REVOKE_JOB_TYPE = "iperf.revoke"

# The name the management public key is written under while it is staged. Only
# the enrolment script reads it, and only from the directory it arrived in.
_KEY_FILE = "management.pub"
# The release build of iperf3, staged under this name when one fits the host.
_IPERF3_FILE = "iperf3"
_IPERF3 = "iperf3"


def require_takeover(
    runtime: RuntimeFileStore, name: str, host: str, port: int, username: str
) -> None:
    endpoint = runtime.read_iperf_endpoint(name)
    if not endpoint.takeover_required or (
        endpoint.host,
        endpoint.port,
        endpoint.username,
    ) != (host, port, username):
        raise ConflictError(details="the endpoint is not the expected shell record")


async def adopt(context: JobContext) -> dict[str, Any]:
    """Use endpoint-info only. Even an idempotent endpoint-setup sets a password."""
    payload = context.payload
    name = payload["name"]
    host = payload["host"]
    port = payload["iperf_port"]
    username = payload["username"]
    ssh_port = payload["ssh_port"]
    require_takeover(context.runtime, name, host, port, username)
    managed = payload.get("mode") == "verify" or payload.get("takeover") is True
    if managed:
        await context.step("verify_access")
        try:
            connection = EndpointConnection(name=name, host=host, port=ssh_port)
            info = await context.endpoints.endpoint_info(connection)
        except AppError as exc:
            raise IperfAccessUnverifiedError(details=technical_details(exc)) from exc
        material = context.runtime.read_iperf_profile_material(name)
        digest = hashlib.sha256(base64.b64decode(material.public_key_b64)).hexdigest()
        if (
            not material.public_key_b64
            or info.command != "endpoint-info"
            or not info.value("helper")
            or info.value("username") != username
            or info.value("port") != str(port)
            or info.value("public_key_sha256") != digest
        ):
            raise IperfAccessUnverifiedError(
                details="helper does not match the stored user, port and public key"
            )
    await context.step("write_record")
    context.runtime.adopt_iperf_record(name, managed=managed, ssh_port=ssh_port)
    return {"endpoint": name, "managed": managed}


async def provision(context: JobContext) -> dict[str, Any]:
    payload = context.payload
    name: str = payload["name"]
    host: str = payload["host"]
    ssh_port: int = int(payload.get("ssh_port") or 22)
    iperf_port: int = int(payload.get("iperf_port") or 5201)
    username: str = payload.get("username") or "prtg-probe"
    source_cidr: str = payload["ssh_source_cidr"]
    reported_keys: list[str] = list(payload.get("host_keys") or [])
    if payload.get("takeover"):
        require_takeover(context.runtime, name, host, iperf_port, username)
    elif context.runtime.iperf_endpoint_exists(name):
        raise ConflictError(details=f"an endpoint named {name} already exists")

    # --- 1. Pin what the operator accepted ----------------------------------
    # The keys were read from the host by the scan route and shown to somebody
    # before any credential was typed. Pinning them here, before the sign-in
    # below, is what makes that acceptance count: the password goes to the host
    # whose key was on screen, not to whatever answers the address now.
    await context.step("pin_host_key")
    keys = tuple(
        key
        for key in (known_hosts.HostKey.parse(line) for line in reported_keys)
        if key
    )
    if not keys:
        raise RuntimeStateError(
            params={"host": host}, details="no usable SSH host keys were accepted"
        )
    written = known_hosts.pin(
        context.settings.ssh_known_hosts_path, host, ssh_port, keys
    )
    await context.log(
        "jobs.iperf.host_key_pinned",
        params={
            "host": host,
            "fingerprints": ", ".join(key.fingerprint for key in (written or keys)),
            "new": str(bool(written)).lower(),
        },
    )

    # --- 2. Install the restricted access ------------------------------------
    await context.step("install_access")
    credentials = _credentials_from(context)
    enrollment = EnrollmentService(context.db, context.settings)
    files = {name_: _asset_text(context, name_) for name_ in IPERF_ASSETS}
    files[_KEY_FILE] = enrollment.management_public_key() + "\n"
    chosen: dict[str, str] = {}

    report = await install_access(
        host=host,
        port=ssh_port,
        credentials=credentials,
        known_hosts_path=context.settings.ssh_known_hosts_path,
        files=files,
        command=[
            "bash",
            "@@STAGE@@/iperf-enroll.sh",
            "--public-key",
            f"@@STAGE@@/{_KEY_FILE}",
            "--helper",
            "@@STAGE@@/prtg-nats-iperf-helper",
            "--setup-script",
            "@@STAGE@@/setup-iperf3-endpoint.sh",
            "--source-cidr",
            source_cidr,
        ],
        tools=None
        if payload.get("takeover")
        else lambda platform: _release_iperf3(context, platform, chosen),
    )
    await context.log(
        "jobs.iperf.access_installed",
        params={
            "endpoint": name,
            "host": host,
            "admin": credentials.username,
            "allowed": source_cidr,
        },
        raw="\n".join(report.lines) or None,
    )
    if payload.get("takeover"):
        return await adopt(context)
    if chosen.get("version"):
        await context.log(
            "jobs.iperf.release_iperf3",
            params={
                "endpoint": name,
                "version": chosen["version"],
                "platform": chosen["platform"],
            },
        )
    else:
        await context.log(
            "jobs.iperf.system_iperf3",
            params={"endpoint": name, "platform": chosen.get("platform", "unknown")},
        )

    # --- 3-5. The same as the bootstrap path ---------------------------------
    return await finish_setup(
        context,
        name=name,
        host=host,
        ssh_port=ssh_port,
        iperf_port=iperf_port,
        username=username,
        expected_from=source_cidr,
    )


def _release_iperf3(
    context: JobContext, platform: str, chosen: dict[str, str]
) -> StagedTools:
    """The release build of iperf3 for this host, if the release has one.

    Distributions ship iperf3 releases older than the 3.17 that authenticated
    endpoints need - Ubuntu 24.04 carries 3.16 - and the probes already get a
    build of their own for exactly that reason. The same bytes serve an
    endpoint: it is one executable, and server mode is a flag. A platform
    without a build goes on with the system package, and the setup script's
    version check is what stops it if that one is too old.

    The digest travels along and the host checks it before anything runs. The
    channel is the administrator's own SSH session to a pinned host key, so
    this proves the bytes arrived whole rather than who made them; the
    manifest check below is what ties them to this release.
    """
    chosen["platform"] = platform
    catalog = ToolCatalog(context.settings.tool_source_dir)
    try:
        if not catalog.has_managed_artifact(_IPERF3, platform):
            return StagedTools()
        artifact = catalog.select(_IPERF3, platform)
        payload = artifact.read_verified()
    except RuntimeStateError:
        # A checkout without built artifacts has no manifest. Refusing the
        # endpoint for that would also refuse one whose own iperf3 is new
        # enough; the setup's version check still stops one that is not.
        return StagedTools()
    chosen["version"] = artifact.version
    return StagedTools(
        files={_IPERF3_FILE: payload},
        arguments=[
            "--iperf3",
            f"@@STAGE@@/{_IPERF3_FILE}",
            "--iperf3-sha256",
            artifact.sha256,
            "--iperf3-version",
            artifact.version,
            "--iperf3-platform",
            artifact.platform,
        ],
    )


async def remove(context: JobContext) -> dict[str, Any]:
    """Take an endpoint back off - as far as this platform can reach.

    The order is the only one that does not strand anything: the probes lose
    the credentials first, then the endpoint stops accepting them, then the
    access that did the work removes itself, and the record goes last. Reversed,
    a failure halfway would leave probes measuring against a host that no longer
    answers, with no way left to tell them.

    Each step tolerates a host that has already gone. An endpoint somebody
    decommissioned last week still has a record here, and refusing to clean that
    up because the machine is unreachable would be a record nobody can ever
    remove.
    """
    payload = context.payload
    name: str = payload["name"]
    host: str = payload["host"]
    ssh_port: int = int(payload.get("ssh_port") or 22)
    endpoint = context.runtime.read_iperf_endpoint(name)
    managed = bool(payload.get("managed")) and endpoint.managed
    probes: list[str] = list(payload.get("probes") or [])
    sensors: list[str] = list(payload.get("sensors") or [])

    outcome: dict[str, Any] = {
        "endpoint": name,
        "revoked_from": [],
        "endpoint_removed": False,
        "access_removed": False,
    }

    # --- 1. The probes -------------------------------------------------------
    await context.step("revoke_profiles")
    for probe in probes:
        try:
            inventory = context.runtime.read_probe(probe)
        except Exception:
            await context.log(
                "jobs.iperf.probe_skipped",
                level=LogLevel.WARNING,
                params={"endpoint": name, "probe": probe},
            )
            continue
        connection = _probe_connection(probe, inventory)
        removed = False
        for sensor in sensors:
            try:
                await context.helper.remove_profile(connection, sensor, name)
                # "default" goes with it, always. Either it was this endpoint's
                # alias and would now name a host that no longer answers, or a
                # second endpoint had already left it without a meaning. It
                # comes back on the next rollout if one endpoint is left alone.
                await context.helper.remove_profile(
                    connection, sensor, deploy_sensor.DEFAULT_PROFILE
                )
                removed = True
            except Exception:
                # One sensor on one probe that did not let go is not a reason
                # to keep the endpoint. It is a reason to say so.
                await context.log(
                    "jobs.iperf.profile_kept",
                    level=LogLevel.WARNING,
                    params={"endpoint": name, "probe": probe, "sensor": sensor},
                )
        context.runtime.forget_iperf(probe, name)
        if removed:
            outcome["revoked_from"].append(probe)
            await context.log(
                "jobs.iperf.profile_revoked",
                params={"endpoint": name, "probe": probe},
            )

    # --- 2. The endpoint -----------------------------------------------------
    # Only for one this platform set up. A host somebody else operates was
    # never ours to change, and the record here is the whole of what we have.
    await context.step("remove_endpoint")
    connection_to_endpoint = None
    if managed:
        connection_to_endpoint = EndpointConnection(name=name, host=host, port=ssh_port)
        try:
            await context.endpoints.endpoint_remove(connection_to_endpoint)
            outcome["endpoint_removed"] = True
            await context.log(
                "jobs.iperf.endpoint_removed", params={"endpoint": name, "host": host}
            )
        except Exception as exc:
            await context.log(
                "jobs.iperf.endpoint_unreachable",
                level=LogLevel.WARNING,
                params={"endpoint": name, "host": host},
                raw=technical_details(exc),
            )
    else:
        await context.log(
            "jobs.iperf.unmanaged_left_alone", params={"endpoint": name, "host": host}
        )

    # --- 3. The access itself ------------------------------------------------
    # The last thing the channel does is take itself away.
    await context.step("remove_access")
    if connection_to_endpoint is not None:
        try:
            await context.endpoints.unenroll(connection_to_endpoint)
            outcome["access_removed"] = True
            await context.log(
                "jobs.iperf.access_removed", params={"endpoint": name, "host": host}
            )
        except Exception as exc:
            await context.log(
                "jobs.iperf.access_kept",
                level=LogLevel.WARNING,
                params={"endpoint": name, "host": host},
                raw=technical_details(exc),
            )

    # --- 4. The record -------------------------------------------------------
    await context.step("forget_record")
    context.runtime.remove_iperf_record(name)
    if endpoint.managed:
        known_hosts.forget(context.settings.ssh_known_hosts_path, host, ssh_port)
    await context.log("jobs.iperf.forgotten", params={"endpoint": name, "host": host})
    return outcome


async def rotate(context: JobContext) -> dict[str, Any]:
    """Give the endpoint a new password and carry it to the probes.

    One request on the endpoint - endpoint-setup is idempotent and always
    leaves it holding exactly what was just sent - and then the probes that
    measure against it, which would otherwise be locked out by the very change
    that was meant to be routine.
    """
    payload = context.payload
    name: str = payload["name"]
    host: str = payload["host"]
    ssh_port: int = int(payload.get("ssh_port") or 22)
    iperf_port: int = int(payload.get("iperf_port") or 5201)
    username: str = payload.get("username") or "prtg-probe"

    await context.step("set_password")
    endpoint = context.runtime.read_iperf_endpoint(name)
    if not endpoint.managed or (
        endpoint.host,
        endpoint.ssh_port,
        endpoint.port,
        endpoint.username,
    ) != (host, ssh_port, iperf_port, username):
        raise IperfAccessUnverifiedError()
    connection = EndpointConnection(name=name, host=host, port=ssh_port)
    password = secrets.token_hex(PASSWORD_BYTES)
    await context.endpoints.endpoint_setup(
        connection, username=username, port=iperf_port, password=password
    )
    await context.log(
        "jobs.iperf.password_set", params={"endpoint": name, "host": host}
    )

    # The stored public key is deliberately not replaced: the key pair on the
    # endpoint is untouched by a credential change, and writing nothing over it
    # would cost every probe the ability to encrypt what it sends.
    await context.step("update_record")
    context.runtime.write_iperf_record(
        name=name,
        host=host,
        port=iperf_port,
        username=username,
        password=password,
        public_key_pem=None,
        managed=True,
        ssh_port=ssh_port,
    )

    # Every probe that holds this endpoint is locked out from the moment above
    # until it has the new password. That makes this not a convenience but the
    # repair of the state the rotation just created.
    await context.step("refresh_probes")
    refreshed, _ = await _redeploy_profiles(context, name, payload)
    await context.log(
        "jobs.iperf.rotated",
        params={"endpoint": name, "probes": str(len(refreshed))},
    )
    return {"endpoint": name, "refreshed": refreshed}


async def update_foreign_credentials(context: JobContext) -> dict[str, Any]:
    """Store a foreign operator's new password and refresh current holders.

    There is deliberately no call through ``context.endpoints`` here. The far
    side is operated elsewhere and has already changed; this platform owns only
    its protected runtime copy and the profiles derived from it.
    """
    name: str = context.payload["name"]
    password = context.secrets.get("iperf_password")
    if not password:
        raise RuntimeStateError(
            params={"endpoint": name},
            details="the replacement password is no longer available; submit it again",
        )

    endpoint = context.runtime.read_iperf_endpoint(name)
    if endpoint.takeover_required:
        raise IperfAccessUnverifiedError()
    if endpoint.managed:
        raise RuntimeStateError(
            params={"endpoint": name},
            details="the endpoint is now managed here; rotate its password instead",
        )
    if not endpoint.username or not endpoint.has_public_key:
        raise RuntimeStateError(
            params={"endpoint": name},
            details="the endpoint no longer has an authenticated credential set",
        )

    # The API snapshot is useful in the queued job description, but not for
    # execution. A deploy or revoke queued before this job can change the set
    # before the endpoint lock is acquired.
    holders = sorted(
        probe.nats_username
        for probe in context.runtime.read_all_probes()
        if name in probe.known_iperf_endpoints
    )
    refresh_payload = {**context.payload, "probes": holders}

    await context.step("update_record")
    context.runtime.write_iperf_record(
        name=name,
        host=endpoint.host,
        port=endpoint.port,
        username=endpoint.username,
        password=password,
        # None means preserve the existing PEM file. It is the endpoint's
        # encryption key and does not change with its measurement password.
        public_key_pem=None,
        managed=False,
        ssh_port=endpoint.ssh_port,
        kind=endpoint.kind,
    )
    await context.log(
        "jobs.iperf.foreign_credentials_stored",
        params={
            "endpoint": name,
            "probes": str(len(holders)),
        },
    )

    await context.step("refresh_probes")
    succeeded, failed = await _redeploy_profiles(context, name, refresh_payload)
    return {"endpoint": name, "succeeded": succeeded, "failed": failed}


async def deploy(context: JobContext) -> dict[str, Any]:
    """Hand one endpoint's credentials to the probes that were named.

    The counterpart of "iperf-server deploy NAME USER" on the command line, and
    the reason the interface has one at all: without it the only way to widen
    what a probe holds was to roll the whole sensor out again, and the only way
    to narrow it was a terminal.

    The profile carries the whole measurement path, so a probe that receives it
    can be pointed at this endpoint with "--profile NAME" and nothing else.
    """
    name: str = context.payload["name"]
    probes: list[str] = list(context.payload.get("probes") or [])
    sensors: list[str] = list(context.payload.get("sensors") or [])

    await context.step("resolve_targets")
    content = endpoint_profile_content(context.runtime, name)
    await context.log(
        "jobs.iperf.targets", params={"endpoint": name, "probes": str(len(probes))}
    )

    await context.step("deploy_profiles")
    # "succeeded" rather than a name of its own: the runner reads that key to
    # tell a rollout that lost one probe from one that reached none, and a
    # deployment naming its list differently was counted as a total failure
    # however many probes it had reached.
    succeeded: list[str] = []
    failed: list[dict[str, str]] = []
    for probe in probes:
        try:
            inventory = context.runtime.read_probe(probe)
            connection = _probe_connection(probe, inventory)
            for sensor in sensors:
                await context.helper.write_profile(connection, sensor, name, content)
            # Before the alias, so that it sees the endpoint this probe now
            # holds - it is derived from the assignment, not from the payload.
            context.runtime.remember_iperf(probe, name)
            for sensor in sensors:
                await sync_default_profile(context, connection, sensor, probe)
            succeeded.append(probe)
            await context.log(
                "jobs.iperf.profile_deployed",
                params={"probe": probe, "endpoint": name},
                target=probe,
            )
        except Exception as exc:
            # Named rather than raised: one unreachable probe is not a reason to
            # abandon the rest, and it is exactly what has to be reported.
            failed.append({"probe": probe, "details": technical_details(exc)})
            await context.log(
                "jobs.iperf.probe_not_reached",
                level=LogLevel.WARNING,
                params={"probe": probe, "endpoint": name},
                target=probe,
                raw=technical_details(exc),
            )
    return {"endpoint": name, "succeeded": succeeded, "failed": failed}


async def revoke(context: JobContext) -> dict[str, Any]:
    """Take one endpoint's credentials off the probes that were named.

    Removal is the half that has to succeed even when the probe is gone, so a
    probe that cannot be reached still loses its assignment here. The record
    would otherwise claim a probe holds credentials nobody can take away, and
    the next sensor rollout would deploy them again from that claim.
    """
    name: str = context.payload["name"]
    probes: list[str] = list(context.payload.get("probes") or [])
    sensors: list[str] = list(context.payload.get("sensors") or [])

    await context.step("resolve_targets")
    await context.log(
        "jobs.iperf.targets", params={"endpoint": name, "probes": str(len(probes))}
    )

    await context.step("revoke_profiles")
    revoked: list[str] = []
    for probe in probes:
        try:
            inventory = context.runtime.read_probe(probe)
            connection = _probe_connection(probe, inventory)
            for sensor in sensors:
                await context.helper.remove_profile(connection, sensor, name)
            context.runtime.forget_iperf(probe, name)
            for sensor in sensors:
                await sync_default_profile(context, connection, sensor, probe)
            revoked.append(probe)
            await context.log(
                "jobs.iperf.profile_revoked",
                params={"endpoint": name, "probe": probe},
                target=probe,
            )
        except Exception as exc:
            context.runtime.forget_iperf(probe, name)
            await context.log(
                "jobs.iperf.profile_kept_on_probe",
                level=LogLevel.WARNING,
                params={"endpoint": name, "probe": probe},
                target=probe,
                raw=technical_details(exc),
            )
    return {"endpoint": name, "revoked_from": revoked}


# --- Bits --------------------------------------------------------------------


def _credentials_from(context: JobContext) -> AdminCredentials:
    """The one-time sign-in, from the values handed over out of band.

    They are in context.secrets and nowhere else - not in the payload, which is
    a database row, and not in the log.
    """
    given = context.secrets
    username = given.get("admin_username")
    if not username:
        raise RuntimeStateError(
            details="no administrator credentials were handed to this job; "
            "it cannot sign in to install the access"
        )
    return AdminCredentials(
        username=username,
        password=given.get("admin_password") or None,
        private_key=given.get("admin_private_key") or None,
        key_passphrase=given.get("admin_key_passphrase") or None,
        sudo_password=given.get("sudo_password") or None,
    )


def _asset_text(context: JobContext, name: str) -> str:
    relative = IPERF_ASSETS[name]
    path = context.settings.asset_dir / relative
    if not path.is_file():
        raise RuntimeStateError(
            params={"path": str(path)}, details=f"asset is missing: {name}"
        )
    return path.read_text(encoding="utf-8")


def _probe_connection(probe: str, inventory: ProbeInventory) -> ProbeConnection:
    return ProbeConnection.for_probe(inventory)


async def _redeploy_profiles(
    context: JobContext, name: str, payload: dict[str, Any]
) -> tuple[list[str], list[dict[str, str]]]:
    """Write the new credentials to every probe that holds this endpoint.

    "default" is refreshed along with the profile under the endpoint's own
    name. On an installation with one endpoint that alias is the profile the
    sensors actually use - it is what makes --profile unnecessary - so leaving
    it on the old password would lock out exactly the probes a rotation is
    meant to keep running, and do it silently.
    """
    probes: list[str] = list(payload.get("probes") or [])
    sensors: list[str] = list(payload.get("sensors") or [])
    content = endpoint_profile_content(context.runtime, name)
    refreshed: list[str] = []
    failed: list[dict[str, str]] = []

    for probe in probes:
        try:
            inventory = context.runtime.read_probe(probe)
            connection = _probe_connection(probe, inventory)
            for sensor in sensors:
                await context.helper.write_profile(connection, sensor, name, content)
                await sync_default_profile(context, connection, sensor, probe)
            refreshed.append(probe)
            await context.log(
                "jobs.iperf.profile_deployed",
                params={"probe": probe, "endpoint": name},
                target=probe,
            )
        except Exception as exc:
            # Named rather than raised: one unreachable probe must not undo a
            # rotation the endpoint has already accepted, and the probe that
            # missed it is exactly what an operator has to be told.
            details = _redact_profile_secrets(technical_details(exc), content)
            failed.append({"probe": probe, "details": details})
            await context.log(
                "jobs.iperf.probe_locked_out",
                level=LogLevel.WARNING,
                params={"probe": probe, "endpoint": name},
                target=probe,
                raw=details,
            )
    return refreshed, failed


def _redact_profile_secrets(details: str, content: str) -> str:
    """Remove values a helper could have echoed from the profile it received."""
    for line in content.splitlines():
        key, separator, value = line.partition("=")
        if separator and value and is_secret_key(key):
            details = details.replace(value, MASK)
    return redact_text(details)
