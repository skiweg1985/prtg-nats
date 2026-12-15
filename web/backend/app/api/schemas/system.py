"""System, sensor, job and audit payloads."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.api.schemas.common import ApiModel
from app.domain.enums import (
    AlertSeverity,
    AuditResult,
    CertificateKind,
    CertificateStatus,
    JobStatus,
    JobStepStatus,
    LogLevel,
    UpdateChannel,
)

# --- System -----------------------------------------------------------------


class SiteSettingsOut(ApiModel):
    nats_fqdn: str | None
    nats_port: int
    nats_host_ip: str | None
    ca_http_port: int
    ca_organization: str
    prtg_core_ip: str | None
    nats_endpoint: str | None
    is_configured: bool


class ContainerStateOut(ApiModel):
    name: str
    exists: bool
    running: bool
    status: str | None = None
    health: str | None = None
    image: str | None = None
    restart_count: int = 0


class JetStreamOut(ApiModel):
    enabled: bool
    streams: int = 0
    consumers: int = 0
    messages: int = 0
    bytes_used: int = 0
    store_used: int = 0
    store_limit: int = 0
    store_usage_ratio: float | None = None


class NatsStateOut(ApiModel):
    available: bool
    healthy: bool
    server_name: str | None = None
    version: str | None = None
    uptime: str | None = None
    connections: int = 0
    slow_consumers: int = 0
    jetstream: JetStreamOut | None = None
    connected_user_count: int = 0
    error_details: str | None = None


class BackupFileOut(ApiModel):
    """An archive sitting in the runtime volume, and how to get it out."""

    name: str
    kind: str  # "runtime" | "jetstream"
    size_bytes: int
    created_at: datetime
    sha256: str | None = None
    download_url: str


class CertificateOut(ApiModel):
    kind: CertificateKind
    path: str
    status: CertificateStatus
    subject: str | None = None
    issuer: str | None = None
    not_after: datetime | None = None
    days_remaining: int | None = None
    sha256: str | None = None
    subject_alt_names: list[str] = Field(default_factory=list)
    key_matches: bool | None = None


class CapabilitiesOut(ApiModel):
    """What this installation can actually do.

    The interface hides actions it cannot perform rather than offering a button
    that fails. Docker is the interesting one: without the socket, server
    lifecycle control is simply absent and everything else still works.
    """

    docker: bool
    runtime_state: str
    dev_auth: bool


class SystemStatusOut(ApiModel):
    site: SiteSettingsOut
    nats: NatsStateOut
    containers: list[ContainerStateOut]
    certificates: list[CertificateOut]
    capabilities: CapabilitiesOut
    runtime_missing: list[str] = Field(default_factory=list)


class AlertOut(ApiModel):
    id: str
    kind: str
    severity: AlertSeverity
    object_type: str
    object_ref: str
    object_label: str
    params: dict[str, Any] = Field(default_factory=dict)
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_at: datetime | None = None


class SetupStepOut(ApiModel):
    key: str
    state: Literal["done", "open", "unknown"]
    optional: bool
    detail: str | None
    probe_id: str | None
    object_url: str | None


class SetupChecklistOut(ApiModel):
    """How far the first setup has come; see app/domain/setup_checklist.py.

    ``completed_at`` is set once, when the first probe PRTG really sees was
    noticed, and never cleared: the interface hides the checklist from then
    on, whatever happens to that probe later.
    """

    completed_at: datetime | None
    steps: list[SetupStepOut]


class DashboardOut(ApiModel):
    """Everything the landing page needs, in one request.

    A dashboard assembled from eight parallel calls is eight chances to show a
    half-drawn page; this is one call that either renders or explains itself.
    """

    system: SystemStatusOut
    probe_total: int
    probe_healthy: int
    probe_degraded: int
    probe_unreachable: int
    probe_pending: int
    probe_prtg_missing: int
    probes_with_deviations: int
    failed_jobs_24h: int
    running_jobs: int
    expiring_certificates: list[CertificateOut]
    alerts: list[AlertOut]
    recent_jobs: list[JobSummaryOut]
    recent_audit: list[AuditEventOut]
    setup: SetupChecklistOut


# --- Sensors ----------------------------------------------------------------


class WirelessInterfaceOut(ApiModel):
    """One radio interface of a probe, and what reserving it would cost."""

    name: str
    reserved_by: str | None = None
    carries_default_route: bool = False
    operstate: str | None = None
    nm_state: str | None = None
    connection: str | None = None


class SensorJobOut(ApiModel):
    """One job a sensor's helper measures on a probe."""

    label: str
    interface: str | None = None
    ssid: str | None = None
    auth: str | None = None
    # The variant the sensor names with --profile.
    profile: str | None = None
    bssid: str | None = None
    stage: str | None = None
    result: str | None = None
    code: str | None = None
    age: float | None = None
    asked_every: float | None = None
    asked_ago: float | None = None
    interval: float | None = None
    idle: bool = False
    expires_in: float | None = None
    sensor_id: str | None = None


