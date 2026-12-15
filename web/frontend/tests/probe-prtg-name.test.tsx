import { FIELD } from './field-query'
import { QueryClient } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { keys } from '@/api/hooks'
import type { PrtgStatus } from '@/api/types'
import { SettingsPage } from '@/features/misc/Pages'
import { ProbeDetailPage } from '@/features/probes/ProbeDetailPage'
import { ProbeListPage } from '@/features/probes/ProbeListPage'
import { changeLanguage } from '@/i18n'

const CONNECTED: PrtgStatus = {
  source: 'api',
  state: 'connected',
  object_id: '2041',
  object_url: 'https://prtg.example.test/probe.htm?id=2041',
  checked_at: null,
  stale: false,
  last_attempt: 'ok',
  last_attempt_at: null,
  registered_at: null,
  registered_by: null,
}
let prtg = CONNECTED

const SUMMARY = {
  id: 'P1',
  nats_username: 'mpp-berlin-01',
  display_name: null,
  host: '192.0.2.10',
  probe_name: 'berlin-01',
  status: 'healthy',
  service: 'active',
  package_version: '3.10.0-1',
  ca_state: 'ok',
  nats_connection: 'connected',
  sensor_count: 0,
  deviation_count: 0,
  observed_at: null,
  stale: false,
  running_job_id: null,
  error_code: null,
  helper_version: 3,
  helper_outdated: false,
}

const DETAIL = {
  summary: SUMMARY,
  inventory: {
    ssh_host: '192.0.2.10',
    ssh_port: 22,
    probe_id: '11111111-2222-3333-4444-555555555555',
    probe_name: 'berlin-01',
    access_key_present: true,
    pending_transaction: null,
    assigned_sensors: [],
    known_iperf_endpoints: [],
    prtg_object_id: null,
  },
  observed: null,
  sensors: [],
  deviations: [],
  notes: null,
  labels: {},
}

function nameAnswer(overrides: Record<string, unknown>) {
  return {
    state: 'ok',
    object_id: '2041',
    enrollment_name: 'berlin-01',
    name_in_prtg: 'berlin-01',
    differs: false,
    ...overrides,
  }
}

let linked: unknown[] = []
let savedSettings: unknown[] = []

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
        permissions: ['probe.read', 'probe.update', 'system.read', 'system.settings'],
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/probes', () => HttpResponse.json([{ ...SUMMARY, prtg }])),
  http.get('/api/v1/probes/P1', () =>
    HttpResponse.json({ ...DETAIL, prtg, summary: { ...SUMMARY, prtg } }),
  ),
  http.get('/api/v1/probes/P1/prtg-name', () => HttpResponse.json(nameAnswer({}))),
  http.get('/api/v1/prtg/probe-names', () => HttpResponse.json({ state: 'ok', names: [] })),
  http.get('/api/v1/probes/P1/prtg-link/candidates', () =>
    HttpResponse.json({
      suggested_object_id: '2041',
      candidates: [
        { object_id: '2041', name: 'berlin-01', status: 'CONNECTED' },
        { object_id: '1', name: 'Local Probe', status: 'CONNECTED' },
      ],
    }),
  ),
  http.put('/api/v1/probes/P1/prtg-link', async ({ request }) => {
    linked.push(await request.json())
    prtg = CONNECTED
    return HttpResponse.json(nameAnswer({}))
  }),
  http.get('/api/v1/prtg/settings', () =>
    HttpResponse.json({
      core_url: 'https://prtg.example.test:1616',
      web_url: 'https://prtg.example.test',
      token_configured: true,
      ca_bundle_configured: false,
    }),
  ),
  http.put('/api/v1/prtg/settings', async ({ request }) => {
    savedSettings.push(await request.json())
    return HttpResponse.json({
      core_url: 'https://prtg.example.test:1616',
      token_configured: true,
      ca_bundle_configured: false,
    })
  }),
  http.get('/api/v1/system/capabilities', () =>
    HttpResponse.json({ docker: false, runtime_state: 'complete' }),
  ),
  http.get('/api/v1/users', () => HttpResponse.json([])),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
beforeEach(async () => {
  prtg = CONNECTED
  linked = []
  savedSettings = []
  await changeLanguage('en')
})
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function wrap(path: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/probes" element={<ProbeListPage />} />
          <Route path="/probes/:probeId" element={<ProbeDetailPage />} />
          <Route path="/settings" element={<SettingsPage />} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
  return client
}

async function prtgRow() {
  const label = await screen.findByText('PRTG status', { selector: 'dt' })
  return label.closest('div') as HTMLElement
}

