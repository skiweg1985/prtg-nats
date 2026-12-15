import { FIELD } from './field-query'
import { QueryClient } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import type { Mpp4Readiness } from '@/api/types'
import { AppProviders } from '@/app/providers'
import { EnrollWizard } from '@/features/probes/EnrollWizard'
import { ProbeListPage } from '@/features/probes/ProbeListPage'
import { changeLanguage } from '@/i18n'
import en from '@/i18n/locales/en.json'
import { prtgStatus } from './fixtures/prtg'

/**
 * Enrolling a new probe on 4.x, and seeing which probes still run 3.x.
 *
 * 4.x is preselected only where the platform itself reached the PRTG core's
 * probe adapter with the trust a probe gets, and the overlay carries the
 * core. Anything less leaves 3.x as the default and says why; no core at all
 * takes 4.x off the table, because the server would refuse the invitation.
 */

const generation = en.probes.enroll.generation

function readiness(overrides: Partial<Mpp4Readiness> = {}): Mpp4Readiness {
  return {
    core_address: '192.0.2.20',
    server_name: 'prtg.example.test',
    trust: 'ca_bundle',
    adapter: 'ready',
    adapter_details: null,
    overlay_routes_core: true,
    recommended_major: 4,
    checked_at: '2026-12-15T10:00:00Z',
    ...overrides,
  }
}

function probe(overrides: Record<string, unknown>) {
  return {
    id: 'P0',
    nats_username: 'mpp-probe',
    display_name: null,
    host: '192.0.2.1',
    probe_name: null,
    status: 'healthy',
    service: 'active',
    package_version: '3.10.0-1',
    ca_state: 'ok',
    nats_connection: 'connected',
    prtg: prtgStatus(),
    sensor_count: 0,
    deviation_count: 0,
    observed_at: null,
    stale: false,
    running_job_id: null,
    error_code: null,
    helper_version: 28,
    helper_outdated: false,
    ...overrides,
  }
}

let permissions = ['probe.read', 'probe.create', 'probe.update', 'job.read', 'system.read']
let answer: () => Response = () => HttpResponse.json(readiness())
let probes: unknown[] = []
let createdBodies: Record<string, unknown>[] = []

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
        roles: ['operator'],
        permissions,
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/credentials', () => HttpResponse.json([])),
  http.get('/api/v1/probes', () => HttpResponse.json(probes)),
  http.get('/api/v1/probes/enrollment/tokens', () => HttpResponse.json([])),
  http.get('/api/v1/probes/enrollment/mpp4', () => answer()),
  http.post('/api/v1/probes/enrollment/tokens', async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>
    createdBodies.push(body)
    return HttpResponse.json(
      {
        id: '01ABC',
        kind: 'probe',
        nats_username: body.nats_username,
        probe_name: body.probe_name,
        expected_host: null,
        expires_at: new Date(Date.now() + 3_600_000).toISOString(),
        created_by_name: 'admin',
        redeemed_at: null,
        revoked_at: null,
        source_ip: null,
        job_id: null,
        mpp_major: body.mpp_major,
        token: 'a-token',
        command: 'curl -fsSL https://nats.example.test/enroll | sh',
        setup_steps: [],
        ca_sha256: 'e7'.repeat(32),
        ca_fingerprint: 'ab'.repeat(32),
      },
      { status: 201 },
    )
  }),
  http.get('/api/v1/probes/enrollment/tokens/:id', () =>
    HttpResponse.json({ error: { code: 'enrollment.token_invalid' } }, { status: 404 }),
  ),
  http.get('/api/v1/overlay', () => HttpResponse.json({ enabled: false, peers: [] })),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => {
  server.resetHandlers()
  permissions = ['probe.read', 'probe.create', 'probe.update', 'job.read', 'system.read']
  answer = () => HttpResponse.json(readiness())
  probes = []
  createdBodies = []
})
afterAll(() => server.close())

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } })
}

function wrapWizard() {
  return render(
    <AppProviders client={client()}>
      <MemoryRouter>
        <EnrollWizard />
      </MemoryRouter>
    </AppProviders>,
  )
}

const radio4 = () => screen.getByRole('radio', { name: new RegExp(generation.options['4'].name) })
const radio3 = () => screen.getByRole('radio', { name: new RegExp(generation.options['3'].name) })

async function invite(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
  await user.click(screen.getByRole('button', { name: /create the command/i }))
}

