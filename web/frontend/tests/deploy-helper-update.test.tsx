import { FIELD } from './field-query'
import { QueryClient } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import type { JobDetail } from '@/api/types'
import { DeployDialog } from '@/features/deployments/DeployDialog'
import { renewedBy } from '@/features/deployments/OutdatedHelpers'
import { changeLanguage } from '@/i18n'

/**
 * Outdated helpers, fixed without leaving the rollout dialog.
 *
 * The warning used to send the reader to the probe page or the fleet list -
 * out of the dialog, with the selection gone. Now it renews the helper on
 * exactly the probes it names, or takes them out of this rollout.
 */

function probe(id: string, name: string, helper: number | null, outdated: boolean) {
  return {
    id,
    nats_username: name,
    display_name: null,
    host: `${name}.example`,
    probe_name: name,
    status: 'healthy',
    service: 'active',
    package_version: '3.10.0-1',
    ca_state: 'ok',
    nats_connection: 'connected',
    sensor_count: 1,
    deviation_count: 0,
    observed_at: null,
    stale: false,
    running_job_id: null,
    error_code: null,
    helper_version: helper,
    helper_outdated: outdated,
  }
}

const SENSOR = {
  name: 'link-quality',
  version: '2',
  description: 'Links',
  needs_interface: false,
  requires_privileged_helper: false,
  iperf_kind: null,
  has_parameter_schema: false,
  supports_profiles: false,
  installed_on: 0,
  outdated_on: 0,
}

function job(status: JobDetail['status'], result: Record<string, unknown> | null): JobDetail {
  return {
    id: 'H1',
    type: 'probe.helper_update',
    status,
    target_type: 'probe',
    target_id: null,
    target_label: null,
    progress: 1,
    current_step: null,
    requested_by_name: 'olga',
    trigger: 'user',
    created_at: '2026-08-01T10:00:00Z',
    started_at: null,
    finished_at: null,
    duration_seconds: null,
    blocked_reason_key: null,
    blocked_by_job_id: null,
    error_code: null,
    steps: [],
    payload: {},
    result,
    error_params: null,
    error_details: null,
    retry_of_job_id: null,
    retry_permissions: null,
  }
}

let permissions: string[] = []
let helperJob: JobDetail = job('running', null)
let started: unknown[] = []

