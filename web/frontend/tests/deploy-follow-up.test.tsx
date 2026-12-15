import { QueryClient } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { keys } from '@/api/hooks'
import type { JobDetail } from '@/api/types'
import { observedSince, openSteps } from '@/features/jobs/DeployFollowUp'
import { JobDetailPage, targetLink } from '@/features/jobs/JobPages'
import { changeLanguage } from '@/i18n'
import { prtgStatus } from './fixtures/prtg'

/**
 * The step after a rollout, where everybody lands afterwards.
 *
 * The dialog said before the start that a radio sensor needs an interface and
 * an iperf sensor an endpoint; the job page then offered only the way to the
 * sensor. Now it names the probes still missing the step and links straight
 * to the card that takes it - and the link under the heading keeps the tab.
 */

const PROBES = [
  { id: 'P1', nats_username: 'mpp-berlin', display_name: 'Berlin', host: 'a.example', prtg: prtgStatus() },
  { id: 'P2', nats_username: 'mpp-kiel', display_name: 'Kiel', host: 'b.example', prtg: prtgStatus() },
  { id: 'P3', nats_username: 'mpp-bremen', display_name: 'Bremen', host: 'c.example', prtg: prtgStatus() },
]

const SENSORS = [
  {
    name: 'wlan-auth',
    version: '2',
    description: 'Wi-Fi',
    needs_interface: true,
    requires_privileged_helper: true,
    iperf_kind: null,
    has_parameter_schema: false,
    supports_profiles: false,
    installed_on: 0,
    outdated_on: 0,
  },
  {
    name: 'iperf-throughput',
    version: '1',
    description: 'Throughput',
    needs_interface: false,
    requires_privileged_helper: false,
    iperf_kind: 'iperf3',
    has_parameter_schema: false,
    supports_profiles: false,
    installed_on: 0,
    outdated_on: 0,
  },
  {
    name: 'link-quality',
    version: '1',
    description: 'Links',
    needs_interface: false,
    requires_privileged_helper: false,
    iperf_kind: null,
    has_parameter_schema: false,
    supports_profiles: false,
    installed_on: 0,
    outdated_on: 0,
  },
]

// The probe's own report, after the job below has ended - the only one the
// interface step may be judged by.
const AFTER = '2026-08-01T10:02:00Z'

function probeDetail(id: string, interfaces: string[], endpoints: string[], observedAt = AFTER) {
  return {
    summary: PROBES.find((probe) => probe.id === id),
    inventory: { known_iperf_endpoints: endpoints, assigned_sensors: [] },
    observed: { observed_at: observedAt },
    sensors: [{ name: 'wlan-auth', status: 'installed', interfaces }],
    deviations: [],
    notes: null,
    labels: {},
  }
}

function rollout(
  sensor: string,
  succeeded: string[],
  failed: string[] = [],
  finishedAt = '2026-08-01T10:01:00Z',
): JobDetail {
  return {
    id: 'J1',
    type: 'sensor.deploy',
    status: failed.length ? 'partially_successful' : 'successful',
    target_type: 'deployment',
    target_id: 'D1',
    target_label: `${sensor} → ${succeeded.length + failed.length} probe(s)`,
    progress: 1,
    current_step: null,
    requested_by_name: 'olga',
    trigger: 'user',
    created_at: '2026-08-01T10:00:00Z',
    started_at: '2026-08-01T10:00:00Z',
    finished_at: finishedAt,
    duration_seconds: 60,
    blocked_reason_key: null,
    blocked_by_job_id: null,
    error_code: null,
    steps: [],
    payload: { deployment_id: 'D1', sensor },
    result: {
      sensor,
      dry_run: false,
      succeeded,
      failed: failed.map((probe) => ({ probe, code: 'probe.unreachable', params: {} })),
    },
    error_params: null,
    error_details: null,
    retry_of_job_id: null,
    retry_permissions: ['deployment.create'],
  }
}

let permissions: string[] = []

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
  http.get('/api/v1/probes', () => HttpResponse.json(PROBES)),
  http.get('/api/v1/sensors', () => HttpResponse.json(SENSORS)),
  http.get('/api/v1/jobs/J1/log', () => HttpResponse.json([])),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

