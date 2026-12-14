import { FIELD } from './field-query'
import { QueryClient } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { OverlayPage } from '@/features/infrastructure/OverlayPage'
import { changeLanguage } from '@/i18n'

/**
 * What this page has to get right is not the list of peers - it is the
 * difference between a mode and what a probe is doing with it. A probe set to
 * "auto" that is on the tunnel is working, and it also means somebody's
 * ordinary route is down; a row that reads the same as a healthy one would
 * hide exactly the thing the overlay was built to surface.
 */

let enabled = true
let interfaceUp: boolean | null = true
let defaultMode = 'auto'
let modeRequests: unknown[] = []
let attachRequests: unknown[] = []
let enableRequests: unknown[] = []
let permissions = ['overlay.read', 'overlay.manage', 'overlay.enable', 'probe.read']

const minutesAgo = (minutes: number) =>
  new Date(Date.now() - minutes * 60_000).toISOString()

function freshPeers() {
  return [
    {
      nats_username: 'mpp-berlin',
      address: '10.83.1.0',
      public_key: 'A'.repeat(43) + '=',
      mode: 'auto',
      last_state: 'direct',
      last_state_at: minutesAgo(2) as string | null,
    },
    {
      nats_username: 'mpp-hamburg',
      address: '10.83.1.1',
      public_key: 'B'.repeat(43) + '=',
      mode: 'auto',
      last_state: 'tunnel',
      last_state_at: minutesAgo(2) as string | null,
    },
    {
      nats_username: 'mpp-koeln',
      address: '10.83.1.2',
      public_key: 'C'.repeat(43) + '=',
      mode: 'on',
      last_state: 'no_handshake',
      last_state_at: minutesAgo(2) as string | null,
    },
  ]
}

let PEERS = freshPeers()

// Enrolled, but not on the overlay - what the add dialog offers.
const PROBES = [...PEERS.map((peer) => peer.nats_username), 'mpp-muenchen']

let jobStatus = 'successful'
// What the job changes, applied only once it has run - the 202 comes first.
let onJobDone: () => void = () => {}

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
        permissions,
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/overlay', () => {
    return HttpResponse.json({
      enabled,
      endpoint: 'nats.example.test:51820',
      endpoint_host: 'nats.example.test',
      port: 51820,
      subnet: '10.83.0.0/16',
      hub_address: '10.83.0.1',
      hub_public_key: 'D'.repeat(43) + '=',
      default_mode: defaultMode,
      interface_up: interfaceUp,
      peers: PEERS,
    })
  }),
  http.get('/api/v1/probes', () =>
    HttpResponse.json(
      PROBES.map((username, index) => ({
        id: `P${index}`,
        nats_username: username,
        display_name: null,
        host: 'probe.example.test',
        probe_name: null,
        status: 'ok',
        service: 'active',
        package_version: '2.1.0',
        ca_state: 'current',
        nats_connection: 'connected',
        sensor_count: 0,
        deviation_count: 0,
        observed_at: '2026-08-31T10:00:00Z',
        stale: false,
        running_job_id: null,
        error_code: null,
        helper_version: 9,
        helper_outdated: false,
        prtg_registered: true,
      })),
    ),
  ),
  http.post('/api/v1/overlay/enable', async ({ request }) => {
    enableRequests.push(await request.json())
    return HttpResponse.json({ enabled: true })
  }),
  http.post('/api/v1/overlay/peers/mode', async ({ request }) => {
    modeRequests.push(await request.json())
    return HttpResponse.json(
      { job_id: 'J1', status: 'queued', events_url: '/api/v1/jobs/J1/events' },
      { status: 202 },
    )
  }),
  http.post('/api/v1/overlay/peers/refresh', () =>
    HttpResponse.json(
      { job_id: 'J1', status: 'queued', events_url: '/api/v1/jobs/J1/events' },
      { status: 202 },
    ),
  ),
  http.post('/api/v1/overlay/peers', async ({ request }) => {
    attachRequests.push(await request.json())
    return HttpResponse.json(
      { job_id: 'J2', status: 'queued', events_url: '/api/v1/jobs/J2/events' },
      { status: 202 },
    )
  }),
  http.get('/api/v1/jobs/:id', ({ params }) => {
    onJobDone()
    onJobDone = () => {}
    return HttpResponse.json({
      id: params.id,
      type: 'overlay.mode',
      status: jobStatus,
      target_type: null,
      target_id: null,
      target_label: null,
      progress: 100,
      current_step: null,
      requested_by_name: 'admin',
      trigger: 'manual',
      created_at: '2026-12-14T10:00:00Z',
      started_at: '2026-12-14T10:00:00Z',
      finished_at: '2026-12-14T10:00:05Z',
      duration_seconds: 5,
      blocked_reason_key: null,
      blocked_by_job_id: null,
      error_code: null,
      steps: [],
      payload: {},
      result: null,
      error_params: null,
      error_details: null,
    })
  }),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => {
  server.resetHandlers()
  enabled = true
  interfaceUp = true
  defaultMode = 'auto'
  modeRequests = []
  attachRequests = []
  enableRequests = []
  PEERS = freshPeers()
  jobStatus = 'successful'
  onJobDone = () => {}
  permissions = ['overlay.read', 'overlay.manage', 'overlay.enable', 'probe.read']
})
afterAll(() => server.close())

