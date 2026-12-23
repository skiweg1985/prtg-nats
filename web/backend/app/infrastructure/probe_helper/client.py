"""Talk to the probe management channel over SSH.

The shell tooling opens one ``ssh`` process per request
(``managed_ssh`` in libexec/common.sh). We do the same thing from Python with
asyncssh, using the same key and the same pinned known_hosts file, so both
tools stay interchangeable and the probe side needs no change at all.

Why not reuse the shell for this: the helper protocol is already structured,
and a subprocess per request would cost a fork, lose typed errors and make
every failure a string to grep. Speaking it directly is less code, not more.
"""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import asyncssh

from app.core.errors import (
    ProbeCommandInterruptedError,
    ProbeHelperOutdatedError,
    ProbePackageOperationsPendingError,
    ProbeProtocolError,
    ProbeRejectedError,
    ProbeUnreachableError,
    RuntimeStateError,
    SensorRecoveryConflictError,
)
from app.core.logging import get_logger
from app.infrastructure import known_hosts
from app.infrastructure.probe_helper.protocol import (
    PENDING_PACKAGES_MESSAGE,
    UNSUPPORTED_REQUEST_MESSAGE,
    ChannelSettings,
    HelperCommand,
    HelperRequest,
    HelperResponse,
    SensorRecovery,
    parse_response,
)
from app.infrastructure.runtime_files import ProbeInventory

logger = get_logger(__name__)

# The account the forced command lives under, fixed by enroll_probe().
MANAGEMENT_USER = "prtg-nats-admin"

# Same shape libexec/common.sh validates before it dials.
_HOST_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9]$")
_PENDING_COUNT_PATTERN = re.compile(r"did not finish: (\d+) package")
_ACTIVE_TRANSACTION_PATTERN = re.compile(
    r"^active_transaction=([A-Za-z0-9][A-Za-z0-9._-]{0,63})$", re.MULTILINE
)


def refusal_error(
    probe: str, command: HelperCommand, output: str
) -> ProbeRejectedError | ProbeHelperOutdatedError | ProbePackageOperationsPendingError:
    """Which error a non-zero exit from the helper deserves.

    Its own refusal messages are precise, so they are kept verbatim in
    ``details``, where nothing translates them. One of them is not a rejection
    at all: a helper too old to know the request says so in the same shape, and
    the way out of it is to renew the helper rather than to fix the request.
    """
    reason = output.strip()[:2000]
    params = {"probe": probe, "command": command.value}
    active_transaction = _ACTIVE_TRANSACTION_PATTERN.search(reason)
    if active_transaction is not None:
        params["active_transaction"] = active_transaction.group(1)
    if UNSUPPORTED_REQUEST_MESSAGE in reason:
        return ProbeHelperOutdatedError(params=params, details=reason)
    if PENDING_PACKAGES_MESSAGE in reason:
        pending = _PENDING_COUNT_PATTERN.search(reason)
        params["count"] = pending.group(1) if pending else "?"
        return ProbePackageOperationsPendingError(params=params, details=reason)
    return ProbeRejectedError(params=params, details=reason)


class HelperTarget(Protocol):
    """What the transport needs to dial one host.

    A protocol rather than the dataclass below, because the iperf endpoints
    reach their own helper over the same transport with a different account -
    same key, same pinned known_hosts, different forced command.
    """

    @property
    def label(self) -> str:
        """What this host is called in errors and logs."""
        ...

    @property
    def host(self) -> str: ...

    @property
    def port(self) -> int: ...

    @property
    def fallback_host(self) -> str | None:
        """The address to try when the first one does not answer.

        The overlay gives a probe a second address, and the two fail
        independently: a tunnel can be down while the ordinary route is fine,
        and the other way round is the case the overlay exists for. Trying
        both is what keeps either failure from being a lost probe.
        """
        ...


