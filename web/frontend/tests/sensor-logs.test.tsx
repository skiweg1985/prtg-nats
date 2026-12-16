import { FIELD } from './field-query'
import { QueryClient } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { ProbeDetailPage } from '@/features/probes/ProbeDetailPage'
import { SensorLogPage, SensorLogRecordPage } from '@/features/sensorLogs/SensorLogPages'
import { changeLanguage } from '@/i18n'
import { AppLayout } from '@/layouts/AppLayout'

/**
 * What the probes report over their return channel, read back.
 *
 * An operator looking into a red wlan-auth sensor wants the failed runs of the
 * last day first, the raw output one click away, and new runs appearing while
 * the network is being reconfigured - without reloading the page.
 */

class FakeEventSource {
  static instances: FakeEventSource[] = []

  readonly url: string
  readonly listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>()
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, handler: (event: MessageEvent<string>) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), handler])
  }

  close(): void {
    this.closed = true
  }

  emit(type: string, payload: unknown): void {
    for (const handler of this.listeners.get(type) ?? []) {
      handler(new MessageEvent(type, { data: JSON.stringify(payload) }))
    }
  }
}

function record(overrides: Record<string, unknown> = {}) {
  return {
    id: '0b6f2a52-0000-4000-8000-000000000001',
    probe: 'mpp-berlin-01',
    sensor: 'wlan-auth',
    job: 'a1b2c3d4e5f6',
    time: '2026-11-08T09:00:00Z',
    result: 'error',
    code: 'dhcp_timeout',
    summary: 'no DHCP lease after 30 s',
    ssid: 'corp-wifi',
    ...overrides,
  }
}

let listRequests: URLSearchParams[] = []
let listItems: ReturnType<typeof record>[] = []

