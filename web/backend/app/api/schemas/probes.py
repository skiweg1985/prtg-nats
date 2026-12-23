"""Probe payloads."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from app.api.schemas.common import ApiModel
from app.domain.enums import (
    CaState,
    DeviationKind,
    DeviationSeverity,
    NatsConnectionState,
    ProbeStatus,
    SensorInstallationStatus,
    ServiceState,
    TrustedCaState,
)
from app.domain.prtg_status import PrtgStatus
from app.infrastructure.runtime_files import NAME_PATTERN, NATS_USERNAME_PATTERN


class SensorRecoveryIn(ApiModel):
    transaction: str = Field(pattern=NAME_PATTERN.pattern)


class ProbeSummaryOut(ApiModel):
    id: str
    nats_username: str
    display_name: str | None
    host: str
    probe_name: str | None
    status: ProbeStatus
    service: ServiceState
    package_version: str | None
    ca_state: CaState
    nats_connection: NatsConnectionState
    sensor_count: int
    deviation_count: int
    observed_at: datetime | None
    # True when the cached state is older than the configured window. The
    # interface dims the row rather than pretending the value is fresh.
    stale: bool
    prtg: PrtgStatus
    running_job_id: str | None = None
    error_code: str | None = None
    helper_version: int | None = None
    helper_outdated: bool = False
    package_update: str | None = None
    prtg_registered: bool = False
    managed_over_tunnel: bool = False
    channel_silent: bool = False
    channel_certificate_expired: bool = False


class SensorStateOut(ApiModel):
    name: str
    status: SensorInstallationStatus
    desired_version: str | None
    installed_version: str | None
    installed_sha256: str | None
    expected_sha256: str | None
    interfaces: list[str] = Field(default_factory=list)
    helper_state: str | None = None
    # Which half drifted is the first question a drifted sensor raises, so
    # the helper's digests travel alongside the script's.
    installed_helper_sha256: str | None = None
    expected_helper_sha256: str | None = None
    tool_name: str | None = None
    installed_tool_version: str | None = None
    expected_tool_version: str | None = None
    tool_platform: str | None = None
    installed_tool_sha256: str | None = None
    expected_tool_sha256: str | None = None
    tool_supported: bool | None = None
    tool_source: str | None = None
    tool_path: str | None = None
    tool_compatible: bool | None = None


class DeviationValueOut(ApiModel):
    aspect: str
    expected: str | None = None
    actual: str | None = None


class DeviationOut(ApiModel):
    kind: DeviationKind
    severity: DeviationSeverity
    object_type: str
    object_ref: str
    expected: str | None = None
    actual: str | None = None
    remediation: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    values: list[DeviationValueOut] = Field(default_factory=list)


class ProbeInventoryOut(ApiModel):
    ssh_host: str
    ssh_port: int
    probe_id: str | None
    probe_name: str | None
    # The PRTG access key is a secret; only its presence is reported here.
    access_key_present: bool
    pending_transaction: str | None
    assigned_sensors: list[str] = Field(default_factory=list)
    known_iperf_endpoints: list[str] = Field(default_factory=list)
    # The PRTG object this probe is linked to, by name or by hand.
    prtg_object_id: str | None = None


class AccessKeyOut(ApiModel):
    """The revealed access key, next to the probe it belongs to.

    The account name travels with the value so the interface can name what it
    is showing without trusting the route parameter it sent.
    """

    nats_username: str
    access_key: str


class ObservedStateOut(ApiModel):
    observed_at: datetime
    reachable: bool
    service: ServiceState
    package_version: str | None
    hostname: str | None
    ca_sha256: str | None
    config_path: str | None
    probe_id: str | None
    probe_name: str | None
    helper_version: int | None = None
    helper_sha256: str | None = None
    platform: str | None = None
    helper_outdated: bool = False
    # The access token a 4.x probe signs in to PRTG with. Not a secret: the
    # probe id and the public half of its key.
    prtg_identity: str | None = None
    error_code: str | None = None
    error_details: str | None = None


class ManagementRouteOut(ApiModel):
    """The address management last reached the probe on."""

    host: str
    via: Literal["tunnel", "site"]
    observed_at: datetime
    stale: bool


class ReturnChannelOut(ApiModel):
    """The probe's return channel: last delivery, buffer, gaps, and whether
    it has gone silent. Delivery fields are None until the probe delivered;
    certificate and service come from its last probe-info."""

    last_contact_at: datetime | None = None
    buffer_bytes: int | None = None
    buffer_limit: int | None = None
    gap_count: int = 0
    last_gap_at: datetime | None = None
    observed_at: datetime | None = None
    certificate_expires: str | None = None
    certificate_issued_at: datetime | None = None
    certificate_expired: bool = False
    service: str | None = None
    silent: bool = False


class ProbeTrustedCaOut(ApiModel):
    """One outside CA on the probe's host: what should be there, what is."""

    sha256: str
    state: TrustedCaState
    # None for a certificate only the probe still knows.
    subject: str | None = None
    not_after: datetime | None = None


