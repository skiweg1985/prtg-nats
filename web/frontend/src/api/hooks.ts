import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
  type QueryClient,
  type UseQueryOptions,
} from '@tanstack/react-query'

import { useEffect } from 'react'

import { API_BASE, api } from './client'
import type {
  AuditEvent,
  AuthState,
  BackupFile,
  Capabilities,
  StackVersion,
  UpdateChannel,
  Certificate,
  Dashboard,
  Deployment,
  HostKeyScan,
  Invitation,
  InvitationRequest,
  IperfEndpoint,
  IperfInvitation,
  IperfInvitationRequest,
  IssuedInvitation,
  IssuedIperfInvitation,
  JobAccepted,
  JobDetail,
  JobEvent,
  JobSummary,
  LiveStatus,
  Mpp4Readiness,
  NatsAccount,
  ObservedState,
  Overlay,
  OverlayMode,
  ProbeDetail,
  ProbeSummary,
  PrtgCandidates,
  PrtgName,
  PrtgNames,
  PrtgSettings,
  PrtgSettingsUpdate,
  ProvisionEndpointRequest,
  ReconciliationPlan,
  RegisterEndpointRequest,
  RevealedAccessKey,
  SensorDetail,
  SensorLogFilters,
  SensorLogNeighbours,
  SensorLogPage,
  SensorLogRange,
  SensorLogRecord,
  SensorJob,
  SensorTimeline,
  SensorLogSummary,
  SensorProfile,
  SensorProfileDetail,
  SensorProfileFile,
  SensorRecovery,
  SensorSummary,
  SystemStatus,
  TrustedCa,
  WebUser,
  WirelessInterface,
} from './types'

/** One place that names every cache entry, so invalidation cannot go stale. */
export const keys = {
  auth: ['auth'] as const,
  capabilities: ['capabilities'] as const,
  dashboard: ['dashboard'] as const,
  system: ['system'] as const,
  stackVersion: ['system', 'update'] as const,
  probes: ['probes'] as const,
  probe: (id: string) => ['probes', id] as const,
  probePlan: (id: string) => ['probes', id, 'plan'] as const,
  probeInterfaces: (id: string) => ['probes', id, 'wireless-interfaces'] as const,
  probeLiveStatus: (id: string) => ['probes', id, 'status'] as const,
  sensorJobs: (id: string, sensor: string) => ['probes', id, 'sensor-jobs', sensor] as const,
  sensors: ['sensors'] as const,
  sensor: (name: string) => ['sensors', name] as const,
  sensorProfiles: (name: string) => ['sensors', name, 'profiles'] as const,
  sensorProfile: (name: string, profile: string) =>
    ['sensors', name, 'profiles', profile] as const,
  deployments: ['deployments'] as const,
  deployment: (id: string) => ['deployments', id] as const,
  jobs: (filters?: Record<string, unknown>) => ['jobs', filters ?? {}] as const,
  job: (id: string) => ['jobs', id] as const,
  jobLog: (id: string) => ['jobs', id, 'log'] as const,
  audit: (filters?: Record<string, unknown>) => ['audit', filters ?? {}] as const,
  certificates: ['certificates'] as const,
  trustedCas: ['trusted-cas'] as const,
  backups: ['system', 'backups'] as const,
  credentials: ['credentials'] as const,
  invitations: ['probes', 'invitations'] as const,
  invitation: (id: string) => ['probes', 'invitations', id] as const,
  iperf: ['iperf'] as const,
  iperfInvitations: ['iperf-invitations'] as const,
  overlay: ['overlay'] as const,
  prtgSettings: ['prtg', 'settings'] as const,
  prtgNames: ['prtg', 'probe-names'] as const,
  probePrtgName: (id: string) => ['probes', id, 'prtg-name'] as const,
  probePrtgCandidates: (id: string) => ['probes', id, 'prtg-candidates'] as const,
  users: ['users'] as const,
  sensorLogs: ['sensor-logs', 'list'] as const,
  sensorLogList: (filters: SensorLogFilters, limit: number, offset: number) =>
    ['sensor-logs', 'list', filters, limit, offset] as const,
  sensorLog: (id: string) => ['sensor-logs', 'record', id] as const,
  sensorLogNeighbours: (id: string, failuresOnly: boolean) =>
    ['sensor-logs', 'neighbours', id, failuresOnly] as const,
  sensorLogTimelines: ['sensor-logs', 'timeline'] as const,
  sensorLogTimeline: (probe: string, sensor: string, window: string) =>
    ['sensor-logs', 'timeline', probe, sensor, window] as const,
}

// Jobs move; a dashboard that only updates on reload is a dashboard nobody
// trusts. Everything else is invalidated by the mutation that changed it.
const LIVE_REFETCH_MS = 15_000

export function useAuthState() {
  return useQuery({
    queryKey: keys.auth,
    queryFn: () => api.get<AuthState>('/auth/state'),
    staleTime: 30_000,
    retry: false,
  })
}

export function useCapabilities() {
  return useQuery({
    queryKey: keys.capabilities,
    queryFn: () => api.get<Capabilities>('/system/capabilities'),
    staleTime: 5 * 60_000,
  })
}

/**
 * Which version is installed and whether the branch has moved on.
 *
 * Polled rather than live: the answer comes from a cache the background check
 * refreshes hourly, so anything faster asks the same question of the same row.
 */
export function useStackVersion() {
  return useQuery({
    queryKey: keys.stackVersion,
    queryFn: () => api.get<StackVersion>('/system/update'),
    staleTime: 60_000,
  })
}