const server = setupServer(
  http.get('/api/v1/auth/state', () =>
    HttpResponse.json({
      authenticated: true,
      setup_required: false,
      dev_auth: false,
      principal: {
        user_id: 'U1',
        username: 'viewer',
        display_name: 'viewer',
        roles: ['viewer'],
        permissions: ['sensor_log.read', 'probe.read', 'sensor.read'],
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/probes', () => HttpResponse.json([])),
  http.get('/api/v1/sensors', () => HttpResponse.json([])),
  http.get('/api/v1/sensor-logs', ({ request }) => {
    listRequests.push(new URL(request.url).searchParams)
    return HttpResponse.json({
      items: listItems,
      total: listItems.length,
      limit: 100,
      offset: 0,
    })
  }),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
beforeEach(async () => {
  await changeLanguage('en')
  FakeEventSource.instances = []
  globalThis.EventSource = FakeEventSource as unknown as typeof EventSource
})
afterEach(() => {
  server.resetHandlers()
  listRequests = []
  listItems = []
})
afterAll(() => server.close())

function wrap(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/sensor-logs" element={<SensorLogPage />} />
          <Route path="/sensor-logs/:recordId" element={<SensorLogRecordPage />} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
}

function lastRequest(): URLSearchParams {
  const last = listRequests.at(-1)
  if (!last) throw new Error('the list was never requested')
  return last
}

describe('the sensor log page', () => {
  it('lists the runs of the last 24 hours across probes', async () => {
    listItems = [record()]
    wrap('/sensor-logs')

    const row = (await screen.findByText('no DHCP lease after 30 s')).closest('tr')
    expect(row).not.toBeNull()
    expect(within(row as HTMLElement).getByText('mpp-berlin-01')).toBeInTheDocument()
    expect(within(row as HTMLElement).getByText('corp-wifi')).toBeInTheDocument()

    const since = Date.parse(lastRequest().get('since') ?? '')
    const hours = (Date.now() - since) / 3_600_000
    expect(hours).toBeGreaterThan(23.9)
    expect(hours).toBeLessThan(24.1)
  })

  it('links the probe of a run to its page', async () => {
    server.use(
      http.get('/api/v1/probes', () =>
        HttpResponse.json([{ id: 'P1', nats_username: 'mpp-berlin-01' }]),
      ),
    )
    listItems = [record()]
    wrap('/sensor-logs')

    expect(await screen.findByRole('link', { name: 'mpp-berlin-01' })).toHaveAttribute(
      'href',
      '/probes/P1',
    )
  })

  it('names the probe the way the fleet list does, in the column and the filter', async () => {
    server.use(
      http.get('/api/v1/probes', () =>
        HttpResponse.json([
          {
            id: 'P1',
            nats_username: 'mpp-berlin-01',
            display_name: 'Berlin office',
            probe_name: 'berlin-01',
          },
        ]),
      ),
    )
    listItems = [record()]
    const user = userEvent.setup()
    wrap('/sensor-logs')

    expect(await screen.findByRole('link', { name: 'Berlin office' })).toHaveAttribute(
      'href',
      '/probes/P1',
    )
    // Chosen by name, filtered by the account the records carry.
    const filter = screen.getByRole('combobox', { name: 'Probe' })
    await screen.findByRole('option', { name: 'Berlin office' })
    await user.selectOptions(filter, 'Berlin office')
    await waitFor(() => expect(lastRequest().get('probe')).toBe('mpp-berlin-01'))
  })

  it('opens the exact job from a run with partial measurements', async () => {
    const user = userEvent.setup()
    server.use(http.get('/api/v1/sensor-logs/:id', () => HttpResponse.json({
      ...record({ sensor: 'iperf-throughput', ssid: null, target: 'endpoint.example',
        code: 'busy', summary: 'Endpoint busy' }),
      body: { schema_version: 1, duration_ms: 420, failure_stage: 'upload',
        channels: [{ name: 'throughput', target: 'download', value: 9700, unit: 'kbit/s' }],
        diagnostics: ['iperf3 exit 1'] },
    })))
    wrap('/sensor-logs/R1')
    expect(await screen.findByText('download · throughput')).toBeInTheDocument()
    expect(screen.getByText('9,700 kbit/s')).toBeInTheDocument()
    expect(screen.getByText('iperf3 exit 1')).toBeInTheDocument()
    await user.click(screen.getByRole('link', { name: 'endpoint.example' }))
    await waitFor(() => expect(lastRequest().get('job')).toBe('a1b2c3d4e5f6'))
    expect(lastRequest().get('sensor')).toBe('iperf-throughput')
    expect(lastRequest().get('probe')).toBe('mpp-berlin-01')
  })

  it('shows the runs as cards on a phone, without sideways scrolling', async () => {
    const original = window.matchMedia
    window.matchMedia = ((query: string) => ({
      matches: query.includes('max-width'),
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as unknown as typeof window.matchMedia
    try {
      listItems = [record()]
      wrap('/sensor-logs')

      const summary = await screen.findByText('no DHCP lease after 30 s')
      expect(screen.queryByRole('table')).toBeNull()
      // One control for the run and none nested in it: the card opens the
      // run's own page, and the probe is a separate thing to reach.
      const card = summary.closest('a')
      expect(card).toHaveAttribute('href', '/sensor-logs/0b6f2a52-0000-4000-8000-000000000001')
      expect(within(card as HTMLElement).queryByText('mpp-berlin-01')).toBeNull()
      expect(screen.getByText('mpp-berlin-01')).toBeInTheDocument()
      expect(screen.getByText('corp-wifi')).toBeInTheDocument()
    } finally {
      window.matchMedia = original
    }
  })

  it('asks the server again for every filter that changes', async () => {
    const user = userEvent.setup()
    server.use(
      http.get('/api/v1/probes', () =>
        HttpResponse.json([{ id: 'P1', nats_username: 'mpp-berlin-01' }]),
      ),
      http.get('/api/v1/sensors', () => HttpResponse.json([{ name: 'wlan-auth' }])),
    )
    wrap('/sensor-logs')
    await screen.findByText('No runs in this period')

    await user.selectOptions(screen.getByLabelText('Result', FIELD), 'error')
    await screen.findByText('No runs match these filters')
    expect(lastRequest().get('result')).toBe('error')

    await user.selectOptions(screen.getByLabelText('Probe', FIELD), 'mpp-berlin-01')
    await user.selectOptions(screen.getByLabelText('Sensor', FIELD), 'wlan-auth')
    await user.type(screen.getByLabelText('Network (SSID)', FIELD), 'corp-wifi{Enter}')
    await user.selectOptions(screen.getByLabelText('Period', FIELD), '1h')
    await user.type(screen.getByLabelText('Search output', FIELD), 'EAP-TLS')

    await waitFor(() => expect(lastRequest().get('q')).toBe('EAP-TLS'))
    const last = lastRequest()
    expect(last.get('probe')).toBe('mpp-berlin-01')
    expect(last.get('sensor')).toBe('wlan-auth')
    expect(last.get('ssid')).toBe('corp-wifi')
    expect(last.get('result')).toBe('error')
    const hours = (Date.now() - Date.parse(last.get('since') ?? '')) / 3_600_000
    expect(hours).toBeLessThan(1.1)
  })

  it('pages through more runs than fit on one page', async () => {
    // A minute-by-minute sensor writes over a thousand runs a day; "load
    // more" stopped at 500, so the rest could not be reached at all.
    server.use(
      http.get('/api/v1/sensor-logs', ({ request }) => {
        const params = new URL(request.url).searchParams
        listRequests.push(params)
        const offset = Number(params.get('offset') ?? 0)
        return HttpResponse.json({
          items: [record({ id: `run-${offset}` })],
          total: 1440,
          limit: 100,
          offset,
        })
      }),
    )
    const user = userEvent.setup()
    wrap('/sensor-logs')

    expect(await screen.findByText('Page 1 of 15')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Previous/ })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: /Next/ }))
    expect(await screen.findByText('Page 2 of 15')).toBeInTheDocument()
    expect(lastRequest().get('offset')).toBe('100')
    expect(screen.getByText('101–101 of 1,440')).toBeInTheDocument()
  })

  it('takes its filters from the address', async () => {
    wrap('/sensor-logs?result=gap&ssid=guest&range=7d')
    await screen.findByText('No runs match these filters')

    expect(lastRequest().get('result')).toBe('gap')
    expect(lastRequest().get('ssid')).toBe('guest')
    expect(screen.getByLabelText('Period', FIELD)).toHaveValue('7d')
  })

  it('takes an exact window from the address and drops it for a chosen range', async () => {
    wrap('/sensor-logs?since=2026-11-08T08:00:00.000Z&until=2026-11-08T08:15:00.000Z')
    await screen.findByText('No runs match these filters')

    expect(lastRequest().get('since')).toBe('2026-11-08T08:00:00.000Z')
    expect(lastRequest().get('until')).toBe('2026-11-08T08:15:00.000Z')
    const period = screen.getByLabelText('Period', FIELD)
    expect(period).toHaveValue('custom')

    await userEvent.selectOptions(period, '7d')
    await waitFor(() => expect(lastRequest().get('until')).toBeNull())
    expect(screen.getByLabelText('Period', FIELD)).toHaveValue('7d')
  })

  it('opens a run onto its raw output', async () => {
    const user = userEvent.setup()
    listItems = [record()]
    server.use(
      http.get('/api/v1/sensor-logs/:id', () =>
        HttpResponse.json({
          ...record(),
          body: {
            ssid: 'corp-wifi',
            bssid: '02:00:00:00:00:01',
            timings: { assoc_ms: 41, auth_ms: 230 },
            supplicant: ['wlan0: CTRL-EVENT-EAP-STARTED', 'wlan0: CTRL-EVENT-EAP-FAILURE'],
          },
        }),
      ),
    )
    wrap('/sensor-logs')

    await screen.findByText('no DHCP lease after 30 s')
    expect(screen.queryByText(/CTRL-EVENT-EAP-FAILURE/)).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Show details' }))

    expect(await screen.findByText(/CTRL-EVENT-EAP-FAILURE/)).toBeInTheDocument()
    expect(screen.getByText('02:00:00:00:00:01')).toBeInTheDocument()
    expect(screen.getByText('230 ms')).toBeInTheDocument()
  })

  it('adds a new run from the event stream without reloading', async () => {
    listItems = [record()]
    wrap('/sensor-logs?result=error')
    await screen.findByText('no DHCP lease after 30 s')
    const requests = listRequests.length

    const source = FakeEventSource.instances.at(-1)
    expect(source?.url).toBe('/api/v1/sensor-logs/events')
    act(() => {
      source?.emit(
        'sensor_log.record',
        record({
          id: 'new-error',
          time: new Date().toISOString(),
          summary: 'EAP failure from the RADIUS server',
        }),
      )
      // Filtered out: the page shows failures only.
      source?.emit(
        'sensor_log.record',
        record({
          id: 'new-ok',
          time: new Date().toISOString(),
          result: 'ok',
          summary: 'signed in after 1.2 s',
        }),
      )
    })

    expect(await screen.findByText('EAP failure from the RADIUS server')).toBeInTheDocument()
    expect(screen.queryByText('signed in after 1.2 s')).toBeNull()
    expect(listRequests.length).toBe(requests)
  })
})

describe('the sensor tab of a probe', () => {
  function probeDetail() {
    return {
      summary: {
        id: 'P1',
        nats_username: 'mpp-berlin-01',
        display_name: null,
        host: '198.51.100.29',
        probe_name: 'berlin-01',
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
        helper_version: 10,
        helper_outdated: false,
        prtg_registered: true,
        managed_over_tunnel: false,
      },
      inventory: {
        ssh_host: '198.51.100.29',
        ssh_port: 22,
        probe_id: '11111111-2222-3333-4444-555555555555',
        probe_name: 'berlin-01',
        access_key_present: true,
        pending_transaction: null,
        assigned_sensors: [],
        known_iperf_endpoints: [],
      },
      observed: null,
      sensors: [],
      deviations: [],
      notes: null,
      labels: {},
      prtg_registered_at: null,
      prtg_registered_by: null,
      management_route: null,
      nats_route: null,
    }
  }

  function wrapProbe() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <AppProviders client={client}>
        <MemoryRouter initialEntries={['/probes/P1?tab=sensors']}>
          <Routes>
            <Route path="/probes/:probeId" element={<ProbeDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    )
  }

  function bucket(state: string, index: number) {
    return {
      start: new Date(Date.UTC(2026, 10, 8, 0, index * 15)).toISOString(),
      ok: state === 'none' ? 0 : 4,
      error: state === 'failing' ? 1 : 0,
      state,
      code: state === 'failing' ? 'dhcp_timeout' : null,
    }
  }

  it('shows the last day of each sensor as a small bar and links its page', async () => {
    // Every sensor's runs in one request; the networks of wlan-auth fold
    // into one bar, and the runs themselves are on the sensor's own page.
    let timelineRequests = 0
    const detail = probeDetail()
    detail.sensors = [
      {
        name: 'wlan-auth',
        status: 'current',
        desired_version: '17',
        installed_version: '17',
        installed_sha256: null,
        expected_sha256: null,
        installed_helper_sha256: null,
        expected_helper_sha256: null,
        tool_name: null,
        installed_tool_version: null,
        expected_tool_version: null,
        tool_platform: null,
        tool_source: null,
        tool_path: null,
        installed_tool_sha256: null,
        expected_tool_sha256: null,
        tool_compatible: null,
        interfaces: ['wlan0'],
        helper_state: 'listening',
      },
    ] as never[]
    server.use(
      http.get('/api/v1/probes/P1', () => HttpResponse.json(detail)),
      http.get('/api/v1/probes/P1/wireless-interfaces', () => HttpResponse.json([])),
      http.get('/api/v1/sensor-logs/timeline', ({ request }) => {
        timelineRequests += 1
        const params = new URL(request.url).searchParams
        expect(params.get('probe')).toBe('mpp-berlin-01')
        expect(params.get('sensor')).toBeNull()
        return HttpResponse.json({
          probe: 'mpp-berlin-01',
          sensor: null,
          start: '2026-11-08T00:00:00Z',
          until: '2026-11-08T01:00:00Z',
          bucket_seconds: 900,
          retained_since: '2026-10-27T00:00:00Z',
          streams: [
            {
              sensor: 'wlan-auth',
              ssid: 'corp-wifi',
              ok: 98,
              error: 2,
              success_rate: 0.98,
              runs_per_hour: 50,
              last_failure: null,
              buckets: ['ok', 'failing', 'ok', 'ok'].map(bucket),
            },
            {
              sensor: 'wlan-auth',
              ssid: 'guest',
              ok: 40,
              error: 0,
              success_rate: 1,
              runs_per_hour: 50,
              last_failure: null,
              buckets: ['ok', 'ok', 'ok', 'none'].map(bucket),
            },
          ],
        })
      }),
    )
    wrapProbe()

    expect(await screen.findByText('98.6%')).toBeInTheDocument()
    expect(screen.getByText('2 networks')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Last 24 h' })).toBeInTheDocument()
    expect(
      screen.getAllByRole('link').some(
        (link) => link.getAttribute('href') === '/probes/P1/sensors/wlan-auth',
      ),
    ).toBe(true)
    // The runs card below the table is gone, and the full list is not fetched.
    expect(screen.queryByText('Runs of the last 24 hours')).toBeNull()
    expect(listRequests).toHaveLength(0)
    expect(timelineRequests).toBe(1)
  })
})

describe('the navigation', () => {
  it('offers the sensor log to whoever may read it', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <AppProviders client={client}>
        <MemoryRouter initialEntries={['/']}>
          <Routes>
            <Route element={<AppLayout />}>
              <Route path="/" element={<p>content</p>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    )

    const links = await screen.findAllByRole('link', { name: 'Sensor log' })
    expect(links[0]).toHaveAttribute('href', '/sensor-logs')
  })
})

describe('a single run', () => {
  it('opens from its link', async () => {
    server.use(
      http.get('/api/v1/sensor-logs/:id', ({ params }) =>
        params.id === 'R42'
          ? HttpResponse.json({
              ...record({ id: 'R42', summary: 'gateway did not answer' }),
              body: { dhcp: 'DHCPDISCOVER on wlan0\nNo DHCPOFFERS received.' },
            })
          : new HttpResponse(null, { status: 404 }),
      ),
    )
    wrap('/sensor-logs/R42')

    expect(await screen.findByText('gateway did not answer')).toBeInTheDocument()
    expect(screen.getByText(/No DHCPOFFERS received/)).toBeInTheDocument()
    expect(screen.getByText('R42')).toBeInTheDocument()
  })

  // wlan-auth names its fields for the helper, not for the reader; the run
  // page puts them in words, in both languages.
  function wlanAuthRun() {
    server.use(
      http.get('/api/v1/sensor-logs/:id', () =>
        HttpResponse.json({
          ...record({ id: 'R7' }),
          body: {
            ssid: 'corp-wifi',
            auth: 'peap',
            client_mac: '00:00:5e:00:53:10',
            bssid: '00:00:5e:00:53:c2',
            profile: 'office',
            frequency_mhz: 5180,
            timings: { assoc_ms: 41, total_ms: 2100 },
            supplicant: ['+0.500s wlan0: CTRL-EVENT-EAP-FAILURE'],
            events: ['+0.000s interface wlan0 locked'],
          },
        }),
      ),
    )
    wrap('/sensor-logs/R7')
  }

  it('labels the fields of a wlan-auth run', async () => {
    wlanAuthRun()

    expect(await screen.findByText('Client address')).toBeInTheDocument()
    expect(screen.getByText('Access point (BSSID)')).toBeInTheDocument()
    expect(screen.getByText('Authentication')).toBeInTheDocument()
    expect(screen.getByText('Stage timings')).toBeInTheDocument()
    expect(screen.getByText('Association')).toBeInTheDocument()
    expect(screen.getByText('wpa_supplicant output')).toBeInTheDocument()
    expect(screen.getByText('Helper events')).toBeInTheDocument()
    expect(screen.getByText('Credential profile')).toBeInTheDocument()
    expect(screen.queryByText('client_mac')).toBeNull()
    // Numbers through Intl, like everywhere else in the interface, and the
    // unit with the value: a stage past a second is read in seconds.
    expect(screen.getByText('5,180 MHz')).toBeInTheDocument()
    expect(screen.getByText('41 ms')).toBeInTheDocument()
    expect(screen.getByText('2.1 s')).toBeInTheDocument()
  })

  it('labels them in German too', async () => {
    await changeLanguage('de')
    wlanAuthRun()

    expect(await screen.findByText('Client-Adresse')).toBeInTheDocument()
    expect(screen.getByText('Ausgabe von wpa_supplicant')).toBeInTheDocument()
    expect(screen.getByText('Zugangsdaten-Profil')).toBeInTheDocument()
    expect(screen.getByText('5.180 MHz')).toBeInTheDocument()
    expect(screen.getByText('2,1 s')).toBeInTheDocument()
  })

  it('names the network in its header when only the body carries it', async () => {
    server.use(
      http.get('/api/v1/sensor-logs/:id', () =>
        HttpResponse.json({
          ...record({ id: 'R9', ssid: null }),
          body: { ssid: 'corp-wifi' },
        }),
      ),
    )
    wrap('/sensor-logs/R9')

    expect(
      await screen.findByRole('heading', { level: 1, name: 'wlan-auth · corp-wifi' }),
    ).toBeInTheDocument()
  })

  it('puts the result code, the stage and the probe in words, and drops empty output', async () => {
    server.use(
      http.get('/api/v1/probes', () =>
        HttpResponse.json([
          {
            id: 'P1',
            nats_username: 'mpp-berlin-01',
            display_name: 'Berlin office',
            probe_name: 'berlin-01',
          },
        ]),
      ),
      http.get('/api/v1/sensor-logs/:id', () =>
        HttpResponse.json({
          ...record({ id: 'R10', code: 'dhcp-timeout' }),
          body: {
            ssid: 'corp-wifi',
            stage: 'dhcp',
            timings: {},
            supplicant: ['+0.500s wlan0: CTRL-EVENT-CONNECTED'],
            dhcp: [],
          },
        }),
      ),
    )
    wrap('/sensor-logs/R10')

    expect(await screen.findByText('No DHCP answer')).toBeInTheDocument()
    // The raw code stays beside the words, for searching and the sensor docs.
    expect(screen.getByText('dhcp-timeout')).toBeInTheDocument()
    expect(screen.getByText('Through DHCP')).toBeInTheDocument()
    // In the breadcrumb and in the details, the latter leading to the sensor
    // on that probe.
    const probeLinks = await screen.findAllByRole('link', { name: 'Berlin office' })
    expect(probeLinks.map((link) => link.getAttribute('href'))).toContain(
      '/probes/P1/sensors/wlan-auth',
    )
    expect(screen.getByText('wpa_supplicant output')).toBeInTheDocument()
    expect(screen.queryByText('DHCP client output')).not.toBeInTheDocument()
    expect(screen.queryByText('Stage timings')).not.toBeInTheDocument()
  })

  it('keeps the field names of a sensor it has no labels for', async () => {
    server.use(
      http.get('/api/v1/sensor-logs/:id', () =>
        HttpResponse.json({
          ...record({ id: 'R8', sensor: 'aruba-uplink' }),
          body: { client_mac: '00:00:5e:00:53:10' },
        }),
      ),
    )
    wrap('/sensor-logs/R8')

    expect(await screen.findByText('client_mac')).toBeInTheDocument()
  })
})