class SensorFileOut(ApiModel):
    slot: str
    relative_path: str
    size_bytes: int
    sha256: str


class SensorSummaryOut(ApiModel):
    name: str
    version: str
    description: str
    needs_interface: bool
    requires_privileged_helper: bool
    iperf_kind: str | None = None
    has_parameter_schema: bool = False
    # Whether the sensor takes settings, credentials or files, and can
    # therefore be configured into variants at all.
    supports_profiles: bool = False
    # How many enrolled probes currently run it, from cached observed state.
    installed_on: int = 0
    outdated_on: int = 0


class ParameterFieldOut(ApiModel):
    """One option of the sensor, as the PRTG parameter line takes it."""

    name: str
    type: str
    required: bool = False
    default: Any = None
    choices: list[str] = Field(default_factory=list)
    description: str = ""
    label_key: str | None = None
    description_key: str | None = None
    group: str | None = None
    minimum: int | None = None
    maximum: int | None = None
    placeholder: str | None = None
    repeatable: bool = False
    # "prtg" means PRTG substitutes the value; the interface then shows the
    # placeholder instead of asking for it.
    source: str = "manual"
    prtg_placeholder: str | None = None


class ProfileFieldOut(ApiModel):
    """One ``KEY=VALUE`` line of a variant - a setting or a credential."""

    name: str
    type: str
    required: bool = False
    default: Any = None
    choices: list[str] = Field(default_factory=list)
    description: str = ""
    label_key: str | None = None
    description_key: str | None = None
    groups: list[str] = Field(default_factory=list)
    required_unless: str | None = None
    sensitive: bool = False
    maps_to: str | None = None


class FileFieldOut(ApiModel):
    """A certificate or key that travels with a variant."""

    name: str
    kind: str = "file"
    secret: bool = False
    required: bool = False
    max_bytes: int
    extension: str
    description: str = ""
    label_key: str | None = None
    description_key: str | None = None
    groups: list[str] = Field(default_factory=list)
    required_unless: str | None = None
    maps_to: str | None = None


class SensorSchemaOut(ApiModel):
    """What the sensor declares in ``parameters.json``.

    Typed rather than passed through as raw JSON: the interface renders four
    different things from it, and guessing the shape at the other end is how
    a renamed key becomes a blank form instead of an error.
    """

    parameters: list[ParameterFieldOut] = Field(default_factory=list)
    settings: list[ProfileFieldOut] = Field(default_factory=list)
    credentials: list[ProfileFieldOut] = Field(default_factory=list)
    files: list[FileFieldOut] = Field(default_factory=list)
    supports_profiles: bool = False
    # Every required parameter with its placeholders filled in - the line an
    # operator would otherwise copy out of the README by hand.
    default_parameter_line: str = ""


class SensorInstallationOut(ApiModel):
    """One probe that reports the sensor installed, and how far behind.

    The list used to be bare usernames, which made "outdated on 12" a number
    with no way to find the twelve: the version comparison happened for the
    counters and was thrown away.
    """

    probe: str
    version: str
    current: bool


class SensorDetailOut(ApiModel):
    name: str
    version: str
    description: str
    needs_interface: bool
    requires_privileged_helper: bool
    iperf_kind: str | None
    files: list[SensorFileOut]
    parameter_schema: SensorSchemaOut | None = None
    readme: str | None = None
    profile_template: str | None = None
    installations: list[SensorInstallationOut] = Field(default_factory=list)