describe('the name in PRTG on the probe page', () => {
  it('updates the title when a detail poll discovers an automatic link', async () => {
    prtg = { ...CONNECTED, state: 'unknown', object_id: null, object_url: null }
    server.use(
      http.get('/api/v1/probes/P1/prtg-name', () => {
        const answer = prtg.object_id
          ? { name_in_prtg: 'Berlin Office', differs: true }
          : { state: 'not_linked', object_id: null, name_in_prtg: null }
        return HttpResponse.json(nameAnswer(answer))
      }),
    )
    const client = wrap('/probes/P1')
    await screen.findByRole('heading', { name: 'berlin-01' })
    await waitFor(() => {
      expect(client.getQueryData(keys.probePrtgName('P1'))).toMatchObject({ state: 'not_linked' })
    })

    prtg = CONNECTED
    await act(() => client.refetchQueries({ queryKey: keys.probe('P1'), exact: true }))
    expect(await screen.findByRole('heading', { name: 'Berlin Office' })).toBeInTheDocument()
  })

  it('is the one name the page shows once the probe is linked', async () => {
    server.use(
      http.get('/api/v1/probes/P1/prtg-name', () =>
        HttpResponse.json(nameAnswer({ name_in_prtg: 'Berlin Office', differs: true })),
      ),
    )
    wrap('/probes/P1')

    // PRTG is where probes are named, so its name heads the page - and it
    // appears there only, not again as a row, a badge or the enrollment name.
    expect(await screen.findByRole('heading', { name: 'Berlin Office' })).toBeInTheDocument()
    expect(screen.getAllByText('Berlin Office')).toHaveLength(1)
    expect(screen.queryByText('berlin-01')).not.toBeInTheDocument()
    expect(screen.queryByText(/Differs/)).not.toBeInTheDocument()
    expect(screen.queryByText('Enrollment name')).not.toBeInTheDocument()
  })

  it('shows the connection with a direct link to the object', async () => {
    wrap('/probes/P1')

    const row = await prtgRow()
    expect(await within(row).findByText('Object id 2041')).toBeInTheDocument()
    expect(within(row).getByText('Connected')).toBeInTheDocument()
    const open = within(row).getByRole('link', { name: 'Open' })
    expect(open).toHaveAttribute('href', CONNECTED.object_url)
    expect(open).toHaveAttribute('target', '_blank')
    expect(open).toHaveAttribute('rel', 'noopener')
    expect(screen.queryByRole('button', { name: 'Mark as registered' })).toBeNull()
  })

  it('points to approval in PRTG while the request is pending', async () => {
    prtg = { ...CONNECTED, state: 'pending_approval' }
    wrap('/probes/P1')
    const row = await prtgRow()
    expect(row).toHaveTextContent('Pending approval')
    expect(row).toHaveTextContent('Approve the probe in PRTG with “Approve”')
  })

  it.each([
    ['unreachable', 'PRTG cannot be reached'],
    ['rejected', 'PRTG refused the API token'],
    ['ok', 'Last checked'],
  ] as const)('keeps the previous reading and its age when the last attempt was %s', async (attempt, reason) => {
    prtg = {
      ...CONNECTED,
      stale: attempt === 'ok',
      checked_at: new Date(Date.now() - 12 * 60_000).toISOString(),
      last_attempt: attempt,
    }
    wrap('/probes/P1')

    const row = await prtgRow()
    expect(row).toHaveTextContent('Connected')
    expect(row).toHaveTextContent('Last checked: 12 minutes ago')
    expect(row).toHaveTextContent(reason)
  })

  it('says it in German as well', async () => {
    await changeLanguage('de')
    server.use(
      http.get('/api/v1/probes/P1/prtg-name', () =>
        HttpResponse.json(nameAnswer({ name_in_prtg: 'Berlin Office', differs: true })),
      ),
    )
    wrap('/probes/P1')

    expect(await screen.findByRole('heading', { name: 'Berlin Office' })).toBeInTheDocument()
    const label = await screen.findByText('PRTG-Status', { selector: 'dt' })
    const row = label.closest('div') as HTMLElement
    expect(await within(row).findByText('Objekt-Id 2041')).toBeInTheDocument()
  })
})

