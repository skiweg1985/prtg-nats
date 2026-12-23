/**
 * The shapes the API returns.
 *
 * Hand-written rather than generated for now: the surface is small, and a
 * generated client would still need this layer to give the enums real union
 * types. The OpenAPI schema at /api/openapi.json is the reference.
 */

export type ProbeStatus =
  | 'pending'
  | 'enrolled'
  | 'healthy'
  | 'degraded'
  | 'unreachable'

export type SensorInstallationStatus =
  | 'absent'
  | 'current'
  | 'outdated'
  | 'drifted'
  | 'failed'
  | 'unmanaged'

export type JobStatus =
  | 'queued'
  | 'running'
  /**
   * Still going, but not in the process that started it. A stack update
   * replaces the API container, so the work carries on in a container that
   * outlives it. Not terminal - the outcome is recorded on the way back up.
   */
  | 'detached'
  | 'successful'
  | 'failed'
  | 'cancelled'
  | 'partially_successful'

export type JobStepStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped'
export type LogLevel = 'debug' | 'info' | 'warning' | 'error'
export type ServiceState = 'active' | 'inactive' | 'unknown'
export type CaState = 'ok' | 'missing' | 'mismatched' | 'unknown'
export type NatsConnectionState = 'connected' | 'disconnected' | 'unknown' | 'not_used'
export type CertificateStatus =
  | 'valid'
  | 'expiring_soon'
  | 'expired'
  | 'mismatched'
  | 'missing'
export type AuditResult = 'success' | 'failure' | 'denied'
export type AlertSeverity = 'info' | 'warning' | 'critical'
export type DeviationSeverity = 'info' | 'warning' | 'critical'

/** The error envelope. `message_key` and `params` are translated here; `details` never is. */
export interface ApiErrorBody {
  code: string
  message_key: string
  params: Record<string, unknown>
  fields: string[]
  details: string | null
  correlation_id: string | null
  retryable: boolean
}

export interface Principal {
  user_id: string
  username: string
  display_name: string
  roles: string[]
  permissions: string[]
  locale: string
  is_development: boolean
  must_change_password: boolean
}

export interface AuthState {
  authenticated: boolean
  setup_required: boolean
  dev_auth: boolean
  restore_max_upload_bytes?: number
  principal: Principal | null
}

export interface PrtgStatus {
  source: 'api' | 'manual'
  state:
    | 'connected'
    | 'pending_approval'
    | 'disconnected'
    | 'not_found'
    | 'ambiguous'
    | 'unknown'
    | 'registered'
    | 'not_registered'
  object_id: string | null
  object_url: string | null
  checked_at: string | null
  stale: boolean
  last_attempt: 'ok' | 'unreachable' | 'rejected' | null
  last_attempt_at: string | null
  registered_at: string | null
  registered_by: string | null
}

export interface ProbeSummary {
  id: string
  nats_username: string
  display_name: string | null
  host: string
  probe_name: string | null
  status: ProbeStatus
  service: ServiceState
  package_version: string | null
  ca_state: CaState
  nats_connection: NatsConnectionState
  sensor_count: number
  deviation_count: number
  observed_at: string | null
  stale: boolean
  running_job_id: string | null
  error_code: string | null
  helper_version: number | null
  helper_outdated: boolean
  package_update?: string | null
  prtg_registered: boolean
  prtg: PrtgStatus
  managed_over_tunnel: boolean
  channel_silent?: boolean
  channel_certificate_expired?: boolean
}

export interface SensorState {
  name: string
  status: SensorInstallationStatus
  desired_version: string | null
  installed_version: string | null
  installed_sha256: string | null
  expected_sha256: string | null
  installed_helper_sha256: string | null
  expected_helper_sha256: string | null
  tool_name: string | null
  installed_tool_version: string | null
  expected_tool_version: string | null
  tool_platform: string | null
  tool_source: 'managed' | 'system' | null
  tool_path: string | null
  installed_tool_sha256: string | null
  expected_tool_sha256: string | null
  tool_compatible: boolean | null
  interfaces: string[]
  helper_state: string | null
}

