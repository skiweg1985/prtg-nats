import { describe, expect, it } from 'vitest'

import type { PrtgStatus } from '@/api/types'
import { handoffMajor, packageMajor } from '@/features/probes/packageMajor'
import { needsPrtgAttention, prtgPresentation } from '@/features/probes/prtgStatus'

const reading: PrtgStatus = {
  source: 'api',
  state: 'connected',
  object_id: '2043',
  object_url: null,
  checked_at: '2026-12-15T10:30:00Z',
  stale: false,
  last_attempt: 'ok',
  last_attempt_at: '2026-12-15T10:30:00Z',
  registered_at: null,
  registered_by: null,
}

describe('PRTG status in the fleet', () => {
  it.each([
    ['connected', 'ok', false],
    ['pending_approval', 'warn', true],
    ['disconnected', 'danger', true],
    ['not_found', 'warn', true],
    ['ambiguous', 'warn', true],
    ['unknown', 'neutral', false],
    ['registered', 'ok', false],
    ['not_registered', 'warn', true],
  ] as const)('presents %s and matches the dashboard count', (state, tone, attention) => {
    const prtg = { ...reading, state }
    expect(prtgPresentation(prtg).tone).toBe(tone)
    expect(needsPrtgAttention({ status: 'healthy', prtg })).toBe(attention)
    expect(needsPrtgAttention({ status: 'pending', prtg })).toBe(false)
    expect(needsPrtgAttention({ status: 'enrolled', prtg })).toBe(false)
  })

  it('keeps the last answer through an outage without showing a green light', () => {
    const prtg = { ...reading, last_attempt: 'unreachable' } as const
    expect(prtgPresentation(prtg)).toMatchObject({
      label: prtgPresentation(reading).label,
      tone: 'neutral',
      dated: true,
    })
    expect(needsPrtgAttention({ status: 'healthy', prtg })).toBe(false)
  })
})

describe('the PRTG handoff after enrollment', () => {
  it('asks for the handoff while a just enrolled probe waits for its first observation', () => {
    const prtg = { ...reading, source: 'manual', state: 'not_registered' } as const
    expect(needsPrtgAttention({ status: 'pending', prtg }, { enrolled: true })).toBe(true)
    expect(needsPrtgAttention({ status: 'pending', prtg })).toBe(false)
    expect(
      needsPrtgAttention({ status: 'pending', prtg: { ...prtg, state: 'unknown' } }, { enrolled: true }),
    ).toBe(false)
  })

  it.each([
    ['3.10.0-1', false, 3],
    ['1:3.11.0-1', false, 3],
    ['4.3.0', true, 4],
    [null, true, 3],
    [null, false, null],
    ['none', true, 3],
  ] as const)('reads %s (enrolled: %s) as %s', (version, enrolled, major) => {
    expect(handoffMajor(version, enrolled)).toBe(major)
  })

  it('skips a Debian epoch like the backend does', () => {
    expect(packageMajor('2:4.0.1-1')).toBe(4)
  })
})