/** Ask the repository right now instead of waiting for the next pass. */
export function useCheckForUpdate() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<StackVersion>('/system/update/check', {}),
    onSuccess: (data) => {
      client.setQueryData(keys.stackVersion, data)
      void client.invalidateQueries({ queryKey: keys.capabilities })
    },
  })
}

/** Choose the update channel. Answers with what the new channel offers. */
export function useSetUpdateChannel() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (channel: UpdateChannel) =>
      api.put<StackVersion>('/system/update/channel', { channel }),
    onSuccess: (data) => {
      client.setQueryData(keys.stackVersion, data)
    },
  })
}

/**
 * Start the update, or a rebuild of what the checkout already holds.
 *
 * The second is for the state a `git pull` on the host leaves behind: the code
 * is there, the image is not built from it. Same job, two steps fewer.
 */
export function useStartUpdate() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (mode: 'update' | 'rebuild' = 'update') =>
      api.post<JobAccepted>('/system/update', { mode }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.jobs() })
    },
  })
}

export function useDashboard() {
  return useQuery({
    queryKey: keys.dashboard,
    queryFn: () => api.get<Dashboard>('/dashboard'),
    refetchInterval: LIVE_REFETCH_MS,
  })
}

export function useSystemStatus(enabled = true) {
  return useQuery({
    queryKey: keys.system,
    enabled,
    queryFn: () => api.get<SystemStatus>('/system'),
    refetchInterval: LIVE_REFETCH_MS,
  })
}

// Polling refreshes just the list or detail, unlike a mutation that invalidates
// the whole probes key. A link made by the worker also changes the page title.
function refreshPrtgNames(client: QueryClient, rows: ProbeSummary[], previous: ProbeSummary[]) {
  const before = new Map(previous.map((row) => [row.id, row.prtg]))
  let changed = false
  for (const { id, prtg } of rows) {
    const old = before.get(id)
    if (!old || (old.object_id === prtg?.object_id && old.state === prtg?.state)) continue
    void client.invalidateQueries({ queryKey: keys.probePrtgName(id) })
    changed = true
  }
  if (changed) void client.invalidateQueries({ queryKey: keys.prtgNames })
}

export function useProbes({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: keys.probes,
    enabled,
    queryFn: async ({ client, queryKey }) => {
      const rows = await api.get<ProbeSummary[]>('/probes')
      const previous = client.getQueryData<ProbeSummary[]>(queryKey)
      if (previous) refreshPrtgNames(client, rows, previous)
      return rows
    },
    refetchInterval: LIVE_REFETCH_MS,
  })
}

/** PRTG can approve or disconnect a probe even when no job is running. */
export function probeRefetchInterval(detail: ProbeDetail | undefined) {
  if (detail?.summary.running_job_id) return LIVE_REFETCH_MS
  // Match the worker's default cadence; its configured interval is server-only.
  return detail?.prtg?.source === 'api' ? 60_000 : (false as const)
}

export function useProbe(id: string | undefined) {
  return useQuery({
    queryKey: keys.probe(id ?? ''),
    queryFn: async ({ client, queryKey }) => {
      const detail = await api.get<ProbeDetail>(`/probes/${id}`)
      const previous = client.getQueryData<ProbeDetail>(queryKey)
      if (previous) refreshPrtgNames(client, [detail.summary], [previous.summary])
      return detail
    },
    enabled: Boolean(id),
    refetchInterval: (query) => probeRefetchInterval(query.state.data),
  })
}

/**
 * Several probes' details at once, under the same keys as useProbe so the
 * probe page and this share one cache. For the step after a rollout, which
 * needs to know per probe whether it is still open.
 */
/**
 * Several probes' details at once.
 *
 * `refetchInterval` decides per probe whether to ask again; the first answer
 * is always fetched on mount, because a cached detail may predate whatever
 * the caller is about to judge.
 */
export function useProbeDetails(
  ids: string[],
  refetchInterval?: (detail: ProbeDetail | undefined) => number | false,
) {
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: keys.probe(id),
      queryFn: () => api.get<ProbeDetail>(`/probes/${id}`),
      refetchOnMount: 'always' as const,
      refetchInterval: refetchInterval
        ? (query: { state: { data: ProbeDetail | undefined } }) =>
            refetchInterval(query.state.data)
        : undefined,
    })),
  })
}

export function useProbePlan(id: string | undefined, enabled = false) {
  return useQuery({
    queryKey: keys.probePlan(id ?? ''),
    queryFn: () => api.post<ReconciliationPlan>(`/probes/${id}/reconcile?dry_run=true`),
    enabled: Boolean(id) && enabled,
  })
}

export function useRefreshProbe() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.post<ObservedState>(`/probes/${id}/refresh`),
    onSuccess: (_, id) => {
      void client.invalidateQueries({ queryKey: keys.probe(id) })
      void client.invalidateQueries({ queryKey: keys.probes })
    },
  })
}

export function useUpdateProbe() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string } & Record<string, unknown>) =>
      api.patch<ProbeDetail>(`/probes/${id}`, body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: keys.dashboard })
    },
  })
}

/** Upgrade one probe's package, optionally finishing a broken system update. */
export function useMppUpgrade() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, finishPending }: { id: string; finishPending: boolean }) =>
      api.post<JobAccepted>('/probes/actions/mpp-upgrade', {
        probe_ids: [id],
        finish_pending: finishPending,
      }),
    onSuccess: (_, { id }) => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      void client.invalidateQueries({ queryKey: keys.probe(id) })
    },
  })
}