/** One compared aspect of a deviation; `aspect` is a token, never prose. */
export interface DeviationValue {
  aspect: string
  expected: string | null
  actual: string | null
}

export interface Deviation {
  kind: string
  severity: DeviationSeverity
  object_type: string
  object_ref: string
  expected: string | null
  actual: string | null
  remediation: string | null
  params: Record<string, string>
  /** Every aspect that differs; `expected`/`actual` repeat the first. */
  values?: DeviationValue[]
}

export interface ObservedState {
  observed_at: string
  reachable: boolean
  service: ServiceState
  package_version: string | null
  hostname: string | null
  ca_sha256: string | null
  config_path: string | null
  probe_id: string | null
  probe_name: string | null
  helper_version: number | null
  helper_sha256: string | null
  platform: string | null
  helper_outdated: boolean
  /** The access token a 4.x probe signs in to PRTG with; null on 3.x. */
  prtg_identity?: string | null
  error_code: string | null
  error_details: string | null
}

export interface ProbeInventory {
  ssh_host: string
  ssh_port: number
  probe_id: string | null
  probe_name: string | null
  access_key_present: boolean
  pending_transaction: string | null
  assigned_sensors: string[]
  known_iperf_endpoints: string[]
  /** The PRTG object this probe is linked to, once somebody confirmed it. */
  prtg_object_id?: string | null
}

/** Why the name in PRTG is or is not known. */
export type PrtgNameState =
  | 'ok'
  | 'not_configured'
  | 'not_linked'
  | 'unreachable'
  | 'rejected'
  | 'not_found'

export interface PrtgName {
  state: PrtgNameState
  object_id: string | null
  enrollment_name: string | null
  name_in_prtg: string | null
  /** PRTG's own word for the probe's connection, e.g. CONNECTED. */
  status_in_prtg: string | null
  differs: boolean
}

export interface PrtgNames {
  state: PrtgNameState
  names: {
    nats_username: string
    object_id: string | null
    name_in_prtg: string | null
    differs: boolean
  }[]
}

export interface PrtgCandidate {
  object_id: string
  name: string
  status: string | null
}

export interface PrtgCandidates {
  suggested_object_id: string | null
  candidates: PrtgCandidate[]
}

/** The token itself never comes back - only whether one is stored. */
export interface PrtgSettings {
  core_url: string | null
  web_url: string | null
  token_configured: boolean
  ca_bundle_configured: boolean
}

export interface PrtgSettingsUpdate {
  core_url: string | null
  web_url?: string | null
  token?: string
  clear_token?: boolean
  ca_bundle?: string
  clear_ca_bundle?: boolean
}

/** Only ever the answer of the audited reveal endpoint, never part of a list. */
export interface RevealedAccessKey {
  nats_username: string
  access_key: string
}

/** The address management last reached the probe on, and when. */
export interface ManagementRoute {
  host: string
  via: 'tunnel' | 'site'
  observed_at: string
  stale: boolean
}

export interface ProbeDetail {
  summary: ProbeSummary
  prtg: PrtgStatus
  inventory: ProbeInventory
  observed: ObservedState | null
  sensors: SensorState[]
  deviations: Deviation[]
  notes: string | null
  labels: Record<string, string>
  prtg_registered_at: string | null
  prtg_registered_by: string | null
  management_route: ManagementRoute | null
  nats_route: 'tunnel' | 'direct' | null
  return_channel?: ReturnChannel | null
  /** Outside CAs on the probe's host, assignment against what is there. */
  trusted_cas?: ProbeTrustedCa[]
}

export type TrustedCaState = 'installed' | 'missing' | 'expired' | 'unexpected' | 'unknown'

export interface ProbeTrustedCa {
  sha256: string
  state: TrustedCaState
  /** Null for a certificate only the probe still knows. */
  subject: string | null
  not_after: string | null
}

