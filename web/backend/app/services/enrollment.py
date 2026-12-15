"""Enrolling a host by invitation.

The shell tooling opened an SSH session to the target as its administrator and
worked from there. That needs a stranger's root password to travel through
this process, and it needs the platform to be able to reach the host at the
moment of enrolment.

This turns the direction around. The platform mints a single-use token and
prints a command; an operator runs that command on the host; the host installs
the restricted management access itself and reports back. What crosses the
wire is a secret this platform issued and can revoke - not a standing
administrator credential - and the host proves it is the intended one by being
where the operator typed the command.

After that, nothing changes: the management channel is the same restricted
SSH forced command it always was, and the same libexec/enroll-probe.sh
installs it. That script is served, not reimplemented.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import Update, and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import EnrollmentTokenInvalidError, RuntimeStateError
from app.core.security import hash_session_token
from app.domain.enums import JobStatus
from app.infrastructure.certificates import fingerprint_of_pem
from app.infrastructure.helper_signing import HelperSigner
from app.infrastructure.overlay import (
    CORE_ADAPTER_PORT,
    INTERFACE,
    OverlayRuntime,
    PendingPeer,
    generate_keypair,
)
from app.infrastructure.pki import Pki
from app.infrastructure.runtime_files import RuntimeFileStore, SiteSettings
from app.persistence.models.inventory import EnrollmentToken
from app.persistence.models.jobs import Job
from app.services.auth import Principal

# Long enough that guessing is not a strategy, short enough to retype from a
# screen if copy and paste is not available.
TOKEN_BYTES = 32

# The window an operator needs to walk to a console and paste a command. Long
# enough to be practical, short enough that a forgotten invitation expires on
# its own rather than waiting to be found.
DEFAULT_TTL_MINUTES = 60

# How old a reservation has to be before a prune may take it. Far longer than
# the request that issues or redeems an invitation takes to commit, far
# shorter than the five minutes an invitation lives at the least - so it never
# keeps an expired key for long, and never drops one whose invitation or job
# is still being written.
RESERVATION_SETTLE_SECONDS = 60


class InvitationKind(StrEnum):
    """What an invitation enrols. A closed set, stored as its plain value.

    A StrEnum rather than a new column type: the database keeps the strings
    it always had, and a value read back from it still compares equal.
    """

    PROBE = "probe"
    IPERF = "iperf"


PROBE = InvitationKind.PROBE
IPERF = InvitationKind.IPERF

# Step one of a tunnel enrolment. Debian and Ubuntu carry wireguard-tools in
# the main archive; on RHEL 9 it comes from EPEL, which the operator has to
# enable - the interface says so beside this command rather than adding a
# repository to somebody's host.
INSTALL_WIREGUARD = "sudo apt-get install -y wireguard-tools"


@dataclass(frozen=True, slots=True)
class EnrolmentStep:
    """One command an operator runs on the probe, before the one-liner.

    ``key`` names the step; the interface holds its heading and its note, so
    the wording stays translatable and out of here.
    """

    key: str
    command: str
    # True where the command carries the probe's private overlay key, so the
    # warning sits on that step alone instead of over everything.
    carries_secret: bool = False


# What the bootstrap script is allowed to fetch. A closed set, because the
# request that fetches these carries a valid token but no identity beyond it.
PROBE_ASSETS: dict[str, str] = {
    "enroll-probe.sh": "libexec/enroll-probe.sh",
    "prtg-nats-probe-helper": "libexec/prtg-nats-probe-helper",
    "install-mpp.sh": "install-mpp.sh",
}
_IPERF_ENDPOINT_DIR = "sensors/iperf-throughput/endpoint"
IPERF_ASSETS: dict[str, str] = {
    "iperf-enroll.sh": "libexec/iperf-enroll.sh",
    "prtg-nats-iperf-helper": "libexec/prtg-nats-iperf-helper",
    # Installed next to the helper, which calls it rather than reimplementing
    # what it does. It is also the manual path the sensor's README documents,
    # so it stays where the sensor keeps it.
    "setup-iperf3-endpoint.sh": f"{_IPERF_ENDPOINT_DIR}/setup-iperf3-endpoint.sh",
}


@dataclass(frozen=True, slots=True)
class CaMaterial:
    """The command verifies the PEM file; operators compare the DER fingerprint."""

    pem: str
    file_sha256: str
    fingerprint: str


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """The cleartext token, which exists only in this return value."""

    token: str
    record: EnrollmentToken


@dataclass(frozen=True, slots=True)
class EnrolmentTarget:
    """What the caller asked to create, resolved against the site settings."""

    kind: InvitationKind
    payload: dict[str, Any]
    expected_host: str | None
    ttl_minutes: int


def _update_unspent(record: EnrollmentToken) -> Update:
    # Revocation and redemption compete for the same row. Only the winner
    # may start a job or remove the peer reserved for that job.
    return (
        update(EnrollmentToken)
        .where(
            EnrollmentToken.id == record.id,
            EnrollmentToken.redeemed_at.is_(None),
            EnrollmentToken.revoked_at.is_(None),
        )
        .execution_options(synchronize_session="fetch")
    )


class EnrollmentService:
    def __init__(self, db: AsyncSession, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._runtime = RuntimeFileStore(settings)

    # --- Issuing ------------------------------------------------------------

    async def issue(
        self, target: EnrolmentTarget, principal: Principal | None
    ) -> IssuedToken:
        token = secrets.token_urlsafe(TOKEN_BYTES)
        payload = dict(target.payload)
        if target.kind == PROBE:
            # Before the new reservation, so an address freed by an invitation
            # that expired unnoticed can be handed out again straight away.
            await self.prune_overlay_reservations()
            payload.update(await self._reserve_overlay_address())
            if payload.get("overlay_bootstrap") and payload.get("overlay_address"):
                # "on", never the site default. This probe has no direct path
                # by definition, and "auto" only moves NATS onto the tunnel
                # after three failed checks a minute apart - so the callback at
                # the end of the bootstrap would leave over a route that is not
                # there yet. It is also the honest setting: "auto" here would
                # measure a path that does not exist, once a minute, forever.
                payload["overlay_mode"] = "on"
        record = EnrollmentToken(
            kind=target.kind,
            token_hash=hash_session_token(token),
            payload=payload,
            expected_host=target.expected_host,
            expires_at=datetime.now(UTC) + timedelta(minutes=target.ttl_minutes),
            created_by_id=getattr(principal, "user_id", None),
            created_by_name=getattr(principal, "username", None),
        )
        self._db.add(record)
        # The reservation is named after the invitation, so it cannot be
        # written before the invitation has an id.
        await self._db.flush()
        if payload.get("overlay_bootstrap"):
            self._reserve_overlay_peer(record)
        return IssuedToken(token=token, record=record)

    def _reserve_overlay_peer(self, record: EnrollmentToken) -> None:
        """Put this invitation's peer into the hub before the probe speaks.

        The whole point of the tunnel-first enrolment: a probe that cannot
        reach the platform cannot report a public key first, so the platform
        makes the pair, keeps the peer here and hands the private half over in
        the bootstrap script (ADR 0010).
        """
        address = record.payload.get("overlay_address")
        if not address:
            raise RuntimeStateError(
                details="the overlay reserved no address for this invitation"
            )
        overlay = OverlayRuntime(self._settings)
        private_key, public_key = generate_keypair()
        overlay.write_pending_peer(
            PendingPeer(
                token_id=record.id,
                nats_username=str(record.payload.get("nats_username") or ""),
                address=str(address),
                private_key=private_key,
                public_key=public_key,
                mode=str(record.payload.get("overlay_mode") or "auto"),
            )
        )
        # The hub picks this up on its own: the entrypoint polls the file and
        # runs "wg syncconf", so no tunnel that is already up is disturbed.
        overlay.write_hub_config()

    async def prune_overlay_reservations(self) -> tuple[str, ...]:
        """Drop every reserved peer whose invitation is no longer open.

        A reservation is a working overlay key. An invitation expires; the key
        it handed out would not, so it has to be taken away when the invitation
        stops being usable - including the ones that expired while nothing was
        running to notice.
        """
        overlay = OverlayRuntime(self._settings)
        if not overlay.pending_peers():
            return ()
        keep = {record.id for record in await self._holding_overlay_claims()}
        dropped = overlay.prune_pending_peers(
            keep, settle_seconds=RESERVATION_SETTLE_SECONDS
        )
        # Rendering needs the hub key. Without one there is no hub to render
        # for, and the keys are gone either way - which is the part that
        # matters here.
        if dropped and overlay.has_hub_key():
            overlay.write_hub_config()
        return dropped

    async def _holding_overlay_claims(self) -> list[EnrollmentToken]:
        """Probe invitations whose key and address are still spoken for.

        That is every open invitation, and every redeemed one whose enrolment
        job has not finished yet. Redeeming takes the invitation off the open
        list, but the job only takes the peer over into the inventory once it
        runs - possibly minutes later, behind other jobs, and after the
        invitation itself expired. Until then the invitation is the only
        record of the address the probe was promised, and for a tunnel-first
        enrolment the reservation is the only record of its key. Once the job
        has ended, however it ended, the claim goes: a successful job wrote
        the inventory, and a failed or cancelled one leaves nothing anybody
        will use. A redeemed invitation without its job row is orphaned and
        gives up its claim too.

        One query, not the open list and the redeemed list one after the
        other: an invitation redeemed between two reads would be in neither.
        """
        now = datetime.now(UTC)
        result = await self._db.execute(
            select(EnrollmentToken)
            .outerjoin(Job, Job.id == EnrollmentToken.job_id)
            .where(
                EnrollmentToken.kind == PROBE,
                EnrollmentToken.revoked_at.is_(None),
                or_(
                    and_(
                        EnrollmentToken.redeemed_at.is_(None),
                        EnrollmentToken.expires_at > now,
                    ),
                    and_(
                        EnrollmentToken.redeemed_at.is_not(None),
                        Job.status.not_in(
                            [status for status in JobStatus if status.is_terminal]
                        ),
                    ),
                ),
            )
        )
        return list(result.scalars().all())

    async def _reserve_overlay_address(self) -> dict[str, str]:
        """Promise this invitation an address, if there is an overlay at all.

        Reserved when the invitation is issued rather than when it is redeemed,
        because that is the only moment the platform is certain to be talking
        to somebody: a probe behind NAT reports in once and is never reachable
        the other way, so its tunnel has to be configurable from the script it
        was handed.
        """
        overlay = OverlayRuntime(self._settings)
        settings = overlay.settings()
        if not settings.enabled or not settings.endpoint:
            return {}
        overlay.check_endpoint_collision()
        # Not only open invitations: a probe enrolled without the tunnel has
        # no reservation file, so between its callback and the job writing the
        # inventory the redeemed invitation is all that holds its address.
        reserved = [
            record.payload["overlay_address"]
            for record in await self._holding_overlay_claims()
            if record.payload.get("overlay_address")
        ]
        return {
            "overlay_address": overlay.allocate_address(reserved),
            "overlay_mode": settings.default_mode,
        }

    async def list_open(self, kind: InvitationKind) -> list[EnrollmentToken]:
        """Invitations that could still be used, newest first."""
        now = datetime.now(UTC)
        result = await self._db.execute(
            select(EnrollmentToken)
            .where(
                EnrollmentToken.kind == kind,
                EnrollmentToken.redeemed_at.is_(None),
                EnrollmentToken.revoked_at.is_(None),
                EnrollmentToken.expires_at > now,
            )
            .order_by(EnrollmentToken.created_at.desc())
        )
        return list(result.scalars().all())

    async def get(
        self, token_id: str, *, kind: InvitationKind | None = None
    ) -> EnrollmentToken:
        """One invitation by id, in whatever state it is in.

        Deliberately unfiltered, unlike list_open(). Redeeming an invitation
        and writing the job id it started happen in the same request, so an
        invitation leaves the open list at the very moment it gains the job
        id - anything watching only that list loses the record exactly when
        the interesting part appears.
        """
        record = await self._db.get(EnrollmentToken, token_id)
        if record is None:
            raise EnrollmentTokenInvalidError()
        if kind is not None and record.kind != kind:
            raise EnrollmentTokenInvalidError()
        return record

    async def revoke(
        self, token_id: str, *, kind: InvitationKind | None = None
    ) -> EnrollmentToken | None:
        """Withdraw an invitation nobody has redeemed yet.

        ``kind`` is checked against the stored row as well as typed here. The
        id comes from the URL of one kind's route, and without the check the
        probe route could withdraw an iperf invitation and the other way
        round. None leaves the check to the caller.
        """
        record = await self.get(token_id, kind=kind)
        revoked = await self._db.scalar(
            _update_unspent(record)
            .values(revoked_at=datetime.now(UTC))
            .returning(EnrollmentToken.id)
        )
        if revoked is None:
            return None
        # Revoking has to take the overlay key with it, or the invitation is
        # withdrawn while the tunnel it handed out still works.
        self.drop_overlay_reservation(record)
        return record

    def drop_overlay_reservation(self, record: EnrollmentToken) -> None:
        """Forget the peer reserved for this invitation, if there was one."""
        overlay = OverlayRuntime(self._settings)
        if overlay.drop_pending_peer(record.id) and overlay.has_hub_key():
            overlay.write_hub_config()

    # --- Redeeming ----------------------------------------------------------

    async def resolve(
        self, token: str, *, kind: InvitationKind | None = None
    ) -> EnrollmentToken:
        """Find a usable token, or refuse without saying which rule it broke.

        Looked up by hash, so a database dump does not hand out live
        invitations, and the lookup is a plain equality on a unique column -
        no comparison of the caller's secret against a stored one.
        """
        result = await self._db.execute(
            select(EnrollmentToken).where(
                EnrollmentToken.token_hash == hash_session_token(token)
            )
        )
        record = result.scalar_one_or_none()
        if record is None:
            raise EnrollmentTokenInvalidError()
        if kind is not None and record.kind != kind:
            raise EnrollmentTokenInvalidError()
        if record.revoked_at is not None or record.redeemed_at is not None:
            raise EnrollmentTokenInvalidError()
        if record.expires_at <= datetime.now(UTC):
            raise EnrollmentTokenInvalidError()
        return record

    async def redeem(
        self,
        record: EnrollmentToken,
        *,
        source_ip: str | None,
        reported: dict[str, Any],
    ) -> None:
        """Claim the invitation in the transaction that creates its job."""
        now = datetime.now(UTC)
        expires_at = await self._db.scalar(
            _update_unspent(record)
            .where(EnrollmentToken.expires_at > now)
            .values(redeemed_at=now, source_ip=source_ip, reported=reported)
            .returning(EnrollmentToken.expires_at)
        )
        # The invitation can expire while the UPDATE waits for another writer.
        # Raising here rolls the claim back with the rest of the request.
        if expires_at is None or expires_at <= datetime.now(UTC):
            raise EnrollmentTokenInvalidError()
        if record.kind == PROBE:
            # Until this request commits, a prune elsewhere sees neither the
            # claim nor the job. If the invitation runs out in that moment it
            # is not open any more either, so the reservation would go with
            # the job about to need it. A fresh timestamp puts it inside the
            # settling window that also covers an invitation being issued.
            OverlayRuntime(self._settings).touch_pending_peer(record.id)

    # --- What the host fetches ----------------------------------------------

    def asset_path(self, kind: str, name: str) -> Path:
        """Resolve a named asset, never a caller-supplied path.

        The lookup is a dictionary rather than a join against asset_dir: the
        request carries a valid token, but a token is not a reason to let the
        caller name a file.
        """
        table = PROBE_ASSETS if kind == PROBE else IPERF_ASSETS
        relative = table.get(name)
        if relative is None:
            raise EnrollmentTokenInvalidError()
        path = self._settings.asset_dir / relative
        if not path.is_file():
            raise RuntimeStateError(
                params={"path": str(path)}, details=f"asset is missing: {name}"
            )
        return path

    # --- The rendered script ------------------------------------------------

    def base_url(self, *, by_address: bool = False) -> str:
        """Where the host reaches this platform, over TLS.

        The name, not the address: it is the name in the certificate the probe
        just learned to trust. The port is left out when it is the default
        one - this URL is pasted into a one-liner and read back from runbooks.

        ``by_address`` is for a probe enrolling over the tunnel. Its site has
        no name server that knows this one, so the name would be a dead end
        even with the tunnel up. The certificate carries NATS_HOST_IP as a SAN
        (see infrastructure/pki.py), so the address is verified just as fully -
        it is only less readable.
        """
        site = self._runtime.site_settings()
        if by_address:
            if not site.nats_host_ip:
                raise RuntimeStateError(details="NATS_HOST_IP is not configured")
            host = site.nats_host_ip
        else:
            if not site.web_fqdn:
                raise RuntimeStateError(details="NATS_FQDN is not configured")
            host = site.web_fqdn
        port = self._settings.web_https_port
        if port == 443:
            return f"https://{host}"
        return f"https://{host}:{port}"

    def ca_material(self) -> CaMaterial:
        """Derive both digests from the same copy, even during CA rotation."""
        ca_path = self._settings.cert_dir / "ca.pem"
        if not ca_path.is_file():
            raise RuntimeStateError(
                params={"path": str(ca_path)},
                details="CA is missing; initialise the runtime first",
            )
        data = ca_path.read_bytes()
        pem = data.decode("utf-8").strip()
        fingerprint = fingerprint_of_pem(pem)
        if not fingerprint:
            raise RuntimeStateError(
                details="the CA in runtime/ is not a PEM certificate"
            )
        return CaMaterial(
            pem=pem,
            file_sha256=hashlib.sha256(data).hexdigest(),
            fingerprint=fingerprint,
        )

    def render_bootstrap(self, record: EnrollmentToken, token: str) -> str:
        """Fill the template for this one invitation.

        The CA, the management public key and the helper signing key are
        embedded rather than fetched. All three are public, all three are
        already implied by the channel this script arrived over, and inlining
        them means one less thing to fail halfway through on a host with an
        awkward network.
        """
        template = (
            self._settings.asset_dir / "bootstrap" / "probe-bootstrap.sh.template"
        )
        if not template.is_file():
            raise RuntimeStateError(
                params={"path": str(template)}, details="bootstrap template is missing"
            )

        site = self._runtime.site_settings()
        source_cidr = site.ssh_source_cidr
        if not source_cidr:
            raise RuntimeStateError(
                details="MPP_SSH_SOURCE_CIDR is not configured and NATS_HOST_IP "
                "is unset; the management key would be valid from anywhere"
            )
        # The installer has no default for this and asks at a prompt the
        # bootstrap cannot answer - it runs from a pipe. Refused here, where an
        # operator is looking at the answer, rather than on a console halfway
        # through an installation.
        if not site.nats_fqdn:
            raise RuntimeStateError(
                details="NATS_FQDN is not configured; the probe would have "
                "nothing to install the package against"
            )

        ca = self.ca_material()
        # An outpost enrolling over the tunnel is addressed by IP throughout.
        # Its site has no name server that knows this platform, so every name
        # in this script would be a dead end - including after the tunnel is
        # up. The certificate covers the address, so nothing is weakened.
        by_address = bool(record.payload.get("overlay_bootstrap"))
        values = {
            "@@BASE_URL@@": self.base_url(by_address=by_address),
            "@@TOKEN@@": token,
            "@@CA_PEM@@": ca.pem,
            "@@CA_SHA256@@": ca.file_sha256,
            "@@CA_FINGERPRINT@@": ca.fingerprint,
            "@@SSH_SOURCE_CIDR@@": self._source_cidr_with_hub(source_cidr, site),
            "@@NATS_HOST@@": (
                (site.nats_host_ip or site.nats_fqdn) if by_address else site.nats_fqdn
            ),
            "@@NATS_PORT@@": str(site.nats_port),
            "@@MANAGEMENT_PUBLIC_KEY@@": self.management_public_key(),
            "@@HELPER_SIGNING_KEY@@": HelperSigner(self._settings)
            .public_key_pem()
            .strip(),
            "@@INSTALL_PACKAGE@@": (
                "true" if record.payload.get("install_package", True) else "false"
            ),
            "@@MPP_MAJOR@@": "4" if record.payload.get("mpp_major") == 4 else "3",
        }
        values.update(self._overlay_values(record, site))

        return self._fill(template, values)

    def _overlay_values(
        self, record: EnrollmentToken, site: SiteSettings
    ) -> dict[str, str]:
        """What the bootstrap needs to bring the tunnel up by itself.

        Everything except the probe's own key, which the probe generates and
        reports back - the private half has no reason to exist here.
        """
        overlay = OverlayRuntime(self._settings)
        settings = overlay.settings()
        address = record.payload.get("overlay_address")
        endpoint = settings.endpoint
        if not settings.enabled or not address or not endpoint:
            return {
                "@@OVERLAY_ENABLED@@": "false",
                "@@OVERLAY_MODE@@": "off",
                "@@OVERLAY_ADDRESS@@": "",
                "@@OVERLAY_SUBNET@@": "",
                "@@OVERLAY_ENDPOINT@@": "",
                "@@OVERLAY_HUB_KEY@@": "",
                "@@OVERLAY_NATS_HOST_IP@@": "",
                "@@OVERLAY_CORE_HOST_IP@@": "",
                "@@OVERLAY_CORE_PORT@@": "",
                "@@OVERLAY_FIRST@@": "false",
            }
        # The reserved key, never a fresh one: the peer built from its public
        # half is already in the hub, and a second fetch of this script has to
        # render the same key or the tunnel the first fetch built stops
        # matching.
        pending = None
        if record.payload.get("overlay_bootstrap"):
            pending = overlay.read_pending_peer(record.id)
            if pending is None:
                # Refused rather than quietly rendered as an ordinary
                # enrolment: this invitation was issued for a probe that
                # cannot reach the platform, and a script without the tunnel
                # would fail on the far side with nobody there to read why.
                raise RuntimeStateError(
                    details=(
                        "the overlay peer reserved for this invitation is gone;"
                        " issue a new invitation"
                    )
                )
        return {
            "@@OVERLAY_ENABLED@@": "true",
            "@@OVERLAY_MODE@@": str(
                record.payload.get("overlay_mode") or settings.default_mode
            ),
            "@@OVERLAY_ADDRESS@@": str(address),
            "@@OVERLAY_SUBNET@@": settings.subnet,
            "@@OVERLAY_ENDPOINT@@": endpoint,
            "@@OVERLAY_HUB_KEY@@": overlay.ensure_hub_key(),
            "@@OVERLAY_NATS_HOST_IP@@": site.nats_host_ip or "",
            "@@OVERLAY_CORE_HOST_IP@@": overlay.core_host_ip() or "",
            "@@OVERLAY_CORE_PORT@@": str(CORE_ADAPTER_PORT),
            "@@OVERLAY_FIRST@@": "true" if pending else "false",
        }

    def _source_cidr_with_hub(self, source_cidr: str, site: SiteSettings) -> str:
        """The from= list the probe's management key is written with.

        The hub address is added, never substituted: a probe whose tunnel
        breaks has to stay reachable the way it would have been without one.
        """
        settings = OverlayRuntime(self._settings).settings()
        if not settings.enabled:
            return source_cidr
        hub = f"{settings.hub_address}/32"
        sources = [part.strip() for part in source_cidr.split(",") if part.strip()]
        if hub not in sources:
            sources.append(hub)
        return ",".join(sources)

    def render_iperf_bootstrap(self, record: EnrollmentToken, token: str) -> str:
        """The same for an iperf measurement endpoint, and shorter.

        Nothing secret is filled in here. The endpoint's password is generated
        on this side and travels over the management channel this script
        installs, not through the script itself: fetching it does not spend the
        invitation, so anything embedded would stay readable for as long as the
        token lives.
        """
        template = (
            self._settings.asset_dir / "bootstrap" / "iperf-bootstrap.sh.template"
        )
        if not template.is_file():
            raise RuntimeStateError(
                params={"path": str(template)},
                details="iperf bootstrap template is missing",
            )

        ca = self.ca_material()
        return self._fill(
            template,
            {
                "@@BASE_URL@@": self.base_url(),
                "@@TOKEN@@": token,
                "@@CA_PEM@@": ca.pem,
                "@@CA_SHA256@@": ca.file_sha256,
                "@@CA_FINGERPRINT@@": ca.fingerprint,
                "@@SSH_SOURCE_CIDR@@": self.iperf_source_cidr(record),
                "@@MANAGEMENT_PUBLIC_KEY@@": self.management_public_key(),
            },
        )

    def iperf_source_cidr(self, record: EnrollmentToken) -> str:
        """Which network the endpoint will accept this platform from.

        The invitation's own answer wins, and there is deliberately no fallback
        to NATS_HOST_IP the way the probe path has one. A probe sees us under
        our internal address; an endpoint on a public network sees us under the
        address we leave the site with, and nothing here can derive that. A
        guess would install a management key valid from the wrong network, and
        the only repair is a walk to that host's console.
        """
        cidr = str(record.payload.get("ssh_source_cidr") or "").strip()
        if not cidr:
            cidr = (self._runtime.site_settings().iperf_ssh_source_cidr or "").strip()
        if not cidr:
            raise RuntimeStateError(
                details="no source network for the endpoint: set one on the "
                "invitation, or IPERF_SSH_SOURCE_CIDR for the site"
            )
        return cidr

    def _fill(self, template: Path, values: dict[str, str]) -> str:
        script = template.read_text(encoding="utf-8")
        for placeholder, value in values.items():
            script = script.replace(placeholder, value)

        remaining = re.findall(r"@@[A-Z_]+@@", script)
        if remaining:
            raise RuntimeStateError(
                params={"placeholders": ", ".join(sorted(set(remaining)))},
                details="bootstrap template has placeholders nothing filled in",
            )
        return script

    def one_liner(
        self,
        token: str,
        *,
        ca: CaMaterial,
        script: str = "bootstrap.sh",
        by_address: bool = False,
    ) -> str:
        """The command an operator pastes on the host.

        Fetches the CA over plain HTTP first, checks the file against the
        checksum in the command, and only then speaks TLS.

        The script name is the only difference between a probe and an iperf
        endpoint here: both ceremonies are the same, and having one of them
        drift would be a second thing to keep right for no reason.

        ``by_address`` is for an enrolment over the tunnel: that site has no
        name server that knows this platform, so the name would fail where the
        address works. Both certificates carry NATS_HOST_IP as a SAN.
        """
        site = self._runtime.site_settings()
        host = site.nats_host_ip if by_address else site.web_fqdn
        if not host:
            raise RuntimeStateError(
                details="NATS_HOST_IP is not configured"
                if by_address
                else "NATS_FQDN is not configured"
            )
        ca_port = "" if site.ca_http_port == 80 else f":{site.ca_http_port}"
        ca_url = f"http://{host}{ca_port}/nats-ca.pem"
        return (
            f"curl -fsSL {ca_url} -o /tmp/prtg-nats-ca.pem \\\n"
            f'  && echo "{ca.file_sha256}  /tmp/prtg-nats-ca.pem" | sha256sum -c - \\\n'
            f"  && curl -fsSL --cacert /tmp/prtg-nats-ca.pem \\\n"
            f"       {self.base_url(by_address=by_address)}"
            f"/enroll/{token}/{script} | sudo sh"
        )

    def tunnel_setup_steps(self, record: EnrollmentToken) -> list[EnrolmentStep]:
        """What has to happen on the probe before the ordinary one-liner works.

        Two short commands rather than the whole script pasted at once. The
        script is 19,000 characters; through a browser console that echoes
        every one of them it took minutes, and it arrived as a wall of text
        with the one warning that mattered lost at the top of it.

        Split this way each command is a few hundred characters, carries its
        own heading, and fails on its own - an operator who sees an error
        knows which step it belongs to. It also brings back the CA ceremony
        the one-liner has always used, because step three *is* the one-liner.
        """
        overlay = OverlayRuntime(self._settings)
        settings = overlay.settings()
        site = self._runtime.site_settings()
        pending = overlay.read_pending_peer(record.id)
        endpoint = settings.endpoint
        if pending is None or not endpoint or not site.nats_host_ip:
            raise RuntimeStateError(
                details="this invitation has no reserved overlay peer to set up"
            )
        allowed = f"{settings.subnet},{site.nats_host_ip}/32"
        # The core as well, for a probe that runs or will run prtgmpprobe
        # 4.x: a site with no way in has no other path to it either. In the
        # main table rather than for the adapter port alone, which is fine
        # here - nothing else of the core is reachable from such a site.
        # The helper replaces all of this with its own routing at enrolment.
        core_route: tuple[str, ...] = ()
        core = overlay.core_host_ip()
        if core:
            allowed = f"{allowed},{core}/32"
            core_route = (f"ip route replace {core}/32 dev {INTERFACE}",)
        # One "sh -c" rather than a line each: every one of these needs root,
        # and ten sudo prompts for one logical step is worse than one.
        # "ip link delete" first so a second run replaces the interface
        # instead of failing on it, which is what a retry looks like.
        tunnel = "\n".join(
            (
                "sudo sh -c 'set -e",
                "umask 077",
                "install -d -m 0755 /etc/prtg-nats",
                f'printf "%s\\n" "{pending.private_key}" > /etc/prtg-nats/overlay.key',
                "chmod 0600 /etc/prtg-nats/overlay.key",
                f"ip link delete {INTERFACE} 2>/dev/null || true",
                f"ip link add {INTERFACE} type wireguard",
                f"wg set {INTERFACE} private-key /etc/prtg-nats/overlay.key \\",
                f"  peer {overlay.ensure_hub_key()} \\",
                f"  endpoint {endpoint} \\",
                f"  allowed-ips {allowed} \\",
                "  persistent-keepalive 25",
                f"ip address add {pending.address}/32 dev {INTERFACE}",
                f"ip link set {INTERFACE} up",
                f"ip route replace {settings.subnet} dev {INTERFACE}",
                *core_route,
                f"ip route replace {site.nats_host_ip}/32 dev {INTERFACE}'",
            )
        )
        return [
            EnrolmentStep(key="install_wireguard", command=INSTALL_WIREGUARD),
            EnrolmentStep(key="build_tunnel", command=tunnel, carries_secret=True),
        ]

    def management_public_key(self) -> str:
        pki = Pki(self._settings)
        fqdn = self._runtime.site_settings().nats_fqdn
        if not fqdn:
            raise RuntimeStateError(details="NATS_FQDN is not configured")
        pki.ensure_management_key(fqdn=fqdn)
        return pki.management_public_key().strip()