const OPERATOR = [
  'job.read',
  'probe.read',
  'sensor.read',
  'sensor.configure',
  'sensor.deploy',
  'iperf.read',
  'deployment.create',
]

const FAILURE = { error: { code: 'internal.unexpected', message_key: 'errors.internal.unexpected' } }

function wrap(
  job: JobDetail,
  details: Record<string, object>,
  granted = OPERATOR,
  cached: Record<string, object> = {},
) {
  permissions = granted
  server.use(
    http.get('/api/v1/jobs/J1', () => HttpResponse.json(job)),
    http.get('/api/v1/probes/:id', ({ params }) =>
      details[String(params.id)]
        ? HttpResponse.json(details[String(params.id)])
        : HttpResponse.json(FAILURE, { status: 500 }),
    ),
  )
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // What a visit to the probe before the rollout left behind.
  for (const [id, detail] of Object.entries(cached)) client.setQueryData(keys.probe(id), detail)
  return render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={['/jobs/J1']}>
        <Routes>
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
}

describe('the step after a rollout', () => {
  it('links one probe straight to its interfaces', async () => {
    await changeLanguage('en')
    wrap(rollout('wlan-auth', ['mpp-berlin']), { P1: probeDetail('P1', [], []) })

    expect(
      await screen.findByText('One more step: reserve a radio interface'),
    ).toBeInTheDocument()
    expect(screen.getByText(/wlan-auth does not measure on Berlin/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Reserve interface' })).toHaveAttribute(
      'href',
      '/probes/P1?tab=sensors#interfaces',
    )
    // The PRTG step stays: it comes after this one, not instead of it.
    expect(screen.getByText('The sensor is on the probes')).toBeInTheDocument()
  })

  it('names only the probes that succeeded and still miss the step', async () => {
    await changeLanguage('en')
    wrap(rollout('wlan-auth', ['mpp-berlin', 'mpp-kiel'], ['mpp-bremen']), {
      P1: probeDetail('P1', [], []),
      P2: probeDetail('P2', ['wlan1'], []),
      P3: probeDetail('P3', [], []),
    })

    const banner = (
      await screen.findByText('One more step: reserve a radio interface')
    ).closest('[role="status"]') as HTMLElement
    // Kiel has its interface, Bremen failed - only Berlin is left.
    expect(within(banner).getByRole('link', { name: 'Reserve interface' })).toHaveAttribute(
      'href',
      '/probes/P1?tab=sensors#interfaces',
    )
    expect(within(banner).queryByText(/Kiel|Bremen/)).not.toBeInTheDocument()
  })

  it('lists one link per probe when several miss it', async () => {
    await changeLanguage('en')
    wrap(rollout('iperf-throughput', ['mpp-berlin', 'mpp-kiel']), {
      P1: probeDetail('P1', [], []),
      P2: probeDetail('P2', [], []),
    })

    const banner = (
      await screen.findByText('One more step: assign an endpoint')
    ).closest('[role="status"]') as HTMLElement
    expect(within(banner).getByText(/these 2 probes/)).toBeInTheDocument()
    expect(within(banner).getByRole('link', { name: 'Berlin' })).toHaveAttribute(
      'href',
      '/probes/P1?tab=sensors#endpoints',
    )
    expect(within(banner).getByRole('link', { name: 'Kiel' })).toHaveAttribute(
      'href',
      '/probes/P2?tab=sensors#endpoints',
    )
  })

  it('says it could not check a probe it could not read, and asks again', async () => {
    await changeLanguage('en')
    wrap(rollout('iperf-throughput', ['mpp-berlin']), {})

    const banner = (await screen.findByText('Next steps not checked')).closest(
      '[role="status"]',
    ) as HTMLElement
    expect(within(banner).getByText(/still needs a step on Berlin could not be read/)).toBeInTheDocument()
    expect(screen.queryByText(/One more step/)).not.toBeInTheDocument()

    server.use(
      http.get('/api/v1/probes/:id', () => HttpResponse.json(probeDetail('P1', [], []))),
    )
    fireEvent.click(within(banner).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('One more step: assign an endpoint')).toBeInTheDocument()
    expect(screen.queryByText('Next steps not checked')).not.toBeInTheDocument()
  })

  it('judges by the answer after the rollout, not by the cache from before', async () => {
    await changeLanguage('en')
    wrap(
      rollout('iperf-throughput', ['mpp-berlin']),
      { P1: probeDetail('P1', [], []) },
      OPERATOR,
      // The cache still has the endpoint that was revoked since.
      { P1: probeDetail('P1', [], ['berlin'], '2026-08-01T09:00:00Z') },
    )

    expect(await screen.findByText('One more step: assign an endpoint')).toBeInTheDocument()
  })

  it('names no step from the cache when asking again fails', async () => {
    await changeLanguage('en')
    wrap(rollout('iperf-throughput', ['mpp-berlin']), {}, OPERATOR, {
      P1: probeDetail('P1', [], [], '2026-08-01T09:00:00Z'),
    })

    expect(await screen.findByText('Next steps not checked')).toBeInTheDocument()
    expect(screen.queryByText(/One more step/)).not.toBeInTheDocument()
  })

  it('waits for the report the job runner asks for after the job', async () => {
    await changeLanguage('en')
    const finished = new Date(Date.now() - 1_000).toISOString()
    let calls = 0
    wrap(rollout('wlan-auth', ['mpp-berlin'], [], finished), {})
    server.use(
      http.get('/api/v1/probes/:id', () => {
        calls += 1
        // First the state from before the refresh, which still shows the
        // reservation of the sensor's previous install; then the probe's own.
        return HttpResponse.json(
          calls === 1
            ? probeDetail('P1', ['wlan1'], [], '2026-08-01T09:00:00Z')
            : probeDetail('P1', [], [], new Date().toISOString()),
        )
      }),
    )

    expect(
      await screen.findByText('One more step: reserve a radio interface', {}, { timeout: 6_000 }),
    ).toBeInTheDocument()
    expect(calls).toBeGreaterThan(1)
  }, 10_000)

  it('says so when a probe never reported after the rollout', async () => {
    await changeLanguage('en')
    wrap(rollout('wlan-auth', ['mpp-berlin']), {
      P1: probeDetail('P1', ['wlan1'], [], '2026-08-01T10:00:30Z'),
    })

    const banner = (await screen.findByText('No state since the rollout')).closest(
      '[role="status"]',
    ) as HTMLElement
    expect(within(banner).getByRole('link', { name: 'Berlin' })).toHaveAttribute(
      'href',
      '/probes/P1?tab=sensors#interfaces',
    )
    expect(within(banner).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(screen.queryByText(/One more step/)).not.toBeInTheDocument()
  })

  it('needs no fresh report for the endpoint, which the runtime answers', async () => {
    await changeLanguage('en')
    wrap(rollout('iperf-throughput', ['mpp-berlin']), {
      P1: probeDetail('P1', [], [], '2026-08-01T10:00:30Z'),
    })

    expect(await screen.findByText('One more step: assign an endpoint')).toBeInTheDocument()
    expect(screen.queryByText('No state since the rollout')).not.toBeInTheDocument()
  })

  it('says it could not check when the sensor catalogue fails', async () => {
    await changeLanguage('en')
    server.use(http.get('/api/v1/sensors', () => HttpResponse.json(FAILURE, { status: 500 })))
    wrap(rollout('wlan-auth', ['mpp-berlin']), { P1: probeDetail('P1', [], []) })

    const banner = (await screen.findByText('Next steps not checked')).closest(
      '[role="status"]',
    ) as HTMLElement
    server.use(http.get('/api/v1/sensors', () => HttpResponse.json(SENSORS)))
    fireEvent.click(within(banner).getByRole('button', { name: 'Retry' }))
    expect(
      await screen.findByText('One more step: reserve a radio interface'),
    ).toBeInTheDocument()
  })

  it('says it could not check when the probe list fails', async () => {
    await changeLanguage('en')
    server.use(http.get('/api/v1/probes', () => HttpResponse.json(FAILURE, { status: 500 })))
    wrap(rollout('wlan-auth', ['mpp-berlin']), { P1: probeDetail('P1', [], []) })

    expect(await screen.findByText('Next steps not checked')).toBeInTheDocument()
    expect(screen.queryByText(/One more step/)).not.toBeInTheDocument()
  })

  it('stays away when nothing is left to do', async () => {
    await changeLanguage('en')
    wrap(rollout('wlan-auth', ['mpp-berlin']), { P1: probeDetail('P1', ['wlan1'], []) })

    expect(await screen.findByText('The sensor is on the probes')).toBeInTheDocument()
    expect(screen.queryByText(/One more step/)).not.toBeInTheDocument()
  })

  it('stays away for a sensor that needs neither', async () => {
    await changeLanguage('en')
    wrap(rollout('link-quality', ['mpp-berlin']), { P1: probeDetail('P1', [], []) })

    expect(await screen.findByText('The sensor is on the probes')).toBeInTheDocument()
    expect(screen.queryByText(/One more step/)).not.toBeInTheDocument()
  })

  it('leads a reader without the permission to the probe instead', async () => {
    await changeLanguage('en')
    wrap(
      rollout('wlan-auth', ['mpp-berlin']),
      { P1: probeDetail('P1', [], []) },
      ['job.read', 'probe.read', 'sensor.read'],
    )

    expect(await screen.findByRole('link', { name: 'To the probe' })).toHaveAttribute(
      'href',
      '/probes/P1?tab=sensors#interfaces',
    )
  })

  it('links the rollout under the heading to its unfolded row', async () => {
    await changeLanguage('en')
    wrap(rollout('link-quality', ['mpp-berlin']), { P1: probeDetail('P1', [], []) })

    expect(
      await screen.findByRole('link', { name: 'link-quality → 1 probe' }),
    ).toHaveAttribute('href', '/jobs?view=rollouts&open=D1')
  })
})

describe('observedSince', () => {
  it('takes only a report from after the moment', () => {
    const since = Date.parse('2026-08-01T10:01:00Z')
    expect(observedSince(probeDetail('P1', [], []) as never, since)).toBe(true)
    expect(observedSince(probeDetail('P1', [], [], '2026-08-01T10:00:00Z') as never, since)).toBe(false)
    expect(observedSince({ ...probeDetail('P1', [], []), observed: null } as never, since)).toBe(false)
    expect(observedSince(undefined, since)).toBe(false)
  })
})

describe('openSteps', () => {
  const needs = { interface: true, endpoint: true }

  it('wants both on a probe that has neither', () => {
    expect(openSteps('wlan-auth', needs, probeDetail('P1', [], []) as never)).toEqual([
      'interface',
      'endpoint',
    ])
  })

  it('wants nothing on a probe that has both', () => {
    expect(
      openSteps('wlan-auth', needs, probeDetail('P1', ['wlan1'], ['berlin']) as never),
    ).toEqual([])
  })

  it('counts a sensor the probe has not reported yet as open', () => {
    const detail = { ...probeDetail('P1', [], ['berlin']), sensors: [] }
    expect(openSteps('wlan-auth', needs, detail as never)).toEqual(['interface'])
  })
})

describe('targetLink', () => {
  const can = () => true

  it('keeps the tab the action was started from', () => {
    expect(
      targetLink(
        { target_type: 'probe', target_id: 'mpp-berlin' },
        { id: 'P1' },
        { pathname: '/probes/P1', search: '?tab=sensors', key: 'k1' },
        can,
      ),
    ).toEqual({ to: '/probes/P1?tab=sensors', state: { crumb: 'k1' } })
  })

  it('ignores an origin that is another page', () => {
    expect(
      targetLink(
        { target_type: 'probe', target_id: 'mpp-berlin' },
        { id: 'P1' },
        { pathname: '/probes/P2', search: '?tab=sensors', key: 'k1' },
        can,
      ),
    ).toEqual({ to: '/probes/P1' })
  })

  it('opens an endpoint only for a reader who may see it', () => {
    const job = { target_type: 'iperf_endpoint', target_id: 'berlin' }
    expect(targetLink(job, undefined, undefined, can)).toEqual({
      to: '/infrastructure/iperf/berlin',
    })
    expect(targetLink(job, undefined, undefined, () => false)).toBeNull()
  })
})