/** The probe's return channel; delivery fields stay null until it delivered. */
export interface ReturnChannel {
  last_contact_at: string | null
  buffer_bytes: number | null
  buffer_limit: number | null
  gap_count: number
  last_gap_at: string | null
  observed_at: string | null
  certificate_expires: string | null
  certificate_issued_at?: string | null
  certificate_expired?: boolean
  service: string | null
  silent: boolean
}

export interface WirelessInterface {
  name: string
  reserved_by: string | null
  carries_default_route: boolean
  operstate: string | null
  nm_state: string | null
  connection: string | null
}

/** One job a sensor's own helper measures on a probe (wlan-auth). */
export interface SensorJob {
  /** The configuration without its credentials; records carry it as `job`. */
  label: string
  interface: string | null
  ssid: string | null
  /** psk, peap or eap-tls; null from a probe helper below version 18. */
  auth?: string | null
  /** The variant the sensor names with --profile. */
  profile?: string | null
  /** The access point the configuration is pinned to. */
  bssid?: string | null
  stage: string | null
  result: string | null
  code: string | null
  age: number | null
  asked_every: number | null
  asked_ago: number | null
  interval: number | null
  /** Not asked for a while: no longer measured, kept until it expires. */
  idle: boolean
  expires_in: number | null
  sensor_id: string | null
}

export interface PlannedAction {
  kind: string
  target: string
  description_key: string
  params: Record<string, string>
  restarts_service: boolean
  risk_key: string | null
}

export interface ReconciliationPlan {
  probe_username: string
  deviations: Deviation[]
  actions: PlannedAction[]
  restarts_service: boolean
  is_empty: boolean
}

export interface SensorSummary {
  name: string
  version: string
  description: string
  needs_interface: boolean
  requires_privileged_helper: boolean
  iperf_kind: string | null
  has_parameter_schema: boolean
  supports_profiles: boolean
  installed_on: number
  outdated_on: number
}

export interface SensorFile {
  slot: string
  relative_path: string
  size_bytes: number
  sha256: string
}

export type FieldType = 'string' | 'integer' | 'boolean' | 'choice'

interface FieldBase {
  name: string
  required?: boolean
  description?: string
  label_key?: string
  description_key?: string
}

/** One option of the sensor, as the PRTG parameter line takes it. */
export interface ParameterField extends FieldBase {
  /** 'internal' and 'moved' - deployment plumbing, not a line to offer. */
  group?: string
  type: FieldType
  default?: unknown
  choices?: string[]
  minimum?: number
  maximum?: number
  placeholder?: string
  /** argparse action="append": the flag is repeated, not given a list. */
  repeatable?: boolean
  /** 'prtg' means PRTG substitutes the value - show the placeholder, do not ask. */
  source?: 'manual' | 'prtg'
  prtg_placeholder?: string | null
}

/** One KEY=VALUE line of a variant - a setting or a credential. */
export interface ProfileField extends FieldBase {
  /** The selector groups this key belongs to; empty means it always applies. */
  groups?: string[]
  /** A key whose being switched on lifts "required" from this one. */
  required_unless?: string
  type: FieldType
  default?: unknown
  choices?: string[]
  /** Never sent back by the API; an empty input means "leave as it is". */
  sensitive?: boolean
  /** The parameter this key stands in for, so PRTG can leave it out. */
  maps_to?: string | null
}

/** A certificate or key that travels with a variant. */
export interface FileField extends FieldBase {
  /** The selector groups this file belongs to; empty means it always applies. */
  groups?: string[]
  /** A key whose being switched on lifts "required" from this one. */
  required_unless?: string
  kind?: string
  secret?: boolean
  max_bytes: number
  extension: string
  maps_to?: string | null
}

export interface ParameterSchema {
  parameters: ParameterField[]
  settings: ProfileField[]
  credentials: ProfileField[]
  files: FileField[]
  supports_profiles: boolean
  default_parameter_line: string
}

