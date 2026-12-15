import type { ProbeSummary, PrtgStatus } from '@/api/types'

const states = {
  connected: { label: 'probes.prtg.connected', tone: 'ok' },
  pending_approval: { label: 'probes.prtg.pendingApproval', tone: 'warn' },
  disconnected: { label: 'probes.prtg.disconnected', tone: 'danger' },
  not_found: { label: 'probes.prtg.notFound', tone: 'warn' },
  ambiguous: { label: 'probes.prtg.ambiguous', tone: 'warn' },
  unknown: { label: 'probes.prtg.unknown', tone: 'neutral' },
  registered: { label: 'probes.prtg.registered', tone: 'ok' },
  not_registered: { label: 'probes.prtg.notRegistered', tone: 'warn' },
} as const

export function prtgPresentation(status: PrtgStatus) {
  const state = states[status.state]
  const failure =
    status.last_attempt === 'unreachable' || status.last_attempt === 'rejected'
      ? status.last_attempt
      : null
  // An old reading is useful, but its colour would imply a current connection.
  const dated = status.stale || failure !== null
  return { label: state.label, tone: dated ? 'neutral' : state.tone, dated, failure } as const
}

/**
 * Match the dashboard: enrollment has to finish before PRTG needs attention.
 *
 * A finished enrollment job is that proof even while the probe still waits
 * for its first observation, so its own result asks for the handoff at once.
 */
export function needsPrtgAttention(
  { status, prtg }: Pick<ProbeSummary, 'status' | 'prtg'>,
  { enrolled = false }: { enrolled?: boolean } = {},
) {
  if (!enrolled && (status === 'pending' || status === 'enrolled')) return false
  return prtg.state !== 'unknown' && prtg.state !== 'connected' && prtg.state !== 'registered'
}

/** Candidates carry the core's raw connection state, unlike linked probes. */
export function candidateLabel(status: string) {
  if (status === 'CONNECTED') return states.connected.label
  if (status === 'PENDING_APPROVAL') return states.pending_approval.label
  return states.disconnected.label
}
