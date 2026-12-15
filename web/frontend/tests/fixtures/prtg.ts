import type { PrtgStatus } from '@/api/types'

/**
 * The PRTG half of a probe summary. The API always sends it, so a mock
 * without it describes a response that cannot happen.
 */
export function prtgStatus(overrides: Partial<PrtgStatus> = {}): PrtgStatus {
  return {
    source: 'manual',
    state: 'registered',
    object_id: null,
    object_url: null,
    checked_at: null,
    stale: false,
    last_attempt: null,
    last_attempt_at: null,
    registered_at: null,
    registered_by: null,
    ...overrides,
  }
}