@dataclass(frozen=True, slots=True)
class ProbeConnection:
    """Everything needed to reach one probe. Comes from its inventory file."""

    nats_username: str
    host: str
    port: int = 22
    fallback_host: str | None = None

    def __post_init__(self) -> None:
        for candidate in (self.host, self.fallback_host):
            if candidate is None:
                continue
            if not _HOST_PATTERN.match(candidate):
                raise ProbeProtocolError(
                    params={"probe": self.nats_username},
                    details=f"invalid enrolled SSH host: {candidate!r}",
                )

    @classmethod
    def for_probe(cls, inventory: ProbeInventory) -> ProbeConnection:
        """The connection to a probe, overlay address first where there is one.

        One place decides this, so a job cannot reach a probe by a different
        route than the one the interface reports it under.
        """
        hosts = inventory.management_hosts
        if not hosts:
            raise ProbeProtocolError(
                params={"probe": inventory.nats_username},
                details="the probe inventory names no host to reach it at",
            )
        return cls(
            nats_username=inventory.nats_username,
            host=hosts[0],
            port=inventory.ssh_port,
            fallback_host=hosts[1] if len(hosts) > 1 else None,
        )

    @property
    def label(self) -> str:
        return self.nats_username

    @property
    def host_key_alias(self) -> str:
        """What the key is verified against, whichever route answers - ADR 0011."""
        return known_hosts.probe_host_key_alias(self.nats_username)


AnswerObserver = Callable[["HelperTarget", str, HelperRequest, str], None]
"""Called with the target, the address that answered, the request and its
output, after every successful call. How a moved probe's new address reaches
the inventory without the transport knowing about inventories."""


class HelperTransport(Protocol):
    """Seam for tests: the whole SSH layer behind one method."""

    async def run(
        self, connection: HelperTarget, request: HelperRequest, timeout: int
    ) -> str: ...


class SshHelperTransport:
    def __init__(
        self,
        *,
        key_path: Path,
        known_hosts_path: Path,
        connect_timeout: int = 10,
        username: str = MANAGEMENT_USER,
        on_answer: AnswerObserver | None = None,
    ) -> None:
        self._key_path = key_path
        self._known_hosts_path = known_hosts_path
        self._connect_timeout = connect_timeout
        self._username = username
        self._on_answer = on_answer

    async def run(
        self, connection: HelperTarget, request: HelperRequest, timeout: int
    ) -> str:
        if not self._key_path.is_file():
            raise RuntimeStateError(
                params={"path": str(self._key_path)},
                details="management SSH key not found; run the stack setup first",
            )

        fallback = getattr(connection, "fallback_host", None)
        try:
            answered = connection.host
            output = await self._run_against(
                connection, connection.host, request, timeout
            )
        except ProbeUnreachableError:
            # Only a failure to reach the host is retried. A refusal from the
            # helper is an answer, and sending the same request down a second
            # route would run it twice.
            if not fallback:
                raise
            logger.info(
                "probe did not answer on its first address, trying the other",
                extra={"probe": connection.label, "fallback": fallback},
            )
            answered = fallback
            output = await self._run_against(connection, fallback, request, timeout)
        self._report_answer(connection, answered, request, output)
        return output

    def _report_answer(
        self,
        connection: HelperTarget,
        answered: str,
        request: HelperRequest,
        output: str,
    ) -> None:
        """Tell the observer which route answered. Never fails the request:
        the answer is already in hand, and losing it over bookkeeping would
        turn a working probe into a failed job."""
        if self._on_answer is None:
            return
        try:
            self._on_answer(connection, answered, request, output)
        except Exception:
            logger.exception(
                "could not record which route the probe answered on",
                extra={"probe": connection.label, "host": answered},
            )

    async def _run_against(
        self,
        connection: HelperTarget,
        host: str,
        request: HelperRequest,
        timeout: int,
    ) -> str:
        # Host keys stay pinned in the file the shell tooling maintains.
        # Accepting an unknown host here would silently undo the fingerprint
        # confirmation that enrollment insists on.
        #
        # A probe is verified against its identity rather than the address
        # being tried (ADR 0011), so it keeps its key when it moves. The iperf
        # endpoints share this transport and have no such alias; they stay
        # pinned by address.
        alias: str | None = getattr(connection, "host_key_alias", None)
        if alias:
            await asyncio.to_thread(
                known_hosts.carry_to_alias,
                self._known_hosts_path,
                alias,
                host,
                connection.port,
            )
        connected = False
        params = {"probe": connection.label, "command": request.command.value}
        try:
            async with asyncssh.connect(
                host,
                port=connection.port,
                username=self._username,
                client_keys=[str(self._key_path)],
                known_hosts=str(self._known_hosts_path),
                host_key_alias=alias,
                connect_timeout=self._connect_timeout,
                keepalive_interval=5,
                keepalive_count_max=3,
            ) as ssh:
                # From here on even a lost connection during cleanup must not
                # cause a second execution over the fallback route (ADR 0011).
                connected = True
                # The forced command ignores whatever we would pass as a
                # command line; the request travels on stdin.
                stdin_payload = request.encode()
                if request.payload is not None:
                    stdin_payload += request.payload
                result = await asyncio.wait_for(
                    ssh.run("", input=stdin_payload, check=False),
                    timeout=timeout,
                )
        except TimeoutError as exc:
            if connected:
                raise ProbeCommandInterruptedError(
                    params={**params, "timeout": timeout},
                    details=f"no command result within {timeout} seconds",
                ) from exc
            raise ProbeUnreachableError(
                params={"probe": connection.label, "timeout": self._connect_timeout},
                details=f"SSH connect timed out after {self._connect_timeout} seconds",
            ) from exc
        except (OSError, asyncssh.Error) as exc:
            if connected:
                raise ProbeCommandInterruptedError(
                    params=params, details=str(exc) or type(exc).__name__
                ) from exc
            if isinstance(exc, asyncssh.HostKeyNotVerifiable):
                raise ProbeUnreachableError(
                    params={"probe": connection.label, "host": host},
                    details=f"host key is not pinned in known_hosts: {exc}",
                ) from exc
            raise ProbeUnreachableError.of(connection.label, details=str(exc)) from exc

        if result.exit_status in (None, -1):
            raise ProbeCommandInterruptedError(
                params=params, details="SSH session ended without an exit status"
            )
        stdout = result.stdout if isinstance(result.stdout, str) else ""
        stderr = result.stderr if isinstance(result.stderr, str) else ""
        if result.exit_status != 0:
            raise refusal_error(connection.label, request.command, (stderr or stdout))
        return stdout