class RenderParametersIn(ApiModel):
    values: dict[str, Any] = Field(default_factory=dict)


class RenderParametersOut(ApiModel):
    """The exact string to paste into the PRTG sensor's parameter field."""

    parameters: str


# --- Sensor variants --------------------------------------------------------


class SensorProfileFileOut(ApiModel):
    """An uploaded certificate or key, described but never handed back.

    Not even a public certificate is returned: the fingerprint answers "is this
    still the one I uploaded" without the endpoint ever becoming a way to read
    files out of the runtime directory.
    """

    key: str
    filename: str
    size_bytes: int
    sha256: str
    # Where it sits on the probe, which is also what stands in the profile.
    probe_path: str


class SensorProfileOut(ApiModel):
    sensor: str
    name: str
    updated_at: datetime | None = None
    probes: list[str] = Field(default_factory=list)
    files: list[SensorProfileFileOut] = Field(default_factory=list)
    # The line that selects this variant in PRTG.
    parameter_line: str = ""


class SensorProfileDetailOut(SensorProfileOut):
    """One variant, as far as it may be shown.

    ``values`` holds the settings only. A credential is never read back - what
    is returned is its name in ``secrets_set``, so the form can say "stored,
    leave empty to keep" instead of pretending the field is empty.
    """

    values: dict[str, str] = Field(default_factory=dict)
    secrets_set: list[str] = Field(default_factory=list)


class SensorProfileIn(ApiModel):
    values: dict[str, str] = Field(default_factory=dict)
    # Which probes are meant to hold it. An empty list stores the variant
    # without deploying it, which is how one is prepared before the site exists.
    probes: list[str] = Field(default_factory=list)


class SensorProfileFileIn(ApiModel):
    """A certificate or key on its way in.

    Base64 because that is the encoding it travels in from here to the probe;
    one representation for the whole path beats a format change in the middle.
    """

    content_base64: str = Field(min_length=1)


# --- Deployments ------------------------------------------------------------


class DeploymentCreateIn(ApiModel):
    sensor: str
    probe_ids: list[str] = Field(min_length=1)
    dry_run: bool = False


class DeploymentTargetOut(ApiModel):
    probe_id: str
    probe_label: str
    status: JobStatus
    previous_version: str | None = None
    error_code: str | None = None
    error_params: dict[str, Any] | None = None
    error_details: str | None = None
    finished_at: datetime | None = None


class DeploymentOut(ApiModel):
    id: str
    sensor_name: str
    sensor_version: str
    status: JobStatus
    job_id: str | None
    dry_run: bool
    requested_by_name: str | None
    created_at: datetime
    targets: list[DeploymentTargetOut]


# --- Jobs -------------------------------------------------------------------


class JobStepOut(ApiModel):
    name: str
    position: int
    status: JobStepStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    target_label: str | None = None


class JobEventOut(ApiModel):
    sequence: int
    ts: datetime
    level: LogLevel
    step: str | None
    target: str | None
    # Translated in the browser; `raw` never is.
    code: str
    params: dict[str, Any] = Field(default_factory=dict)
    raw: str | None = None


class JobSummaryOut(ApiModel):
    id: str
    type: str
    status: JobStatus
    target_type: str | None
    target_id: str | None
    target_label: str | None
    progress: int
    current_step: str | None
    requested_by_name: str | None
    trigger: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    blocked_reason_key: str | None = None
    blocked_by_job_id: str | None = None
    error_code: str | None = None


class JobDetailOut(JobSummaryOut):
    steps: list[JobStepOut]
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    error_params: dict[str, Any] | None = None
    error_details: str | None = None
    retry_of_job_id: str | None = None
    # What a retry asks for on top of job.retry, so the interface can hide the
    # button instead of offering a refusal. None for a job that cannot be run
    # again at all.
    retry_permissions: list[str] | None = None


# --- Audit ------------------------------------------------------------------


class AuditEventOut(ApiModel):
    id: str
    ts: datetime
    actor_name: str
    source_ip: str | None
    action: str
    object_type: str
    object_id: str | None
    object_label: str | None
    result: AuditResult
    error_code: str | None = None
    job_id: str | None = None
    before_state: dict[str, Any] | None = None
    after_state: dict[str, Any] | None = None
    comment: str | None = None