/**
 * Move one probe to prtgmpprobe 4.x, or with checkOnly only let it connect to
 * the PRTG core once. Both end in a job.
 */
export function useMppMigrate() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, checkOnly }: { id: string; checkOnly: boolean }) =>
      api.post<JobAccepted>('/probes/actions/mpp-migrate', {
        probe_ids: [id],
        check_only: checkOnly,
      }),
    onSuccess: (_, { id }) => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      void client.invalidateQueries({ queryKey: keys.probe(id) })
    },
  })
}

export function useProbeAction(action: 'install-ca' | 'validate' | 'helper-update') {
  const client = useQueryClient()
  return useMutation({
    // The fleet route with a one-probe selection: the per-probe twins did the
    // same thing under a second path, and both had to be kept working.
    mutationFn: (id: string) =>
      api.post<JobAccepted>(`/probes/actions/${action}`, { probe_ids: [id] }),
    onSuccess: (_, id) => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      // The probe now holds a job, and its detail decides by that whether to
      // keep itself current. Without this the page would wait for the next
      // load to find out that anything started.
      void client.invalidateQueries({ queryKey: keys.probe(id) })
    },
  })
}

/** Reinstall the probe's return channel, with a new certificate if needed. */
export function useRepairReturnChannel() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) =>
      api.post<JobAccepted>(`/probes/${id}/return-channel/repair`),
    onSuccess: (_, id) => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      void client.invalidateQueries({ queryKey: keys.probe(id) })
    },
  })
}

/** The actions a selection of probes can be asked for in one go. */
export type FleetAction =
  | 'refresh'
  | 'validate'
  | 'install-ca'
  | 'helper-update'
  | 'mpp-upgrade'
  | 'mpp-migrate'
  | 'configure'
  | 'reconcile'

/**
 * One action over a selection: one job, one lock per probe.
 *
 * The same endpoints the detail page uses, addressed by selection rather than
 * by probe. A single id is a legitimate selection - the caller does not have
 * to decide between two shapes of request at twelve probes and at one.
 *
 * One mutation for all six actions rather than one hook per action: the bar
 * that calls this runs one at a time, so one pending flag and one error are
 * exactly what it has to render.
 */
export function useFleetAction() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({
      action,
      probeIds,
      options,
    }: {
      action: FleetAction
      probeIds: string[]
      /** Fields an action takes besides the selection, e.g. finish_pending. */
      options?: Record<string, boolean>
    }) =>
      api.post<JobAccepted>(`/probes/actions/${action}`, {
        probe_ids: probeIds,
        ...options,
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      void client.invalidateQueries({ queryKey: keys.probes })
    },
  })
}

export function useSensors() {
  return useQuery({
    queryKey: keys.sensors,
    queryFn: () => api.get<SensorSummary[]>('/sensors'),
  })
}

export function useSensor(name: string | undefined) {
  return useQuery({
    queryKey: keys.sensor(name ?? ''),
    queryFn: () => api.get<SensorDetail>(`/sensors/${name}`),
    enabled: Boolean(name),
  })
}

export function useRenderParameters(name: string) {
  return useMutation({
    mutationFn: (values: Record<string, unknown>) =>
      api.post<{ parameters: string }>(`/sensors/${name}/render-parameters`, { values }),
  })
}

export function useSensorProfiles(name: string | undefined, enabled = true) {
  return useQuery({
    queryKey: keys.sensorProfiles(name ?? ''),
    queryFn: () => api.get<SensorProfile[]>(`/sensors/${name}/profiles`),
    enabled: Boolean(name) && enabled,
  })
}

export function useSensorProfile(
  name: string | undefined,
  profile: string | undefined,
) {
  return useQuery({
    queryKey: keys.sensorProfile(name ?? '', profile ?? ''),
    queryFn: () =>
      api.get<SensorProfileDetail>(`/sensors/${name}/profiles/${profile}`),
    enabled: Boolean(name && profile),
  })
}

/**
 * Store a variant and hand it to the probes it is meant to be on.
 *
 * Files go first: the profile carries their paths, and the sensor checks that
 * a path it is given exists. Uploading afterwards would deploy a profile that
 * points at a file the probe has not seen yet.
 */
export function useWriteSensorProfile(name: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: async ({
      profile,
      values,
      probeIds,
      files,
    }: {
      profile: string
      values: Record<string, string>
      probeIds: string[]
      files: { key: string; contentBase64: string }[]
    }) => {
      for (const file of files) {
        await api.put<SensorProfileFile>(
          `/sensors/${name}/profiles/${profile}/files/${file.key}`,
          { content_base64: file.contentBase64 },
        )
      }
      return api.put<JobAccepted>(`/sensors/${name}/profiles/${profile}`, {
        values,
        probes: probeIds,
      })
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.sensorProfiles(name) })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useDeleteSensorProfile(name: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (profile: string) =>
      api.delete<JobAccepted>(`/sensors/${name}/profiles/${profile}`),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.sensorProfiles(name) })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useDeployments() {
  return useQuery({
    queryKey: keys.deployments,
    queryFn: () => api.get<Deployment[]>('/deployments'),
    refetchInterval: LIVE_REFETCH_MS,
  })
}

export function useDeployment(id: string | undefined) {
  return useQuery({
    queryKey: keys.deployment(id ?? ''),
    queryFn: () => api.get<Deployment>(`/deployments/${id}`),
    enabled: Boolean(id),
  })
}

