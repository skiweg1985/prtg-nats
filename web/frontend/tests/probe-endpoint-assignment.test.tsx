import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { ProbeDetailPage } from '@/features/probes/ProbeDetailPage'
import { changeLanguage } from '@/i18n'
import { prtgStatus } from './fixtures/prtg'

/**
 * Giving a probe an endpoint from the probe's own page.
 *
 * It used to mean leaving the probe, finding the endpoint and picking the
 * probe out of the fleet again. The same two jobs now run from the sensors
 * tab, under the same permission as on the endpoint's page, and the overview
 * no longer lists the names a second time.
 */

function detail(held: string[], sensors: { name: string }[] = []) {
  return {
    summary: {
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
      prtg: prtgStatus(),
      sensor_count: sensors.length,
      deviation_count: 0,
      observed_at: null,
      stale: false,
      running_job_id: null,
      error_code: null,
      helper_version: 3,
      helper_outdated: false,
    },
    inventory: {
      ssh_host: '192.0.2.10',
      ssh_port: 22,
      probe_id: '11111111-2222-3333-4444-555555555555',
      probe_name: 'berlin-01',
      access_key_present: true,
      pending_transaction: null,
      assigned_sensors: sensors.map((entry) => entry.name),
      known_iperf_endpoints: held,
    },
    observed: null,
    sensors: sensors.map((entry) => ({
      name: entry.name,
      status: 'installed',
      desired_version: '1',
      installed_version: '1',
      interfaces: [],
      tool_name: null,
      helper_state: null,
    })),
    deviations: [],
    notes: null,
    labels: {},
  }
}

function endpoint(name: string, holders: { probe: string; endpoints_held: number }[]) {
  return {
    name,
    host: `${name}.example.test`,
    port: 5201,
    username: 'prtg-probe',
    kind: 'iperf3',
    updated_at: null,
    has_public_key: true,
    managed: true,
    takeover_required: false,
    ssh_port: 22,
    holders: holders.map((holder) => ({
      ...holder,
      uses_default_alias: holder.endpoints_held === 1,
      parameter_line: holder.endpoints_held === 1 ? '' : `--profile ${name}`,
    })),
  }
}

const SENSORS = [
  {
    name: 'iperf-throughput',
    version: '1',
    description: 'Throughput',
    needs_interface: false,
    requires_privileged_helper: false,
    iperf_kind: 'iperf3',
    has_parameter_schema: false,
    supports_profiles: false,
    installed_on: 1,
    outdated_on: 0,
  },
]

let permissions: string[] = []
const FAILURE = { error: { code: 'internal.unexpected', message_key: 'errors.internal.unexpected' } }
let posted: { url: string; body: unknown }[] = []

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
  http.get('/api/v1/sensors', () => HttpResponse.json(SENSORS)),
  http.post('/api/v1/iperf-endpoints/:name/:action', async ({ request, params }) => {
    posted.push({
      url: `/${String(params.name)}/${String(params.action)}`,
      body: await request.json(),
    })
    return HttpResponse.json(
      { job_id: 'J9', status: 'queued', events_url: '/api/v1/jobs/J9/events' },
      { status: 202 },
    )
  }),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => {
  server.resetHandlers()
  posted = []
})
afterAll(() => server.close())

function Where() {
  const location = useLocation()
  return <p data-testid="where">{`${location.pathname}${location.search}${location.hash}`}</p>
}

function wrap(
  probe: ReturnType<typeof detail>,
  endpoints: ReturnType<typeof endpoint>[] | 'fail',
  granted: string[],
  entry = '/probes/P1?tab=sensors',
) {
  permissions = granted
  server.use(
    http.get('/api/v1/probes/P1', () => HttpResponse.json(probe)),
    http.get('/api/v1/iperf-endpoints', () =>
      endpoints === 'fail'
        ? HttpResponse.json(FAILURE, { status: 500 })
        : HttpResponse.json(endpoints),
    ),
  )
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/probes/:probeId" element={<ProbeDetailPage />} />
          <Route path="/jobs/:jobId" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
}

const DEPLOYER = ['probe.read', 'sensor.read', 'iperf.read', 'sensor.deploy']

