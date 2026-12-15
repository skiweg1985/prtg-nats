import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SetupChecklist, SetupStep } from '@/api/types'
import { AppProviders } from '@/app/providers'
import { DashboardPage } from '@/features/dashboard/DashboardPage'
import { checklistVisible, resetChecklistMemory } from '@/features/dashboard/SetupChecklist'
import { changeLanguage } from '@/i18n'

/**
 * The first-setup checklist: there from the first sign-in, gone once the
 * backend has seen the first probe PRTG really has, and back only when the
 * guide asks for it.
 */

function step(key: SetupStep['key'], state: SetupStep['state'], extra: Partial<SetupStep> = {}) {
  return {
    key,
    state,
    optional: key === 'first_sensor',
    detail: null,
    probe_id: null,
    object_url: null,
    ...extra,
  } satisfies SetupStep
}

const FRESH: SetupChecklist = {
  completed_at: null,
  steps: [
    step('sign_in', 'done'),
    step('stack', 'done'),
    step('prtg_core', 'done', { detail: 'manual' }),
    step('probe_enrolled', 'open'),
    step('probe_connected', 'open'),
    step('first_sensor', 'open'),
  ],
}

const DASHBOARD = {
  system: {
    site: { nats_endpoint: 'nats://nats.example.test:4222', prtg_core_ip: null, is_configured: true },
    nats: {
      available: true,
      healthy: true,
      connections: 0,
      server_name: 'nats',
      version: '2.10.0',
      uptime: '1d',
      jetstream: null,
    },
    capabilities: { docker: true, runtime_state: 'complete' },
    containers: [],
  },
  probe_total: 0,
  probe_healthy: 0,
  probe_degraded: 0,
  probe_unreachable: 0,
  probe_pending: 0,
  probe_prtg_missing: 0,
  probes_with_deviations: 0,
  failed_jobs_24h: 0,
  running_jobs: 0,
  expiring_certificates: [],
  alerts: [],
  recent_jobs: [],
  recent_audit: [],
}

const VIEWER = ['system.read', 'probe.read', 'sensor.read']
const OPERATOR = [...VIEWER, 'probe.update', 'deployment.create']
const ADMIN = [...OPERATOR, 'system.settings', 'system.restart', 'probe.create']

let permissions = ADMIN
let setup: SetupChecklist | undefined = FRESH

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
        roles: [],
        permissions,
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/dashboard', () => HttpResponse.json({ ...DASHBOARD, setup })),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
beforeEach(async () => {
  permissions = ADMIN
  setup = FRESH
  window.localStorage.clear()
  resetChecklistMemory()
  await changeLanguage('en')
})
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function Address() {
  const location = useLocation()
  return <output data-testid="address">{location.pathname + location.search}</output>
}

function wrap(path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[path]}>
        <DashboardPage />
        <Address />
      </MemoryRouter>
    </AppProviders>,
  )
}

function connectedStep(extra: Partial<SetupStep>): SetupChecklist {
  return {
    completed_at: null,
    steps: FRESH.steps.map((s) =>
      s.key === 'probe_enrolled'
        ? step('probe_enrolled', 'done', { probe_id: 'P1' })
        : s.key === 'probe_connected'
          ? step('probe_connected', extra.state ?? 'open', { probe_id: 'P1', ...extra })
          : s,
    ),
  }
}

async function card() {
  const title = await screen.findByText('First setup')
  return title.closest('section') as HTMLElement
}