export function useCreateDeployment() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: { sensor: string; probe_ids: string[]; dry_run: boolean }) =>
      api.post<Deployment>('/deployments', body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.deployments })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useJobs(filters: Record<string, string | undefined> = {}) {
  return useQuery({
    queryKey: keys.jobs(filters),
    queryFn: () => api.get<JobSummary[]>('/jobs', filters),
    refetchInterval: LIVE_REFETCH_MS,
  })
}

export function useJob(
  id: string | undefined,
  options?: Partial<UseQueryOptions<JobDetail>>,
) {
  return useQuery({
    queryKey: keys.job(id ?? ''),
    queryFn: () => api.get<JobDetail>(`/jobs/${id}`),
    enabled: Boolean(id),
    ...options,
  })
}

export function useJobLog(id: string | undefined) {
  return useQuery({
    queryKey: keys.jobLog(id ?? ''),
    queryFn: () => api.get<JobEvent[]>(`/jobs/${id}/log`),
    enabled: Boolean(id),
  })
}

export function useRecoverSensor() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ probeId, sensor, transaction }: SensorRecovery & { probeId: string }) =>
      api.post<JobAccepted>(`/probes/${probeId}/sensors/${encodeURIComponent(sensor)}/recover`, {
        transaction,
      }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useRetryJob() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.post<JobAccepted>(`/jobs/${id}/retry`),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useCancelJob() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.post<JobSummary>(`/jobs/${id}/cancel`),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useAuditEvents(filters: Record<string, string | undefined> = {}) {
  return useQuery({
    queryKey: keys.audit(filters),
    queryFn: () => api.get<AuditEvent[]>('/audit-events', filters),
  })
}

export function useTrustedCas(enabled = true) {
  return useQuery({
    queryKey: keys.trustedCas,
    queryFn: () => api.get<TrustedCa[]>('/trusted-cas'),
    enabled,
  })
}

/** Stores the CAs of one file. No probe trusts them before a rollout. */
export function useUploadTrustedCas() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (contentBase64: string) =>
      api.post<{ added: string[]; known: string[] }>('/trusted-cas', {
        content_base64: contentBase64,
      }),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.trustedCas }),
  })
}

/** Whether probes enrolled from now on are assigned this CA. */
export function useUpdateTrustedCa() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ sha256, forNewProbes }: { sha256: string; forNewProbes: boolean }) =>
      api.patch<void>(`/trusted-cas/${sha256}`, { for_new_probes: forNewProbes }),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.trustedCas }),
  })
}

export function useRemoveTrustedCa() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (sha256: string) => api.delete<void>(`/trusted-cas/${sha256}`),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.trustedCas }),
  })
}

/** Changes which outside CAs the hosts of the given probes trust. */
export function useChangeTrustedCas() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({
      probeIds,
      assign = [],
      unassign = [],
    }: {
      probeIds: string[]
      assign?: string[]
      unassign?: string[]
    }) =>
      api.post<JobAccepted>('/probes/actions/trusted-cas', {
        probe_ids: probeIds,
        assign,
        unassign,
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: keys.trustedCas })
    },
  })
}

export function useCertificates() {
  return useQuery({
    queryKey: keys.certificates,
    queryFn: () => api.get<Certificate[]>('/certificates'),
  })
}

export function useOverlay() {
  return useQuery({
    queryKey: keys.overlay,
    queryFn: () => api.get<Overlay>('/overlay'),
  })
}

/**
 * The three probe-facing overlay actions.
 *
 * All of them take a selection rather than one probe: moving a site onto the
 * tunnel is the realistic operation, and doing it one detail page at a time is
 * how half a site ends up in a different mode than the rest of it.
 */
/**
 * Turning the overlay on and off.
 *
 * Synchronous rather than a job: it is a settings form, and its mistakes - an
 * endpoint that is the NATS address, a subnet probes already hold addresses
 * from - are worth refusing in front of the person typing.
 */
export function useOverlayEnable() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: {
      endpoint_host: string
      port?: number
      subnet?: string
      default_mode?: OverlayMode
    }) => api.post<Overlay>('/overlay/enable', request),
    onSuccess: () => invalidateOverlay(client),
  })
}

export function useOverlayDisable() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<Overlay>('/overlay/disable', {}),
    onSuccess: () => invalidateOverlay(client),
  })
}

export function useOverlayAttach() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: { probe_ids: string[]; mode?: OverlayMode }) =>
      api.post<JobAccepted>('/overlay/peers', request),
    onSuccess: () => invalidateOverlay(client),
  })
}

export function useOverlayMode() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: {
      probe_ids: string[]
      mode: OverlayMode
      force?: boolean
    }) => api.post<JobAccepted>('/overlay/peers/mode', request),
    onSuccess: () => invalidateOverlay(client),
  })
}

export function useOverlayDetach() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: { probe_ids: string[]; force?: boolean }) =>
      api.post<JobAccepted>('/overlay/peers/remove', request),
    onSuccess: () => invalidateOverlay(client),
  })
}

export function useOverlayRefresh() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: { probe_ids: string[] }) =>
      api.post<JobAccepted>('/overlay/peers/refresh', request),
    onSuccess: () => invalidateOverlay(client),
  })
}

/**
 * The job an overlay action started, followed until it ends.
 *
 * The actions answer with a 202 before the job has touched a probe, so the
 * refresh on that answer still shows the old state. The end of the job is the
 * earliest moment the list can be right, so the overlay is asked again then.
 */
export function useOverlayJob(id: string | null) {
  const client = useQueryClient()
  const job = useJob(id ?? undefined, {
    refetchInterval: (query) =>
      query.state.data && isTerminalJob(query.state.data.status) ? false : 2000,
  })
  const ended = job.data != null && isTerminalJob(job.data.status)
  useEffect(() => {
    if (ended) invalidateOverlay(client)
  }, [ended, id, client])
  return job
}

