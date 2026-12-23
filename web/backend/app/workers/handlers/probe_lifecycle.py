"""Configure, reconcile, and retire probes - the lifecycle jobs.

These replace the retired manage-probes configure/apply/unenroll paths. The
probe-side transaction protocol does the heavy lifting; the handlers decide
what goes into it and report each step.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from datetime import UTC, datetime
from typing import Any, Protocol

from app.core.errors import (
    ConflictError,
    ProbeHelperOutdatedError,
    ProbeProtocolError,
    ProbeRejectedError,
    ProbeUnreachableError,
    RuntimeStateError,
    technical_details,
)
from app.domain import probe_config
from app.domain.enums import CertificateKind, LogLevel
from app.domain.models import (
    DesiredProbeState,
    parse_probe_info,
    parse_sensor_list,
)
from app.domain.reconciliation import build_plan, find_deviations
from app.infrastructure.certificates import read_certificate
from app.infrastructure.docker import DockerAdapter
from app.infrastructure.nats import NatsMonitoringClient
from app.infrastructure.nats_runtime import NatsRuntime, generate_password
from app.infrastructure.overlay import OverlayRuntime
from app.infrastructure.probe_helper import ProbeConnection
from app.infrastructure.probe_helper.protocol import (
    CONFIG_RECOVERY_VERSION,
    normalise_optional,
)
from app.infrastructure.trusted_cas import TrustedCaStore
from app.services.provisioning import ProvisioningService
from app.services.trusted_cas import trusted_ca_assignment
from app.workers.context import JobContext
from app.workers.handlers import deploy_sensor as deploy_sensor_handler
from app.workers.handlers import sensor_actions, trusted_cas
from app.workers.handlers.fanout import over_targets, targets
from app.workers.handlers.return_channel import ChannelContext

CONFIGURE_STEPS: tuple[str, ...] = (
    "resolve_identity",
    "render_config",
    "stage_files",
    "activate",
    "verify",
    "commit",
)
CONFIGURE_JOB_TYPE = "probe.configure"

RECONCILE_STEPS: tuple[str, ...] = ("plan", "apply", "verify")
RECONCILE_JOB_TYPE = "probe.reconcile"

UNENROLL_STEPS: tuple[str, ...] = ("revoke_access", "remove_inventory")
UNENROLL_JOB_TYPE = "probe.unenroll"

# The optional parts of a retirement. Each one is a step only when it was
# asked for, so the progress display never shows work that will not happen.
REMOVE_SENSORS_STEP = "remove_sensors"
UNINSTALL_MPP_STEP = "uninstall_mpp"
DELETE_ACCOUNT_STEP = "delete_account"

ROTATE_STEPS: tuple[str, ...] = ("rotate_server", "reconfigure_probe", "verify")
ROTATE_JOB_TYPE = "credential.rotate"


def _connection(context: JobContext, username: str) -> ProbeConnection:
    inventory = context.runtime.read_probe(username)
    return ProbeConnection.for_probe(inventory)


class ConfigurationContext(ChannelContext, Protocol):
    @property
    def docker(self) -> DockerAdapter: ...

    async def step(self, name: str) -> None: ...

    async def log(
        self,
        code: str,
        *,
        level: LogLevel = LogLevel.INFO,
        params: dict[str, Any] | None = None,
        target: str | None = None,
        raw: str | None = None,
    ) -> None: ...


async def _recover_configuration(
    context: ConfigurationContext,
    connection: ProbeConnection,
    transaction: str,
    *,
    receipts: bool,
    no_active_means_unstaged: bool,
) -> str | None:
    """Return only a matching commit receipt, never infer it from a missing id.

    ``no_active_means_unstaged`` is true only inside the attempt that chose
    the id, while the helper has not confirmed staging it. A pending id read
    from the inventory may already be staged, activated or committed, and the
    helper may no longer know it - after a restart, or because a helper older
    than 26 staged it without a record - so ``no-active`` proves nothing there.
    """
    username = connection.nats_username
    if not re.fullmatch(r"web-[0-9a-f]{16}", transaction):
        raise ConflictError(
            details="a configuration transaction is pending outside the platform"
        )
    rotation = NatsRuntime(context.settings).has_rotation(username, transaction)
    if rotation and not receipts:
        raise ProbeHelperOutdatedError(
            params={"probe": username, "command": "rollback recover"},
            details="a pending rotation requires configuration receipts (helper 26)",
        )
    response = await context.helper.rollback(connection, transaction, recover=receipts)
    outcome = response.raw.strip()
    if receipts:
        if outcome == f"OK committed {transaction}":
            return outcome
        if (
            outcome == f"OK no-active {transaction}"
            and no_active_means_unstaged
            and not rotation
        ):
            # A worker may have died before sending write-config. With no
            # account change and no reservation there is nothing to undo.
            context.runtime.set_pending_transaction(username, "")
            return None
    if outcome != f"OK rolled-back {transaction}":
        raise ProbeProtocolError(
            params={"command": "rollback"},
            details="unconfirmed configuration rollback",
        )
    # Never restore the old password while the probe may have committed the new one.
    if rotation:
        provisioning = ProvisioningService(context.settings, context.docker)
        await provisioning.restore_probe_rotation(username, transaction)
    context.runtime.set_pending_transaction(username, "")
    await context.log(
        "jobs.probe.config_rolled_back",
        level=LogLevel.WARNING,
        params={"probe": username},
        target=username,
    )
    return None


async def run_config_transaction(
    context: ConfigurationContext,
    username: str,
    *,
    probe_name: str | None,
    rotate: bool = False,
    verify_step: bool = False,
) -> dict[str, str]:
    with context.runtime.configuration_lock(username):
        return await _configure_locked(
            context,
            username,
            probe_name=probe_name,
            rotate=rotate,
            verify_step=verify_step,
        )


async def _configure_locked(
    context: ConfigurationContext,
    username: str,
    *,
    probe_name: str | None,
    rotate: bool,
    verify_step: bool,
) -> dict[str, str]:
    """Render the configuration and roll it out transactionally.

    The helper checks whether the service starts. Only the server can say
    whether it connected, while the probe can still roll back.
    """
    inventory = context.runtime.read_probe(username)
    if inventory.nats_username != username:
        raise ConflictError(details="probe inventory names a different NATS account")
    connection = ProbeConnection.for_probe(inventory)
    site = context.runtime.site_settings()

    await context.step("resolve_identity")
    # Asked before anything is staged, and asked here rather than trusted from
    # a caller: this is the one gate every configuration passes through, so a
    # probe without the package is turned away once instead of in four
    # handlers.
    info = await context.helper.probe_info(connection)
    observed = parse_probe_info(username, info, datetime.now(UTC))
    probe_config.require_nats_package(username, observed.package_version)
    receipts = (observed.helper_version or 0) >= CONFIG_RECOVERY_VERSION
    if rotate and not receipts:
        raise ProbeHelperOutdatedError(
            params={"probe": username, "command": "rollback recover"},
            details="credential rotation requires configuration receipts (helper 26)",
        )
    if inventory.pending_transaction and await _recover_configuration(
        context,
        connection,
        inventory.pending_transaction,
        receipts=receipts,
        no_active_means_unstaged=False,
    ):
        # A worker can die after the first commit but before persisting a
        # generated id or access key. Never generate replacements on retry.
        # A probe that reports a legacy config.toml has no id, key or name to
        # read, and cannot hold our commit either: write-config refuses to
        # stage while config.toml is active. Someone changed the probe since,
        # so the inventory cannot be trusted to describe it.
        recovered_id = observed.probe_id
        recovered_key = normalise_optional(info.value("access_key"))
        recovered_name = observed.probe_name
        if not (
            recovered_id
            and probe_config.PROBE_ID_PATTERN.fullmatch(recovered_id)
            and recovered_key
            and probe_config.ACCESS_KEY_PATTERN.fullmatch(recovered_key)
            and recovered_name
            and probe_config.PROBE_NAME_PATTERN.fullmatch(recovered_name)
            and inventory.probe_id in (None, recovered_id)
            and context.runtime.read_access_key(username) in (None, recovered_key)
        ):
            raise ConflictError(details="cannot confirm the committed probe identity")
        context.runtime.confirm_probe_configuration(
            username,
            probe_id=recovered_id,
            access_key=recovered_key,
            probe_name=recovered_name,
        )
        inventory = context.runtime.read_probe(username)
    probe_id = inventory.probe_id or probe_config.generate_probe_id()
    resolved_name = (
        probe_name
        or inventory.probe_name
        or probe_config.default_probe_name(inventory.ssh_host)
    )
    access_key = context.runtime.read_access_key(username) or (
        probe_config.default_access_key(resolved_name)
    )
    await context.log(
        "jobs.probe.identity_resolved",
        params={"probe": username, "probe_name": resolved_name},
        target=username,
    )

    await context.step("render_config")
    if not site.nats_fqdn:
        raise RuntimeStateError(details="NATS_FQDN is not configured")
    transaction = probe_config.new_transaction_id()
    values = probe_config.ProbeConfigValues(
        probe_id=probe_id,
        access_key=access_key,
        probe_name=resolved_name,
        # The probe's own answer first. An outpost enrolled over the tunnel
        # has no name server that knows NATS_FQDN, so its inventory carries
        # the address instead - see ProbeInventory.nats_host_override.
        nats_host=inventory.nats_host_override or site.nats_fqdn,
        nats_port=site.nats_port,
        nats_user=username,
        # Even a reconnect from the previous process must not prove that the
        # candidate worked. Only this file carries the new NATS client name.
        client_name=f"{probe_config.DEFAULT_CLIENT_NAME}-{transaction}",
        nats_password=(
            generate_password()
            if rotate
            else NatsRuntime(context.settings).read_password(username)
        ),
    )
    rendered = probe_config.render_probe_config(
        context.settings.template_dir / "mpprobe-config.yaml.template",
        values,
    )
    await context.log(
        "jobs.probe.config_rendered", params={"probe": username}, target=username
    )

    # The inventory records the pending transaction first, so a crash between
    # here and commit leaves a visible trace instead of a mystery.
    await context.step("stage_files")
    context.runtime.set_pending_transaction(username, transaction)
    staged = False
    committing = False
    receipt: str | None
    try:
        try:
            response = await context.helper.write_config(
                connection, transaction, rendered
            )
        except (ProbeRejectedError, ProbeUnreachableError):
            # A refusal or a failed connect cannot have activated our candidate.
            context.runtime.set_pending_transaction(username, "")
            raise
        if response.raw.strip() != f"OK staged-config {transaction}":
            raise ProbeProtocolError(
                params={"command": "write-config"}, details="unexpected staging receipt"
            )
        staged = True
        if rotate:
            provisioning = ProvisioningService(context.settings, context.docker)
            await provisioning.rotate_for_probe(
                username, transaction, values.nats_password
            )
            await context.log(
                "jobs.credential.rotated_server", params={"probe": username}
            )
            await context.step("reconfigure_probe")
        await context.log(
            "jobs.probe.config_staged", params={"probe": username}, target=username
        )

        # Said before the step rather than after it, because this is the one
        # that can sit there. Where the NATS account changed, the running
        # process holds on to a connection the server no longer accepts and
        # ignores SIGTERM while it retries; systemd then spends its full stop
        # timeout - about ninety seconds - before the new process starts. A
        # job that goes quiet for that long reads as a job that died.
        await context.step("activate")
        await context.log(
            "jobs.probe.config_activating", params={"probe": username}, target=username
        )
        response = await context.helper.activate(connection, transaction)
        if response.raw.strip() != f"OK activated {transaction}":
            raise ProbeProtocolError(
                params={"command": "activate"}, details="unexpected activation receipt"
            )
        await context.log(
            "jobs.probe.config_activated",
            params={"probe": username},
            target=username,
            raw=response.raw.strip() or None,
        )

        # Reconciliation has its own verify step after all actions.
        if verify_step or rotate:
            await context.step("verify")
        await context.log(
            "jobs.probe.checking_nats", params={"probe": username}, target=username
        )
        monitoring = NatsMonitoringClient(context.settings.nats_monitoring_url)
        await monitoring.wait_for_probe(username, client_name=values.client_name)
        await context.step("commit")
        committing = True
        result = await context.helper.commit(connection, transaction)
        receipt = result.raw.strip()
        if receipt != f"OK committed {transaction}":
            raise ProbeProtocolError(
                params={"command": "commit"}, details="unexpected commit receipt"
            )
    except (Exception, asyncio.CancelledError) as original:
        if context.runtime.read_probe(username).pending_transaction != transaction:
            raise
        try:
            receipt = await _recover_configuration(
                context,
                connection,
                transaction,
                receipts=receipts,
                # Staging comes before activation and rotation, so an
                # unconfirmed write-config means neither has begun.
                no_active_means_unstaged=not staged,
            )
        except Exception as exc:
            # Keep the transaction id for recovery if the probe did not answer.
            await context.log(
                "jobs.probe.config_rollback_failed",
                level=LogLevel.ERROR,
                params={"probe": username},
                target=username,
                raw=technical_details(exc),
            )
            receipt = None
        if (
            not committing
            or not receipt
            or isinstance(original, asyncio.CancelledError)
        ):
            raise

    context.runtime.confirm_probe_configuration(
        username,
        probe_id=probe_id,
        access_key=access_key,
        probe_name=resolved_name,
    )
    await context.log(
        "jobs.probe.configured",
        params={"probe": username},
        target=username,
        raw=receipt,
    )
    return {"probe": username, "probe_name": resolved_name, "probe_id": probe_id}


async def configure(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, configure_on)


async def configure_on(context: JobContext, username: str) -> dict[str, Any]:
    # The name identifies one probe in PRTG. A job for a selection therefore
    # never carries one, and reading it only when there is a single target
    # means twelve probes cannot be handed the same name by accident either.
    probe_name: str | None = (
        context.payload.get("probe_name") if len(targets(context)) == 1 else None
    )
    return await run_config_transaction(
        context, username, probe_name=probe_name, verify_step=True
    )


def _desired_document(context: JobContext, username: str) -> dict[str, Any]:
    """The desired state this run plans against.

    Written per probe when a selection asked for the job, because there is no
    such thing as one desired state for twelve probes - each carries its own
    sensors and its own identity.
    """
    by_probe = context.payload.get("desired_by_probe")
    if isinstance(by_probe, dict):
        document = by_probe.get(username)
        return dict(document) if isinstance(document, dict) else {}
    document = context.payload.get("desired")
    return dict(document) if isinstance(document, dict) else {}


async def reconcile(context: JobContext) -> dict[str, Any]:
    return await over_targets(context, reconcile_on)


async def reconcile_on(context: JobContext, username: str) -> dict[str, Any]:
    """Make the probe match its desired state - the plan, executed.

    The plan is rebuilt from fresh observation inside the job rather than
    trusted from the preview: the probe may have changed since the operator
    looked, and acting on a stale plan is how automation earns distrust.
    """
    desired = DesiredProbeState.from_document(_desired_document(context, username))

    await context.step("plan")
    connection = _connection(context, username)
    info = await context.helper.probe_info(connection)
    observed = parse_probe_info(username, info, datetime.now(UTC))
    try:
        sensors = await context.helper.sensor_list(connection)
        observed = dataclasses.replace(observed, sensors=parse_sensor_list(sensors))
    except Exception:
        await context.log(
            "jobs.probe.finding",
            level=LogLevel.WARNING,
            params={"probe": username, "finding": "sensor list unavailable"},
        )

    definitions = context.catalog.list()
    ca_info = read_certificate(context.settings.cert_dir / "ca.pem", CertificateKind.CA)
    deviations = find_deviations(
        desired,
        observed,
        catalogue_versions={d.name: d.version for d in definitions},
        catalogue_needs_interface={d.name for d in definitions if d.needs_interface},
        catalogue_checksums={
            d.name: f.sha256 for d in definitions if (f := d.file_for("script"))
        },
        catalogue_helper_checksums={
            d.name: f.sha256 for d in definitions if (f := d.file_for("wrapper"))
        },
        expected_ca_sha256=ca_info.sha256,
        trusted_cas=trusted_ca_assignment(
            context.runtime,
            TrustedCaStore(context.settings).by_fingerprint(),
            username,
        ),
    )
    plan = build_plan(username, deviations)
    await context.log(
        "jobs.reconcile.planned",
        params={"probe": username, "actions": len(plan.actions)},
    )
    if plan.is_empty:
        await context.step("verify")
        await context.log("jobs.reconcile.nothing_to_do", params={"probe": username})
        return {"probe": username, "actions": []}

    await context.step("apply")
    applied: list[str] = []
    for action in plan.actions:
        if await context.cancelled():
            break
        await context.log(
            "jobs.reconcile.action",
            params={"kind": action.kind, **action.params},
            target=username,
        )
        if action.kind == "install_ca":
            await context.helper.install_ca(connection, context.runtime.ca_pem())
        elif action.kind == "trusted_cas":
            await deploy_sensor_handler.ensure_current_helper(
                context, connection, username, info
            )
            await trusted_cas.apply_assignment(context, connection, username)
        elif action.kind in {"configure", "restart_service"}:
            # The configuration transaction activates and restarts the service,
            # which covers both kinds in one honest operation.
            await run_config_transaction(
                context, username, probe_name=desired.probe_name
            )
        elif action.kind == "deploy_sensor":
            outcome = await deploy_sensor_handler.deploy_one(
                context,
                context.catalog.get(action.params["sensor"]),
                username,
                dry_run=False,
            )
            if outcome is not None:
                params: dict[str, Any] = {"probe": username, "command": "sensor-deploy"}
                if "recovery" in outcome:
                    params["recovery"] = outcome["recovery"]
                raise ProbeRejectedError(
                    params=params,
                    details=outcome.get("details"),
                )
        applied.append(action.kind)

    if context.stopped:
        # Stopped between two actions: what ran is done, the rest is not, and
        # verifying or reporting it as applied would claim otherwise.
        return {"probe": username, "actions": applied, "cancelled": True}

    await context.step("verify")
    await context.log(
        "jobs.reconcile.applied", params={"probe": username, "count": len(applied)}
    )
    return {"probe": username, "actions": applied}


def unenroll_steps(*, remove_sensors: bool, uninstall_mpp: bool) -> tuple[str, ...]:
    """The steps one retirement runs, in the only order they work in.

    Anything that needs the management channel has to happen before
    revoke_access, which is the step that closes it. Deleting the NATS
    account has to happen after remove_inventory, because the server refuses
    while an inventory still points at it.

    The account step is not optional any more. The account exists because
    the probe does - it is created by the enrolment - so it leaves with the
    probe, the same way the overlay peer does. Keeping it used to be a
    checkbox, which meant every retirement quietly left a working NATS
    credential behind unless somebody remembered to tick it.
    """
    steps: list[str] = []
    if remove_sensors:
        steps.append(REMOVE_SENSORS_STEP)
    if uninstall_mpp:
        steps.append(UNINSTALL_MPP_STEP)
    steps.extend(UNENROLL_STEPS)
    steps.append(DELETE_ACCOUNT_STEP)
    return tuple(steps)


async def _remove_every_sensor(
    context: JobContext, connection: ProbeConnection, username: str
) -> list[str]:
    """Take every sensor off the probe.

    Both sources are asked, because they can disagree after an interrupted
    rollout: the inventory knows what we deployed, the probe knows what it
    actually carries. Trusting the bookkeeping alone would leave behind
    precisely the sensors something already went wrong with.
    """
    names = set(context.runtime.read_probe(username).assigned_sensors)
    listed = await context.helper.sensor_list(connection)
    names.update(
        record["name"] for record in listed.records if record.get("name", "").strip()
    )

    removed: list[str] = []
    for sensor in sorted(names):
        await sensor_actions.remove_from_probe(context, connection, username, sensor)
        removed.append(sensor)
    await context.log(
        "jobs.probe.sensors_removed",
        params={"probe": username, "count": len(removed)},
    )
    return removed


async def _uninstall_probe_software(
    context: JobContext, connection: ProbeConnection, username: str
) -> str:
    """Remove the probe software, and report what was left standing."""
    response = await context.helper.mpp_uninstall(connection)
    package = response.header_fields.get("package", "none")
    await context.log(
        "jobs.probe.mpp_uninstalled",
        params={"probe": username, "package": package},
    )
    # Sensors outlive the package they were installed for. Saying so beats
    # letting the next operator find dead units on a host nobody manages.
    leftover = response.header_fields.get("sensors", "0")
    if leftover.isdigit() and int(leftover) > 0:
        await context.log(
            "jobs.probe.sensors_left_behind",
            level=LogLevel.WARNING,
            params={"probe": username, "count": leftover},
        )
    return package


async def unenroll(context: JobContext) -> dict[str, Any]:
    """Retire a probe - as far as the operator asked for.

    On its own this removes the management access and the inventory: the
    probe keeps running and stays connected to NATS, and only our ability to
    manage it disappears. The three optional parts go further, and a failure
    in either of the first two aborts the job before the access is revoked -
    a probe that could not be cleaned up has to stay reachable, or nobody
    will ever reach it again.
    """
    username: str = context.payload["probe"]
    remove_sensors = bool(context.payload.get("remove_sensors"))
    uninstall_mpp = bool(context.payload.get("uninstall_mpp"))
    removed_sensors: list[str] = []
    package = "none"

    # Refuse an ambiguous registry before revoking access or removing inventory.
    nats = NatsRuntime(context.settings)
    nats.ensure_auth_registry()

    if remove_sensors:
        await context.step(REMOVE_SENSORS_STEP)
        removed_sensors = await _remove_every_sensor(
            context, _connection(context, username), username
        )

    if uninstall_mpp:
        await context.step(UNINSTALL_MPP_STEP)
        package = await _uninstall_probe_software(
            context, _connection(context, username), username
        )

    # They stay in the host's store: the services checked against them did not
    # change because the probe left this platform. Said here because nobody
    # can remove them from the interface afterwards.
    if trusted := context.runtime.assigned_trusted_cas(username):
        await context.log(
            "jobs.probe.trusted_cas_left_behind",
            level=LogLevel.WARNING,
            params={"probe": username, "count": len(trusted)},
        )

    await context.step("revoke_access")
    try:
        connection = _connection(context, username)
        await context.helper.unenroll(connection)
        await context.log("jobs.probe.access_revoked", params={"probe": username})
    except Exception as exc:
        # An unreachable probe cannot revoke its own key. The inventory is
        # removed regardless - that is what the operator asked for - and the
        # leftover key on the probe is named rather than forgotten.
        await context.log(
            "jobs.probe.access_revoke_failed",
            level=LogLevel.WARNING,
            params={"probe": username},
            raw=technical_details(exc)[:500],
        )

    await context.step("remove_inventory")
    context.runtime.remove_probe(username)
    # The peer goes with it. The hub is rendered from the inventory, so
    # removing the entry is only half of it - without this the probe keeps a
    # working way onto the overlay, and with it a route to the NATS address,
    # after an operator retired it. Retiring a probe has to take its network
    # access, not just our ability to manage it.
    overlay = OverlayRuntime(context.settings)
    if overlay.has_hub_key():
        overlay.write_hub_config()
    await context.log("jobs.probe.unenrolled", params={"probe": username})

    await context.step(DELETE_ACCOUNT_STEP)
    account_deleted = False
    if nats.is_last_account(username):
        # Retiring the last probe must not fail over its account: NATS needs
        # at least one, and a stuck half-retirement helps nobody. The account
        # stays, and the log says so instead of pretending.
        await context.log(
            "jobs.credential.kept_last",
            level=LogLevel.WARNING,
            params={"probe": username},
        )
    else:
        provisioning = ProvisioningService(context.settings, context.docker)
        await provisioning.delete_account(username)
        account_deleted = True
        await context.log("jobs.credential.deleted", params={"probe": username})

    return {
        "probe": username,
        "sensors_removed": removed_sensors,
        "package": package,
        "account_deleted": account_deleted,
    }


async def rotate_credential(context: JobContext) -> dict[str, Any]:
    """Rotate one NATS account end to end.

    Reserve the probe before changing its server account. For the shared
    core account there is no probe; the operator updates
    the PRTG core and the job says so.
    """
    username: str = context.payload["probe"]
    await context.step("rotate_server")
    has_probe = (context.settings.probe_dir / f"{username}.env").is_file()
    if has_probe:
        await run_config_transaction(context, username, probe_name=None, rotate=True)
    else:
        provisioning = ProvisioningService(context.settings, context.docker)
        await provisioning.rotate_account(username)
        await context.log("jobs.credential.rotated_server", params={"probe": username})
        await context.log(
            "jobs.credential.manual_followup",
            level=LogLevel.WARNING,
            params={"probe": username},
        )

    return {"probe": username, "probe_reconfigured": has_probe}