/** One probe that reports the sensor installed, and whether it is current. */
export interface SensorInstallation {
  probe: string
  version: string
  current: boolean
}

export interface SensorDetail extends Omit<SensorSummary, 'has_parameter_schema'> {
  files: SensorFile[]
  parameter_schema: ParameterSchema | null
  readme: string | null
  profile_template: string | null
  installations: SensorInstallation[]
}

/** An uploaded certificate or key. Described, never handed back. */
export interface SensorProfileFile {
  key: string
  filename: string
  size_bytes: number
  sha256: string
  /** Where it sits on the probe, which is also what stands in the profile. */
  probe_path: string
}

/** One variant of a sensor: one SSID, one endpoint, one site. */
export interface SensorProfile {
  sensor: string
  name: string
  updated_at: string | null
  probes: string[]
  files: SensorProfileFile[]
  /** The line that selects this variant in PRTG. */
  parameter_line: string
}

export interface SensorProfileDetail extends SensorProfile {
  /** Settings only - a credential is never sent back. */
  values: Record<string, string>
  /** Names of the credentials that are stored, so the form can say so. */
  secrets_set: string[]
}

export interface JobStep {
  name: string
  position: number
  status: JobStepStatus
  started_at: string | null
  finished_at: string | null
  target_label: string | null
}

export interface JobEvent {
  sequence: number
  ts: string
  level: LogLevel
  step: string | null
  target: string | null
  code: string
  params: Record<string, unknown>
  raw: string | null
}

export interface JobSummary {
  id: string
  type: string
  status: JobStatus
  target_type: string | null
  target_id: string | null
  target_label: string | null
  progress: number
  current_step: string | null
  requested_by_name: string | null
  trigger: string
  created_at: string
  started_at: string | null
  finished_at: string | null
  duration_seconds: number | null
  blocked_reason_key: string | null
  blocked_by_job_id: string | null
  error_code: string | null
}

export interface SensorRecovery {
  username: string
  sensor: string
  transaction: string
}

export interface JobDetail extends JobSummary {
  steps: JobStep[]
  payload: Record<string, unknown>
  result: Record<string, unknown> | null
  error_params: Record<string, unknown> | null
  error_details: string | null
  retry_of_job_id: string | null
  retry_permissions: string[] | null
}

export interface DeploymentTarget {
  probe_id: string
  probe_label: string
  status: JobStatus
  previous_version: string | null
  error_code: string | null
  error_params?: Record<string, unknown> | null
  error_details: string | null
  finished_at: string | null
}

export interface Deployment {
  id: string
  sensor_name: string
  sensor_version: string
  status: JobStatus
  job_id: string | null
  dry_run: boolean
  requested_by_name: string | null
  created_at: string
  targets: DeploymentTarget[]
}

export interface AuditEvent {
  id: string
  ts: string
  actor_name: string
  source_ip: string | null
  action: string
  object_type: string
  object_id: string | null
  object_label: string | null
  result: AuditResult
  error_code: string | null
  job_id: string | null
  before_state: Record<string, unknown> | null
  after_state: Record<string, unknown> | null
  comment: string | null
}

export interface Certificate {
  kind: 'ca' | 'server'
  path: string
  status: CertificateStatus
  subject: string | null
  issuer: string | null
  not_after: string | null
  days_remaining: number | null
  sha256: string | null
  subject_alt_names: string[]
  key_matches: boolean | null
}

/** A CA from outside this platform that probe hosts can be told to trust. */
export interface TrustedCa {
  sha256: string
  subject: string
  issuer: string
  not_before: string
  not_after: string
  status: CertificateStatus
  /** The NATS accounts of the probes it is assigned to. */
  probes: string[]
  /** Assigned to every probe enrolled from now on. */
  for_new_probes: boolean
}

