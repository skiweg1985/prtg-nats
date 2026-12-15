"""The live status of one probe, as ``probe-status`` reports it.

Read when somebody opens the probe page, never stored: every figure here is
only true for the moment it was asked, and a cached one would show a tunnel
as up that went down a minute ago.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.domain.core_session import (
    CoreSession,
    mask_access_tokens,
    parse_core_session,
    parse_core_session_at,
)
from app.infrastructure.probe_helper.protocol import HelperResponse

TargetKind = Literal["core", "nats"]
JOURNAL_RECORD = "journal"


@dataclass(frozen=True, slots=True)
class PathStatus:
    """What the probe dials, and whether it answers over the path in use."""

    kind: TargetKind | None
    host: str | None
    port: int | None
    protocol: str | None
    reachable: bool | None
    rtt_ms: int | None
    # The overlay part. ``overlay_mode`` is "off" on a probe without it.
    overlay_mode: str
    overlay_address: str | None
    overlay_endpoint: str | None
    overlay_interface_up: bool
    handshake_age: int | None
    via_hub: bool
    # The watcher's last look at the direct path, and when it took it.
    direct_ok: bool | None
    direct_checked_at: datetime | None


@dataclass(frozen=True, slots=True)
class SystemStatus:
    hostname: str | None
    addresses: tuple[str, ...]
    os: str | None
    kernel: str | None
    arch: str | None
    cpus: int | None
    uptime_seconds: int | None
    load: tuple[float, ...]
    memory_total_kb: int | None
    memory_available_kb: int | None
    disk_total_kb: int | None
    disk_used_kb: int | None
    temperature_celsius: float | None
    time_synced: bool | None


@dataclass(frozen=True, slots=True)
class JournalLine:
    at: datetime
    # syslog's scale: 0 emergency to 7 debug, so 4 and below is a warning.
    priority: int | None
    message: str


@dataclass(frozen=True, slots=True)
class ServiceStatus:
    package_version: str | None
    state: str | None
    substate: str | None
    active_seconds: int | None
    restarts: int | None
    memory_bytes: int | None
    journal: tuple[JournalLine, ...]
    # 4.x only: whether the PRTG core let the probe in, and when the journal
    # last said so. None on 3.x and on helpers before 25.
    core_session: CoreSession | None
    core_session_at: datetime | None


@dataclass(frozen=True, slots=True)
class LiveStatus:
    measured_at: datetime
    path: PathStatus
    system: SystemStatus
    service: ServiceStatus


def _text(value: str | None) -> str | None:
    return None if value in (None, "", "none", "unknown") else value


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _flag(value: str | None) -> bool | None:
    if value in ("true", "yes"):
        return True
    if value in ("false", "no"):
        return False
    return None


def _timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _journal(response: HelperResponse) -> tuple[JournalLine, ...]:
    lines = []
    for record in response.records:
        if record.get("name") != JOURNAL_RECORD:
            continue
        at = _int(record.get("at"))
        if at is None:
            continue
        lines.append(
            JournalLine(
                at=datetime.fromtimestamp(at, UTC),
                priority=_int(record.get("priority")),
                message=mask_access_tokens(record.get("message", "")),
            )
        )
    return tuple(lines)


def parse_live_status(response: HelperResponse, measured_at: datetime) -> LiveStatus:
    """Tolerant like every other parser here: a missing field is unknown."""
    v = response.values
    kind = v.get("target_kind")
    target: TargetKind | None = (
        "core" if kind == "core" else "nats" if kind == "nats" else None
    )

    temperature = _int(v.get("temperature_millicelsius"))
    load = []
    for part in (v.get("load") or "").split():
        try:
            load.append(float(part))
        except ValueError:
            break

    # Both on the probe's monotonic clock, so a probe whose wall clock is off
    # still reports how long the service has been running.
    since = _int(v.get("service_since_monotonic_us"))
    now = _int(v.get("monotonic_now_us"))
    active_seconds = (
        (now - since) // 1_000_000 if since and now and now >= since else None
    )

    addresses = v.get("addresses") or ""
    handshake = v.get("overlay_handshake_age", "")

    return LiveStatus(
        measured_at=measured_at,
        path=PathStatus(
            kind=target,
            host=_text(v.get("target_host")),
            port=_int(v.get("target_port")),
            protocol=_text(v.get("target_protocol")),
            reachable=_flag(v.get("target_reachable")),
            rtt_ms=_int(v.get("target_rtt_ms")),
            overlay_mode=v.get("overlay_mode") or "off",
            overlay_address=_text(v.get("overlay_address")),
            overlay_endpoint=_text(v.get("overlay_endpoint")),
            overlay_interface_up=v.get("overlay_interface_up") == "true",
            handshake_age=int(handshake) if handshake.isdigit() else None,
            via_hub=v.get("overlay_route_active") == "true",
            direct_ok=_flag(v.get("overlay_direct_ok")),
            direct_checked_at=_timestamp(v.get("overlay_checked")),
        ),
        system=SystemStatus(
            hostname=_text(v.get("hostname")),
            addresses=tuple(
                part for part in addresses.split(",") if part and part != "none"
            ),
            os=_text(v.get("os")),
            kernel=_text(v.get("kernel")),
            arch=_text(v.get("arch")),
            cpus=_int(v.get("cpus")),
            uptime_seconds=_int(v.get("uptime")),
            load=tuple(load),
            memory_total_kb=_int(v.get("memory_total_kb")),
            memory_available_kb=_int(v.get("memory_available_kb")),
            disk_total_kb=_int(v.get("disk_total_kb")),
            disk_used_kb=_int(v.get("disk_used_kb")),
            temperature_celsius=(
                round(temperature / 1000, 1) if temperature is not None else None
            ),
            time_synced=_flag(v.get("time_synced")),
        ),
        service=ServiceStatus(
            package_version=_text(v.get("package")),
            state=_text(v.get("service_state")),
            substate=_text(v.get("service_substate")),
            active_seconds=active_seconds,
            restarts=_int(v.get("service_restarts")),
            # systemd reports "[not set]" or a huge sentinel where it does
            # not account memory; neither is a figure worth showing.
            memory_bytes=(
                memory
                if (memory := _int(v.get("service_memory_bytes"))) is not None
                and memory < 2**62
                else None
            ),
            journal=_journal(response),
            core_session=parse_core_session(v.get("core_session")),
            core_session_at=parse_core_session_at(v.get("core_session_at")),
        ),
    )