describe('choosing the probe software for a new probe', () => {
  it('preselects 4.x where the core accepts it and the overlay carries it', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrapWizard()

    expect(await screen.findByText(generation.recommended)).toBeVisible()
    expect(radio4()).toBeChecked()
    expect(screen.getByText(generation.afterwards)).toBeVisible()
    expect(screen.getByText(en.probes.enroll.fields.accountHintMpp4)).toBeVisible()

    await invite(user)
    await waitFor(() => expect(createdBodies).toHaveLength(1))
    expect(createdBodies[0]).toMatchObject({ mpp_major: 4 })
    // The command step names the generation the invitation is for.
    expect(await screen.findByText(generation.options['4'].name)).toBeVisible()
  })

  it('keeps 3.x as the default without the overlay, and lets 4.x be chosen', async () => {
    await changeLanguage('en')
    answer = () =>
      HttpResponse.json(readiness({ overlay_routes_core: false, recommended_major: 3 }))
    const user = userEvent.setup()
    wrapWizard()

    expect(await screen.findByText(generation.readyWithoutOverlay)).toBeVisible()
    expect(radio3()).toBeChecked()
    expect(radio4()).toBeEnabled()
    expect(screen.queryByText(generation.afterwards)).toBeNull()

    await user.click(radio4())
    expect(screen.getByText(generation.afterwards)).toBeVisible()
    await invite(user)
    await waitFor(() => expect(createdBodies).toHaveLength(1))
    expect(createdBodies[0]).toMatchObject({ mpp_major: 4 })
  })

  it.each(['unreachable', 'untrusted', 'unconfirmed'] as const)(
    'explains a core that is %s and stays on 3.x',
    async (adapter) => {
      await changeLanguage('en')
      answer = () =>
        HttpResponse.json(
          readiness({ adapter, adapter_details: 'connection refused', recommended_major: 3 }),
        )
      const user = userEvent.setup()
      wrapWizard()

      expect(await screen.findByText(generation.adapter[adapter])).toBeVisible()
      expect(screen.getByText('connection refused')).toBeVisible()
      expect(radio3()).toBeChecked()

      await invite(user)
      await waitFor(() => expect(createdBodies).toHaveLength(1))
      expect(createdBodies[0]).toMatchObject({ mpp_major: 3 })
    },
  )

  it('explains why a core URL alone cannot serve a tunnel-only probe', async () => {
    await changeLanguage('en')
    answer = () => HttpResponse.json(readiness({
      adapter: 'tunnel_unconfigured', recommended_major: 3, overlay_routes_core: false,
    }))
    wrapWizard()
    expect(await screen.findByText(/Set PRTG_CORE_IP/)).toBeVisible()
    expect(radio4()).toBeDisabled()
    expect(radio3()).toBeChecked()
  })

  it('requires a routed core only while tunnel bootstrap overrides auto', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    server.use(http.get('/api/v1/overlay', () =>
      HttpResponse.json({ enabled: true, default_mode: 'auto', peers: [] }),
    ))
    answer = () => HttpResponse.json(readiness({
      overlay_routes_core: false, recommended_major: 3,
    }))
    wrapWizard()
    await screen.findByText(generation.readyWithoutOverlay)
    await user.click(radio4())
    const tunnel = await screen.findByLabelText(en.probes.enroll.fields.overlayBootstrap, FIELD)
    await user.click(tunnel)
    expect(radio4()).toBeDisabled()
    expect(screen.getByText(/Set PRTG_CORE_IP/)).toBeVisible()
    await user.click(tunnel)
    expect(radio4()).toBeEnabled()
    expect(radio4()).toBeChecked()
    expect(screen.queryByText(/Set PRTG_CORE_IP/)).toBeNull()
  })

  it('takes 4.x off the table without a PRTG core', async () => {
    await changeLanguage('en')
    answer = () =>
      HttpResponse.json(
        readiness({
          core_address: null,
          server_name: null,
          adapter: 'not_configured',
          recommended_major: 3,
          overlay_routes_core: false,
        }),
      )
    wrapWizard()

    expect(await screen.findByText(generation.notConfigured)).toBeVisible()
    expect(radio4()).toBeDisabled()
    expect(radio3()).toBeChecked()
    expect(screen.getByRole('link', { name: generation.toSettings })).toBeVisible()
  })

  it('offers the way to the settings only to who may open them', async () => {
    await changeLanguage('en')
    permissions = ['probe.read', 'probe.create', 'job.read']
    answer = () =>
      HttpResponse.json(readiness({ adapter: 'not_configured', recommended_major: 3 }))
    wrapWizard()

    expect(await screen.findByText(generation.notConfigured)).toBeVisible()
    expect(screen.queryByRole('link', { name: generation.toSettings })).toBeNull()
  })

  it('does not invite before the recommendation is in', async () => {
    await changeLanguage('en')
    answer = () => new Promise<Response>(() => {}) as unknown as Response
    const user = userEvent.setup()
    wrapWizard()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    expect(screen.getByRole('status')).toHaveTextContent(generation.checking)
    expect(screen.getByRole('button', { name: /create the command/i })).toBeDisabled()
    // Neither is shown as chosen while nothing has been decided.
    expect(radio3()).not.toBeChecked()
    expect(radio4()).not.toBeChecked()

    // A deliberate choice does not have to wait for it.
    await user.click(radio3())
    expect(screen.getByRole('button', { name: /create the command/i })).toBeEnabled()
  })

  it('falls back to 3.x when the check itself fails', async () => {
    await changeLanguage('en')
    answer = () =>
      HttpResponse.json({ error: { code: 'internal.error' } }, { status: 500 })
    const user = userEvent.setup()
    wrapWizard()

    await screen.findByPlaceholderText('mpp-berlin-01')
    await waitFor(() => expect(radio3()).toBeChecked())
    expect(screen.queryByText(generation.afterwards)).toBeNull()
    await invite(user)
    await waitFor(() => expect(createdBodies).toHaveLength(1))
    expect(createdBodies[0]).toMatchObject({ mpp_major: 3 })
  })

  it('still says what follows when 4.x is chosen without a check', async () => {
    await changeLanguage('en')
    answer = () =>
      HttpResponse.json({ error: { code: 'internal.error' } }, { status: 500 })
    const user = userEvent.setup()
    wrapWizard()

    await screen.findByPlaceholderText('mpp-berlin-01')
    await waitFor(() => expect(radio3()).toBeChecked())
    await user.click(radio4())
    expect(screen.getByText(generation.afterwards)).toBeVisible()
  })

  it('asks for the repository on 4.x even where the package was switched off', async () => {
    await changeLanguage('en')
    answer = () =>
      HttpResponse.json(readiness({ overlay_routes_core: false, recommended_major: 3 }))
    const user = userEvent.setup()
    wrapWizard()

    await screen.findByText(generation.readyWithoutOverlay)
    await user.click(screen.getByText(/more options/i))
    await user.click(screen.getByLabelText(en.probes.enroll.fields.installPackage, FIELD))
    await user.click(radio4())
    expect(screen.queryByLabelText(en.probes.enroll.fields.installPackage, FIELD)).toBeNull()
    await invite(user)
    await waitFor(() => expect(createdBodies).toHaveLength(1))
    expect(createdBodies[0]).toMatchObject({ mpp_major: 4, install_package: true })
  })
})

