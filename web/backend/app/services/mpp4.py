"""Where prtgmpprobe 4.x dials, and whether a new probe should start on it.

4.x does not speak NATS: it connects to the PRTG core's probe adapter on
23563, QUIC on UDP or TLS on TCP. Two jobs need the same answer to "where is
that adapter, and what does a probe trust there" - the move of a 3.x probe
and the enrolment of a new one - so it is worked out once, here.

The readiness check is what the enrolment wizard asks before it offers 4.x
as the default. It connects to the adapter from this host the way a probe
does, with the same address, server name and CA. A TLS handshake that
verifies is the proof that the core has an adapter at all (PRTG 26.3.124 had
none; the port opened with 26.4.126) and that the trust a probe will be given
holds. It says nothing about the path from a probe's own site - which is why
4.x is recommended only where the overlay carries the core, so every probe has
a way to the adapter through this host. Without that, the enrolment job checks
the way from the probe before it installs anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from ipaddress import ip_address
from urllib.parse import urlsplit

from app.core.config import Settings
from app.core.errors import ProbeMigrationCoreMissingError, ProbeTunnelCoreMissingError
from app.infrastructure.overlay import CORE_ADAPTER_PORT, OverlayRuntime
from app.infrastructure.prtg_core import PrtgCoreStore

ADAPTER_TIMEOUT_SECONDS = 4.0


@dataclass(frozen=True, slots=True)
class CoreTarget:
    """What a 4.x probe is provisioned with."""

    address: str
    # The name the adapter certificate is checked against, where the address
    # is not one: the certificate carries DNS names only.
    server_name: str | None
    # The CA the adapter certificate chains to; None means the system store.
    ca_pem: str | None


def core_target(settings: Settings) -> CoreTarget | None:
    """Where a 4.x probe dials, the name to verify, and the CA to trust.

    The address is PRTG_CORE_IP where it is set: the overlay routes exactly
    that address, so a probe behind the tunnel reaches the core only there.
    The adapter certificate names hosts, not addresses, so the host of the
    PRTG core URL becomes the server name in that case. The CA is the bundle
    stored for the core's API; without one the probe trusts its system store,
    the way the platform does for the API.
    """
    stored = PrtgCoreStore(settings).read()
    host = urlsplit(stored.core_url).hostname if stored.core_url else None
    address = OverlayRuntime(settings).core_host_ip() or host
    if not address:
        return None
    server_name = host if host and host != address and not _is_ip(host) else None
    ca_pem = (
        stored.ca_bundle_path.read_text(encoding="utf-8")
        if stored.ca_bundle_path is not None
        else None
    )
    return CoreTarget(address=address, server_name=server_name, ca_pem=ca_pem)


def enrollment_requires_tunnel(settings: Settings) -> bool:
    overlay = OverlayRuntime(settings).settings()
    return bool(overlay.enabled and overlay.endpoint and overlay.default_mode == "on")


def require_core_target(settings: Settings, *, tunnel_only: bool = False) -> CoreTarget:
    if tunnel_only and not OverlayRuntime(settings).core_host_ip():
        raise ProbeTunnelCoreMissingError(
            details="tunnel-only 4.x probes need an IPv4 address in PRTG_CORE_IP"
        )
    target = core_target(settings)
    if target is None:
        raise ProbeMigrationCoreMissingError(
            details="neither PRTG_CORE_IP nor a PRTG core URL is configured"
        )
    return target


def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True


class AdapterState(StrEnum):
    # The handshake verified with the trust and name a probe is given.
    READY = "ready"
    # Nothing answered on 23563/TCP: no adapter (a core before 26.4) or a
    # firewall between this host and the core.
    UNREACHABLE = "unreachable"
    # The adapter answered with a certificate a probe would refuse too.
    UNTRUSTED = "untrusted"
    # It answered, but the handshake ended for another reason.
    UNCONFIRMED = "unconfirmed"
    # No address to try.
    NOT_CONFIGURED = "not_configured"
    TUNNEL_UNCONFIGURED = "tunnel_unconfigured"


@dataclass(frozen=True, slots=True)
class AdapterCheck:
    state: AdapterState
    # Why, in the TLS library's words. Shown to an administrator as a detail;
    # never more than one line of it.
    details: str | None = None


AdapterChecker = Callable[[CoreTarget], Awaitable[AdapterCheck]]


async def check_adapter(target: CoreTarget) -> AdapterCheck:
    """Connect to the adapter once over TCP+TLS, the fallback transport.

    TCP rather than QUIC because this side has a TLS stack and no QUIC one;
    the adapter serves the same certificate on both. Nothing is sent after
    the handshake, so the core sees a connection and nothing it could take
    for a probe.
    """
    try:
        context = ssl.create_default_context(cadata=target.ca_pem or None)
    except ssl.SSLError as exc:
        return AdapterCheck(AdapterState.UNTRUSTED, _one_line(exc))
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(
                target.address,
                CORE_ADAPTER_PORT,
                ssl=context,
                server_hostname=target.server_name or target.address,
            ),
            timeout=ADAPTER_TIMEOUT_SECONDS,
        )
    except ssl.SSLCertVerificationError as exc:
        return AdapterCheck(
            AdapterState.UNTRUSTED, _one_line(exc.verify_message or exc)
        )
    except ssl.SSLError as exc:
        return AdapterCheck(AdapterState.UNCONFIRMED, _one_line(exc))
    except (OSError, TimeoutError) as exc:
        return AdapterCheck(
            AdapterState.UNREACHABLE, _one_line(exc) or type(exc).__name__
        )
    writer.close()
    with contextlib.suppress(OSError, TimeoutError, ssl.SSLError):
        await asyncio.wait_for(writer.wait_closed(), timeout=1)
    return AdapterCheck(AdapterState.READY)


def _one_line(value: object) -> str:
    return " ".join(str(value).split())[:300]


@dataclass(frozen=True, slots=True)
class Mpp4Readiness:
    core_address: str | None
    server_name: str | None
    # "ca_bundle" or "system": what the probe is told to trust.
    trust: str
    adapter: AdapterState
    adapter_details: str | None
    # The overlay is on and routes the core: every new probe gets a tunnel,
    # and the hub on this host forwards the adapter port to the core.
    overlay_routes_core: bool
    recommended_major: int
    checked_at: datetime


async def readiness(
    settings: Settings, checker: AdapterChecker = check_adapter
) -> Mpp4Readiness:
    """What the wizard needs to choose between 3.x and 4.x for a new probe."""
    target = core_target(settings)
    overlay = OverlayRuntime(settings)
    overlay_settings = overlay.settings()
    routes_core = bool(
        overlay_settings.enabled
        and overlay_settings.endpoint
        and overlay.core_host_ip()
    )
    if enrollment_requires_tunnel(settings) and not routes_core:
        check = AdapterCheck(AdapterState.TUNNEL_UNCONFIGURED)
    elif target is None:
        check = AdapterCheck(AdapterState.NOT_CONFIGURED)
    else:
        check = await checker(target)
    recommended = 4 if check.state is AdapterState.READY and routes_core else 3
    return Mpp4Readiness(
        core_address=target.address if target else None,
        server_name=target.server_name if target else None,
        trust="ca_bundle" if target and target.ca_pem else "system",
        adapter=check.state,
        adapter_details=check.details,
        overlay_routes_core=routes_core,
        recommended_major=recommended,
        checked_at=datetime.now(UTC),
    )