function isTerminalJob(status: JobSummary['status']): boolean {
  return ['successful', 'failed', 'cancelled', 'partially_successful'].includes(status)
}

function invalidateOverlay(client: ReturnType<typeof useQueryClient>) {
  void client.invalidateQueries({ queryKey: keys.overlay })
  void client.invalidateQueries({ queryKey: keys.probes })
  void client.invalidateQueries({ queryKey: ['jobs'] })
}

export function useIperfEndpoints(enabled = true) {
  return useQuery({
    queryKey: keys.iperf,
    queryFn: () => api.get<IperfEndpoint[]>('/iperf-endpoints'),
    // The argument is for callers that only sometimes need the list - the
    // rollout dialog asks only for a sensor that measures against an endpoint,
    // and only when the reader may see them at all.
    enabled,
  })
}

export function useIperfEndpoint(name: string | undefined) {
  return useQuery({
    queryKey: [...keys.iperf, name],
    queryFn: () => api.get<IperfEndpoint>(`/iperf-endpoints/${name}`),
    enabled: Boolean(name),
  })
}

/** Read a host's SSH keys without signing in, so a person can accept them
 *  before any administrator credential travels to that address. */
export function useScanHostKeys() {
  return useMutation({
    mutationFn: (body: { host: string; ssh_port?: number }) =>
      api.post<HostKeyScan>('/iperf-endpoints/host-keys', body),
  })
}

export function useProvisionEndpoint() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: ProvisionEndpointRequest) =>
      api.post<JobAccepted>('/iperf-endpoints', request),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.iperf })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useAdoptEndpoint() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ name, ...body }: {
      name: string
      mode: 'verify' | 'external'
      ssh_port?: number
    }) => api.post<JobAccepted>(`/iperf-endpoints/${name}/adopt`, body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.iperf })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useRegisterEndpoint() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: RegisterEndpointRequest) =>
      api.post<IperfEndpoint>('/iperf-endpoints/register', request),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.iperf }),
  })
}

export function useRotateEndpoint() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (name: string) =>
      api.post<JobAccepted>(`/iperf-endpoints/${name}/rotate`),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.iperf })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useUpdateForeignEndpointCredentials() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ name, password }: { name: string; password: string }) =>
      api.put<JobAccepted>(`/iperf-endpoints/${name}/credentials`, { password }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.iperf })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

/**
 * Which probes hold one endpoint's credentials.
 *
 * The list showed a "deployed to" count that nothing on this page could
 * change: widening it meant rolling the whole sensor out again, narrowing it
 * meant a terminal. Both directions are the same shape, so they are one hook
 * with the verb as an argument.
 */
export function useEndpointDeployment(action: 'deploy' | 'revoke') {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ name, probes }: { name: string; probes: string[] }) =>
      api.post<JobAccepted>(`/iperf-endpoints/${name}/${action}`, { probes }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.iperf })
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useRemoveEndpoint() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ name, keepService }: { name: string; keepService: boolean }) =>
      api.delete<JobAccepted>(
        `/iperf-endpoints/${name}${keepService ? '?keep_service=true' : ''}`,
      ),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.iperf })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

// --- Maintenance -------------------------------------------------------------

export function useBackups(enabled = true) {
  return useQuery({
    queryKey: keys.backups,
    queryFn: () => api.get<BackupFile[]>('/system/backups'),
    enabled,
  })
}

export function useVerifySystem() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<JobAccepted>('/system/verify'),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useCreateBackup() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<JobAccepted>('/system/backup'),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.backups })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useExportRuntime() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<JobAccepted>('/system/export'),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.backups })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useRestartNats() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<JobAccepted>('/system/restart'),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useRenewServerCertificate() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<JobAccepted>('/certificates/server/renew'),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.certificates })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useUsers() {
  return useQuery({
    queryKey: keys.users,
    queryFn: () => api.get<WebUser[]>('/users'),
  })
}

export function useLogin() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: { username: string; password: string }) =>
      api.post<AuthState>('/auth/login', body),
    onSuccess: (state) => {
      client.setQueryData(keys.auth, state)
      void client.invalidateQueries()
    },
  })
}

export function useSetup() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: {
      username: string
      password: string
      display_name: string
      setup_code: string
    }) => api.post<AuthState>('/auth/setup', body),
    onSuccess: (state) => client.setQueryData(keys.auth, state),
  })
}

export function useChangePassword() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: { current_password: string; new_password: string }) =>
      api.post<void>('/auth/change-password', body),
    // The server ends every session of the account and hands out a fresh one,
    // so everything cached under the old one is reloaded.
    onSuccess: () => client.invalidateQueries(),
  })
}

export function useLogout() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<void>('/auth/logout'),
    onSuccess: () => {
      client.clear()
    },
  })
}

/**
 * One invitation, polled while the wizard waits for a host to report in.
 *
 * By id and not through the list above: the list holds open invitations, and
 * redeeming an invitation is what writes the job id the wizard is waiting for
 * - so following the list would lose the record at exactly the wrong moment.
 * There is nothing to push here, the host talks to the platform, not to the
 * browser.
 */
export function useInvitation(
  id: string | null,
  options?: { refetchInterval?: number | false },
) {
  return useQuery({
    queryKey: keys.invitation(id ?? ''),
    queryFn: () => api.get<Invitation>(`/probes/enrollment/tokens/${id}`),
    enabled: id !== null,
    refetchInterval: options?.refetchInterval ?? false,
  })
}