export interface Capabilities {
  docker: boolean
  runtime_state: 'missing' | 'partial' | 'complete'
  dev_auth: boolean
  /** Whether this installation can update itself from its own checkout. */
}

export interface StackCommit {
  sha: string
  subject: string
  date: string
}

/** Which versions an installation takes when it updates itself. */
export type UpdateChannel = 'stable' | 'preview' | 'development'

/** One CHANGELOG.md section an update would bring. */
export interface StackReleaseNote {
  version: string
  /** The heading without its marker: "0.2.0 - minor release (2027-01-10)". */
  title: string
  /** Markdown, as the changelog has it. */
  body: string
}

/**
 * Three commits rather than one version, because they diverge in ways an
 * operator has to be able to tell apart. The most common divergence is a
 * checkout that was pulled but never rebuilt, which a single version number
 * would report as up to date.
 */
export interface StackVersion {
  running_commit: string
  /** What `git describe` called it, when the repository has tags. */
  running_version: string
  checkout_commit: string
  checkout_dirty: boolean
  /** Empty only before the first check has settled the default. */
  channel: UpdateChannel | ''
  /** What the channel offers: the commit, and the tag on it (none for
      development). */
  remote_commit: string
  remote_version: string
  /** The branch the channel moves. */
  branch: string
  state:
    | 'current'
    | 'update_available'
    | 'rebuild_pending'
    | 'channel_behind'
    | 'unreachable'
    | 'unknown'
  reachable: boolean
  error: string
  commits: StackCommit[]
  /** Changelog sections between the installed version and the branch tip,
      newest first. Empty when no release lies in between. */
  release_notes: StackReleaseNote[]
  /** The section of the installed version, whatever the state. Null when the
      branch tip's changelog does not name it. */
  installed_release_note: StackReleaseNote | null
  checked_at: string | null
  /** When this installation was last updated from here, and to what. */
  last_update_at: string | null
  last_update_commit: string
  /** The job that ran it, so its log can be reached after the reload. */
  last_update_job_id: string
  checkout_dir: string | null
  available: boolean
  unavailable_reason: string | null
}

export interface NatsAccount {
  username: string
  is_shared: boolean
  has_auth_entry: boolean
  probe_enrolled: boolean
}

export interface SiteSettings {
  nats_fqdn: string | null
  nats_port: number
  nats_host_ip: string | null
  ca_http_port: number
  ca_organization: string
  prtg_core_ip: string | null
  nats_endpoint: string | null
  is_configured: boolean
}

export interface JetStreamState {
  enabled: boolean
  streams: number
  consumers: number
  messages: number
  bytes_used: number
  store_used: number
  store_limit: number
  store_usage_ratio: number | null
}

export interface NatsState {
  available: boolean
  healthy: boolean
  server_name: string | null
  version: string | null
  uptime: string | null
  connections: number
  slow_consumers: number
  jetstream: JetStreamState | null
  connected_user_count: number
  error_details: string | null
}

export interface ContainerState {
  name: string
  exists: boolean
  running: boolean
  status: string | null
  health: string | null
  image: string | null
  restart_count: number
}

export interface SystemStatus {
  site: SiteSettings
  nats: NatsState
  containers: ContainerState[]
  certificates: Certificate[]
  capabilities: Capabilities
  runtime_missing: string[]
}

export interface Alert {
  id: string
  kind: string
  severity: AlertSeverity
  object_type: string
  object_ref: string
  object_label: string
  params: Record<string, string | number>
  first_seen_at: string
  last_seen_at: string
  acknowledged_at: string | null
}

export interface Dashboard {
  system: SystemStatus
  probe_total: number
  probe_healthy: number
  probe_degraded: number
  probe_unreachable: number
  probe_pending: number
  probe_prtg_missing: number
  probes_with_deviations: number
  failed_jobs_24h: number
  running_jobs: number
  expiring_certificates: Certificate[]
  alerts: Alert[]
  recent_jobs: JobSummary[]
  recent_audit: AuditEvent[]
  /** Absent from a backend older than the checklist, as during a stack update. */
  setup?: SetupChecklist
}