describe('linking a probe to its object in PRTG', () => {
  beforeEach(() => {
    prtg = { ...CONNECTED, state: 'not_found', object_id: null, object_url: null }
    server.use(
      http.get('/api/v1/probes/P1/prtg-name', () =>
        HttpResponse.json(
          nameAnswer({
            state: 'not_linked',
            object_id: null,
            name_in_prtg: null,
          }),
        ),
      ),
    )
  })

  it('lets the operator choose between several matches and refreshes the status', async () => {
    prtg = { ...prtg, state: 'ambiguous' }
    server.use(http.get('/api/v1/probes/P1/prtg-link/candidates', () => HttpResponse.json({
      suggested_object_id: null,
      candidates: ['2041', '2042'].map((object_id) => ({ object_id, name: 'berlin-01' })),
    })))
    const user = userEvent.setup()
    wrap('/probes/P1')
    const row = await prtgRow()
    expect(row).toHaveTextContent('Multiple matches')
    await user.click(within(row).getByRole('button', { name: 'Link' }))
    const dialog = await screen.findByRole('dialog')
    const choice = await within(dialog).findByRole('radio', { name: /2041/ })
    expect(choice).not.toBeChecked()
    await user.click(choice)
    await user.click(within(dialog).getByRole('button', { name: 'Link' }))
    expect(await within(row).findByText('Connected')).toBeInTheDocument()
    expect(linked).toEqual([{ object_id: '2041' }])
  })

  it('preselects the matching name and links only on confirmation', async () => {
    const user = userEvent.setup()
    wrap('/probes/P1')

    const row = await prtgRow()
    await user.click(await within(row).findByRole('button', { name: 'Link' }))
    const dialog = await screen.findByRole('dialog', {
      name: 'Link to the probe in PRTG',
    })

    const suggested = await within(dialog).findByRole('radio', {
      name: /berlin-01/,
    })
    expect(suggested).toBeChecked()
    expect(within(dialog).getByText('Same name as at enrollment')).toBeInTheDocument()
    expect(within(dialog).getByRole('radio', { name: /Local Probe/ })).toHaveAccessibleName(
      /1.*Connected/,
    )
    expect(linked).toEqual([])

    await user.click(within(dialog).getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(linked).toEqual([{ object_id: '2041' }]))
  })

  it('takes an id entered by hand and says where to find it', async () => {
    const user = userEvent.setup()
    wrap('/probes/P1')

    const row = await prtgRow()
    expect(row).toHaveTextContent('Not found')
    await user.click(await within(row).findByRole('button', { name: 'Link' }))
    const dialog = await screen.findByRole('dialog')

    const field = within(dialog).getByLabelText(/^Object id/, FIELD)
    expect(within(dialog).getByText(/id=/)).toBeInTheDocument()
    await user.type(field, '2077')
    await user.click(within(dialog).getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(linked).toEqual([{ object_id: '2077' }]))
  })
})

describe('unlinking a probe from PRTG', () => {
  it('asks before it drops the link', async () => {
    await changeLanguage('en')
    let unlinked = 0
    server.use(
      http.delete('/api/v1/probes/P1/prtg-link', () => {
        unlinked += 1
        prtg = { ...CONNECTED, state: 'unknown', object_id: null, object_url: null }
        return HttpResponse.json(nameAnswer({ state: 'not_linked', object_id: null }))
      }),
    )
    const user = userEvent.setup()
    wrap('/probes/P1')

    const row = await prtgRow()
    await user.click(await within(row).findByRole('button', { name: 'More actions' }))
    await user.click(screen.getByRole('menuitem', { name: 'Remove link' }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/object 2041/)).toBeInTheDocument()
    expect(unlinked).toBe(0)
    await user.click(within(dialog).getByRole('button', { name: 'Remove link' }))
    await waitFor(() => expect(unlinked).toBe(1))
    expect(await within(row).findByText('Unknown')).toBeInTheDocument()
    expect(within(row).queryByRole('link', { name: 'Open' })).toBeNull()
  })
})

describe('the name in PRTG in the probe list', () => {
  it('is the name the list shows, with nothing beside it', async () => {
    server.use(
      http.get('/api/v1/prtg/probe-names', () =>
        HttpResponse.json({
          state: 'ok',
          names: [
            {
              nats_username: 'mpp-berlin-01',
              object_id: '2041',
              name_in_prtg: 'Berlin Office',
              differs: true,
            },
          ],
        }),
      ),
    )
    wrap('/probes')

    expect(await screen.findByText('Berlin Office')).toBeInTheDocument()
    expect(screen.queryByText(/In PRTG:/)).not.toBeInTheDocument()
    expect(screen.queryByText('berlin-01')).not.toBeInTheDocument()
  })

  it('says why the names are missing when PRTG cannot be reached', async () => {
    server.use(
      http.get('/api/v1/prtg/probe-names', () =>
        HttpResponse.json({ state: 'unreachable', names: [] }),
      ),
    )
    wrap('/probes')

    expect(await screen.findByText(/PRTG cannot be reached/)).toBeInTheDocument()
  })

  it('stays quiet without a token', async () => {
    server.use(
      http.get('/api/v1/prtg/probe-names', () =>
        HttpResponse.json({ state: 'not_configured', names: [] }),
      ),
    )
    wrap('/probes')

    await screen.findByText('berlin-01')
    expect(screen.queryByText(/API token/)).not.toBeInTheDocument()
  })
})

describe('the PRTG settings', () => {
  it('never shows the stored token and keeps it when the field stays empty', async () => {
    const user = userEvent.setup()
    wrap('/settings')

    const field = await screen.findByLabelText(/^API token/, FIELD)
    expect(field).toHaveValue('')
    expect(field).toHaveAttribute('type', 'password')

    const card = field.closest('section') as HTMLElement
    await user.click(within(card).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(savedSettings).toHaveLength(1))
    expect(savedSettings[0]).not.toHaveProperty('token')
    expect(savedSettings[0]).not.toHaveProperty('web_url')
  })

  it.each(['https://ui.example.test:8443', ''])('saves the web address %s or resets it', async (url) => {
    const user = userEvent.setup()
    wrap('/settings')
    const field = await screen.findByDisplayValue('https://prtg.example.test')
    await user.clear(field)
    if (url) await user.type(field, url)
    await user.click(within(field.closest('section')!).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(savedSettings[0]).toHaveProperty('web_url', url || null))
  })
})