/**
 * Every invitation that could still be used. The cache key existed since the
 * beginning - two mutations invalidated it and nothing ever read it, which
 * left an open invitation invisible the moment its tab closed.
 */
export function useInvitations(enabled = true) {
  return useQuery({
    queryKey: keys.invitations,
    queryFn: () => api.get<Invitation[]>('/probes/enrollment/tokens'),
    enabled,
  })
}

export function useIperfInvitations(enabled = true) {
  return useQuery({
    queryKey: keys.iperfInvitations,
    queryFn: () => api.get<IperfInvitation[]>('/iperf-endpoints/enrollment/tokens'),
    enabled,
  })
}

/** Watched by id while the dialog waits - redemption removes the record from
 *  the open list in the same request that gives it its job. */
export function useIperfInvitation(
  id: string | null,
  options?: { refetchInterval?: number | false },
) {
  return useQuery({
    queryKey: [...keys.iperfInvitations, id],
    queryFn: () => api.get<IperfInvitation>(`/iperf-endpoints/enrollment/tokens/${id}`),
    enabled: id !== null,
    refetchInterval: options?.refetchInterval ?? false,
  })
}

export function useCreateIperfInvitation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: IperfInvitationRequest) =>
      api.post<IssuedIperfInvitation>('/iperf-endpoints/enrollment/tokens', request),
    onSuccess: () =>
      void client.invalidateQueries({ queryKey: keys.iperfInvitations }),
  })
}

export function useRevokeIperfInvitation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) =>
      api.delete<void>(`/iperf-endpoints/enrollment/tokens/${id}`),
    onSuccess: () =>
      void client.invalidateQueries({ queryKey: keys.iperfInvitations }),
  })
}

/**
 * Asked by the enrolment form only. Each call opens one connection to the
 * PRTG core, so it is not polled; a minute is fresh enough to choose a default.
 */
export function useMpp4Readiness(enabled = true) {
  return useQuery({
    queryKey: ['probes', 'enrollment', 'mpp4'] as const,
    queryFn: () => api.get<Mpp4Readiness>('/probes/enrollment/mpp4'),
    enabled,
    staleTime: 60_000,
    retry: false,
  })
}

export function useCreateInvitation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (request: InvitationRequest) =>
      api.post<IssuedInvitation>('/probes/enrollment/tokens', request),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.invitations }),
  })
}

export function useRevokeInvitation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) =>
      api.delete<void>(`/probes/enrollment/tokens/${id}`),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.invitations }),
  })
}

export function useNatsAccounts() {
  return useQuery({
    queryKey: keys.credentials,
    queryFn: () => api.get<NatsAccount[]>('/credentials'),
  })
}

export function useCreateNatsAccount() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (username: string) =>
      api.post<NatsAccount>('/credentials', { username }),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.credentials }),
  })
}

export function useRotateNatsAccount() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (username: string) =>
      api.post<JobAccepted>(`/credentials/${username}/rotate`),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.credentials })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useDeleteNatsAccount() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (username: string) => api.delete<void>(`/credentials/${username}`),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.credentials }),
  })
}

export function useRevealNatsPassword() {
  return useMutation({
    mutationFn: (username: string) =>
      api.get<{ username: string; password: string }>(
        `/credentials/${username}/reveal`,
      ),
  })
}

export function useRevealAccessKey() {
  return useMutation({
    gcTime: 0,
    mutationFn: (id: string) => api.get<RevealedAccessKey>(`/probes/${id}/access-key`),
  })
}

export function useConfigureProbe() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) =>
      api.post<JobAccepted>('/probes/actions/configure', { probe_ids: [id] }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useExecuteReconcile() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) =>
      api.post<JobAccepted>(`/probes/${id}/reconcile?dry_run=false`),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export type UnenrollOptions = {
  removeSensors?: boolean
  uninstallMpp?: boolean
}

export function useUnenrollProbe() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...options }: UnenrollOptions & { id: string }) => {
      const query = new URLSearchParams({
        remove_sensors: String(options.removeSensors ?? false),
        uninstall_mpp: String(options.uninstallMpp ?? false),
      })
      return api.delete<JobAccepted>(`/probes/${id}?${query.toString()}`)
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: keys.credentials })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useRemoveSensorFromProbe() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ probeId, sensor }: { probeId: string; sensor: string }) =>
      api.post<JobAccepted>(`/probes/${probeId}/sensors/${sensor}/remove`),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

export function useProbeLiveStatus(id: string | undefined) {
  return useQuery({
    queryKey: keys.probeLiveStatus(id ?? ''),
    queryFn: () => api.get<LiveStatus>(`/probes/${id}/status`),
    enabled: Boolean(id),
    // Asked of the probe on every look, never cached: the path it reports
    // changes within a minute when a site loses its uplink. One answer per
    // visit, no polling - "Neu messen" is there for a second one.
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  })
}

export function useWirelessInterfaces(id: string | undefined, enabled = true) {
  return useQuery({
    queryKey: keys.probeInterfaces(id ?? ''),
    queryFn: () => api.get<WirelessInterface[]>(`/probes/${id}/wireless-interfaces`),
    enabled: Boolean(id) && enabled,
    // Asked live rather than served from the observed-state cache: the answer
    // decides which interface somebody hands over, and a stale one would offer
    // an interface that has since been given a connection.
    staleTime: 0,
  })
}

/**
 * What a sensor's own helper on the probe measures - every configuration a
 * sensor in PRTG asked for. Asked live: it is read to clean up, and a cached
 * list would offer to remove a job that is already gone.
 */