export type SetupStepKey =
  | 'sign_in'
  | 'stack'
  | 'prtg_core'
  | 'probe_enrolled'
  | 'probe_connected'
  | 'first_sensor'

/** One step of the first-setup checklist. "unknown" means the evidence is
    missing or too old to say - neither done nor left undone. */
export interface SetupStep {
  key: SetupStepKey
  state: 'done' | 'open' | 'unknown'
  optional: boolean
  /** Why the step stands where it does, as a code the interface words. */
  detail: string | null
  /** The probe the step is about, whose page is where to carry on. */
  probe_id: string | null
  /** PRTG's own page for that probe, when the API knows it. */
  object_url: string | null
}

export interface SetupChecklist {
  /** Set once, when the first probe PRTG really sees was noticed; never
      cleared, so a later outage does not bring the checklist back. */
  completed_at: string | null
  steps: SetupStep[]
}

/**
 * One probe holding an endpoint's credentials, and what PRTG needs there.
 *
 * The parameter line belongs to the pair, not to the endpoint. A probe that
 * holds this endpoint alone also carries the "default" profile alias, and a
 * sensor object there needs no connection parameter at all - it reads address,
 * port and user out of that profile. From the second endpoint on the alias is
 * gone and every object has to name its own.
 */
export interface IperfHolder {
  probe: string
  /** Registered endpoints this probe holds in total. One is the threshold the
   *  alias hangs on, which is what makes a warning before crossing it
   *  possible. */
  endpoints_held: number
  uses_default_alias: boolean
  /** Empty exactly when the alias applies: nothing to paste is the answer. */
  parameter_line: string
}

export interface IperfEndpoint {
  name: string
  host: string
  port: number
  username: string
  kind: string
  updated_at: string | null
  has_public_key: boolean
  /** A shell record is neither managed nor explicitly external yet. */
  managed: boolean
  takeover_required: boolean
  ssh_port: number
  holders: IperfHolder[]
}

export interface HostKeyOffer {
  line: string
  algorithm: string
  fingerprint: string
}

export interface HostKeyScan {
  host: string
  ssh_port: number
  keys: HostKeyOffer[]
  already_pinned: boolean
}

/** The one-time sign-in. Held in component state for the length of one form
 *  and never stored anywhere - the server does not echo it back either. */
export interface AdminSignIn {
  username: string
  password?: string
  private_key?: string
  key_passphrase?: string
  sudo_password?: string
}

export interface ProvisionEndpointRequest {
  takeover?: boolean
  name: string
  host: string
  ssh_port?: number
  iperf_port?: number
  username?: string
  ssh_source_cidr?: string | null
  host_keys: string[]
  admin: AdminSignIn
}

export interface RegisterEndpointRequest {
  name: string
  host: string
  port?: number
  username?: string
  password?: string
  public_key_pem?: string | null
}

/** An archive in the runtime volume, and how to get it out. */
export interface BackupFile {
  name: string
  kind: string
  size_bytes: number
  created_at: string
  sha256: string | null
  download_url: string
}

export interface JobAccepted {
  job_id: string
  status: JobStatus
  events_url: string
}

/** An open invitation for one host to enrol itself. Never carries the token. */
export interface Invitation {
  id: string
  kind: string
  nats_username: string | null
  probe_name: string | null
  expected_host: string | null
  expires_at: string
  created_by_name: string | null
  redeemed_at: string | null
  revoked_at: string | null
  source_ip: string | null
  job_id: string | null
  /** The prtgmpprobe generation the probe is enrolled with. */
  mpp_major?: MppMajor
}

/** 3.x speaks NATS; 4.x connects to the PRTG core directly. */
export type MppMajor = 3 | 4

/**
 * Whether a new probe should start on 4.x. The platform connects to the PRTG
 * core's probe adapter once, with the address, name and CA a probe would be
 * given; 4.x is recommended only where that works and the overlay carries
 * the core, so every new probe has a way there.
 */
