import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { ProbeDetailPage } from '@/features/probes/ProbeDetailPage'
import { changeLanguage } from '@/i18n'
import { prtgStatus } from './fixtures/prtg'

/**
 * Each side of a deviation, whole and labelled (#152).
 *
 * The comparison under a finding used to be "actual → expected" with anything
 * over sixteen characters cut to 8…8: probe names came out mangled, the tool
 * findings were English sentences cut in half, and nothing said which side
 * was which.
 */

function detail(overrides: {
  summary?: Record<string, unknown>
  observed?: Record<string, unknown> | null
  management_route?: Record<string, unknown> | null
  sensors?: Record<string, unknown>[]
  deviations?: Record<string, unknown>[]
} = {}) {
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
      sensor_count: 0,
      deviation_count: 0,
      observed_at: new Date().toISOString(),
      stale: false,
      running_job_id: null,
      error_code: null,
      helper_version: 13,
      helper_outdated: false,
      prtg_registered: true,
      managed_over_tunnel: false,
      ...overrides.summary,
    },
    inventory: {
      ssh_host: '192.0.2.10',
      ssh_port: 22,
      probe_id: '11111111-2222-3333-4444-555555555555',
      probe_name: 'berlin-01',
      access_key_present: false,
      pending_transaction: null,
      assigned_sensors: [],
      known_iperf_endpoints: [],
    },
    observed:
      overrides.observed === null
        ? null
        : {
            observed_at: new Date().toISOString(),
            reachable: true,
            service: 'active',
            package_version: '3.10.0-1',
            hostname: 'berlin-probe-01',
            ca_sha256: 'aa',
            config_path: '/etc/paessler/mpprobe/config.yaml',
            probe_id: '11111111-2222-3333-4444-555555555555',
            probe_name: 'berlin-01',
            helper_version: 13,
            helper_sha256: 'bb',
            platform: 'linux-amd64',
            helper_outdated: false,
            error_code: null,
            error_details: null,
            ...overrides.observed,
          },
    sensors: overrides.sensors ?? [],
    deviations: overrides.deviations ?? [],
    notes: null,
    labels: {},
    prtg_registered_at: null,
    prtg_registered_by: null,
    management_route:
      overrides.management_route === undefined ? null : overrides.management_route,
    nats_route: null,
    return_channel: null,
  }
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
        permissions: ['probe.read', 'probe.update', 'probe.delete', 'probe.reconcile', 'sensor.remove'],
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function serve(body: ReturnType<typeof detail>) {
  server.use(http.get('/api/v1/probes/P1', () => HttpResponse.json(body)))
}

function wrap(path = '/probes/P1') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/probes/:probeId" element={<ProbeDetailPage />} />
          <Route path="/jobs/:jobId" element={<p>job page</p>} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
}

function deviation(overrides: Record<string, unknown>) {
  return {
    severity: 'warning',
    object_type: 'sensor',
    object_ref: 'iperf-throughput',
    expected: null,
    actual: null,
    remediation: 'sensor.deploy',
    params: { probe: 'mpp-berlin-01', sensor: 'iperf-throughput', tool: 'iperf3' },
    ...overrides,
  }
}

async function findingFor(sentence: string) {
  const text = await screen.findByText(sentence)
  return within(text.closest('li') as HTMLElement)
}