class ProbeDetailOut(ApiModel):
    summary: ProbeSummaryOut
    prtg: PrtgStatus
    inventory: ProbeInventoryOut
    observed: ObservedStateOut | None
    sensors: list[SensorStateOut]
    deviations: list[DeviationOut]
    notes: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    prtg_registered_at: datetime | None = None
    prtg_registered_by: str | None = None
    management_route: ManagementRouteOut | None = None
    # None when the overlay peer's last state says nothing either way.
    nats_route: Literal["tunnel", "direct"] | None = None
    return_channel: ReturnChannelOut | None = None
    trusted_cas: list[ProbeTrustedCaOut] = Field(default_factory=list)


class ProbeUpdateIn(ApiModel):
    display_name: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=4000)
    labels: dict[str, str] | None = None
    # True records who ticked and when, False clears the tick, None leaves it.
    prtg_registered: bool | None = None


class ProbeActionIn(ApiModel):
    """The probes one action is meant for.

    A single id is the request the detail page already makes. The list is why
    this schema exists: acting on a selection of twelve is one job with one
    lock per probe, not twelve visits to twelve detail pages.
    """

    probe_ids: list[str] = Field(min_length=1)


class MppUpgradeIn(ProbeActionIn):
    """The upgrade's one option.

    ``finish_pending`` lets the probe complete a system update that stopped
    halfway before it upgrades. Off unless asked for: it installs every
    half-installed package on the host, not only the probe software.
    """

    finish_pending: bool = False


class MppMigrateIn(ProbeActionIn):
    """The move to prtgmpprobe 4.x.

    ``check_only`` lets each probe connect to the core with a throwaway
    configuration and changes nothing - the way to find the probes that
    cannot reach it before any of them is moved. ``finish_pending`` as for
    the upgrade.
    """

    check_only: bool = False
    finish_pending: bool = False


class DesiredSensorIn(ApiModel):
    name: str
    version: str | None = None
    profiles: list[str] = Field(default_factory=list)
    interfaces: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not NATS_USERNAME_PATTERN.match(value):
            raise ValueError("invalid sensor name")
        return value


class DesiredStateIn(ApiModel):
    sensors: list[DesiredSensorIn] = Field(default_factory=list)
    probe_name: str | None = None
    ca_required: bool = True


class DesiredStateOut(ApiModel):
    version: int
    sensors: list[DesiredSensorIn]
    probe_name: str | None
    ca_required: bool
    updated_at: datetime | None = None
    author_name: str | None = None


class PlannedActionOut(ApiModel):
    kind: str
    target: str
    description_key: str
    params: dict[str, str] = Field(default_factory=dict)
    restarts_service: bool = False
    risk_key: str | None = None


class ReconciliationPlanOut(ApiModel):
    """The preview shown before "fix deviations" runs anything."""

    probe_username: str
    deviations: list[DeviationOut]
    actions: list[PlannedActionOut]
    restarts_service: bool
    is_empty: bool


# --- Live status ------------------------------------------------------------


class PathStatusOut(ApiModel):
    kind: Literal["core", "nats"] | None
    host: str | None
    port: int | None
    protocol: str | None
    reachable: bool | None
    rtt_ms: int | None
    overlay_mode: str
    overlay_address: str | None
    overlay_endpoint: str | None
    overlay_interface_up: bool
    handshake_age: int | None
    via_hub: bool
    direct_ok: bool | None
    direct_checked_at: datetime | None


class SystemStatusOut(ApiModel):
    hostname: str | None
    addresses: list[str]
    os: str | None
    kernel: str | None
    arch: str | None
    cpus: int | None
    uptime_seconds: int | None
    load: list[float]
    memory_total_kb: int | None
    memory_available_kb: int | None
    disk_total_kb: int | None
    disk_used_kb: int | None
    temperature_celsius: float | None
    time_synced: bool | None


class JournalLineOut(ApiModel):
    at: datetime
    priority: int | None
    message: str


class ServiceStatusOut(ApiModel):
    package_version: str | None
    state: str | None
    substate: str | None
    active_seconds: int | None
    restarts: int | None
    memory_bytes: int | None
    journal: list[JournalLineOut]
    core_session: Literal["up", "refused", "down", "none"] | None
    core_session_at: datetime | None


class LiveStatusOut(ApiModel):
    """The probe page's connection, system and service cards, asked live."""

    measured_at: datetime
    path: PathStatusOut
    system: SystemStatusOut
    service: ServiceStatusOut