export interface Mpp4Readiness {
  core_address: string | null
  server_name: string | null
  trust: 'ca_bundle' | 'system'
  adapter: 'ready' | 'unreachable' | 'untrusted' | 'unconfirmed' | 'not_configured' | 'tunnel_unconfigured'
  adapter_details: string | null
  overlay_routes_core: boolean
  recommended_major: MppMajor
  checked_at: string
}

/**
 * What creating an invitation returns. The token is in here once and is never
 * retrievable again - it is not stored in the clear, only its hash is.
 */
/** One command to run on the probe before the one-liner works. */
export interface EnrolmentStep {
  /** Names the step; heading and note live in the translations. */
  key: string
  command: string
  /** True where the command carries the probe's private overlay key. */
  carries_secret?: boolean
}

export interface IssuedInvitation extends Invitation {
  token: string
  command: string
  /**
   * What has to happen on the probe first, for an enrolment over the tunnel.
   * Empty for every other invitation, where the one-liner is the whole thing.
   */
  setup_steps?: EnrolmentStep[]
  /** Checksum of the PEM file in the command. */
  ca_sha256: string
  /** SHA-256 fingerprint of the DER certificate, as reported by the probe. */
  ca_fingerprint: string
}

/** An open invitation for an iperf endpoint to enrol itself. */
export interface IperfInvitation {
  id: string
  kind: string
  name: string | null
  expected_host: string | null
  iperf_port: number | null
  username: string | null
  ssh_source_cidr: string | null
  expires_at: string
  created_by_name: string | null
  redeemed_at: string | null
  revoked_at: string | null
  source_ip: string | null
  job_id: string | null
}

export interface IssuedIperfInvitation extends IperfInvitation {
  token: string
  command: string
  ca_sha256: string
  ca_fingerprint: string
}

export interface IperfInvitationRequest {
  name: string
  expected_host?: string | null
  iperf_port?: number
  username?: string
  ssh_source_cidr?: string | null
  ttl_minutes?: number
}

export interface InvitationRequest {
  nats_username: string
  probe_name?: string | null
  expected_host?: string | null
  install_package?: boolean
  /**
   * For a probe that cannot reach this platform at all - a site with no
   * site-to-site tunnel. The script then builds the overlay before its first
   * request, and carries a private key to do it.
   */
  overlay_bootstrap?: boolean
  mpp_major?: MppMajor
  ttl_minutes?: number
}

export interface WebUser {
  id: string
  username: string
  display_name: string
  email: string | null
  roles: string[]
  is_active: boolean
  locale: string
  last_login_at: string | null
  locked_until: string | null
  created_at: string
}

/** One probe on the overlay, as the hub and the probe last reported it. */
export interface OverlayPeer {
  nats_username: string
  address: string
  public_key: string
  mode: OverlayMode
  /**
   * What the probe was last seen doing, which is not the mode: "auto" says
   * when the tunnel may be used, this says whether it is being used.
   */
  last_state: string | null
  /**
   * When that state was last confirmed (ISO 8601, UTC). null where it never
   * was - a state from before the field existed, or one nobody has seen since.
   */
  last_state_at: string | null
}

export type OverlayMode = 'off' | 'auto' | 'on'

export interface Overlay {
  enabled: boolean
  endpoint: string | null
  /** Split out as well: the form edits these two, not the joined string. */
  endpoint_host: string | null
  port: number
  subnet: string
  hub_address: string
  hub_public_key: string | null
  default_mode: OverlayMode
  /** null where the API container could not read it - not the same as down. */
  interface_up: boolean | null
  peers: OverlayPeer[]
}

/**
 * How a sensor run ended, as the probe reported it. `gap` is no run at all:
 * the probe's buffer overflowed and this record stands for what was lost.
 */
export type SensorLogResult = 'ok' | 'error' | 'gap'