describe('the setup checklist', () => {
  it('counts the required steps and leads to the next one', async () => {
    wrap()
    const checklist = await card()

    expect(within(checklist).getByText('3 of 5')).toBeInTheDocument()
    expect(within(checklist).getByText('optional')).toBeInTheDocument()
    expect(
      within(checklist).getByText(
        'Without an API token: you confirm each probe as registered on its page.',
      ),
    ).toBeInTheDocument()
    const enroll = within(checklist).getByRole('link', { name: 'Enroll probe' })
    expect(enroll).toHaveAttribute('href', '/probes/new')
    expect(within(checklist).getByRole('link', { name: 'Open sensors' })).toHaveAttribute(
      'href',
      '/sensors',
    )
  })

  it('names who can do a step instead of linking a viewer into a refusal', async () => {
    permissions = VIEWER
    wrap()
    const checklist = await card()

    expect(within(checklist).queryByRole('link', { name: 'Enroll probe' })).toBeNull()
    expect(
      within(checklist).getByText('Someone with administrator rights does this.'),
    ).toBeInTheDocument()
    // Opening the sensors is not deploying one.
    expect(within(checklist).queryByRole('link', { name: 'Open sensors' })).toBeNull()
    expect(
      within(checklist).getByText('Someone with operator or administrator rights does this.'),
    ).toBeInTheDocument()
  })

  it('gives an operator the probe but not the enrollment', async () => {
    permissions = OPERATOR
    setup = connectedStep({ detail: 'not_linked' })
    wrap()
    const checklist = await card()

    expect(within(checklist).getByRole('link', { name: 'Open probe' })).toHaveAttribute(
      'href',
      '/probes/P1',
    )
    expect(within(checklist).getByRole('link', { name: 'Open sensors' })).toBeInTheDocument()
  })

  it('says a step is unknown rather than open', async () => {
    setup = connectedStep({ state: 'unknown', detail: 'prtg_unreachable' })
    wrap()
    const checklist = await card()

    expect(within(checklist).getByText('state unknown')).toBeInTheDocument()
    expect(
      within(checklist).getByText('PRTG cannot be reached or refuses the API token.'),
    ).toBeInTheDocument()
  })

  it('leaves the host setup to its command, without a link', async () => {
    setup = {
      ...FRESH,
      steps: FRESH.steps.map((s) =>
        s.key === 'stack' ? step('stack', 'open', { detail: 'not_configured' }) : s,
      ),
    }
    wrap()
    const checklist = await card()

    expect(within(checklist).queryByRole('link', { name: 'Open maintenance' })).toBeNull()
  })

  it('opens the waiting probe and its page in PRTG', async () => {
    setup = connectedStep({
      detail: 'pending_approval',
      object_url: 'https://prtg.example.test/probe.htm?id=101',
    })
    wrap()
    const checklist = await card()

    expect(within(checklist).getByText('Waiting for your approval in the PRTG core.')).toBeInTheDocument()
    expect(within(checklist).getByRole('link', { name: 'Open probe' })).toHaveAttribute(
      'href',
      '/probes/P1',
    )
    expect(within(checklist).getByRole('link', { name: 'Open in PRTG' })).toHaveAttribute(
      'href',
      'https://prtg.example.test/probe.htm?id=101',
    )
  })

  it('stays away once the setup is complete, and comes back from the guide', async () => {
    setup = { ...FRESH, completed_at: '2026-12-15T09:00:00Z' }
    const first = wrap()
    expect(await screen.findByText('Probes')).toBeInTheDocument()
    expect(screen.queryByText('First setup')).toBeNull()
    first.unmount()

    wrap('/?checklist=open')
    const checklist = await card()
    expect(within(checklist).getByText(/^Completed on/)).toBeInTheDocument()
  })

  it('stays hidden after a hide, until the guide asks for it again', async () => {
    const user = userEvent.setup()
    const first = wrap()
    const checklist = await card()
    await user.click(within(checklist).getByRole('button', { name: 'Hide checklist' }))
    expect(screen.queryByText('First setup')).toBeNull()
    first.unmount()

    resetChecklistMemory()
    const second = wrap()
    expect(await screen.findByText('Probes')).toBeInTheDocument()
    expect(screen.queryByText('First setup')).toBeNull()
    second.unmount()

    const third = wrap('/?checklist=open')
    await card()
    third.unmount()
    // Asked for again: the earlier hide no longer stands.
    wrap()
    expect(await card()).toBeInTheDocument()
  })

  it('drops the request from the address when it is hidden', async () => {
    const user = userEvent.setup()
    setup = { ...FRESH, completed_at: '2026-12-15T09:00:00Z' }
    wrap('/?checklist=open')
    const checklist = await card()

    await user.click(within(checklist).getByRole('button', { name: 'Hide checklist' }))
    expect(screen.queryByText('First setup')).toBeNull()
    expect(screen.getByTestId('address')).toHaveTextContent(/^\/$/)
    // Finished, it stays away on its own: nothing to remember.
    expect(localStorage.getItem('prtg-nats.setup-checklist.hidden')).toBeNull()
  })

  it('still hides it for the session when the browser keeps no storage', async () => {
    const user = userEvent.setup()
    const original = Storage.prototype.setItem
    const setItem = vi
      .spyOn(Storage.prototype, 'setItem')
      .mockImplementation(function (this: Storage, key: string, value: string) {
        // Only this one key: the rest of the app keeps its own storage.
        if (key === 'prtg-nats.setup-checklist.hidden') {
          throw new DOMException('blocked', 'SecurityError')
        }
        original.call(this, key, value)
      })
    try {
      wrap()
      const checklist = await card()
      await user.click(within(checklist).getByRole('button', { name: 'Hide checklist' }))
      expect(screen.queryByText('First setup')).toBeNull()
    } finally {
      setItem.mockRestore()
    }
  })

  it('shows nothing, and keeps a hide, when the backend sends no checklist', async () => {
    window.localStorage.setItem('prtg-nats.setup-checklist.hidden', '1')
    setup = undefined
    wrap('/?checklist=open')

    expect(await screen.findByText('Probes')).toBeInTheDocument()
    expect(screen.queryByText('First setup')).toBeNull()
    expect(window.localStorage.getItem('prtg-nats.setup-checklist.hidden')).toBe('1')
    expect(checklistVisible(undefined, { requested: true, hidden: false })).toBe(false)
  })
})