export function useSensorJobs(id: string | undefined, sensor: string, enabled = true) {
  return useQuery({
    queryKey: keys.sensorJobs(id ?? '', sensor),
    queryFn: () => api.get<SensorJob[]>(`/probes/${id}/sensors/${sensor}/jobs`),
    enabled: Boolean(id) && enabled,
    staleTime: 0,
    refetchInterval: 60_000,
  })
}

export function useForgetSensorJob() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, sensor, label }: { id: string; sensor: string; label: string }) =>
      api.delete<void>(`/probes/${id}/sensors/${sensor}/jobs/${label}`),
    onSuccess: (_, { id, sensor }) =>
      void client.invalidateQueries({ queryKey: keys.sensorJobs(id, sensor) }),
  })
}

export function useReserveInterface() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({
      probeId,
      sensor,
      iface,
    }: {
      probeId: string
      sensor: string
      iface: string
    }) =>
      api.post<JobAccepted>(
        `/probes/${probeId}/sensors/${sensor}/interfaces/${iface}/reserve`,
      ),
    onSuccess: (_result, variables) => {
      void client.invalidateQueries({ queryKey: keys.probeInterfaces(variables.probeId) })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useReleaseInterface() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({
      probeId,
      sensor,
      iface,
    }: {
      probeId: string
      sensor: string
      iface: string
    }) =>
      api.post<JobAccepted>(
        `/probes/${probeId}/sensors/${sensor}/interfaces/${iface}/release`,
      ),
    onSuccess: (_result, variables) => {
      void client.invalidateQueries({ queryKey: keys.probeInterfaces(variables.probeId) })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useSetupStack() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<JobAccepted>('/system/setup'),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.capabilities })
      void client.invalidateQueries({ queryKey: ['jobs'] })
    },
  })
}

export function useCreateUser() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: {
      username: string
      password: string
      display_name: string
      roles: string[]
      must_change_password: boolean
    }) => api.post<WebUser>('/users', body),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.users }),
  })
}

export function useUpdateUser() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string } & Record<string, unknown>) =>
      api.patch<WebUser>(`/users/${id}`, body),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.users }),
  })
}

export function useDeleteUser() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.delete<void>(`/users/${id}`),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.users }),
  })
}

// --- The name in PRTG -------------------------------------------------------
// Asked separately from the probe list and the probe page, so a slow PRTG core
// delays one value and never the page around it.

export function usePrtgSettings() {
  return useQuery({
    queryKey: keys.prtgSettings,
    queryFn: () => api.get<PrtgSettings>('/prtg/settings'),
  })
}

export function useSavePrtgSettings() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: PrtgSettingsUpdate) => api.put<PrtgSettings>('/prtg/settings', body),
    onSuccess: (data) => {
      client.setQueryData(keys.prtgSettings, data)
      void client.invalidateQueries({ queryKey: ['prtg'] })
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: keys.dashboard })
    },
  })
}

export function usePrtgProbeNames() {
  return useQuery({
    queryKey: keys.prtgNames,
    queryFn: () => api.get<PrtgNames>('/prtg/probe-names'),
    staleTime: 60_000,
  })
}

export function useProbePrtgName(id: string | undefined) {
  return useQuery({
    queryKey: keys.probePrtgName(id ?? ''),
    queryFn: () => api.get<PrtgName>(`/probes/${id}/prtg-name`),
    enabled: Boolean(id),
    staleTime: 60_000,
  })
}

export function usePrtgLinkCandidates(id: string, enabled: boolean) {
  return useQuery({
    queryKey: keys.probePrtgCandidates(id),
    queryFn: () => api.get<PrtgCandidates>(`/probes/${id}/prtg-link/candidates`),
    enabled,
    staleTime: 0,
  })
}

export function useLinkPrtgObject() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, objectId }: { id: string; objectId: string }) =>
      api.put<PrtgName>(`/probes/${id}/prtg-link`, { object_id: objectId }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: keys.dashboard })
      void client.invalidateQueries({ queryKey: keys.prtgNames })
    },
  })
}

const RANGE_MS: Record<SensorLogRange, number> = {
  '1h': 3_600_000,
  '24h': 24 * 3_600_000,
  '7d': 7 * 24 * 3_600_000,
  '14d': 14 * 24 * 3_600_000,
}

/** The oldest moment a range covers, measured from now. */
export function rangeStart(range: SensorLogRange, now = Date.now()): Date {
  return new Date(now - RANGE_MS[range])
}

/**
 * Sensor log records matching the filters, newest first.
 *
 * The range sits in the cache key as its name, not as a timestamp: the start
 * is worked out when the request goes out, so a refetch an hour later covers
 * the hour that passed instead of a window frozen at the first load.
 */
export function useSensorLogs(filters: SensorLogFilters, limit = 100, offset = 0) {
  return useQuery({
    queryKey: keys.sensorLogList(filters, limit, offset),
    queryFn: () =>
      api.get<SensorLogPage>('/sensor-logs', {
        probe: filters.probe,
        sensor: filters.sensor,
        ssid: filters.ssid,
        job: filters.job,
        variant: filters.variant,
        result: filters.result,
        q: filters.q,
        since: filters.since ?? rangeStart(filters.range).toISOString(),
        until: filters.until,
        limit,
        offset,
      }),
    placeholderData: (previous) => previous,
  })
}

/** The windows a sensor timeline offers, with the bucket each is drawn in. */
export const TIMELINE_WINDOWS = {
  '24h': { range: '24h', bucket: 900 },
  '7d': { range: '7d', bucket: 3600 },
} as const satisfies Record<string, { range: SensorLogRange; bucket: number }>