describe('the values of a deviation', () => {
  it('labels both sides and keeps a long probe name whole', async () => {
    await changeLanguage('de')
    const long = 'Standort Hamburg-Altona Rechenzentrum Etage 3 Raum 312'
    serve(
      detail({
        deviations: [
          deviation({
            kind: 'probe_name_mismatch',
            severity: 'info',
            object_type: 'probe',
            object_ref: 'mpp-berlin-01',
            expected: long,
            actual: 'Standort Hamburg',
            remediation: 'probe.configure',
            params: {},
            values: [{ aspect: 'probe_name', expected: long, actual: 'Standort Hamburg' }],
          }),
        ],
      }),
    )
    wrap()

    const row = await findingFor('Der Probe-Name weicht vom gewünschten ab')
    expect(row.getByText('Probe-Name')).toBeInTheDocument()
    expect(row.getByText('Ist:', { exact: false })).toBeInTheDocument()
    expect(row.getByText(long)).toBeInTheDocument()
    expect(row.getByText('Standort Hamburg')).toBeInTheDocument()
    expect(row.queryByText(/…/)).not.toBeInTheDocument()
  })

  it('shortens a SHA-256 digest and nothing else, with the full value at hand', async () => {
    await changeLanguage('de')
    const expected = 'a'.repeat(64)
    const actual = 'b'.repeat(64)
    serve(
      detail({
        deviations: [
          deviation({
            kind: 'sensor_drifted',
            expected,
            actual,
            values: [
              { aspect: 'helper_sha256', expected, actual },
              {
                aspect: 'tool_path',
                expected: '/usr/bin/iperf3',
                actual: '/opt/prtg-nats/tools/iperf3/3.21/linux-arm64-glibc/iperf3',
              },
            ],
          }),
        ],
      }),
    )
    wrap()

    const row = await findingFor('Sensor iperf-throughput wurde auf der Probe verändert')
    expect(row.getByText('Fingerabdruck des Helfers')).toBeInTheDocument()
    expect(row.getByTitle(expected)).toHaveTextContent('aaaaaaaa…aaaaaaaa')
    expect(row.getByTitle(actual)).toHaveTextContent('bbbbbbbb…bbbbbbbb')
    expect(row.getByText('Pfad von iperf3')).toBeInTheDocument()
    expect(
      row.getByText('/opt/prtg-nats/tools/iperf3/3.21/linux-arm64-glibc/iperf3'),
    ).toBeInTheDocument()
  })

  it('translates tool findings instead of showing English prose', async () => {
    await changeLanguage('de')
    serve(
      detail({
        deviations: [
          deviation({
            kind: 'sensor_outdated',
            expected: '3.18',
            actual: '3.17',
            values: [
              { aspect: 'tool_min_version', expected: '3.18', actual: '3.17' },
              { aspect: 'tool_compatible', expected: 'true', actual: 'false' },
              { aspect: 'tool_source', expected: 'system', actual: 'managed' },
            ],
          }),
          deviation({
            kind: 'sensor_drifted',
            object_ref: 'iperf-latency',
            params: { probe: 'mpp-berlin-01', sensor: 'iperf-latency', tool: 'iperf3' },
            values: [{ aspect: 'tool_unsupported', expected: null, actual: 'linux-riscv64-musl' }],
          }),
        ],
      }),
    )
    wrap()

    const outdated = await findingFor('Sensor iperf-throughput ist veraltet')
    expect(outdated.getByText('mindestens 3.18')).toBeInTheDocument()
    expect(outdated.getByText('3.17')).toBeInTheDocument()
    expect(outdated.getByText('Inkompatibel')).toBeInTheDocument()
    expect(outdated.getByText('Kompatibel')).toBeInTheDocument()
    expect(outdated.getByText('Verwaltet')).toBeInTheDocument()

    const unsupported = await findingFor('Sensor iperf-latency wurde auf der Probe verändert')
    expect(
      unsupported.getByText(
        'Für die Plattform linux-riscv64-musl gibt es keine freigegebene Quelle für iperf3',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/supported|unsupported|compatible=/)).not.toBeInTheDocument()
  })

  it('names an unreported compatibility as not verified, not as a dash', async () => {
    await changeLanguage('de')
    serve(
      detail({
        deviations: [
          deviation({
            kind: 'sensor_drifted',
            values: [{ aspect: 'tool_compatible', expected: 'true', actual: null }],
          }),
        ],
      }),
    )
    wrap()

    const row = await findingFor('Sensor iperf-throughput wurde auf der Probe verändert')
    expect(row.getByText('Nicht verifiziert')).toBeInTheDocument()
    expect(row.getByText('Kompatibel')).toBeInTheDocument()
    expect(row.queryByText('—')).not.toBeInTheDocument()
  })

  it('says a version once when the sentence already carries it', async () => {
    await changeLanguage('de')
    serve(
      detail({
        sensors: [
          {
            name: 'internet-speed',
            status: 'outdated',
            desired_version: '2',
            installed_version: '1',
            installed_sha256: null,
            expected_sha256: null,
            installed_helper_sha256: null,
            interfaces: [],
            helper_state: null,
            tool_name: null,
          },
        ],
        deviations: [
          deviation({
            kind: 'sensor_outdated',
            object_ref: 'internet-speed',
            expected: '2',
            actual: '1',
            params: { probe: 'mpp-berlin-01', sensor: 'internet-speed', version: '2' },
            values: [{ aspect: 'sensor_version', expected: '2', actual: '1' }],
          }),
        ],
      }),
    )
    wrap()

    const row = await findingFor('Sensor internet-speed ist veraltet (1 → 2)')
    expect(row.queryByText('Ist:', { exact: false })).not.toBeInTheDocument()
  })

  it('counts only what needs attention, and stays quiet for information', async () => {
    await changeLanguage('de')
    const info = deviation({
      kind: 'profile_missing',
      severity: 'info',
      object_type: 'iperf_endpoint',
      object_ref: 'rz-frankfurt',
      remediation: null,
      params: { probe: 'mpp-berlin-01', endpoint: 'rz-frankfurt' },
      values: [],
    })
    serve(
      detail({
        deviations: [
          deviation({ kind: 'sensor_missing', values: [] }),
          info,
          { ...info, object_ref: 'rz-hamburg', params: { probe: 'mpp-berlin-01', endpoint: 'rz-hamburg' } },
        ],
      }),
    )
    const { unmount } = wrap()

    const title = (await screen.findByText('Abweichungen')).parentElement as HTMLElement
    expect(within(title).getByText('1')).toBeInTheDocument()
    unmount()

    serve(detail({ deviations: [info] }))
    wrap()
    const quiet = (await screen.findByText('Abweichungen')).parentElement as HTMLElement
    expect(within(quiet).getByText('1')).toBeInTheDocument()
    expect(quiet.querySelector('svg')).toHaveClass('text-ink-3')
  })

  it('names the variant or endpoint an assignment points at', async () => {
    await changeLanguage('de')
    serve(
      detail({
        deviations: [
          deviation({
            kind: 'profile_missing',
            severity: 'info',
            object_type: 'variant',
            object_ref: 'wlan-auth/lager-nord',
            remediation: null,
            params: { probe: 'mpp-berlin-01', sensor: 'wlan-auth', variant: 'lager-nord' },
            values: [],
          }),
          deviation({
            kind: 'profile_missing',
            severity: 'info',
            object_type: 'iperf_endpoint',
            object_ref: 'rz-frankfurt',
            remediation: null,
            params: { probe: 'mpp-berlin-01', endpoint: 'rz-frankfurt' },
            values: [],
          }),
        ],
      }),
    )
    wrap()

    expect(
      await screen.findByText(
        'Variante "lager-nord" von wlan-auth ist der Probe zugewiesen, existiert aber nicht mehr - ein Rollout überspringt sie',
      ),
    ).toBeInTheDocument()
    expect(
      screen.getByText(
        'Messpunkt "rz-frankfurt" ist der Probe zugewiesen, existiert aber nicht mehr - ein Rollout überspringt ihn',
      ),
    ).toBeInTheDocument()
  })

  it('still labels the one pair an older backend sends', async () => {
    await changeLanguage('en')
    serve(
      detail({
        deviations: [
          deviation({
            kind: 'service_inactive',
            severity: 'critical',
            object_type: 'probe',
            object_ref: 'mpp-berlin-01',
            expected: 'active',
            actual: 'inactive',
            remediation: 'probe.restart_service',
            params: {},
          }),
        ],
      }),
    )
    wrap()

    const row = await findingFor('The probe service is not running')
    expect(row.getByText('Actual:', { exact: false })).toBeInTheDocument()
    expect(row.getByText('inactive')).toBeInTheDocument()
    expect(row.getByText('Expected:', { exact: false })).toBeInTheDocument()
    expect(row.getByText('active')).toBeInTheDocument()
  })
})
