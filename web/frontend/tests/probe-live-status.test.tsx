import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import type { LiveStatus } from '@/api/types'
import { AppProviders } from '@/app/providers'
import { LiveStatusCards } from '@/features/probes/LiveStatus'
import { changeLanguage } from '@/i18n'

/**
 * The live view on the probe page.
 *
 * It exists to answer one question at a glance: which way does this probe
 * measure right now, and does that work. A 4.x probe whose direct path to
 * the core is blocked, carried by the tunnel, is the case it was built for.
 */

const STATUS: LiveStatus = {
  measured_at: new Date().toISOString(),
  path: {
    kind: 'core',
    host: '192.0.2.20',
    port: 23563,
    protocol: 'quic',
    reachable: true,
    rtt_ms: 31,
    overlay_mode: 'auto',
    overlay_address: '198.51.100.14',
    overlay_endpoint: 'hub.example.test:51820',
    overlay_interface_up: true,
    handshake_age: 38,
    via_hub: true,
    direct_ok: false,
    direct_checked_at: new Date().toISOString(),
  },
  system: {
    hostname: 'mpp-berlin-01',
    addresses: ['192.0.2.41'],
    os: 'Debian GNU/Linux 12 (bookworm)',
    kernel: '6.6.51',
    arch: 'aarch64',
    cpus: 4,
    uptime_seconds: 1_051_200,
    load: [0.21, 0.18, 0.15],
    memory_total_kb: 1_953_000,
    memory_available_kb: 1_531_000,
    disk_total_kb: 30_198_988,
    disk_used_kb: 6_501_220,
    temperature_celsius: 48.3,
    time_synced: true,
  },
  service: {
    package_version: '4.3.0',
    state: 'active',
    substate: 'running',
    active_seconds: 259_200,
    restarts: 0,
    memory_bytes: 90_177_536,
    journal: [
      {
        at: '2026-12-14T13:01:52Z',
        priority: 4,
        message: 'connection to core lost, reconnecting',
      },
      { at: '2026-12-14T13:02:31Z', priority: 6, message: 'connected to core (quic)' },
    ],
    core_session: 'up',
    core_session_at: '2026-12-14T13:02:31Z',
  },
}

const server = setupServer(
  http.get('/api/v1/auth/state', () =>
    HttpResponse.json({
      authenticated: true,
      setup_required: false,
      dev_auth: false,
      principal: {
        user_id: 'U1',
        username: 'admin',
        display_name: 'admin',
        roles: ['administrator'],
        permissions: ['probe.read'],
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/probes/P1/status', () => HttpResponse.json(STATUS)),
  http.get('/api/v1/probes/P1/prtg-name', () =>
    HttpResponse.json({
      state: 'ok',
      object_id: '30899',
      enrollment_name: 'berlin-01',
      name_in_prtg: 'Berlin',
      status_in_prtg: 'CONNECTED',
      differs: true,
    }),
  ),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function wrap() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <div>
        <LiveStatusCards probeId="P1" />
      </div>
    </AppProviders>,
  )
}

describe('the live status of a probe', () => {
  it('draws the path the probe takes and says why', async () => {
    await changeLanguage('en')
    wrap()

    const path = await screen.findByLabelText('Path from the probe to its target')
    expect(within(path).getByText('Hub')).toBeInTheDocument()
    expect(within(path).getByText('PRTG core')).toBeInTheDocument()
    expect(within(path).getByText('192.0.2.20:23563')).toBeInTheDocument()
    expect(within(path).getByText('31 ms')).toBeInTheDocument()

    // The reason the hub is in the path: the direct way does not answer.
    expect(screen.getByText('Via the tunnel')).toBeInTheDocument()
    expect(screen.getByText('Signed in')).toBeInTheDocument()
    expect(screen.getByText('Unreachable')).toBeInTheDocument()
    // PRTG's own word, beside the tunnel's: both say connected here.
    const inPrtg = (await screen.findByText('Status in PRTG')).parentElement
    expect(within(inPrtg as HTMLElement).getByText('Connected')).toBeInTheDocument()
  })

  it('leaves the hub out when the probe goes direct', async () => {
    await changeLanguage('en')
    server.use(
      http.get('/api/v1/probes/P1/status', () =>
        HttpResponse.json({
          ...STATUS,
          path: { ...STATUS.path, via_hub: false, overlay_mode: 'off' },
        }),
      ),
    )
    wrap()

    const path = await screen.findByLabelText('Path from the probe to its target')
    expect(within(path).queryByText('Hub')).not.toBeInTheDocument()
    expect(screen.getByText('Direct', { selector: 'span' })).toBeInTheDocument()
    // Without the overlay there is no tunnel and no second path to report.
    expect(screen.queryByText('Tunnel')).not.toBeInTheDocument()
  })

  it('shows the last warning and opens the journal', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    expect(await screen.findByText('connection to core lost, reconnecting')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Journal' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('connected to core (quic)')).toBeInTheDocument()
  })

  it('says whether PRTG let a 4.x probe in, and why not', async () => {
    await changeLanguage('en')
    server.use(
      http.get('/api/v1/probes/P1/status', () =>
        HttpResponse.json({
          ...STATUS,
          service: { ...STATUS.service, core_session: 'refused' },
        }),
      ),
    )
    wrap()

    expect(await screen.findByText('Turned away')).toBeInTheDocument()
    expect(screen.getByText(/Access token missing in PRTG/)).toBeInTheDocument()
  })

  it('has no PRTG sign-in row for a 3.x probe', async () => {
    await changeLanguage('en')
    server.use(
      http.get('/api/v1/probes/P1/status', () =>
        HttpResponse.json({
          ...STATUS,
          service: { ...STATUS.service, core_session: null, core_session_at: null },
        }),
      ),
    )
    wrap()

    expect(await screen.findByText('Restarts')).toBeInTheDocument()
    expect(screen.queryByText('PRTG sign-in')).not.toBeInTheDocument()
  })

  it('reports a helper too old for the request in one row', async () => {
    await changeLanguage('en')
    server.use(
      http.get('/api/v1/probes/P1/status', () =>
        HttpResponse.json(
          {
            error: {
              code: 'probe.helper_outdated',
              message_key: 'errors.probe.helper_outdated',
              params: { probe: 'mpp-berlin-01', command: 'probe-status' },
              fields: [],
              details: 'Unsupported management request',
              correlation_id: 'C1',
              retryable: false,
            },
          },
          { status: 409 },
        ),
      ),
    )
    wrap()

    expect(await screen.findByText('Measurement')).toBeInTheDocument()
    expect(screen.queryByText('What failed')).not.toBeInTheDocument()
  })
})