describe('assigning an endpoint from the probe', () => {
  it('assigns the picked endpoint to this probe through the endpoint job', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(
      detail(['berlin'], [{ name: 'iperf-throughput' }]),
      [
        endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 1 }]),
        endpoint('hamburg', []),
      ],
      DEPLOYER,
    )

    await user.click(await screen.findByRole('button', { name: 'Assign endpoint' }))
    const dialog = await screen.findByRole('dialog', { name: 'Assign an endpoint' })
    // Only what the probe does not hold yet is offered.
    expect(within(dialog).queryByRole('radio', { name: /berlin/ })).not.toBeInTheDocument()
    expect(within(dialog).getByRole('radio', { name: /hamburg/ })).toBeChecked()
    // The probe holds one, so the second one takes its "default" alias away.
    expect(
      within(dialog).getByText('Existing sensors on these probes stop measuring'),
    ).toBeInTheDocument()

    await user.click(within(dialog).getByRole('button', { name: 'Assign' }))

    expect(await screen.findByTestId('where')).toHaveTextContent('/jobs/J9')
    expect(posted).toEqual([
      { url: '/hamburg/deploy', body: { probes: ['mpp-berlin-01'] } },
    ])
  })

  it('takes an assignment away after a confirmation, through the same job as the endpoint page', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(
      detail(['berlin', 'hamburg'], [{ name: 'iperf-throughput' }]),
      [
        endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 2 }]),
        endpoint('hamburg', [{ probe: 'mpp-berlin-01', endpoints_held: 2 }]),
      ],
      DEPLOYER,
    )

    const row = (await screen.findByRole('link', { name: 'hamburg' })).closest('li')!
    await user.click(within(row).getByRole('button', { name: 'More actions' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Remove assignment' }))

    const dialog = await screen.findByRole('dialog', {
      name: 'Remove the assignment of hamburg?',
    })
    // Down to one endpoint: the "default" profile comes back.
    expect(within(dialog).getByText(/get the "default" profile back/)).toBeInTheDocument()
    expect(posted).toEqual([])

    await user.click(within(dialog).getByRole('button', { name: 'Remove assignment' }))

    expect(await screen.findByTestId('where')).toHaveTextContent('/jobs/J9')
    expect(posted).toEqual([{ url: '/hamburg/revoke', body: { probes: ['mpp-berlin-01'] } }])
  })

  it('says nothing about the default profile while two endpoints stay', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    const holders = [{ probe: 'mpp-berlin-01', endpoints_held: 3 }]
    wrap(
      detail(['berlin', 'hamburg', 'kiel'], [{ name: 'iperf-throughput' }]),
      [endpoint('berlin', holders), endpoint('hamburg', holders), endpoint('kiel', holders)],
      DEPLOYER,
    )

    const row = (await screen.findByRole('link', { name: 'kiel' })).closest('li')!
    await user.click(within(row).getByRole('button', { name: 'More actions' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Remove assignment' }))

    const dialog = await screen.findByRole('dialog', { name: 'Remove the assignment of kiel?' })
    expect(within(dialog).queryByText(/"default" profile/)).not.toBeInTheDocument()
  })

  it('keeps the removal open with the reason when the server refuses', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(
      detail(['berlin', 'hamburg'], [{ name: 'iperf-throughput' }]),
      [
        endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 2 }]),
        endpoint('hamburg', [{ probe: 'mpp-berlin-01', endpoints_held: 2 }]),
      ],
      DEPLOYER,
    )
    server.use(
      http.post('/api/v1/iperf-endpoints/:name/revoke', () =>
        HttpResponse.json(
          {
            error: {
              code: 'probe.unreachable',
              message_key: 'errors.probe.unreachable',
              params: { probe: 'mpp-berlin-01' },
            },
          },
          { status: 409 },
        ),
      ),
    )

    const row = (await screen.findByRole('link', { name: 'hamburg' })).closest('li')!
    await user.click(within(row).getByRole('button', { name: 'More actions' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Remove assignment' }))
    const dialog = await screen.findByRole('dialog', { name: 'Remove the assignment of hamburg?' })
    await user.click(within(dialog).getByRole('button', { name: 'Remove assignment' }))

    // The reason under the question, and the question still open.
    expect(await within(dialog).findByText(/did not answer over the management channel/)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Remove assignment' })).toBeEnabled()
    expect(screen.queryByTestId('where')).not.toBeInTheDocument()
  })

  it('says why it cannot assign when the endpoint list fails, and asks again', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(detail(['berlin'], [{ name: 'iperf-throughput' }]), 'fail', DEPLOYER)

    const button = await screen.findByRole('button', { name: 'Assign endpoint' })
    expect(button).toBeDisabled()
    const retry = await screen.findByRole('button', { name: 'Retry' })

    server.use(
      http.get('/api/v1/iperf-endpoints', () =>
        HttpResponse.json([endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 1 }])]),
      ),
    )
    await user.click(retry)
    expect(await screen.findByRole('link', { name: 'berlin' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Assign endpoint' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
  })

  it('keeps the card when the sensor catalogue fails, rather than dropping it', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    server.use(http.get('/api/v1/sensors', () => HttpResponse.json(FAILURE, { status: 500 })))
    wrap(detail([], [{ name: 'iperf-throughput' }]), [], DEPLOYER)

    expect(await screen.findByText(/sensor catalogue could not be loaded/)).toBeInTheDocument()
    server.use(http.get('/api/v1/sensors', () => HttpResponse.json(SENSORS)))
    await user.click(screen.getAllByRole('button', { name: 'Retry' })[0]!)
    expect(
      await screen.findByText('The sensor has nothing to measure against'),
    ).toBeInTheDocument()
  })

  it('keeps the dialog open with the reason when the server refuses', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(
      detail(['berlin'], [{ name: 'iperf-throughput' }]),
      [endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 1 }])],
      DEPLOYER,
    )
    server.use(
      http.post('/api/v1/iperf-endpoints/:name/revoke', () =>
        HttpResponse.json(
          {
            error: {
              code: 'probe.unreachable',
              message_key: 'errors.probe.unreachable',
              params: { probe: 'mpp-berlin-01' },
              fields: [],
              details: null,
              correlation_id: null,
              retryable: true,
            },
          },
          { status: 409 },
        ),
      ),
    )

    const row = (await screen.findByRole('link', { name: 'berlin' })).closest('li')!
    await user.click(within(row).getByRole('button', { name: 'More actions' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Remove assignment' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Remove assignment' }))

    expect(
      await within(dialog).findByText(/mpp-berlin-01/),
    ).toBeInTheDocument()
    expect(screen.queryByTestId('where')).not.toBeInTheDocument()
  })

  it('offers the assignment on the warning when the iperf sensor holds nothing', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(detail([], [{ name: 'iperf-throughput' }]), [endpoint('hamburg', [])], DEPLOYER)

    expect(
      await screen.findByText('The sensor has nothing to measure against'),
    ).toBeInTheDocument()
    await user.click(await screen.findByRole('button', { name: 'Assign endpoint' }))
    expect(await screen.findByRole('radio', { name: /hamburg/ })).toBeChecked()
  })

  it('says so when there is nothing left to assign', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap(
      detail(['berlin'], [{ name: 'iperf-throughput' }]),
      [endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 1 }])],
      DEPLOYER,
    )

    await user.click(await screen.findByRole('button', { name: 'Assign endpoint' }))
    const dialog = await screen.findByRole('dialog')
    expect(
      within(dialog).getByText('This probe already holds every endpoint that is set up.'),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Assign' })).toBeDisabled()
  })

  it('shows neither action to somebody who may not deploy', async () => {
    await changeLanguage('en')
    wrap(
      detail(['berlin'], [{ name: 'iperf-throughput' }]),
      [endpoint('berlin', [{ probe: 'mpp-berlin-01', endpoints_held: 1 }])],
      ['probe.read', 'sensor.read', 'iperf.read'],
    )

    const row = (await screen.findByRole('link', { name: 'berlin' })).closest('li')!
    expect(screen.queryByRole('button', { name: 'Assign endpoint' })).not.toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument()
  })

  it('does not call held endpoints unknown when the registry cannot be read', async () => {
    await changeLanguage('en')
    wrap(
      detail(['berlin'], [{ name: 'iperf-throughput' }]),
      [],
      ['probe.read', 'sensor.read', 'sensor.deploy'],
    )

    expect(await screen.findByText('berlin')).toBeInTheDocument()
    expect(screen.queryByText('not registered')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Assign endpoint' })).not.toBeInTheDocument()
  })
})

describe('the endpoints on the overview', () => {
  it('counts them and leads to the card instead of listing them again', async () => {
    await changeLanguage('en')
    wrap(
      detail(['berlin', 'hamburg'], [{ name: 'iperf-throughput' }]),
      [],
      DEPLOYER,
      '/probes/P1',
    )

    const row = (await screen.findByText('iperf endpoints')).closest('div')!
    expect(await within(row).findByText('2 assigned')).toBeInTheDocument()
    expect(screen.queryByText('berlin, hamburg')).not.toBeInTheDocument()
    expect(within(row).getByRole('link', { name: 'Manage' })).toHaveAttribute(
      'href',
      '/probes/P1?tab=sensors#endpoints',
    )
  })

  it('offers no way to a card that is not there', async () => {
    await changeLanguage('en')
    wrap(detail([]), [], DEPLOYER, '/probes/P1')

    const row = (await screen.findByText('iperf endpoints')).closest('div')!
    expect(within(row).getByText('none')).toBeInTheDocument()
    expect(within(row).queryByRole('link')).not.toBeInTheDocument()
  })
})