function wrap() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter>
        <OverlayPage />
      </MemoryRouter>
    </AppProviders>,
  )
}

describe('the overlay page', () => {
  it('separates the mode from the path the probe is actually on', async () => {
    await changeLanguage('en')
    wrap()

    // Berlin and Hamburg are both in auto. Only one of them is on the tunnel,
    // and that is the row worth noticing.
    expect(await screen.findByText('mpp-berlin')).toBeInTheDocument()
    const table = within(screen.getByRole('table'))
    expect(table.getAllByText('Auto')).toHaveLength(2)
    expect(table.getByText('Direct')).toBeInTheDocument()
    // Auto on the tunnel says why it is worth a look; the mode itself is
    // configuration and reads as plain text, not as a badge.
    expect(table.getByText('Tunnel - direct path disrupted')).toBeInTheDocument()
    expect(table.getByText('No handshake')).toBeInTheDocument()
  })

  it('keeps colour for the rows that are a fault', async () => {
    await changeLanguage('en')
    wrap()

    expect(await screen.findByText('mpp-berlin')).toBeInTheDocument()
    const table = within(screen.getByRole('table'))
    const cell = (text: string) => table.getByText(text).closest('span')!
    expect(cell('Direct').querySelector('.bg-ok, .bg-warn, .bg-danger')).toBeNull()
    expect(cell('Tunnel - direct path disrupted').querySelector('.bg-warn')).not.toBeNull()
    expect(cell('No handshake').querySelector('.bg-danger')).not.toBeNull()
  })

  it('offers to turn the overlay on rather than naming a shell command', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    enabled = false
    wrap()

    expect(
      await screen.findByText(/overlay is off for this installation/i),
    ).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Turn the overlay on' }))
    await user.type(screen.getByPlaceholderText('nats.example.com'), 'vpn.example.com')
    await user.click(screen.getByRole('button', { name: 'Turn on' }))

    expect(enableRequests).toEqual([{ endpoint_host: 'vpn.example.com' }])
  })

  it('names the probes that turning the overlay off would cut off', async () => {
    // A general sentence about tunnels is not enough to decide on. Hamburg
    // reaches this host only through the tunnel right now, Köln is pinned to
    // it; Berlin is on its ordinary route and loses nothing.
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    expect(await screen.findByText('mpp-berlin')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Turn off' }))
    const dialog = within(await screen.findByRole('dialog'))

    const tunnel = dialog.getByText(/on the tunnel right now/).parentElement as HTMLElement
    expect(within(tunnel).getByText('mpp-hamburg')).toBeInTheDocument()
    const pinned = dialog.getByText(/set to "On"/).parentElement as HTMLElement
    expect(within(pinned).getByText('mpp-koeln')).toBeInTheDocument()
    expect(dialog.queryByText('mpp-berlin')).not.toBeInTheDocument()
  })

  it('does not call the hub down when it simply cannot read it', async () => {
    // The API container answers null when it has no way to look. Painting a
    // red banner from that reported a healthy hub as broken for everyone who
    // enabled the overlay.
    await changeLanguage('en')
    interfaceUp = null
    wrap()

    expect(await screen.findByText('mpp-berlin')).toBeInTheDocument()
    expect(screen.queryByText(/hub interface is not up/i)).not.toBeInTheDocument()
  })

  it('does call it down when it is', async () => {
    await changeLanguage('en')
    interfaceUp = false
    wrap()

    expect(await screen.findByText(/hub interface is not up/i)).toBeInTheDocument()
  })

  it('hides the switch from anyone who may not press it', async () => {
    await changeLanguage('en')
    enabled = false
    permissions = ['overlay.read', 'overlay.manage', 'probe.read']
    wrap()

    expect(
      await screen.findByText(/overlay is off for this installation/i),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Turn the overlay on' }),
    ).not.toBeInTheDocument()
  })

  it('warns before switching a probe off, because that is the way back out', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.click(await screen.findByLabelText('mpp-berlin', FIELD))
    await user.click(screen.getByRole('button', { name: 'Change mode' }))
    await user.click(screen.getByRole('radio', { name: /Off/ }))

    expect(screen.getByText(/does not answer there is refused/)).toBeInTheDocument()
    expect(modeRequests).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: 'Apply' }))
    // No force flag: the interface never asks the backend to skip the check
    // that keeps a probe from being switched off through the tunnel that the
    // switch takes down. That override is a command-line decision.
    expect(modeRequests).toEqual([{ probe_ids: ['P0'], mode: 'off' }])
  })
})

