"""Finishing an enrolment the host started.

The host has already installed the restricted management access and reported
its SSH host keys. What is left is everything the platform owns: pinning those
keys, creating the NATS account, writing the inventory, and configuring the
probe over the channel that was just installed.

The order matters and is the same order the shell tooling used. Nothing is
written to the inventory until the management channel has actually answered -
an inventory entry for a probe that cannot be reached is worse than no entry,
because everything downstream believes it.

An invitation for prtgmpprobe 4.x takes the same steps with three
differences: no NATS account, because 4.x never connects to NATS; a host that
already runs a 3.x probe is turned away before the inventory, because a new
4.x identity would orphan the probe PRTG knows; and the configuration step
provisions 4.x through the helper - checked against the PRTG core first,
exactly as the move from 3.x is - instead of writing config.yaml.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.core.errors import (
    HostAlreadyEnrolledError,
    ProbeMpp3ConfigLeftError,
    ProbePackageMissingError,
    ProbeRunsMpp3Error,
    RuntimeStateError,
)
from app.domain import probe_config
from app.domain.enums import LogLevel, ServiceState
from app.domain.models import ObservedProbeState, parse_probe_info, probe_id_of_identity
from app.infrastructure import known_hosts
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.overlay import (
    OverlayRuntime,
    validate_mode,
    validate_public_key,
)
from app.infrastructure.probe_helper import HelperResponse, ProbeConnection
from app.infrastructure.probe_helper.protocol import normalise_optional
from app.services.mpp4 import require_core_target
from app.services.probes import ProbeService
from app.services.provisioning import ProvisioningService
from app.workers.context import JobContext
from app.workers.handlers import probe_lifecycle, return_channel, trusted_cas
from app.workers.handlers.deploy_sensor import ensure_current_helper

_COMMON_STEPS = (
    "pin_host_key",
    "ensure_account",
    "verify_access",
    "write_inventory",
    "install_ca",
)
ENROLL_STEPS = (*_COMMON_STEPS, return_channel.STEP, "configure")
MPP4_ENROLL_STEPS = (*_COMMON_STEPS, "configure", return_channel.STEP)
ENROLL_JOB_TYPE = "probe.enroll"


def _drop_reservation(overlay: OverlayRuntime, token_id: str) -> None:
    """Give back the peer reserved for an invitation, hub included."""
    if overlay.drop_pending_peer(token_id) and overlay.has_hub_key():
        overlay.write_hub_config()


async def _record_overlay_peer(context: JobContext, username: str) -> None:
    """Write the peer the bootstrap already built on the probe.

    The probe brought its own tunnel up from the script it was handed and
    reported the public half of its key, so all that is left here is to write
    it down and re-render the hub. A probe that could not join says so by
    reporting no key, and is enrolled with one path instead of two.
    """
    address = context.payload.get("overlay_address")
    public_key = context.payload.get("overlay_public_key")
    overlay = OverlayRuntime(context.settings)
    token_id = str(context.payload.get("invitation_id") or "")
    if not address or not public_key:
        # An enrolment over the tunnel that reports no key contradicts itself:
        # the probe reached this platform, so the tunnel it was handed came up.
        # The reservation goes either way - leaving a key behind for a peer
        # nobody will use is the one outcome worth refusing.
        if token_id and context.payload.get("overlay_bootstrap"):
            _drop_reservation(overlay, token_id)
        return
    mode = str(context.payload.get("overlay_mode") or "auto")
    reported = validate_public_key(str(public_key))

    # The probe was handed a key, so it has to report that one back. A
    # different key means it generated its own - an older helper, or a probe
    # that had been enrolled before - and the hub would now hold a peer the
    # probe does not answer as. Say so rather than write it down.
    reserved = overlay.read_pending_peer(token_id) if token_id else None
    if reserved is not None and reserved.public_key != reported:
        raise RuntimeStateError(
            params={"probe": username},
            details=(
                "the probe reported a different overlay key than the one it "
                "was given; issue a new invitation for it"
            ),
        )

    context.runtime.write_probe_overlay(
        username,
        address=str(address),
        public_key=reported,
        mode=validate_mode(mode),
    )
    # After the inventory, never before: from here the peer is rendered from
    # the probe, and dropping the reservation first would take it out of the
    # hub for as long as the write takes - on the very tunnel this callback
    # arrived over.
    if token_id:
        overlay.drop_pending_peer(token_id)
    overlay.write_hub_config()
    await context.log(
        "jobs.overlay.attached",
        params={"probe": username, "address": str(address), "mode": mode},
        target=username,
    )


async def _record_nats_host_override(context: JobContext, username: str) -> None:
    """Point an outpost at the address, because the name is a dead end there.

    A site with no route to this platform has no name server that knows
    NATS_FQDN either, so the probe would be configured with something it can
    never resolve - tunnel or no tunnel. NATS_HOST_IP is what it uses instead,
    and the server certificate carries that address as a SAN, so the name is
    the only thing given up.
    """
    if not context.payload.get("overlay_bootstrap") or _enrols_mpp4(context):
        return
    host_ip = context.runtime.site_settings().nats_host_ip
    if not host_ip:
        raise RuntimeStateError(
            details=(
                "NATS_HOST_IP is not configured, so this probe has no usable "
                "address for NATS"
            )
        )
    context.runtime.write_probe_nats_host(username, host_ip)
    await context.log(
        "jobs.probe.nats_host_pinned",
        params={"probe": username, "host": host_ip},
        target=username,
    )


async def enroll(context: JobContext) -> dict[str, Any]:
    """Take over from the bootstrap script and finish the job."""
    created: dict[str, Any] = {
        "pinned_host_key": False,
        "created_account": False,
        "wrote_inventory": False,
    }
    try:
        return await _enroll(context, created)
    except Exception:
        # What this run left behind, said out loud. The runner keeps a result
        # only for a job that succeeded, so without this line a failure half
        # way through is an operator guessing which of these three happened -
        # and each has its own way back (delete the credential, forget the
        # host key, remove the probe).
        await context.log(
            "jobs.probe.enroll_incomplete",
            level=LogLevel.WARNING,
            params={key: str(value).lower() for key, value in created.items()},
        )
        raise


async def _enroll(context: JobContext, created: dict[str, Any]) -> dict[str, Any]:
    payload = context.payload
    username: str = payload["nats_username"]
    host: str = payload["host"]
    port: int = int(payload.get("ssh_port") or 22)
    reported_keys: list[str] = list(payload.get("host_keys") or [])
    mpp4 = _enrols_mpp4(context)

    # Checked again here, not only when the invitation was created. The
    # address may have come from the callback rather than the operator, and
    # the inventory may have gained an entry in between.
    #
    # Two entries for one host share a management access - it belongs to the
    # host, not to the entry - so retiring either one revokes it for both and
    # leaves the survivor unreachable while still connected to NATS.
    claimed = context.runtime.probe_username_for_host(host, excluding=username)
    if claimed:
        raise HostAlreadyEnrolledError(
            params={"host": host, "probe": claimed},
            details=f"{host} is already enrolled as {claimed}",
        )

    # --- 1. Pin what the host reported -------------------------------------
    # Before anything else: every step after this one talks to that host, and
    # this is what decides it is the right one.
    await context.step("pin_host_key")
    keys = tuple(
        key
        for key in (known_hosts.HostKey.parse(line) for line in reported_keys)
        if key
    )
    if not keys:
        raise RuntimeStateError(
            params={"host": host}, details="the host reported no usable SSH host keys"
        )
    written = known_hosts.pin(context.settings.ssh_known_hosts_path, host, port, keys)
    created["pinned_host_key"] = bool(written)
    await context.log(
        "jobs.probe.host_key_pinned",
        params={
            "host": host,
            "fingerprints": ", ".join(key.fingerprint for key in (written or keys)),
            "new": str(bool(written)).lower(),
        },
    )

    # --- 2. The NATS account -----------------------------------------------
    await context.step("ensure_account")
    nats = NatsRuntime(context.settings)
    provisioning = ProvisioningService(context.settings, context.docker)
    if mpp4:
        # 4.x dials the PRTG core and never NATS. An account nobody uses is
        # a credential to rotate and to leak for nothing; a probe re-enrolled
        # from 3.x keeps the one it has until it is retired.
        await context.log(
            "jobs.probe.account_not_needed", params={"username": username}
        )
    elif nats.account_exists(username):
        await context.log("jobs.probe.account_exists", params={"username": username})
    else:
        await provisioning.create_account(username)
        created["created_account"] = True
        await context.log("jobs.probe.account_created", params={"username": username})

    # --- 3. Does the management channel answer? -----------------------------
    # The inventory is written only after this. The shell tooling refused to
    # leave an entry behind for a probe it could not reach, and so does this.
    await context.step("verify_access")
    connection = ProbeConnection(nats_username=username, host=host, port=port)
    response = await context.helper.probe_info(connection)
    observed = parse_probe_info(username, response, _now())
    await context.log(
        "jobs.probe.access_verified",
        params={
            "host": host,
            "package": observed.package_version or "none",
            "service": (observed.service.value if observed.service else "unknown"),
        },
    )
    # Stopped here rather than four steps later in the configuration, which is
    # where it used to surface as a refused request. Nothing is in the
    # inventory yet, so an operator who has to start over is not cleaning up
    # after this run first. The bootstrap's own words carry the reason the
    # package never made it, which is otherwise lost by the time it matters.
    if mpp4:
        _require_mpp4_host(context, username, observed)
    else:
        probe_config.require_nats_package(
            username,
            observed.package_version,
            details=payload.get("package_error") or None,
        )

    # --- 4. The inventory ---------------------------------------------------
    await context.step("write_inventory")
    probe_name: str = payload.get("probe_name") or probe_config.default_probe_name(host)
    # The return channel needs a management address now. Record only an
    # existing identity here: a new id, key or name belongs to the commit.
    # The CLI can start a rotation outside the job queue, so check for its
    # pending id under the same lock as the inventory write.
    with context.runtime.configuration_lock(username):
        existing = (
            context.runtime.read_probe(username)
            if username in context.runtime.list_probe_usernames()
            else None
        )
        if existing and existing.pending_transaction:
            raise RuntimeStateError(
                details="resolve the pending configuration before re-enrolment"
            )
        context.runtime.write_probe_inventory(
            nats_username=username,
            ssh_host=host,
            ssh_port=port,
            probe_id=(existing and existing.probe_id) or observed.probe_id or "",
            access_key=context.runtime.read_access_key(username)
            or normalise_optional(response.value("access_key"))
            or "",
            probe_name=(existing and existing.probe_name) or observed.probe_name or "",
        )
    created["wrote_inventory"] = True
    await _record_overlay_peer(context, username)
    await _record_nats_host_override(context, username)

    # --- 5. The CA ----------------------------------------------------------
    # The bootstrap script already installed it; this proves it over the
    # management channel rather than trusting the report.
    await context.step("install_ca")
    ca_path = context.settings.cert_dir / "ca.pem"
    if not ca_path.is_file():
        raise RuntimeStateError(details="CA is missing; initialise the runtime first")
    await context.helper.install_ca(connection, ca_path.read_text(encoding="utf-8"))
    await context.log("jobs.probe.ca_installed", params={"probe": username})
    # Before the probe software starts for the first time, so that it finds
    # them. A probe enrolled again keeps its own assignment: somebody may have
    # taken one of them off it on purpose.
    if existing is None:
        await trusted_cas.install_on_new_probe(context, connection, username)

    # The channel socket needs the MPP service group and UID. The bootstrap
    # installs 3.x, but on 4.x only mpp-provision installs the package.
    provisioned: dict[str, Any] = {}
    if mpp4:
        await context.step("configure")
        provisioned = await _provision_mpp4(
            context, username, connection, response, probe_name=probe_name
        )

    await context.step(return_channel.STEP)
    await return_channel.install_return_channel(context, username, connection)

    if mpp4:
        enrolled_name = str(provisioned.pop("probe_name"))
    else:
        await context.step("configure")
        configured = await probe_lifecycle.run_config_transaction(
            context, username, probe_name=probe_name
        )
        enrolled_name = configured["probe_name"]
    # Only the commit writes the name, and it may differ from the one asked for.
    await context.log(
        "jobs.probe.inventory_written",
        params={"username": username, "probe_name": enrolled_name},
    )
    await context.log(
        "jobs.probe.enrolled", params={"username": username, "host": host}
    )

    return {
        **created,
        "nats_username": username,
        "host": host,
        "probe_name": enrolled_name,
        # A 4.x probe has an access token instead, in "identity".
        "access_key_available": not mpp4,
        "mpp_major": 4 if mpp4 else 3,
        **provisioned,
    }


def _enrols_mpp4(context: JobContext) -> bool:
    return int(context.payload.get("mpp_major") or 3) >= 4


def _require_mpp4_host(
    context: JobContext, username: str, observed: ObservedProbeState
) -> None:
    """Turn a host away before the inventory when 4.x cannot go on it.

    The helper refuses the same cases, but only in the configuration step,
    after the inventory and the CA - an operator would
    then clean up an entry for a probe that was never going to work.
    """
    error = context.payload.get("package_error")
    if error:
        # The bootstrap refused the system, or could not register the Paessler
        # repository or find a 4.x for this architecture in it - so there is
        # nothing to install 4.x from. Its own words say why.
        raise ProbePackageMissingError(params={"probe": username}, details=error)
    # A 3.x probe is recognised by its configuration as much as by its id:
    # the helper refuses on config.yaml alone, and this has to refuse first.
    has_3x_config = observed.config_path is not None and observed.config_path.endswith(
        "config.yaml"
    )
    version = observed.package_version
    if version and not probe_config.dials_core(version):
        if observed.probe_id or has_3x_config:
            raise ProbeRunsMpp3Error(
                params={"probe": username, "version": version},
                details=(
                    f"prtgmpprobe {version} already runs here as a 3.x probe; "
                    "enrol it with 3.x and move it to 4.x, which keeps its "
                    "probe id"
                ),
            )
    elif has_3x_config and not observed.prtg_identity:
        # 4.x installed but not configured, or no package at all, beside a 3.x
        # configuration that still holds a probe id PRTG may list. A fresh
        # identity would orphan that probe; the move finishes it with the id.
        raise ProbeMpp3ConfigLeftError(
            params={"probe": username},
            details=(
                "the 3.x configuration is still on this host and holds its "
                "probe id; move the probe to 4.x from the probe list, which "
                "keeps that id"
            ),
        )
    # Checked here too, not only when the invitation was made: the core may
    # have been removed from the settings since.
    require_core_target(
        context.settings, tunnel_only=context.payload.get("overlay_mode") == "on"
    )


async def _provision_mpp4(
    context: JobContext,
    username: str,
    connection: ProbeConnection,
    info: HelperResponse,
    *,
    probe_name: str,
) -> dict[str, Any]:
    """Install and provision 4.x and hand back the access token for PRTG.

    The same request shape as the move from 3.x (mpp-migrate), with no probe
    id to keep. The name is resolved once, the way the 3.x configuration step
    resolves it - the invitation's, else the inventory's, else one from the
    host - and that one name goes to probe-admin-tool and into the inventory.
    A probe already on 4.x keeps the name it was provisioned with; the
    helper does not touch it, so the inventory takes the one it reports. A
    probe whose package or service does not come up is not a failure here
    either: until its token is in PRTG it is refused and restarted, which the
    log says.
    """
    target = require_core_target(
        context.settings, tunnel_only=context.payload.get("overlay_mode") == "on"
    )
    inventory = context.runtime.read_probe(username)
    resolved_name = (
        probe_name
        or inventory.probe_name
        or probe_config.default_probe_name(inventory.ssh_host)
    )
    await ensure_current_helper(context, connection, username, info)
    await context.log(
        "jobs.probe.mpp_provision_target",
        params={
            "probe": username,
            "address": target.address,
            "server_name": target.server_name or "-",
        },
    )
    response = await context.helper.mpp_provision(
        connection,
        address=target.address,
        server_name=target.server_name,
        probe_name=resolved_name,
        ca_pem=target.ca_pem,
        finish_pending=bool(context.payload.get("finish_pending")),
    )
    fields = response.header_fields
    state = fields.get("state", "")
    after = fields.get("to", "unknown")
    protocol = fields.get("protocol", "unknown")
    via = fields.get("via", "direct")
    # Not a secret: the probe id and the public half of its key, and the one
    # thing the operator copies into PRTG. Named so the redaction, which
    # masks anything called a token, leaves it readable in the log.
    identity = response.value("access_token") or "none"
    if state == "current":
        await context.log(
            "jobs.probe.mpp_provision_current",
            params={"probe": username, "version": after},
            raw=response.raw,
        )
    else:
        await context.log(
            "jobs.probe.mpp_provisioned",
            params={
                "probe": username,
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

    probes = ProbeService(
        context.db,
        context.settings,
        context.runtime,
        context.helper,
        context.catalog,
    )
    observed = await probes.refresh_observed_state(username)
    enrolled_name = resolved_name
    if state == "current" and observed.probe_name:
        enrolled_name = observed.probe_name

    # The inventory holds no new identity before this point - as on 3.x, the
    # step that configures the probe writes it. probe-admin-tool chose the id,
    # and that is the one PRTG lists, so the inventory takes it from the token.
    with context.runtime.configuration_lock(username):
        inventory = context.runtime.read_probe(username)
        # No access key is made up: 4.x has none, and one in the inventory
        # would be offered for PRTG next to the token. A key a 3.x past left
        # behind stays where it is.
        context.runtime.confirm_probe_configuration(
            username,
            probe_id=probe_id_of_identity(identity) or inventory.probe_id or "",
            access_key=context.runtime.read_access_key(username) or "",
            probe_name=enrolled_name,
        )
    if observed.service is not ServiceState.ACTIVE:
        await context.log(
            "jobs.probe.mpp_waiting_for_token",
            level=LogLevel.WARNING,
            params={"probe": username},
        )
    return {
        "probe_name": enrolled_name,
        "package_version": observed.package_version,
        "protocol": protocol,
        "via": via,
        "identity": identity,
        "service": observed.service.value,
    }


def _now() -> datetime:
    return datetime.now(UTC)