class ProbeHelperClient:
    """Typed access to the probe helper.

    One method per protocol request, so a caller never assembles a command
    string and the set of things that can be asked of a probe stays visible in
    one file.
    """

    def __init__(
        self,
        transport: HelperTransport,
        *,
        default_timeout: int = 120,
    ) -> None:
        self._transport = transport
        self._default_timeout = default_timeout

    async def _call(
        self,
        connection: ProbeConnection,
        command: HelperCommand,
        *arguments: str,
        payload: str | None = None,
        timeout: int | None = None,
    ) -> HelperResponse:
        request = HelperRequest(
            command=command, arguments=tuple(arguments), payload=payload
        )
        raw = await self._transport.run(
            connection, request, timeout or self._default_timeout
        )
        logger.debug(
            "probe helper call",
            extra={
                "probe": connection.nats_username,
                "helper_command": command.value,
            },
        )
        return parse_response(raw, expected=command)

    # --- Reading ------------------------------------------------------------

    async def probe_info(self, connection: ProbeConnection) -> HelperResponse:
        """Package version, service state, hostname, CA fingerprint, identity."""
        return await self._call(connection, HelperCommand.PROBE_INFO, timeout=30)

    async def status(self, connection: ProbeConnection) -> HelperResponse:
        """Fails unless the MPP service is active - the cheapest liveness check."""
        return await self._call(connection, HelperCommand.STATUS, timeout=30)

    async def probe_status(
        self, connection: ProbeConnection, *, nats: str | None, core: str | None
    ) -> HelperResponse:
        """System, MPP service, journal and the measured path, asked live.

        ``nats`` and ``core`` are ``address:port``. The probe measures the
        one its installed package dials; "-" stands for one this site has
        not configured.
        """
        return await self._call(
            connection,
            HelperCommand.PROBE_STATUS,
            nats or "-",
            core or "-",
            timeout=30,
        )

    async def sensor_list(self, connection: ProbeConnection) -> HelperResponse:
        """Installed sensors with version, checksum, interfaces and helper state."""
        return await self._call(connection, HelperCommand.SENSOR_LIST, timeout=30)

    async def wireless_interfaces(self, connection: ProbeConnection) -> HelperResponse:
        """The probe's radio interfaces, with what a reservation would cost."""
        return await self._call(
            connection, HelperCommand.WIRELESS_INTERFACES, timeout=30
        )

    async def sensor_jobs(
        self, connection: ProbeConnection, sensor: str
    ) -> HelperResponse:
        """The jobs a sensor's privileged helper is measuring right now."""
        return await self._call(
            connection, HelperCommand.SENSOR_JOBS, sensor, timeout=30
        )

    async def sensor_forget_job(
        self, connection: ProbeConnection, sensor: str, label: str
    ) -> HelperResponse:
        """Drop one job from a sensor's privileged helper by its label."""
        return await self._call(
            connection, HelperCommand.SENSOR_FORGET_JOB, sensor, label, timeout=30
        )

    async def is_reachable(self, connection: ProbeConnection) -> bool:
        try:
            await self.probe_info(connection)
        except (
            ProbeCommandInterruptedError,
            ProbeUnreachableError,
            ProbeRejectedError,
            ProbeProtocolError,
            ProbeHelperOutdatedError,
            ProbePackageOperationsPendingError,
        ):
            return False
        return True

    # --- Certificate --------------------------------------------------------

    async def install_ca(
        self, connection: ProbeConnection, ca_pem: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.INSTALL_CA, payload=ca_pem, timeout=60
        )

    async def trusted_ca_apply(
        self, connection: ProbeConnection, payload: str, signature: str
    ) -> HelperResponse:
        """Make the outside CAs on the probe's host exactly the ones given.

        Signed like a helper update: trusting another CA changes what every
        program on the host accepts, so the management key alone must not be
        enough. The timeout covers the store's own tool running twice, which
        is what a failed change and its restore take at worst.
        """
        return await self._call(
            connection,
            HelperCommand.TRUSTED_CA_APPLY,
            signature,
            payload=payload,
            timeout=300,
        )

    # --- Return channel -----------------------------------------------------

    async def channel_csr(self, connection: ProbeConnection) -> str:
        """Have the probe make a fresh key and return the CSR for it, as PEM.

        The private half never leaves the probe. The new key waits there
        beside the one in use until channel-install brings the certificate
        for it, so a run that fails in between leaves the channel as it was.
        """
        response = await self._call(connection, HelperCommand.CHANNEL_CSR, timeout=60)
        encoded = response.value("csr")
        try:
            return base64.b64decode(encoded or "", validate=True).decode("ascii")
        except (ValueError, UnicodeDecodeError) as error:
            raise ProbeProtocolError(
                params={"command": HelperCommand.CHANNEL_CSR.value},
                details="the probe answered without a readable CSR",
            ) from error

    async def channel_install(
        self,
        connection: ProbeConnection,
        *,
        certificate_pem: str,
        client_ca_pem: str,
        settings: ChannelSettings,
    ) -> HelperResponse:
        """Store the signed certificate, the client CA and where to report to.

        Certificate first, CA after it, in one payload; the helper tells them
        apart by order and checks the certificate against its pending key.
        """
        return await self._call(
            connection,
            HelperCommand.CHANNEL_INSTALL,
            settings.platform_url,
            *settings.service_arguments(),
            payload=certificate_pem.rstrip("\n") + "\n" + client_ca_pem,
            timeout=60,
        )

    async def channel_service(
        self, connection: ProbeConnection, settings: ChannelSettings
    ) -> HelperResponse:
        """Rewrite and restart the return channel service on the probe.

        For a probe that keeps its certificate: the service is part of the
        helper, so a new helper only runs its new service once this is asked.
        The interface address and the buffer size go along, so a changed
        setting reaches the probe without a new certificate.
        """
        return await self._call(
            connection,
            HelperCommand.CHANNEL_SERVICE,
            *settings.service_arguments(),
            timeout=60,
        )

    # --- Overlay ------------------------------------------------------------

    async def overlay_configure(
        self,
        connection: ProbeConnection,
        *,
        mode: str,
        hub_public_key: str,
        endpoint: str,
        address: str,
        subnet: str,
        nats_host_ip: str,
        nats_port: int,
        core_host_ip: str | None = None,
        core_port: int | None = None,
        keepalive: int = 25,
    ) -> HelperResponse:
        """Write the tunnel configuration and put the probe in that mode.

        The probe answers with the public half of a key it generated itself,
        which is the only way the platform ever learns it - the private half
        has no reason to exist here.

        The core is sent only when there is one. A helper from before
        prtgmpprobe 4.x ignores the two lines; one from after routes the
        core's probe adapter through the tunnel next to NATS.
        """
        fields: list[tuple[str, str]] = [
            ("HUB_PUBLIC_KEY", hub_public_key),
            ("ENDPOINT", endpoint),
            ("ADDRESS", address),
            ("SUBNET", subnet),
            ("NATS_HOST_IP", nats_host_ip),
            ("NATS_PORT", str(nats_port)),
        ]
        if core_host_ip:
            fields.append(("CORE_HOST_IP", core_host_ip))
            if core_port is not None:
                fields.append(("CORE_PORT", str(core_port)))
        fields.append(("KEEPALIVE", str(keepalive)))
        payload = "".join(f"{key}={value}\n" for key, value in fields)
        return await self._call(
            connection,
            HelperCommand.OVERLAY_CONFIGURE,
            mode,
            payload=payload,
            timeout=180,
        )

    async def overlay_info(self, connection: ProbeConnection) -> HelperResponse:
        """Mode, address, handshake age, and which path traffic takes now."""
        return await self._call(connection, HelperCommand.OVERLAY_INFO, timeout=30)

    async def overlay_remove(self, connection: ProbeConnection) -> HelperResponse:
        return await self._call(connection, HelperCommand.OVERLAY_REMOVE, timeout=60)

    async def access_source(
        self, connection: ProbeConnection, source_cidr: str
    ) -> HelperResponse:
        """Replace the from= list on the management key.

        Callers pass the whole list, never a single address: the clause is
        rewritten, and dropping the address the platform currently reaches
        this probe from would lock it out.
        """
        return await self._call(
            connection, HelperCommand.ACCESS_SOURCE, source_cidr, timeout=30
        )

    # --- The helper itself --------------------------------------------------

    async def helper_update(
        self, connection: ProbeConnection, script: str, signature: str
    ) -> HelperResponse:
        """Replace the helper on the probe with the one this platform ships.

        The signature travels as the argument and the script as the payload,
        because the probe checks the one against the other before it writes
        anything. The management key opens this channel, but replacing this
        root helper additionally requires the release signature.
        """
        return await self._call(
            connection,
            HelperCommand.HELPER_UPDATE,
            signature,
            payload=script,
            timeout=60,
        )

    # --- Configuration transaction -----------------------------------------
    # write-config -> activate -> commit, with rollback on failure. The
    # transaction id is chosen by the caller and echoed in every step.
    #
    # The helper also offers a credentials-only entry point (STAGE) that
    # rewrites the active configuration in place. It opens the same
    # transaction write-config would open, so the two are alternatives, not a
    # sequence. This platform always renders the full configuration centrally
    # - credentials included - and therefore only speaks write-config.

    async def write_config(
        self, connection: ProbeConnection, transaction: str, config: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.WRITE_CONFIG, transaction, payload=config
        )

    async def activate(
        self, connection: ProbeConnection, transaction: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.ACTIVATE, transaction, timeout=180
        )

    async def commit(
        self, connection: ProbeConnection, transaction: str
    ) -> HelperResponse:
        return await self._call(connection, HelperCommand.COMMIT, transaction)

    async def rollback(
        self, connection: ProbeConnection, transaction: str, *, recover: bool = False
    ) -> HelperResponse:
        return await self._call(
            connection,
            HelperCommand.ROLLBACK,
            transaction,
            *(("recover",) if recover else ()),
            timeout=180,
        )

    # --- Sensor transaction -------------------------------------------------

    async def sensor_prepare(self, connection: ProbeConnection) -> HelperResponse:
        """Create the directories and the service user a sensor needs."""
        return await self._call(connection, HelperCommand.SENSOR_PREPARE, timeout=300)

    async def sensor_stage(
        self,
        connection: ProbeConnection,
        transaction: str,
        sensor: str,
        slot: str,
        content: str,
    ) -> HelperResponse:
        """Upload one file of a sensor: script, wrapper, requirements or version."""
        return await self._call(
            connection,
            HelperCommand.SENSOR_STAGE,
            transaction,
            sensor,
            slot,
            payload=content,
        )

    async def sensor_tool_stage(
        self,
        connection: ProbeConnection,
        transaction: str,
        sensor: str,
        envelope: str,
        signature: str,
    ) -> HelperResponse:
        """Stage one release-signed executable inside the sensor transaction."""
        return await self._call(
            connection,
            HelperCommand.SENSOR_TOOL_STAGE,
            transaction,
            sensor,
            signature,
            payload=envelope,
            timeout=180,
        )

    async def sensor_activate(
        self, connection: ProbeConnection, transaction: str
    ) -> HelperResponse:
        """Install, then self-test under the MPP service's own hardening.

        This is the step that can legitimately fail: the probe restores the
        previous state itself before reporting it.
        """
        return await self._call(
            connection, HelperCommand.SENSOR_ACTIVATE, transaction, timeout=600
        )

    async def sensor_commit(
        self, connection: ProbeConnection, transaction: str
    ) -> HelperResponse:
        return await self._call(connection, HelperCommand.SENSOR_COMMIT, transaction)

    async def sensor_rollback(
        self, connection: ProbeConnection, transaction: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.SENSOR_ROLLBACK, transaction, timeout=180
        )

    async def sensor_recover(
        self, connection: ProbeConnection, sensor: str, transaction: str
    ) -> SensorRecovery:
        command = HelperCommand.SENSOR_RECOVER
        try:
            response = await self._call(
                connection, command, sensor, transaction, timeout=180
            )
        except ProbeRejectedError as error:
            active = error.params.get("active_transaction")
            if active and active != transaction:
                raise SensorRecoveryConflictError(
                    params={
                        **error.params,
                        "sensor": sensor,
                        "transaction": transaction,
                    },
                    details=error.details,
                ) from error
            raise

        # Only an exact acknowledgement may create a local assignment.
        for outcome in SensorRecovery:
            if response.raw.rstrip("\r\n") == (
                f"OK sensor-recovered {sensor} transaction={transaction} {outcome}"
            ):
                return outcome
        raise ProbeProtocolError(
            params={"command": command.value},
            details="unexpected sensor recovery acknowledgement",
        )

    async def sensor_remove(
        self, connection: ProbeConnection, sensor: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.SENSOR_REMOVE, sensor, timeout=180
        )

    # --- Sensor accessories -------------------------------------------------

    async def reserve_interface(
        self, connection: ProbeConnection, sensor: str, interface: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.SENSOR_RESERVE_INTERFACE, sensor, interface
        )

    async def release_interface(
        self, connection: ProbeConnection, sensor: str, interface: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.SENSOR_RELEASE_INTERFACE, sensor, interface
        )

    async def write_profile(
        self, connection: ProbeConnection, sensor: str, profile: str, content: str
    ) -> HelperResponse:
        """Place a credential profile. The content never touches a command line."""
        return await self._call(
            connection,
            HelperCommand.SENSOR_WRITE_PROFILE,
            sensor,
            profile,
            payload=content,
        )

    async def remove_profile(
        self, connection: ProbeConnection, sensor: str, profile: str
    ) -> HelperResponse:
        return await self._call(
            connection, HelperCommand.SENSOR_REMOVE_PROFILE, sensor, profile
        )

    async def write_profile_file(
        self,
        connection: ProbeConnection,
        sensor: str,
        profile: str,
        filename: str,
        payload: bytes,
    ) -> HelperResponse:
        """Place a certificate or key belonging to a variant.

        Base64 because the channel carries text and a key is bytes; the profile
        itself is KEY=VALUE lines and needs no such wrapping. The helper builds
        the destination path from its own validated tokens, so only the file
        name travels, never a path.
        """
        return await self._call(
            connection,
            HelperCommand.SENSOR_WRITE_FILE,
            sensor,
            profile,
            filename,
            payload=base64.b64encode(payload).decode("ascii"),
        )

    async def remove_profile_files(
        self, connection: ProbeConnection, sensor: str, profile: str
    ) -> HelperResponse:
        """Take every file of one variant off the probe."""
        return await self._call(
            connection, HelperCommand.SENSOR_REMOVE_FILE, sensor, profile
        )

    # --- Retirement ---------------------------------------------------------

    async def mpp_uninstall(self, connection: ProbeConnection) -> HelperResponse:
        """Remove the probe software, its configuration and the package source.

        The timeout is the generous one: this waits for a package manager that
        may first have to take a lock from an unattended-upgrade run.
        """
        return await self._call(connection, HelperCommand.MPP_UNINSTALL, timeout=900)

    async def mpp_upgrade(
        self, connection: ProbeConnection, *, finish_pending: bool = False
    ) -> HelperResponse:
        """Bring the probe package up to the newest version its repository has.

        ``finish_pending`` first completes a system update that stopped
        halfway. The timeout is the longest here: that can mean configuring
        dozens of packages on a Raspberry Pi.
        """
        arguments = ("finish-pending",) if finish_pending else ()
        return await self._call(
            connection,
            HelperCommand.MPP_UPGRADE,
            *arguments,
            timeout=1800 if finish_pending else 900,
        )

    async def mpp_migrate(
        self,
        connection: ProbeConnection,
        *,
        address: str,
        server_name: str | None,
        ca_pem: str | None,
        route_core: bool = False,
        check_only: bool = False,
        finish_pending: bool = False,
    ) -> HelperResponse:
        """Move the probe from prtgmpprobe 3.x to 4.x, keeping its probe id.

        ``ca_pem`` is the CA the core's adapter certificate chains to; without
        one the probe trusts its system store. ``check_only`` provisions a
        throwaway copy and connects once, and changes nothing. The timeout is
        the upgrade's: a download, an install and two connection checks.
        """
        mode = "check" if check_only else "finish-pending" if finish_pending else ""
        options = (
            (mode or "apply", "overlay") if route_core else ((mode,) if mode else ())
        )
        arguments = (address, server_name or "-", *options)
        return await self._call(
            connection,
            HelperCommand.MPP_MIGRATE,
            *arguments,
            payload=ca_pem if ca_pem else "system\n",
            timeout=1800 if finish_pending else 900,
        )

    async def mpp_provision(
        self,
        connection: ProbeConnection,
        *,
        address: str,
        server_name: str | None,
        probe_name: str,
        ca_pem: str | None,
        check_only: bool = False,
        finish_pending: bool = False,
    ) -> HelperResponse:
        """Set up a new probe on prtgmpprobe 4.x and return its access token.

        The same check, install and provisioning as ``mpp_migrate``, for a host
        that never ran a 3.x probe: probe-admin-tool makes a new probe id and
        PRTG shows the probe under ``probe_name``. ``check_only`` stops after
        the throwaway copy has connected once.
        """
        mode = "check" if check_only else "finish-pending" if finish_pending else ""
        arguments = (
            address,
            server_name or "-",
            probe_name,
            *((mode,) if mode else ()),
        )
        return await self._call(
            connection,
            HelperCommand.MPP_PROVISION,
            *arguments,
            payload=ca_pem if ca_pem else "system\n",
            timeout=1800 if finish_pending else 900,
        )

    async def unenroll(self, connection: ProbeConnection) -> HelperResponse:
        """Remove the management access from the probe side."""
        return await self._call(connection, HelperCommand.UNENROLL)