describe('the overlay page after an action', () => {
  it('adds only the probes ticked in the dialog, not those selected in the table', async () => {
    // The table and the dialog shared one selection. Berlin, picked in the
    // table, rode along into "add" and had its mode quietly reset.
    await changeLanguage('en')
    const user = userEvent.setup()
    defaultMode = 'on'
    wrap()

    await user.click(await screen.findByLabelText('mpp-berlin', FIELD))
    await user.click(await screen.findByRole('button', { name: 'Add to the overlay' }))
    const dialog = within(await screen.findByRole('dialog'))

    // Nothing ticked here yet, whatever the table holds.
    const confirm = dialog.getByRole('button', { name: 'Add to the overlay' })
    expect(confirm).toBeDisabled()
    expect(dialog.queryByText('mpp-berlin')).not.toBeInTheDocument()
    // It starts on the installation's default, not on a fixed "auto".
    expect(dialog.getByRole('radio', { name: /On/ })).toBeChecked()

    await user.click(dialog.getByLabelText('mpp-muenchen'))
    await user.click(confirm)

    await waitFor(() => expect(attachRequests).toEqual([{ probe_ids: ['P3'], mode: 'on' }]))
    // The table selection is the table's.
    expect(screen.getByLabelText('mpp-berlin', FIELD)).toBeChecked()
  })

  it('starts the mode dialog on the mode the selected probes share', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.click(await screen.findByLabelText('mpp-koeln', FIELD))
    await user.click(screen.getByRole('button', { name: 'Change mode' }))
    expect(screen.getByRole('radio', { name: /On/ })).toBeChecked()
  })

  it('does not offer a mode change while the overlay is off', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    enabled = false
    wrap()

    await user.click(await screen.findByLabelText('mpp-berlin', FIELD))
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Change mode' })).not.toBeInTheDocument()
  })

  it('shows the new state once the job is over, not the one from before it', async () => {
    // The list was refreshed on the 202, before the job had touched a probe,
    // and then not again until somebody reloaded the page.
    await changeLanguage('en')
    const user = userEvent.setup()
    onJobDone = () => {
      PEERS[0] = { ...PEERS[0], mode: 'on' }
    }
    wrap()

    await user.click(await screen.findByLabelText('mpp-berlin', FIELD))
    await user.click(screen.getByRole('button', { name: 'Change mode' }))
    await user.click(screen.getByRole('radio', { name: /On/ }))
    await user.click(screen.getByRole('button', { name: 'Apply' }))

    const row = () => within(screen.getByText('mpp-berlin').closest('tr') as HTMLElement)
    await waitFor(() => expect(row().getByText('On')).toBeInTheDocument())
    // Worked: nothing to say beyond the list itself.
    expect(screen.queryByText(/The job/)).not.toBeInTheDocument()
  })

  it('says so when the job failed for some probes, and leads to it', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    jobStatus = 'partially_successful'
    wrap()

    await user.click(await screen.findByLabelText('mpp-berlin', FIELD))
    await user.click(screen.getByRole('button', { name: 'Refresh' }))

    expect(await screen.findByText('The job failed for some probes.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open the job' })).toHaveAttribute(
      'href',
      '/jobs/J1',
    )
  })

  it('shows why a request was refused instead of closing silently', async () => {
    await changeLanguage('en')
    server.use(
      http.post('/api/v1/overlay/peers/mode', () =>
        HttpResponse.json(
          {
            error: {
              code: 'common.conflict',
              message_key: 'errors.common.conflict',
              params: {},
              fields: [],
              details: 'another job holds this probe',
              correlation_id: 'C1',
              retryable: false,
            },
          },
          { status: 409 },
        ),
      ),
    )
    const user = userEvent.setup()
    wrap()

    await user.click(await screen.findByLabelText('mpp-berlin', FIELD))
    await user.click(screen.getByRole('button', { name: 'Change mode' }))
    await user.click(screen.getByRole('button', { name: 'Apply' }))

    expect(await screen.findByText('What failed')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('dates a path nobody has confirmed for a while', async () => {
    await changeLanguage('en')
    PEERS[1] = { ...PEERS[1], last_state_at: minutesAgo(120) }
    PEERS[2] = { ...PEERS[2], last_state_at: null }
    wrap()

    expect(await screen.findByText('mpp-berlin')).toBeInTheDocument()
    const table = within(screen.getByRole('table'))
    expect(table.getByText('As of 2 hours ago')).toBeInTheDocument()
    expect(table.getByText('As of unknown')).toBeInTheDocument()
    // Berlin was confirmed two minutes ago and carries no date.
    const berlin = within(table.getByText('mpp-berlin').closest('tr') as HTMLElement)
    expect(berlin.queryByText(/^As of/)).not.toBeInTheDocument()
  })
})