const server = setupServer(
  http.get('/api/v1/auth/state', () =>
    HttpResponse.json({
      authenticated: true,
      setup_required: false,
      dev_auth: false,
      principal: {
        user_id: 'U1',
        username: 'olga',
        display_name: 'Olga',
        roles: ['operator'],
        permissions,
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/probes', () =>
    HttpResponse.json([
      probe('P1', 'mpp-current', 9, false),
      probe('P2', 'mpp-old-a', 7, true),
      probe('P3', 'mpp-old-b', 7, true),
      probe('P4', 'mpp-unsigned', null, true),
    ]),
  ),
  http.get('/api/v1/sensors', () => HttpResponse.json([SENSOR])),
  http.get('/api/v1/sensors/link-quality', () =>
    HttpResponse.json({ ...SENSOR, files: [], installations: [] }),
  ),
  http.post('/api/v1/probes/actions/helper-update', async ({ request }) => {
    started.push(await request.json())
    return HttpResponse.json(
      { job_id: 'H1', status: 'queued', events_url: '/api/v1/jobs/H1/events' },
      { status: 202 },
    )
  }),
  http.get('/api/v1/jobs/H1', () => HttpResponse.json(helperJob)),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => {
  server.resetHandlers()
  started = []
  helperJob = job('running', null)
})
afterAll(() => server.close())

function wrap(granted = ['probe.read', 'sensor.read', 'deployment.create', 'probe.update']) {
  permissions = granted
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter>
        <DeployDialog
          sensorName="link-quality"
          probeIds={['P1', 'P2', 'P3', 'P4']}
          onClose={() => {}}
        />
      </MemoryRouter>
    </AppProviders>,
  )
}

async function warning() {
  return (await screen.findByText('Probe helper outdated')).closest(
    '[role="status"]',
  ) as HTMLElement
}

describe('outdated helpers in the rollout dialog', () => {
  it('renews exactly the probes the channel can reach, and holds the rollout meanwhile', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    const banner = await warning()
    // The rollout renews a signed helper by itself; the one without a version
    // predates signed updates, and the rollout would fail there.
    expect(
      within(banner).getByText('The rollout first renews the probe helper here: mpp-old-a, mpp-old-b.'),
    ).toBeInTheDocument()
    expect(
      within(banner).getByText(/cannot renew this helper: mpp-unsigned\./),
    ).toBeInTheDocument()

    await user.click(
      within(banner).getByRole('button', { name: 'Update the helper on these 2 probes first' }),
    )

    await waitFor(() => expect(started).toEqual([{ probe_ids: ['P2', 'P3'] }]))
    expect(await within(banner).findByText(/rollout waits/)).toBeInTheDocument()
    expect(within(banner).getByRole('link', { name: 'To the job' })).toHaveAttribute(
      'href',
      '/jobs/H1',
    )
    expect(screen.getByRole('button', { name: 'Start deployment' })).toBeDisabled()
  })

  it('keeps naming the probes a mixed outcome left behind', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    helperJob = job('partially_successful', {
      probes: ['mpp-old-a', 'mpp-old-b'],
      succeeded: ['mpp-old-a'],
      failed: [{ probe: 'mpp-old-b', code: 'probe.unreachable' }],
    })
    await user.click(
      within(await warning()).getByRole('button', {
        name: 'Update the helper on these 2 probes first',
      }),
    )

    const banner = await warning()
    expect(await within(banner).findByText(/Not updated: mpp-old-b\./)).toBeInTheDocument()
    expect(within(banner).getByText(/renews the probe helper here: mpp-old-b\./)).toBeInTheDocument()
    expect(within(banner).getByText(/cannot renew this helper: mpp-unsigned/)).toBeInTheDocument()
    expect(banner).not.toHaveTextContent('mpp-old-a')
    expect(screen.getByRole('button', { name: 'Start deployment' })).toBeEnabled()
    // What failed can be tried again, on what is left.
    expect(
      within(banner).getByRole('button', { name: 'Update the helper on this probe first' }),
    ).toBeEnabled()
  })

  it('does not count a probe ticked after the job as one it failed on', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.click(await screen.findByLabelText(/mpp-old-b/, FIELD))
    helperJob = job('successful', {
      probes: ['mpp-old-a'],
      succeeded: ['mpp-old-a'],
      failed: [],
    })
    await user.click(
      within(await warning()).getByRole('button', {
        name: 'Update the helper on this probe first',
      }),
    )
    await waitFor(() => expect(started).toEqual([{ probe_ids: ['P2'] }]))
    expect(await screen.findByRole('button', { name: 'Start deployment' })).toBeEnabled()

    // Ticked again after the job ended: outdated, offered, but not failed.
    await user.click(screen.getByLabelText(/mpp-old-b/, FIELD))
    const banner = await warning()
    expect(within(banner).getByText(/renews the probe helper here: mpp-old-b\./)).toBeInTheDocument()
    expect(within(banner).queryByText(/Not updated/)).not.toBeInTheDocument()
    // Nor the unsigned one, which the job was never started for.
    expect(banner).not.toHaveTextContent(/Not updated: .*mpp-unsigned/)
  })

  it('names what a cancelled update left out', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    helperJob = job('cancelled', {
      probes: ['mpp-old-a', 'mpp-old-b'],
      succeeded: ['mpp-old-a'],
      failed: [],
    })
    await user.click(
      within(await warning()).getByRole('button', {
        name: 'Update the helper on these 2 probes first',
      }),
    )

    const banner = await warning()
    expect(
      await within(banner).findByText(/The update was cancelled, not updated: mpp-old-b\./),
    ).toBeInTheDocument()
    expect(banner).not.toHaveTextContent('mpp-old-a')
    expect(screen.getByRole('button', { name: 'Start deployment' })).toBeEnabled()
  })

  it('names every target of a job that failed outright', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    helperJob = job('failed', null)
    await user.click(
      within(await warning()).getByRole('button', {
        name: 'Update the helper on these 2 probes first',
      }),
    )

    const banner = await warning()
    expect(
      await within(banner).findByText(/Not updated: mpp-old-a, mpp-old-b\./),
    ).toBeInTheDocument()
    expect(
      within(banner).getByRole('button', { name: 'Update the helper on these 2 probes first' }),
    ).toBeEnabled()
  })

  it('says so once every helper is current', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    // Leave the unsigned one out first: no update reaches it.
    await user.click(await screen.findByLabelText(/mpp-unsigned/, FIELD))
    helperJob = job('successful', {
      probes: ['mpp-old-a', 'mpp-old-b'],
      succeeded: ['mpp-old-a', 'mpp-old-b'],
      failed: [],
    })
    await user.click(
      within(await warning()).getByRole('button', {
        name: 'Update the helper on these 2 probes first',
      }),
    )

    expect(await screen.findByText('The helper is updated on 2 probes.')).toBeInTheDocument()
    expect(screen.queryByText('Probe helper outdated')).not.toBeInTheDocument()
  })

  it('takes the named probes out of the rollout', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.click(
      within(await warning()).getByRole('button', { name: 'Deselect these 3 probes' }),
    )

    expect(screen.queryByText('Probe helper outdated')).not.toBeInTheDocument()
    expect(screen.getByLabelText(/mpp-current/, FIELD)).toBeChecked()
    expect(screen.getByLabelText(/mpp-old-a/, FIELD)).not.toBeChecked()
    expect(screen.getByLabelText(/mpp-unsigned/, FIELD)).not.toBeChecked()
    expect(started).toEqual([])
  })

  it('stays out of a dry run, which renews nothing and asks nothing it could refuse', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await warning()
    await user.click(screen.getByLabelText(/Dry run/, FIELD))
    expect(screen.queryByText('Probe helper outdated')).not.toBeInTheDocument()
  })

  it('offers only the deselection without probe.update', async () => {
    await changeLanguage('en')
    wrap(['probe.read', 'sensor.read', 'deployment.create'])

    const banner = await warning()
    expect(within(banner).queryByRole('button', { name: /Update the helper/ })).not.toBeInTheDocument()
    expect(within(banner).getByRole('button', { name: 'Deselect these 3 probes' })).toBeEnabled()
  })
})

describe('renewedBy', () => {
  it('reads nothing from a job still running', () => {
    expect(renewedBy(job('running', { succeeded: ['a'] }))).toEqual(new Set())
  })

  it('reads a single probe from its own result', () => {
    expect(renewedBy(job('successful', { probe: 'a', helper_version: '9' }))).toEqual(
      new Set(['a']),
    )
    expect(renewedBy(job('failed', { probe: 'a' }))).toEqual(new Set())
  })
})