# --- iperf ------------------------------------------------------------------


class IperfHolderOut(ApiModel):
    """One probe holding this endpoint's credentials, and what PRTG needs there.

    The parameter line belongs to the pair, not to the endpoint. A probe that
    holds this endpoint alone also carries the "default" alias, and a sensor
    object there needs no parameter at all - it reads address, port and user
    out of the profile. From the second endpoint on the alias is gone and every
    object has to name its own.
    """

    probe: str
    # How many registered endpoints this probe holds in total. One is the
    # threshold the alias hangs on, so the count is what a caller needs to warn
    # before an assignment crosses it.
    endpoints_held: int
    uses_default_alias: bool
    # Empty exactly when the alias applies: nothing to paste is the answer.
    parameter_line: str


class IperfEndpointOut(ApiModel):
    name: str
    host: str
    port: int
    username: str
    kind: str
    updated_at: datetime | None
    has_public_key: bool
    managed: bool
    takeover_required: bool
    ssh_port: int
    # Which probes hold credentials for it, from runtime/probes/USER.iperf.
    holders: list[IperfHolderOut] = Field(default_factory=list)


DashboardOut.model_rebuild()


class StackUpdateRequest(ApiModel):
    """What kind of update to run.

    "rebuild" builds and replaces what the checkout already holds, without
    fetching or moving it - the state left behind by a `git pull` on the host
    that nobody followed with a build.
    """

    mode: Literal["update", "rebuild"] = "update"


class StackChannelRequest(ApiModel):
    """Which versions this installation takes from now on."""

    channel: UpdateChannel


class StackCommitOut(ApiModel):
    """One commit between what is installed and what the branch has."""

    sha: str
    subject: str
    date: str


class StackReleaseNoteOut(ApiModel):
    """One CHANGELOG.md section an update would bring."""

    version: str
    # The heading without its marker: "0.2.0 - minor release (2027-01-10)".
    title: str
    # Markdown, as the changelog has it.
    body: str


class StackVersionOut(ApiModel):
    """Which version is where, and what may be done about it.

    Three commits rather than one version number, because they diverge in ways
    an operator has to be able to tell apart - most often a checkout that was
    pulled but never rebuilt, which a single number would report as current.
    """

    # What the running image was built from. Empty when it was built without
    # the build argument, and then `state` is "unknown" rather than a guess.
    running_commit: str
    # What `git describe` called the running build, when the repository has
    # tags to describe it with. Empty otherwise, and the commit stands in.
    running_version: str
    # What the working tree on the host is at.
    checkout_commit: str
    checkout_dirty: bool
    # The channel this installation follows, and what it offers: the commit,
    # the tag on it (empty for development) and the branch it moves.
    channel: str
    remote_commit: str
    remote_version: str
    branch: str
    # One word for the situation: current, update_available, rebuild_pending,
    # channel_behind, unreachable, unknown.
    state: str
    # False means the repository did not answer. Never folded into "current".
    reachable: bool
    error: str
    commits: list[StackCommitOut]
    # The changelog sections between the installed version and the branch
    # tip, newest first. Empty when no release lies in between.
    release_notes: list[StackReleaseNoteOut]
    # The section of the installed version, whatever the state. Null when the
    # branch tip's changelog does not name it.
    installed_release_note: StackReleaseNoteOut | None
    checked_at: datetime | None
    # When this installation was last updated from the interface, and to what.
    # The question "since when" is the one still open once the state reads
    # current - an installation can be up to date because it was updated an
    # hour ago or because nothing has changed in six months, and those are
    # different situations to be in.
    #
    # Empty on an installation that has only ever been updated from the host,
    # which is honest: nothing here recorded those.
    last_update_at: datetime | None
    last_update_commit: str
    # The job that did it. A successful update ends by reloading the page -
    # the interface itself was replaced - and the log the operator was
    # watching goes with it. This is the way back to it without hunting
    # through the job list for the right row.
    last_update_job_id: str
    # Where the checkout lives on the host, so an operator can see which one
    # is about to be updated before pressing anything.
    checkout_dir: str | None
    # Whether the feature is available at all, and if not, which piece is
    # missing: docker_socket_missing, checkout_not_found, updater_image_missing.
    available: bool
    unavailable_reason: str | None
