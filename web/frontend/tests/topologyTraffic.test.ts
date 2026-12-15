import { describe, expect, it } from 'vitest'
import { messageRates } from '@/features/probes/topology/traffic'

describe('broker activity', () => {
  const row = { account: 'probe-a', session: '1/start', to_hub: 10, from_hub: 4 }
  const first = { at: 100, rows: [row] }
  it('distinguishes ingress from egress and known idle from missing data', () => {
    expect(messageRates(first, { at: 3100, rows: [{ ...row, to_hub: 22 }] }).get(row.account)).toEqual({ tx: 4, rx: 0 })
    expect(messageRates(first, { at: 3100, rows: [row] }).get(row.account)).toEqual({ tx: 0, rx: 0 })
    expect(messageRates(first, { at: 3100, rows: [] }).size).toBe(0)
  })
  it('establishes a new baseline after a restart, counter reset or sampling gap', () => {
    expect(messageRates(undefined, first).size).toBe(0)
    expect(messageRates(first, { at: 3100, rows: [{ ...row, session: '1/restart' }] }).size).toBe(0)
    expect(messageRates(first, { at: 3100, rows: [{ ...row, from_hub: 3 }] }).size).toBe(0)
    expect(messageRates(first, { at: 60100, rows: [row] }).size).toBe(0)
  })
})
