"""Read the state the shell tooling owns.

``runtime/`` is the source of truth for credentials, certificates, the probe
inventory and the iperf endpoints. The NATS container and every shell script
read those files directly, so the web platform reads them too instead of
keeping a copy that would drift within a week.

Everything here is read-only. Writes go through the domain services, which
either use the probe helper or the legacy adapter - never a stray open().
"""

from __future__ import annotations

import fcntl
import hashlib
import ipaddress
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    RuntimeStateError,
    ValidationFailedError,
)
from app.core.logging import get_logger
from app.domain.probe_config import NATS_HOST_PATTERN

logger = get_logger(__name__)

# Same rule as validate_nats_username in libexec/common.sh.
NATS_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Same rule as validate_iperf_name and validate_sensor_name.
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# The only shape write_sensor_profile() in the probe helper accepts as a key.
PROFILE_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
# runtime/probes/USER.trusted-cas: the outside CAs assigned to one probe, one
# SHA-256 per line. The certificates themselves are in runtime/trusted-cas/.
TRUSTED_CA_SUFFIX = "trusted-cas"


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a KEY=VALUE file the way the shell tooling writes them.

    Deliberately not a shell parser: these files are generated, never sourced
    by us, and treating them as data means a stray backtick cannot become a
    command.
    """
    values: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return values
    except PermissionError as exc:
        raise RuntimeStateError(
            params={"path": str(path)},
            details="permission denied; the service needs read access to runtime/",
        ) from exc

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


def overlay_address_at(subnet: str, index: int) -> str:
    """Index into the overlay range.

    Here rather than beside the rest of the overlay code because SiteSettings
    derives the hub address from the subnet, and a hub address configured
    separately from the network it sits in would be one setting too many.
    Index 0 is the network address and is never handed out.
    """
    network = ipaddress.IPv4Network(subnet, strict=False)
    if index < 1 or index >= network.num_addresses - 1:
        raise ValidationFailedError(
            params={"subnet": subnet, "index": str(index)},
            details="overlay address index is outside the subnet",
        )
    return str(network.network_address + index)


@dataclass(frozen=True, slots=True)
class ProbeInventory:
    """One ``runtime/probes/USER.env`` plus its two sidecar files."""

    nats_username: str
    ssh_host: str
    ssh_port: int
    probe_id: str | None
    access_key_present: bool
    probe_name: str | None
    pending_transaction: str | None
    assigned_sensors: tuple[str, ...] = ()
    known_iperf_endpoints: tuple[str, ...] = ()
    # The overlay, if this probe is on it. The address and the public key are
    # the peer; the mode says when its NATS traffic uses the tunnel, and the
    # last observed state is what the probe reported the last time it was
    # asked - inventory, not truth, which is why it is named that way.
    overlay_address: str | None = None
    overlay_public_key: str | None = None
    overlay_mode: str = "off"
    overlay_last_state: str | None = None
    # When the probe last confirmed that state - renewed by every answer, not
    # only by a change, so a state from last month cannot pass for today's.
    overlay_last_state_at: datetime | None = None
    # What this probe should call the NATS server, where that is not
    # NATS_FQDN. A site with no route to this platform also has no name server
    # that knows it, so an outpost enrolled over the tunnel is configured with
    # NATS_HOST_IP instead - which the server certificate carries as a SAN, so
    # nothing is given up by using it. Empty everywhere else, and the site
    # setting is what applies then.
    nats_host_override: str | None = None
    # Which object in PRTG this probe is, linked by name or by hand. PRTG
    # exposes no probe GID - not in API v2, not in the classic API - so the
    # identity this platform knows cannot be looked up there. The object id
    # is the only stable handle PRTG offers, and the name it currently shows
    # is read by it.
    prtg_object_id: str | None = None

    @property
    def has_credentials(self) -> bool:
        return self.probe_id is not None

    @property
    def on_overlay(self) -> bool:
        """A peer exists. Says nothing about whether the tunnel is up."""
        return bool(self.overlay_address and self.overlay_public_key)

    @property
    def management_hosts(self) -> tuple[str, ...]:
        """Addresses to try for the management channel, best first.

        The overlay address goes first when the tunnel is meant to be up: it
        is the one that keeps working when the probe sits behind NAT. The
        configured host stays as the fallback, because a probe whose tunnel is
        broken has to remain reachable - that is the whole reason the
        ``from=`` clause gains the hub address instead of losing the old one.
        """
        hosts: list[str] = []
        if self.overlay_address and self.overlay_mode != "off":
            hosts.append(self.overlay_address)
        if self.ssh_host and self.ssh_host not in hosts:
            hosts.append(self.ssh_host)
        return tuple(hosts)


@dataclass(frozen=True, slots=True)
class IperfEndpointRecord:
    name: str
    host: str
    port: int
    username: str
    kind: str
    updated_at: datetime | None
    has_public_key: bool
    # 22 is only a suggestion until the management access has been verified.
    ssh_port: int = 22
    managed: bool = False
    takeover_required: bool = False


@dataclass(frozen=True, slots=True)
class IperfProfileMaterial:
    """What the credential profile of one measurement endpoint is made of.

    Named rather than a tuple because the profile carries five values now: the
    endpoint's address belongs in it too, so a variant describes a measurement
    path and not only the secret to walk it.
    """

    password: str
    public_key_b64: str
    host: str
    port: int
    username: str


@dataclass(frozen=True, slots=True)
class SensorProfileFile:
    """One certificate or key that belongs to a variant."""

    key: str
    filename: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class SensorProfileRecord:
    """One variant of a sensor: its settings, credentials and files."""

    sensor: str
    name: str
    updated_at: datetime | None
    files: tuple[SensorProfileFile, ...] = ()
    # Which probes it is meant to be on. Read from the probe sidecars, since
    # that is where the assignment lives.
    probes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SiteSettings:
    """Which NATS server this installation is, and who may reach it.

    Compose supplies these to the container as environment variables. The
    ``.env`` file beside the project is still read as a fallback so an
    installation created by the shell tooling keeps working unchanged; the
    environment wins where both are set.
    """

    nats_fqdn: str | None
    nats_port: int
    nats_host_ip: str | None
    ca_http_port: int
    ca_organization: str
    prtg_core_ip: str | None
    ssh_source_cidr: str | None
    # The same rule for iperf endpoints, and deliberately without the fallback
    # the line above has. A probe stands on the internal network and
    # NATS_HOST_IP is the address it sees us under; a measurement endpoint
    # often stands on a public one and sees us under the address we leave the
    # site with, which nothing here can derive. Left unset, every invitation
    # has to name it - a wrong guess would write a management key that is
    # valid from the wrong network, and there is no round trip that corrects
    # it afterwards.
    iperf_ssh_source_cidr: str | None = None
    # The interface usually answers on the same name as NATS; a deployment
    # that splits them sets WEB_FQDN, exactly as the proxy already expects.
    web_fqdn_override: str | None = None
    # Where probes report back (ADR 0013): its own port on the proxy, because
    # that site demands a client certificate and the interface must not.
    probe_channel_port: int = 8443
    # Where the interface answers. Only used to build addresses that point
    # into it, such as the link to a run a sensor puts in its PRTG message.
    web_https_port: int = 443

    # The overlay is deliberately not here. It is configured through the
    # interface, so its settings live in the runtime where the API can write
    # them - see app/infrastructure/overlay.py.

    @property
    def is_configured(self) -> bool:
        return bool(self.nats_fqdn and self.nats_host_ip)

    @property
    def web_fqdn(self) -> str:
        return self.web_fqdn_override or self.nats_fqdn or ""

    @property
    def web_url(self) -> str | None:
        """The address the interface is opened under, or None if unknown.

        Without the port where it is the HTTPS default, so a link reads the
        way an operator types the address.
        """
        host = self.web_fqdn
        if not host:
            return None
        if ":" in host:
            host = f"[{host}]"
        if self.web_https_port == 443:
            return f"https://{host}"
        return f"https://{host}:{self.web_https_port}"

    def probe_channel_url(self, host_override: str | None = None) -> str:
        """The address a probe reports back to.

        The interface name, like the enrolment channel - the proxy serves the
        interface certificate on this port too. A probe that cannot resolve
        it (an outpost pinned to NATS_HOST_IP) is given its address instead.
        """
        host = host_override or self.web_fqdn
        if ":" in host:
            host = f"[{host}]"
        return f"https://{host}:{self.probe_channel_port}"

    @property
    def nats_endpoint(self) -> str | None:
        if not self.nats_fqdn:
            return None
        return f"tls://{self.nats_fqdn}:{self.nats_port}"


@dataclass(frozen=True, slots=True)
class RuntimeHealth:
    """Whether the shell stack was ever set up in this directory."""

    state: str  # "missing" | "partial" | "complete"
    present: tuple[str, ...] = ()
    missing: tuple[str, ...] = field(default_factory=tuple)


class RuntimeFileStore:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    # --- Site settings ------------------------------------------------------

    def site_settings(self) -> SiteSettings:
        # File first, environment on top: a value set in compose overrides the
        # same key in a leftover .env rather than silently losing to it.
        values = read_env_file(self._settings.project_dir / ".env")
        for key in (
            "NATS_FQDN",
            "NATS_PORT",
            "NATS_HOST_IP",
            "CA_HTTP_PORT",
            "CA_ORGANIZATION",
            "PRTG_CORE_IP",
            "MPP_SSH_SOURCE_CIDR",
            "IPERF_SSH_SOURCE_CIDR",
            "WEB_FQDN",
            "WEB_HTTPS_PORT",
            "PROBE_CHANNEL_PORT",
        ):
            from_environment = os.environ.get(key)
            if from_environment:
                values[key] = from_environment

        host_ip = values.get("NATS_HOST_IP") or None
        return SiteSettings(
            nats_fqdn=values.get("NATS_FQDN") or None,
            nats_port=_as_int(values.get("NATS_PORT"), 23561),
            nats_host_ip=host_ip,
            ca_http_port=_as_int(values.get("CA_HTTP_PORT"), 80),
            ca_organization=values.get("CA_ORGANIZATION") or "PRTG NATS",
            prtg_core_ip=values.get("PRTG_CORE_IP") or None,
            ssh_source_cidr=(
                values.get("MPP_SSH_SOURCE_CIDR")
                or (f"{host_ip}/32" if host_ip else None)
            ),
            iperf_ssh_source_cidr=values.get("IPERF_SSH_SOURCE_CIDR") or None,
            web_fqdn_override=values.get("WEB_FQDN") or None,
            probe_channel_port=_as_int(values.get("PROBE_CHANNEL_PORT"), 8443),
            web_https_port=_as_int(values.get("WEB_HTTPS_PORT"), 443),
        )

    # --- Runtime completeness ----------------------------------------------

    def health(self) -> RuntimeHealth:
        """Check the shell prerequisites and the registry used on a reload."""
        expected = {
            "conf/nats-server.conf": self._settings.runtime_dir
            / "conf"
            / "nats-server.conf",
            "ca.pem": self._settings.cert_dir / "ca.pem",
            "server.pem": self._settings.cert_dir / "server.pem",
            "server-key.pem": self._settings.cert_dir / "server-key.pem",
            "ca-key.pem": self._settings.private_dir / "ca-key.pem",
            "prtg-nats.env": self._settings.credential_dir / "prtg-nats.env",
        }
        for username in self.list_nats_usernames():
            expected[f"auth-users/{username}.auth"] = (
                self._settings.auth_user_dir / f"{username}.auth"
            )
        present = tuple(name for name, path in expected.items() if path.is_file())
        missing = tuple(name for name in expected if name not in present)
        if not present:
            state = "missing"
        elif not missing:
            state = "complete"
        else:
            state = "partial"
        return RuntimeHealth(state=state, present=present, missing=missing)

    # --- Probes -------------------------------------------------------------

    def list_probe_usernames(self) -> list[str]:
        directory = self._settings.probe_dir
        if not directory.is_dir():
            return []
        names = [
            path.stem
            for path in sorted(directory.glob("*.env"))
            if NATS_USERNAME_PATTERN.match(path.stem)
        ]
        return names

    def read_probe(self, username: str) -> ProbeInventory:
        if not NATS_USERNAME_PATTERN.match(username):
            raise NotFoundError.of("probe", username)
        path = self._settings.probe_dir / f"{username}.env"
        if not path.is_file():
            raise NotFoundError.of("probe", username)
        values = read_env_file(path)

        return ProbeInventory(
            nats_username=values.get("NATS_USERNAME", username),
            ssh_host=values.get("SSH_HOST", ""),
            ssh_port=_as_int(values.get("SSH_PORT"), 22),
            probe_id=values.get("PROBE_ID") or None,
            # The access key is a PRTG secret. Its presence is inventory, its
            # value is not - it is fetched explicitly and audited when shown.
            access_key_present=bool(values.get("ACCESS_KEY")),
            probe_name=values.get("PROBE_NAME") or None,
            pending_transaction=values.get("PENDING_TRANSACTION") or None,
            assigned_sensors=self._read_lines(
                self._settings.probe_dir / f"{username}.sensors"
            ),
            known_iperf_endpoints=self._read_lines(
                self._settings.probe_dir / f"{username}.iperf"
            ),
            overlay_address=values.get("OVERLAY_ADDRESS") or None,
            overlay_public_key=values.get("OVERLAY_PUBLIC_KEY") or None,
            overlay_mode=values.get("OVERLAY_MODE") or "off",
            overlay_last_state=values.get("OVERLAY_LAST_STATE") or None,
            overlay_last_state_at=_as_datetime(values.get("OVERLAY_LAST_STATE_AT")),
            nats_host_override=values.get("NATS_HOST_OVERRIDE") or None,
            prtg_object_id=values.get("PRTG_OBJECT_ID") or None,
        )

    def probe_username_for_host(
        self, host: str, *, excluding: str | None = None
    ) -> str | None:
        """Which enrolled probe already claims this address, if any.

        Two inventory entries for one host share a management access, because
        that access belongs to the host and not to the entry. Retiring either
        one revokes it, and the survivor goes unreachable while still happily
        connected to NATS - observed exactly that way.

        Compared as written, lower-cased. A name and the address behind it are
        not recognised as the same host: resolving one to the other would be a
        DNS lookup whose answer can change between the check and the write.
        """
        wanted = host.strip().lower()
        if not wanted:
            return None
        for username in self.list_probe_usernames():
            if username == excluding:
                continue
            try:
                inventory = self.read_probe(username)
            except NotFoundError:
                continue
            if inventory.ssh_host.strip().lower() == wanted:
                return username
        return None

    def read_all_probes(self) -> list[ProbeInventory]:
        probes = []
        for username in self.list_probe_usernames():
            try:
                probes.append(self.read_probe(username))
            except (NotFoundError, RuntimeStateError):
                logger.warning(
                    "skipping unreadable probe inventory", extra={"probe": username}
                )
        return probes

    def read_access_key(self, username: str) -> str | None:
        """Deliberately separate from read_probe(): callers must ask for it."""
        if not NATS_USERNAME_PATTERN.match(username):
            raise NotFoundError.of("probe", username)
        values = read_env_file(self._settings.probe_dir / f"{username}.env")
        return values.get("ACCESS_KEY") or None

    # --- NATS accounts ------------------------------------------------------

    def nats_credential_paths(self) -> dict[str, Path]:
        paths = {}
        for path in sorted(self._settings.credential_dir.glob("*.env")):
            name = path.stem
            if name == "prtg-nats":
                # The shell used a fixed filename even for a custom core name.
                name = read_env_file(path).get("NATS_USERNAME", name)
            if NATS_USERNAME_PATTERN.fullmatch(name):
                paths[name] = path
        return paths

    def list_nats_usernames(self) -> list[str]:
        return list(self.nats_credential_paths())

    def credential_password(self, username: str) -> str | None:
        """The NATS password in clear.

        Only the deployment path calls this, and only to hand the value
        straight to the probe helper over the encrypted channel. It is never
        returned by an endpoint and never logged.
        """
        if not NATS_USERNAME_PATTERN.match(username):
            raise NotFoundError.of("credential", username)
        path = self.nats_credential_paths().get(username)
        if path is None:
            return None
        values = read_env_file(path)
        return values.get("NATS_PASSWORD") or None

    def credential_exists(self, username: str) -> bool:
        if not NATS_USERNAME_PATTERN.match(username):
            return False
        return username in self.nats_credential_paths()

    # --- iperf endpoints ----------------------------------------------------

    def list_iperf_endpoints(self) -> list[IperfEndpointRecord]:
        directory = self._settings.iperf_dir
        if not directory.is_dir():
            return []
        endpoints = []
        for path in sorted(directory.glob("*.env")):
            if not NAME_PATTERN.match(path.stem):
                continue
            values = read_env_file(path)
            management = values.get("IPERF_MANAGED", "").lower()
            ssh_port = _as_int(values.get("IPERF_SSH_PORT"), 0)
            valid_port = 1 <= ssh_port <= 65535
            managed = management in {"true", "yes", "1"} and valid_port
            external = management in {"false", "no", "0"} and valid_port
            endpoints.append(
                IperfEndpointRecord(
                    name=values.get("IPERF_NAME", path.stem),
                    host=values.get("IPERF_HOST", ""),
                    port=_as_int(values.get("IPERF_PORT"), 5201),
                    username=values.get("IPERF_USERNAME", ""),
                    kind=values.get("IPERF_KIND", "iperf3"),
                    updated_at=_as_datetime(values.get("IPERF_UPDATED")),
                    has_public_key=(directory / f"{path.stem}.pem").is_file(),
                    managed=managed,
                    takeover_required=not (managed or external),
                    ssh_port=ssh_port if valid_port else 22,
                )
            )
        return endpoints

    def read_iperf_endpoint(self, name: str) -> IperfEndpointRecord:
        if self.iperf_endpoint_exists(name):
            for endpoint in self.list_iperf_endpoints():
                if endpoint.name == name:
                    return endpoint
        raise NotFoundError.of("iperf_endpoint", name)

    # --- Certificates -------------------------------------------------------

    def ca_pem(self) -> str:
        path = self._settings.cert_dir / "ca.pem"
        if not path.is_file():
            raise RuntimeStateError(
                params={"path": str(path)}, details="public CA certificate not found"
            )
        return path.read_text(encoding="utf-8")

    def certificate_path(self, kind: str) -> Path:
        return self._settings.cert_dir / ("ca.pem" if kind == "ca" else "server.pem")

    # --- Writers ------------------------------------------------------------
    # The platform is a full peer of the retired management scripts now, so it
    # writes the same files with the same modes. Only these paths are written;
    # certificates and credentials go through Pki and NatsRuntime.

    @contextmanager
    def configuration_lock(self, username: str) -> Iterator[None]:
        # The recovery CLI shares the inventory but not the worker's job lease.
        # A pending id is recoverable only after its original writer has gone.
        if not NATS_USERNAME_PATTERN.fullmatch(username):
            raise NotFoundError.of("probe", username)
        # The first enrolment takes this lock before any inventory exists.
        self._settings.probe_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = self._settings.probe_dir / f".{username}.configuration.lock"
        lock.touch(mode=0o600, exist_ok=True)
        with lock.open("r") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ConflictError(
                    details="probe configuration already in progress"
                ) from exc
            yield

    def set_pending_transaction(self, username: str, transaction: str) -> None:
        self._update_probe_values(username, {"PENDING_TRANSACTION": transaction})

    def confirm_probe_configuration(
        self, username: str, *, probe_id: str, access_key: str, probe_name: str
    ) -> None:
        self._update_probe_values(
            username,
            {
                "PROBE_ID": probe_id,
                "ACCESS_KEY": access_key,
                "PROBE_NAME": probe_name,
                "PENDING_TRANSACTION": "",
            },
        )

    def write_probe_inventory(
        self,
        *,
        nats_username: str,
        ssh_host: str,
        ssh_port: int = 22,
        probe_id: str,
        access_key: str,
        probe_name: str,
        pending_transaction: str = "",
    ) -> None:
        if not NATS_USERNAME_PATTERN.match(nats_username):
            raise NotFoundError.of("probe", nats_username)
        path = self._settings.probe_dir / f"{nats_username}.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        # This rewrites the whole file, so anything it does not know about
        # would be dropped. The overlay peer is written by its own job and has
        # to survive a reconfiguration that has no reason to care about it -
        # losing the key here would strand the probe behind its own tunnel.
        content = (
            f"NATS_USERNAME={nats_username}\n"
            f"SSH_HOST={ssh_host}\n"
            f"SSH_PORT={ssh_port}\n"
            f"PENDING_TRANSACTION={pending_transaction}\n"
            f"PROBE_ID={probe_id}\n"
            f"ACCESS_KEY={access_key}\n"
            f"PROBE_NAME={probe_name}\n"
        ) + self._carried_lines(read_env_file(path) if path.is_file() else {})
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_text(content, encoding="utf-8")

    @staticmethod
    def _carried_lines(values: Mapping[str, str]) -> str:
        """The keys a reconfiguration must not drop, omitted where unset.

        write_probe_inventory() rewrites the whole file, and these are written
        by other paths: the overlay peer by its own job, the host override at
        enrollment, the PRTG object id when the probe is linked. Losing the
        first two would strand the probe behind its own tunnel, or point it
        at a name its site cannot resolve; losing the link would make a
        renamed PRTG object impossible to find by name.

        A probe that has none of them keeps the file it always had, which is what
        lets the shell tooling read both without knowing which it is looking
        at.
        """
        keys = (
            "OVERLAY_ADDRESS",
            "OVERLAY_PUBLIC_KEY",
            "OVERLAY_MODE",
            "OVERLAY_LAST_STATE",
            "OVERLAY_LAST_STATE_AT",
            "NATS_HOST_OVERRIDE",
            "PRTG_OBJECT_ID",
        )
        present = {key: values.get(key, "") for key in keys}
        if not any(present.values()):
            return ""
        return "".join(f"{key}={present[key]}\n" for key in keys)

    def write_probe_overlay(
        self,
        nats_username: str,
        *,
        address: str,
        public_key: str,
        mode: str,
        last_state: str = "",
        last_state_at: datetime | None = None,
    ) -> None:
        """Record the overlay peer, leaving the rest of the inventory alone.

        A partial update rather than a full rewrite: the overlay job knows the
        peer and nothing else, and reconstructing the access key just to write
        an address next to it would be a way to lose it.

        No state clears the time with it. A mode change writes the peer before
        it asks the probe, and a time left standing would vouch for a state
        that no longer exists.
        """
        self._update_probe_values(
            nats_username,
            {
                "OVERLAY_ADDRESS": address,
                "OVERLAY_PUBLIC_KEY": public_key,
                "OVERLAY_MODE": mode,
                "OVERLAY_LAST_STATE": last_state,
                "OVERLAY_LAST_STATE_AT": (
                    _format_datetime(last_state_at or datetime.now(UTC))
                    if last_state
                    else ""
                ),
            },
        )

    def write_probe_overlay_state(
        self, nats_username: str, last_state: str, observed_at: datetime
    ) -> None:
        """Record what the probe last said its tunnel is doing, and when.

        Separate from write_probe_overlay because the regular probe-info pass
        writes it: that pass knows the state and nothing about the peer, and
        rewriting address, key and mode from a copy read minutes earlier could
        undo an overlay job that changed them in between.
        """
        self._update_probe_values(
            nats_username,
            {
                "OVERLAY_LAST_STATE": last_state,
                "OVERLAY_LAST_STATE_AT": _format_datetime(observed_at),
            },
        )

    def write_probe_nats_host(self, nats_username: str, host: str) -> None:
        """Record the address this probe should use instead of NATS_FQDN.

        Written at enrolment for an outpost that reaches this platform only
        through the tunnel: its site has no name server that knows NATS_FQDN,
        so the name would be a dead end no matter how good the tunnel is.
        """
        self._update_probe_values(nats_username, {"NATS_HOST_OVERRIDE": host})

    def write_probe_prtg_object_id(self, nats_username: str, object_id: str) -> None:
        """Link this probe to its object in PRTG, or unlink it with "".

        A partial update for the same reason as the overlay peer: the link
        is all this path knows about.
        """
        self._update_probe_values(nats_username, {"PRTG_OBJECT_ID": object_id})

    def claim_probe_prtg_object_id(
        self, nats_username: str, object_id: str, *, only_if_unlinked: bool = False
    ) -> str | None:
        """Link this probe to a PRTG object no other probe here is linked to.

        Returns the probe that holds the object instead, and writes nothing
        then. The check and the write sit under one exclusive lock, the way
        the shared known_hosts file is guarded: two links of the same object,
        from two requests or two workers, cannot both find it free.
        An automatic claim also yields to a link made since the inventory
        was read, returning this probe's own username in that case.
        """
        lock_path = self._settings.probe_dir / ".prtg-links.lock"
        lock_path.touch(mode=0o600, exist_ok=True)
        with lock_path.open("r", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                for entry in self.read_all_probes():
                    if (
                        only_if_unlinked
                        and entry.nats_username == nats_username
                        and entry.prtg_object_id is not None
                    ):
                        return nats_username
                    if (
                        entry.prtg_object_id == object_id
                        and entry.nats_username != nats_username
                    ):
                        return entry.nats_username
                self.write_probe_prtg_object_id(nats_username, object_id)
                return None
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def clear_probe_overlay(self, nats_username: str) -> None:
        self._update_probe_values(
            nats_username,
            {
                "OVERLAY_ADDRESS": "",
                "OVERLAY_PUBLIC_KEY": "",
                "OVERLAY_MODE": "off",
                "OVERLAY_LAST_STATE": "",
                "OVERLAY_LAST_STATE_AT": "",
            },
        )

    def adopt_reported_address(
        self,
        nats_username: str,
        answered_host: str,
        reported: tuple[str, ...],
    ) -> str | None:
        """Take the site address a probe reports as its new fallback route.

        ADR 0011. Only when the answer came over the overlay - an answer over
        the cached address proves that address works, even if the probe
        reports another: behind NAT it sees its private address while this
        platform reaches the public one. And only with a single candidate; a
        probe on two site networks gives no way to tell which one is reachable
        from here. The shell tooling applies the same rule in
        adopt_reported_address().

        Returns the address taken, or None when nothing changed.
        """
        inventory = self.read_probe(nats_username)
        if not inventory.overlay_address or answered_host != inventory.overlay_address:
            return None
        if len(reported) != 1:
            return None
        (address,) = reported
        if address == inventory.ssh_host or not NATS_HOST_PATTERN.match(address):
            return None
        self._update_probe_values(nats_username, {"SSH_HOST": address})
        logger.info(
            "probe reports a new site address",
            extra={
                "probe": nats_username,
                "address": address,
                "previous": inventory.ssh_host,
            },
        )
        return address

    def _update_probe_values(
        self, nats_username: str, updates: Mapping[str, str]
    ) -> None:
        if not NATS_USERNAME_PATTERN.match(nats_username):
            raise NotFoundError.of("probe", nats_username)
        path = self._settings.probe_dir / f"{nats_username}.env"
        if not path.is_file():
            raise NotFoundError.of("probe", nats_username)
        self._update_values(path, updates)

    @staticmethod
    def _update_values(path: Path, updates: Mapping[str, str]) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        remaining = dict(updates)
        rewritten = []
        for line in lines:
            key, separator, _ = line.partition("=")
            if separator and key in remaining:
                rewritten.append(f"{key}={remaining.pop(key)}")
            else:
                rewritten.append(line)
        rewritten.extend(f"{key}={value}" for key, value in remaining.items())
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_text("\n".join(rewritten) + "\n", encoding="utf-8")

    def adopt_iperf_record(self, name: str, *, managed: bool, ssh_port: int) -> None:
        """Keep even the original password timestamp: only the access changed."""
        if not self.iperf_endpoint_exists(name):
            raise NotFoundError.of("iperf_endpoint", name)
        self._update_values(
            self._settings.iperf_dir / f"{name}.env",
            {"IPERF_MANAGED": str(managed).lower(), "IPERF_SSH_PORT": str(ssh_port)},
        )

    def write_iperf_record(
        self,
        *,
        name: str,
        host: str,
        port: int,
        username: str,
        password: str,
        public_key_pem: str | None = None,
        managed: bool = True,
        ssh_port: int = 22,
        kind: str = "iperf3",
    ) -> None:
        """The endpoint's record and its public key, in the format
        ``./prtg-nats iperf-server`` has always written.

        Byte-compatible on purpose: the shell tooling still reads these files,
        and an endpoint set up from the browser has to be one the command line
        can deploy, show and revoke without knowing where it came from.

        The public key is optional because a rotation does not produce a new
        one - the key pair on the endpoint stays untouched, and overwriting the
        stored copy with nothing would cost every probe its ability to encrypt
        the credentials it sends.
        """
        if not NAME_PATTERN.match(name):
            raise NotFoundError.of("iperf_endpoint", name)
        directory = self._settings.iperf_dir
        directory.mkdir(parents=True, exist_ok=True)
        record = directory / f"{name}.env"
        content = (
            f"IPERF_NAME={name}\n"
            f"IPERF_KIND={kind}\n"
            f"IPERF_HOST={host}\n"
            f"IPERF_PORT={port}\n"
            f"IPERF_USERNAME={username}\n"
            f"IPERF_PASSWORD={password}\n"
            f"IPERF_MANAGED={'true' if managed else 'false'}\n"
            f"IPERF_SSH_PORT={ssh_port}\n"
            f"IPERF_UPDATED={_format_datetime(datetime.now(UTC))}\n"
        )
        record.touch(mode=0o600, exist_ok=True)
        record.chmod(0o600)
        record.write_text(content, encoding="utf-8")

        if public_key_pem is None:
            return
        key_file = directory / f"{name}.pem"
        key_file.touch(mode=0o600, exist_ok=True)
        key_file.chmod(0o600)
        key_file.write_text(public_key_pem, encoding="utf-8")

    def remove_iperf_record(self, name: str) -> None:
        """Forget an endpoint here. What runs on that host is not touched by
        this - removing the service is a request over its own channel."""
        if not NAME_PATTERN.match(name):
            raise NotFoundError.of("iperf_endpoint", name)
        directory = self._settings.iperf_dir
        (directory / f"{name}.env").unlink(missing_ok=True)
        (directory / f"{name}.pem").unlink(missing_ok=True)

    def iperf_endpoint_exists(self, name: str) -> bool:
        if not NAME_PATTERN.match(name):
            return False
        return (self._settings.iperf_dir / f"{name}.env").is_file()

    def _sidecar(self, nats_username: str, suffix: str) -> Path:
        if not NATS_USERNAME_PATTERN.match(nats_username):
            raise NotFoundError.of("probe", nats_username)
        return self._settings.probe_dir / f"{nats_username}.{suffix}"

    def _remember_line(self, path: Path, value: str) -> None:
        lines = set(self._read_lines(path))
        if value in lines:
            return
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{value}\n")

    def _forget_line(self, path: Path, value: str) -> None:
        lines = [line for line in self._read_lines(path) if line != value]
        if not path.exists():
            return
        if lines:
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            path.chmod(0o600)
        else:
            path.unlink()

    def remember_sensor(self, nats_username: str, sensor: str) -> None:
        """Record a deployed sensor in USER.sensors - the bookkeeping the CLI
        views and the desired-state fallback both read."""
        self._remember_line(self._sidecar(nats_username, "sensors"), sensor)

    def forget_sensor(self, nats_username: str, sensor: str) -> None:
        self._forget_line(self._sidecar(nats_username, "sensors"), sensor)

    def remember_iperf(self, nats_username: str, endpoint: str) -> None:
        self._remember_line(self._sidecar(nats_username, "iperf"), endpoint)

    def forget_iperf(self, nats_username: str, endpoint: str) -> None:
        self._forget_line(self._sidecar(nats_username, "iperf"), endpoint)

    def assigned_iperf(self, nats_username: str) -> tuple[str, ...]:
        """The endpoints one probe is meant to measure against.

        The counterpart of assigned_profiles for the endpoints, and read for
        the same reason: a rollout deploys what a probe is meant to hold, not
        everything the installation happens to know.
        """
        return self._read_lines(self._sidecar(nats_username, "iperf"))

    def assigned_trusted_cas(self, nats_username: str) -> tuple[str, ...]:
        """The outside CAs one probe's host is meant to trust, by SHA-256."""
        return self._read_lines(self._sidecar(nats_username, TRUSTED_CA_SUFFIX))

    def change_trusted_cas(
        self, nats_username: str, *, assign: Iterable[str], unassign: Iterable[str]
    ) -> None:
        path = self._sidecar(nats_username, TRUSTED_CA_SUFFIX)
        for sha256 in unassign:
            self._forget_line(path, sha256)
        for sha256 in assign:
            self._remember_line(path, sha256)

    def trusted_ca_holders(self) -> dict[str, list[str]]:
        """The probes each outside CA is assigned to."""
        holders: dict[str, list[str]] = {}
        for username in self.list_probe_usernames():
            for sha256 in self.assigned_trusted_cas(username):
                holders.setdefault(sha256, []).append(username)
        return holders

    def remove_probe(self, nats_username: str) -> None:
        """Delete the inventory and its sidecars - the unenroll bookkeeping."""
        for suffix in ("env", "sensors", "iperf", "profiles", TRUSTED_CA_SUFFIX):
            self._sidecar(nats_username, suffix).unlink(missing_ok=True)

    # --- Sensor variants ----------------------------------------------------
    #
    # A variant is a profile file plus the certificates and keys that belong
    # to it, kept centrally under runtime/sensor-profiles/ - in the same
    # protected, git-ignored area as the NATS passwords, and in the byte format
    # "./prtg-nats sensor profile" has always written, so a variant filled in
    # from the interface is one the command line can deploy again.

    def _profile_dir(self, sensor: str) -> Path:
        if not NAME_PATTERN.match(sensor):
            raise NotFoundError.of("sensor", sensor)
        return self._settings.sensor_profile_dir / sensor

    def _profile_path(self, sensor: str, profile: str) -> Path:
        if not NAME_PATTERN.match(profile):
            raise NotFoundError.of("sensor_profile", profile)
        return self._profile_dir(sensor) / f"{profile}.env"

    def _profile_file_dir(self, sensor: str, profile: str) -> Path:
        if not NAME_PATTERN.match(profile):
            raise NotFoundError.of("sensor_profile", profile)
        return self._profile_dir(sensor) / "files" / profile

    def write_sensor_profile(
        self, sensor: str, profile: str, values: dict[str, str]
    ) -> None:
        """Store one variant.

        The probe helper accepts a profile as comments and ``KEY=VALUE`` lines
        and nothing else, so a value carrying a line break is refused here
        rather than on the probe: the same rejection, but with a field name
        attached to it.
        """
        path = self._profile_path(sensor, profile)
        lines = [
            "# Written by the PRTG-NATS web platform.",
            f"# Variant {profile} of {sensor}.",
        ]
        for key in sorted(values):
            value = values[key]
            if not PROFILE_KEY_PATTERN.match(key):
                raise RuntimeStateError(
                    params={"sensor": sensor, "key": key},
                    details="a profile key is upper case, digits and underscores",
                )
            if any(character in value for character in "\n\r\x00"):
                raise RuntimeStateError(
                    params={"sensor": sensor, "key": key},
                    details="a profile value cannot contain a line break",
                )
            lines.append(f"{key}={value}")

        path.parent.mkdir(parents=True, exist_ok=True)
        # 0700 on the directories as well: the file mode alone would still let
        # anything list which variants exist and for which sites.
        self._settings.sensor_profile_dir.chmod(0o700)
        path.parent.chmod(0o700)
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def read_sensor_profile(self, sensor: str, profile: str) -> dict[str, str]:
        path = self._profile_path(sensor, profile)
        if not path.is_file():
            raise NotFoundError.of("sensor_profile", f"{sensor}/{profile}")
        return read_env_file(path)

    def sensor_profile_exists(self, sensor: str, profile: str) -> bool:
        return self._profile_path(sensor, profile).is_file()

    def sensor_profile_content(self, sensor: str, profile: str) -> str:
        """The file as it goes to the probe, byte for byte."""
        path = self._profile_path(sensor, profile)
        if not path.is_file():
            raise NotFoundError.of("sensor_profile", f"{sensor}/{profile}")
        return path.read_text(encoding="utf-8")

    def list_sensor_profiles(self, sensor: str) -> list[SensorProfileRecord]:
        directory = self._profile_dir(sensor)
        if not directory.is_dir():
            return []
        assignments = self._profile_assignments()
        records = []
        for path in sorted(directory.glob("*.env")):
            name = path.stem
            if not NAME_PATTERN.match(name):
                continue
            records.append(
                SensorProfileRecord(
                    sensor=sensor,
                    name=name,
                    updated_at=datetime.fromtimestamp(path.stat().st_mtime, tz=UTC),
                    files=tuple(self.list_sensor_profile_files(sensor, name)),
                    probes=tuple(sorted(assignments.get((sensor, name), ()))),
                )
            )
        return records

    def remove_sensor_profile(self, sensor: str, profile: str) -> None:
        """Forget a variant here. What sits on the probes is a separate
        request, which the job makes before this."""
        self._profile_path(sensor, profile).unlink(missing_ok=True)
        directory = self._profile_file_dir(sensor, profile)
        if directory.is_dir():
            for entry in directory.iterdir():
                entry.unlink()
            directory.rmdir()

    def write_sensor_profile_file(
        self, sensor: str, profile: str, key: str, filename: str, payload: bytes
    ) -> None:
        """Store a certificate or key of one variant.

        Replaces whatever was under this key before, extension included: the
        path is written into the profile, and two files for one key would leave
        the profile pointing at the one that is no longer meant.
        """
        if not PROFILE_KEY_PATTERN.match(key):
            raise NotFoundError.of("sensor_profile_file", key)
        if "/" in filename or filename.startswith("."):
            raise NotFoundError.of("sensor_profile_file", filename)
        directory = self._profile_file_dir(sensor, profile)
        directory.mkdir(parents=True, exist_ok=True)
        self._settings.sensor_profile_dir.chmod(0o700)
        for parent in (directory.parent.parent, directory.parent, directory):
            parent.chmod(0o700)
        for existing in directory.glob(f"{key}.*"):
            existing.unlink()
        path = directory / filename
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_bytes(payload)

    def list_sensor_profile_files(
        self, sensor: str, profile: str
    ) -> list[SensorProfileFile]:
        directory = self._profile_file_dir(sensor, profile)
        if not directory.is_dir():
            return []
        files = []
        for path in sorted(directory.iterdir()):
            if not path.is_file():
                continue
            payload = path.read_bytes()
            files.append(
                SensorProfileFile(
                    key=path.stem,
                    filename=path.name,
                    size_bytes=len(payload),
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
        return files

    def read_sensor_profile_file(self, sensor: str, profile: str, key: str) -> bytes:
        if not PROFILE_KEY_PATTERN.match(key):
            raise NotFoundError.of("sensor_profile_file", key)
        directory = self._profile_file_dir(sensor, profile)
        for path in sorted(directory.glob(f"{key}.*")):
            return path.read_bytes()
        raise NotFoundError.of("sensor_profile_file", f"{sensor}/{profile}/{key}")

    def remove_sensor_profile_file(self, sensor: str, profile: str, key: str) -> None:
        if not PROFILE_KEY_PATTERN.match(key):
            raise NotFoundError.of("sensor_profile_file", key)
        for path in self._profile_file_dir(sensor, profile).glob(f"{key}.*"):
            path.unlink()

    # --- Which variant belongs on which probe -------------------------------
    #
    # In runtime/probes/USER.profiles, one "sensor/variant" per line. Desired
    # state rather than bookkeeping, the same way USER.sensors is: it is what
    # a rollout reads to know which variants have to travel with the sensor.

    def assign_profile(self, nats_username: str, sensor: str, profile: str) -> None:
        self._remember_line(
            self._sidecar(nats_username, "profiles"), f"{sensor}/{profile}"
        )

    def unassign_profile(self, nats_username: str, sensor: str, profile: str) -> None:
        self._forget_line(
            self._sidecar(nats_username, "profiles"), f"{sensor}/{profile}"
        )

    def assigned_profiles(
        self, nats_username: str, sensor: str | None = None
    ) -> tuple[str, ...]:
        """The variants one probe is meant to hold, for one sensor or all."""
        entries = self._read_lines(self._sidecar(nats_username, "profiles"))
        pairs = [entry.partition("/") for entry in entries]
        return tuple(
            profile
            for name, separator, profile in pairs
            if separator and profile and (sensor is None or name == sensor)
        )

    def missing_assignments(
        self, nats_username: str
    ) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
        """Variants and endpoints assigned to a probe that no longer exist.

        The first part holds ``(sensor, variant)`` pairs, the second endpoint
        names. A line no name pattern accepts counts as missing as well: no
        rollout can deploy it either.
        """
        variants: list[tuple[str, str]] = []
        for entry in self._read_lines(self._sidecar(nats_username, "profiles")):
            sensor, separator, profile = entry.partition("/")
            if not separator or not profile:
                continue
            try:
                exists = self.sensor_profile_exists(sensor, profile)
            except NotFoundError:
                exists = False
            if not exists:
                variants.append((sensor, profile))
        endpoints = tuple(
            name
            for name in self.assigned_iperf(nats_username)
            if not self.iperf_endpoint_exists(name)
        )
        return tuple(variants), endpoints

    def _profile_assignments(self) -> dict[tuple[str, str], list[str]]:
        """Every assignment, keyed by variant - the reverse of the sidecars."""
        assignments: dict[tuple[str, str], list[str]] = {}
        for username in self.list_probe_usernames():
            for entry in self._read_lines(self._sidecar(username, "profiles")):
                name, separator, profile = entry.partition("/")
                if separator and profile:
                    assignments.setdefault((name, profile), []).append(username)
        return assignments

    def read_iperf_profile_material(self, name: str) -> IperfProfileMaterial:
        """Everything the profile of one endpoint is made of.

        Only the profile-deployment path calls this; the values go straight to
        the probe helper over the encrypted channel.
        """
        import base64

        if not NAME_PATTERN.match(name):
            raise NotFoundError.of("iperf_endpoint", name)
        record = self._settings.iperf_dir / f"{name}.env"
        key_file = self._settings.iperf_dir / f"{name}.pem"
        if not record.is_file():
            raise NotFoundError.of("iperf_endpoint", name)
        values = read_env_file(record)
        password = values.get("IPERF_PASSWORD", "")
        if not password:
            raise RuntimeStateError(
                params={"endpoint": name},
                details="endpoint record has no password",
            )
        public_key_b64 = ""
        if key_file.is_file():
            public_key_b64 = base64.b64encode(key_file.read_bytes()).decode("ascii")
        return IperfProfileMaterial(
            password=password,
            public_key_b64=public_key_b64,
            host=values.get("IPERF_HOST", ""),
            port=_as_int(values.get("IPERF_PORT"), 5201),
            username=values.get("IPERF_USERNAME", ""),
        )

    # --- Helpers ------------------------------------------------------------

    @staticmethod
    def _read_lines(path: Path) -> tuple[str, ...]:
        try:
            content = path.read_text(encoding="utf-8")
        except (FileNotFoundError, PermissionError):
            return ()
        return tuple(
            line.strip()
            for line in content.splitlines()
            if line.strip() and not line.startswith("#")
        )


def _as_int(value: str | None, default: int) -> int:
    try:
        return int(value) if value else default
    except ValueError:
        return default


# The shape "date -u +%Y-%m-%dT%H:%M:%SZ" writes, so the shell tooling and
# this side read and write the same timestamps.
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _as_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, _TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def _format_datetime(value: datetime) -> str:
    return value.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)