function wrapList(entry = '/probes') {
  return render(
    <AppProviders client={client()}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/probes" element={<ProbeListPage />} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
}

describe('the probes that still run 3.x', () => {
  const fleet = [
    probe({ id: 'P1', nats_username: 'mpp-berlin-01', probe_name: 'berlin-01' }),
    probe({
      id: 'P2',
      nats_username: 'mpp-hamburg-01',
      probe_name: 'hamburg-01',
      package_version: '1:3.11.0-1',
    }),
    probe({
      id: 'P3',
      nats_username: 'mpp-munich-01',
      probe_name: 'munich-01',
      package_version: '4.3.0-1',
    }),
  ]

  it('counts them and narrows the list to them', async () => {
    await changeLanguage('en')
    probes = fleet
    const user = userEvent.setup()
    wrapList()

    expect(await screen.findByText('2 probes still run probe software 3.x')).toBeVisible()
    expect(screen.getByText('munich-01')).toBeVisible()

    await user.click(screen.getByRole('button', { name: en.probes.mpp3.show }))
    expect(screen.queryByText('munich-01')).toBeNull()
    expect(screen.getByText('berlin-01')).toBeVisible()
    expect(screen.getByText('hamburg-01')).toBeVisible()

    await user.click(screen.getByRole('button', { name: en.probes.mpp3.showAll }))
    expect(await screen.findByText('munich-01')).toBeVisible()
  })

  it('says nothing once every probe runs 4.x, or reports no version yet', async () => {
    await changeLanguage('en')
    probes = [
      probe({ id: 'P3', nats_username: 'mpp-munich-01', package_version: '4.3.0-1' }),
      probe({ id: 'P4', nats_username: 'mpp-new-01', package_version: null, status: 'pending' }),
    ]
    wrapList()

    expect(await screen.findByText('mpp-munich-01')).toBeVisible()
    expect(screen.queryByText(/still runs? probe software 3.x/)).toBeNull()
    expect(screen.queryByRole('button', { name: en.probes.filters.mpp3 })).toBeNull()
  })
})