/** One record of the sensor log, without its body - what a list shows. */
export interface SensorLogSummary {
  id: string
  /** The probe's NATS username, set by the platform from its certificate. */
  probe: string
  sensor: string
  job: string | null
  target?: string | null
  time: string
  result: SensorLogResult
  code: string | null
  summary: string
  /** Taken from the body; null for sensors that test no network. */
  ssid: string | null
  /** The variant (wlan-auth's --profile) the run was measured with. */
  variant?: string | null
}

/** One record with its body: the sensor-specific detail and raw output. */
export interface SensorLogRecord extends SensorLogSummary {
  body: Record<string, unknown>
}

export interface SensorLogPage {
  items: SensorLogSummary[]
  total: number
  limit: number
  offset: number
}

/** What a slice of the sensor timeline looks like at a glance. */
export type SensorTimelineState = 'none' | 'ok' | 'outlier' | 'failing'

export interface SensorTimelineBucket {
  start: string
  ok: number
  error: number
  state: SensorTimelineState
  code: string | null
}

/** One network of a sensor over the window. */
export interface SensorTimelineStream {
  sensor: string
  target?: string | null
  /** Opaque key of the row among the sensor's others; sent back to hide it. */
  stream: string
  ssid: string | null
  /** One row per SSID and variant; null for runs that named none. */
  variant?: string | null
  ok: number
  error: number
  success_rate: number | null
  runs_per_hour: number | null
  last_failure: SensorLogSummary | null
  buckets: SensorTimelineBucket[]
  last_run: string | null
  /** Stopped while the sensor's other networks went on: no longer asked for. */
  ended: boolean
  /** The helper's label of the configuration behind the newest run. */
  last_job: string | null
}

/** A run and the runs of its stream on either side, null at either end. */
export interface SensorLogNeighbours {
  record: SensorLogSummary
  previous: SensorLogSummary | null
  next: SensorLogSummary | null
}

export interface SensorTimeline {
  probe: string
  /** The sensor asked for; null when the answer covers every sensor. */
  sensor: string | null
  start: string
  until: string
  bucket_seconds: number
  retained_since: string
  streams: SensorTimelineStream[]
}

/** The time windows the log offers; the API defaults to the last day. */
export type SensorLogRange = '1h' | '24h' | '7d' | '14d'

export interface SensorLogFilters {
  job?: string
  probe?: string
  sensor?: string
  ssid?: string
  variant?: string
  result?: SensorLogResult
  range: SensorLogRange
  /** An exact window, ISO times, as a timeline links it; replaces `range`. */
  since?: string
  until?: string
  q?: string
}

/** The probe page's live view: path, system and service, asked on opening. */
export interface LiveStatus {
  measured_at: string
  path: {
    kind: 'core' | 'nats' | null
    host: string | null
    port: number | null
    protocol: string | null
    reachable: boolean | null
    rtt_ms: number | null
    overlay_mode: string
    overlay_address: string | null
    overlay_endpoint: string | null
    overlay_interface_up: boolean
    handshake_age: number | null
    via_hub: boolean
    direct_ok: boolean | null
    direct_checked_at: string | null
  }
  system: {
    hostname: string | null
    addresses: string[]
    os: string | null
    kernel: string | null
    arch: string | null
    cpus: number | null
    uptime_seconds: number | null
    load: number[]
    memory_total_kb: number | null
    memory_available_kb: number | null
    disk_total_kb: number | null
    disk_used_kb: number | null
    temperature_celsius: number | null
    time_synced: boolean | null
  }
  service: {
    package_version: string | null
    state: string | null
    substate: string | null
    active_seconds: number | null
    restarts: number | null
    memory_bytes: number | null
    journal: { at: string; priority: number | null; message: string }[]
    /** 4.x only: whether the PRTG core let the probe in. Null on 3.x. */
    core_session: 'up' | 'refused' | 'down' | 'none' | null
    core_session_at: string | null
  }
}