export type TimelineWindow = keyof typeof TIMELINE_WINDOWS

/**
 * A probe's runs per sensor and network over a window, in buckets - one
 * sensor's for its page, every sensor's for the probe page. Refetched every
 * minute rather than on each new run: a bucket is a quarter of an hour at
 * least, and a run a minute would refold the whole window each time.
 */
export function useSensorLogTimeline(
  probe: string | undefined,
  sensor: string | undefined,
  window: TimelineWindow = '24h',
) {
  const { range, bucket } = TIMELINE_WINDOWS[window]
  return useQuery({
    queryKey: keys.sensorLogTimeline(probe ?? '', sensor ?? '', window),
    queryFn: () =>
      api.get<SensorTimeline>('/sensor-logs/timeline', {
        probe,
        sensor,
        since: rangeStart(range).toISOString(),
        bucket,
      }),
    enabled: Boolean(probe),
    refetchInterval: 60_000,
    placeholderData: (previous) => previous,
  })
}

/** Whether a record belongs in a list the given filters produced. */
function matchesFilters(record: SensorLogSummary, filters: SensorLogFilters): boolean {
  if (filters.probe && record.probe !== filters.probe) return false
  if (filters.sensor && record.sensor !== filters.sensor) return false
  if (filters.ssid && record.ssid !== filters.ssid) return false
  if (filters.job && record.job !== filters.job) return false
  if (filters.variant && record.variant !== filters.variant) return false
  if (filters.result && record.result !== filters.result) return false
  const time = Date.parse(record.time)
  if (filters.until && time > Date.parse(filters.until)) return false
  const since = filters.since ? Date.parse(filters.since) : rangeStart(filters.range).getTime()
  return time >= since
}

/**
 * New records into every open list of the sensor log, as they are stored.
 *
 * One stream feeds every list in the cache rather than one stream per list:
 * a record that matches a list's filters goes on top of it, one that does not
 * is left out. A full-text filter searches the raw output, which the event
 * does not carry, so such a list asks the server again instead of guessing.
 *
 * The browser reconnects a dropped stream by itself. What arrived in between
 * is not replayed, so the lists are refetched once the stream is back.
 */
export function useSensorLogStream(scope: { probe?: string } = {}) {
  const client = useQueryClient()
  const { probe } = scope

  useEffect(() => {
    const query = probe ? `?probe=${encodeURIComponent(probe)}` : ''
    const source = new EventSource(`${API_BASE}/sensor-logs/events${query}`)
    let dropped = false

    source.onopen = () => {
      if (dropped) {
        void client.invalidateQueries({ queryKey: keys.sensorLogs })
      }
      dropped = false
    }
    source.onerror = () => {
      dropped = true
    }
    source.addEventListener('sensor_log.record', (message) => {
      const record = JSON.parse(
        (message as MessageEvent<string>).data,
      ) as SensorLogSummary
      for (const query of client.getQueryCache().findAll({ queryKey: keys.sensorLogs })) {
        const filters = query.queryKey[2] as SensorLogFilters | undefined
        if (!filters || !matchesFilters(record, filters)) continue
        // A later page is a fixed window into the past. Putting the new run
        // on top of it would push a row onto the next page while somebody is
        // reading this one; the first page is where new runs belong.
        if (query.queryKey[4]) continue
        if (filters.q) {
          void client.invalidateQueries({ queryKey: query.queryKey, exact: true })
          continue
        }
        client.setQueryData<SensorLogPage>(query.queryKey, (page) =>
          !page || page.items.some((item) => item.id === record.id)
            ? page
            : { ...page, items: [record, ...page.items], total: page.total + 1 },
        )
      }
    })

    return () => source.close()
  }, [client, probe])
}

export function useSensorLog(id: string | undefined) {
  return useQuery({
    queryKey: keys.sensorLog(id ?? ''),
    queryFn: () => api.get<SensorLogRecord>(`/sensor-logs/${id}`),
    enabled: Boolean(id),
    // A record never changes once stored.
    staleTime: Infinity,
  })
}

/**
 * The previous and next run of the stream a run belongs to. Not cached for
 * long: a new run makes the newest one's "next" exist.
 */
export function useSensorLogNeighbours(id: string | undefined, failuresOnly: boolean) {
  return useQuery({
    queryKey: keys.sensorLogNeighbours(id ?? '', failuresOnly),
    queryFn: () =>
      api.get<SensorLogNeighbours>(`/sensor-logs/${id}/neighbours`, {
        failures_only: failuresOnly,
      }),
    enabled: Boolean(id),
    staleTime: 30_000,
    placeholderData: (previous) => previous,
  })
}

/** The run a click on one slice of a timeline row opens. */
export function fetchRunAt(params: {
  probe: string
  sensor: string
  stream: string
  since: string
  until: string
}): Promise<SensorLogSummary> {
  return api.get<SensorLogSummary>('/sensor-logs/timeline/run', params)
}

/** Take a row off a sensor's timeline until its next run. */
export function useHideSensorStream() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (row: { probe: string; sensor: string; stream: string }) =>
      api.post<{ hidden_at: string }>('/sensor-logs/hidden-streams', row),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.sensorLogTimelines }),
  })
}

export function useUnlinkPrtgObject() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.delete<void>(`/probes/${id}/prtg-link`),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.probes })
      void client.invalidateQueries({ queryKey: keys.dashboard })
      void client.invalidateQueries({ queryKey: keys.prtgNames })
    },
  })
}
