import { describe, expect, it } from 'vitest'

import { pathTone, stateIsStale } from '@/features/infrastructure/overlayMode'

describe('pathTone', () => {
  // A tunnel whose last handshake is hours old was listed as a plain "Tunnel"
  // while the probe behind it was offline. It is a fault like a missing one.
  it('treats a stale handshake like a missing one', () => {
    expect(pathTone('on', 'stale')).toBe('danger')
    expect(pathTone('auto', 'stale')).toBe('warn')
    expect(pathTone('on', 'no_handshake')).toBe('danger')
  })

  it('leaves the path a probe is meant to take uncoloured', () => {
    expect(pathTone('on', 'tunnel')).toBe('neutral')
    expect(pathTone('auto', 'direct')).toBe('neutral')
    expect(pathTone('off', 'stale')).toBe('neutral')
  })
})

describe('stateIsStale', () => {
  const now = Date.parse('2026-12-14T12:00:00Z')

  it('trusts a path confirmed within three observation rounds', () => {
    expect(
      stateIsStale({ last_state: 'tunnel', last_state_at: '2026-12-14T11:50:00Z' }, now),
    ).toBe(false)
  })

  it('calls a path older than that stale', () => {
    expect(
      stateIsStale({ last_state: 'tunnel', last_state_at: '2026-12-14T11:40:00Z' }, now),
    ).toBe(true)
  })

  // A state that carries no time cannot be told apart from one that has not
  // been confirmed for days.
  it('calls a path without a time stale, and no path not stale', () => {
    expect(stateIsStale({ last_state: 'direct', last_state_at: null }, now)).toBe(true)
    expect(stateIsStale({ last_state: null, last_state_at: null }, now)).toBe(false)
  })
})
