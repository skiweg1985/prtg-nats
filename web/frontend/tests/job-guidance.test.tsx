import { QueryClient } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import type { JobDetail } from '@/api/types'
import { JobDetailPage } from '@/features/jobs/JobPages'
import i18n, { changeLanguage } from '@/i18n'
import en from '@/i18n/locales/en.json'
import de from '@/i18n/locales/de.json'
import { prtgStatus } from './fixtures/prtg'

const PROBES = [
  {
    id: 'P1', nats_username: 'mpp-berlin', display_name: 'Berlin', host: 'a.example',
    prtg: prtgStatus(),
  },
]

function job(overrides: Partial<JobDetail>): JobDetail {
  return {
    id: 'J1',
    type: 'probe.enroll',
    status: 'successful',
    target_type: 'probe',
    target_id: 'mpp-berlin',
    target_label: 'mpp-berlin',
    progress: 1,
    current_step: null,
    requested_by_name: 'admin',
    trigger: 'user',
    created_at: '2026-08-01T10:00:00Z',
    started_at: '2026-08-01T10:00:00Z',
    finished_at: '2026-08-01T10:01:00Z',
    duration_seconds: 60,
    blocked_reason_key: null,
    blocked_by_job_id: null,
    error_code: null,
    steps: [],
    payload: {},
    result: null,
    error_params: null,
    error_details: null,
    retry_of_job_id: null,
    retry_permissions: ['probe.create'],
    ...overrides,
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
        permissions: ['job.read', 'probe.read', 'job.retry', 'iperf.manage', 'deployment.create', 'sensor.deploy'],
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/probes', () => HttpResponse.json(PROBES)),
  http.get('/api/v1/jobs/J1/log', () => HttpResponse.json([])),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function wrap(detail: JobDetail) {
  server.use(http.get('/api/v1/jobs/J1', () => HttpResponse.json(detail)))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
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

describe('failed rollouts', () => {
  const rejected = {
    probe: 'probe-a',
    code: 'probe.request_rejected',
    params: { command: 'sensor-activate' },
    details: 'Self-test failed',
  }

  function rollout(failed: unknown[]) {
    const count = failed.length
    server.use(http.get('/api/v1/jobs/J1/log', () => HttpResponse.json([
      { sequence: 1, code: 'jobs.sensor.resolved', ts: '2026-08-01T10:00:00Z',
        params: { sensor: 'aruba-uplink', version: '2', probes: count } },
      { sequence: 2, code: 'jobs.failed_targets', ts: '2026-08-01T10:01:00Z',
        params: { failed: String(count) } },
    ])))
    wrap(job({
      type: 'sensor.deploy',
      status: 'failed',
      target_type: 'deployment',
      target_id: 'D1',
      target_label: `aruba-uplink → ${count} probe(s)`,
      payload: { deployment_id: 'D1', sensor: 'aruba-uplink' },
      retry_permissions: ['deployment.create'],
      result: { sensor: 'aruba-uplink', failed, succeeded: [] },
      error_code: 'jobs.all_targets_failed',
      error_params: { failed: count },
    }))
  }

  it('explains a single refusal directly and offers exactly one retry', async () => {
    changeLanguage('de')
    rollout([rejected])
    expect(await screen.findByText('Job auf einem Ziel fehlgeschlagen')).toBeInTheDocument()
    expect(screen.getByText('aruba-uplink → 1 Probe')).toBeInTheDocument()
    expect(screen.getByText('aruba-uplink Version 2 für 1 Probe')).toBeInTheDocument()
    expect(screen.getByText('Die Probe hat die Anfrage „sensor-activate“ abgelehnt.')).toBeInTheDocument()
    expect(screen.getByText(de.errors.probe['request_rejected.cause'])).toBeInTheDocument()
    expect(screen.getByText(de.errors.probe['request_rejected.action'])).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fehlgeschlagene wiederholen' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: de.jobs.recover })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Erneut/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: de.common.showTechnicalDetails }))
    expect(screen.getByText(rejected.details)).toBeVisible()
  })

  it.each([false, true])('recovers just the selected transaction (multiple: %s)', async (multiple) => {
    await changeLanguage('en')
    let submitted: unknown
    server.use(
      http.post('/api/v1/probes/P1/sensors/aruba-uplink/recover', async ({ request }) => {
        submitted = await request.json()
        return HttpResponse.json({ job_id: 'J2' }, { status: 202 })
      }),
      http.get('/api/v1/jobs/J2', () => HttpResponse.json(job({ id: 'J2', type: 'sensor.recover' }))),
      http.get('/api/v1/jobs/J2/log', () => HttpResponse.json([])),
    )
    const target = {
      ...rejected, probe: 'mpp-berlin',
      recovery: { username: 'mpp-berlin', sensor: 'aruba-uplink', transaction: 'tx-old' },
    }
    rollout(multiple ? [rejected, target] : [target])
    const button = await screen.findByRole('button', { name: 'Recover deployment' })
    if (multiple) expect(button.closest('li')).toHaveTextContent('Berlin')
    expect(screen.getByRole('button', { name: 'Retry failed probes' })).toBeEnabled()
    fireEvent.click(button)
    expect(await screen.findByRole('heading', { name: 'Recover a sensor deployment' })).toBeVisible()
    expect(submitted).toEqual({ transaction: 'tx-old' })
  })

  it('offers the failed sensor transaction from a reconciliation job', async () => {
    await changeLanguage('en')
    wrap(job({
      type: 'probe.reconcile', status: 'failed', payload: { probe: 'mpp-berlin' },
      error_code: 'probe.request_rejected',
      error_params: {
        probe: 'mpp-berlin', command: 'sensor-deploy',
        recovery: { username: 'mpp-berlin', sensor: 'aruba-uplink', transaction: 'tx-old' },
      },
    }))
    expect(await screen.findByRole('button', { name: 'Recover deployment' })).toBeEnabled()
  })

  it('keeps the cause and action together for each target', async () => {
    changeLanguage('en')
    rollout([rejected, { probe: 'probe-b', code: 'probe.unreachable' }])
    expect(await screen.findByText('Job failed on all 2 targets')).toBeInTheDocument()
    expect(screen.getAllByText('aruba-uplink → 2 probes')).toHaveLength(2)
    expect(screen.getByText('aruba-uplink version 2 for 2 probes')).toBeInTheDocument()
    const rows = screen.getAllByRole('listitem').filter((row) => within(row).queryByText('Likely cause'))
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('probe-a')
    expect(rows[0]).toHaveTextContent('sensor-activate')
    expect(rows[0]).toHaveTextContent(en.errors.probe['request_rejected.cause'])
    expect(rows[0]).toHaveTextContent(en.errors.probe['request_rejected.action'])
    expect(rows[1]).toHaveTextContent('probe-b')
    expect(rows[1]).toHaveTextContent(en.errors.probe['unreachable.cause'])
    expect(rows[1]).toHaveTextContent(en.errors.probe['unreachable.action'])
    expect(screen.getByRole('button', { name: 'Retry failed probes' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
  })

  it('can still explain a refusal saved without its command', async () => {
    changeLanguage('en')
    rollout([{ probe: 'probe-a', code: rejected.code }])
    expect(await screen.findByText('The probe refused the request.')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('{{command}}')
  })

  it.each([['de', 'Abweichung', 'Abweichungen'], ['en', 'deviation', 'deviations']])(
    'pluralises deviations in %s', (lng, one, other) => {
      const text = (count: number) => i18n.t('alerts.probe.degraded', {
        lng, count, deviations: String(count), probe: 'probe-a',
      })
      expect(text(1).endsWith(`1 ${one}`)).toBe(true)
      expect(text(2).endsWith(`2 ${other}`)).toBe(true)
    },
  )
})

describe('the job page names the next step', () => {
  it('shows the current match instead of inferring registration from the job or NATS', async () => {
    await changeLanguage('en')
    server.use(http.get('/api/v1/probes', () => HttpResponse.json([{
      ...PROBES[0], status: 'healthy', package_version: '3.10.0', nats_connection: 'connected',
      prtg_registered: true, prtg: { source: 'api', state: 'ambiguous' },
    }])))
    wrap(job({}))

    expect(await screen.findByText('The probe is enrolled locally')).toBeVisible()
    expect(await screen.findByText('Multiple matches')).toBeVisible()
    expect(screen.getByText(/Check the object id/)).toBeVisible()
    expect(screen.queryByText('Connected')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Mark as registered' })).toBeNull()
    expect(screen.getByRole('link', { name: 'Deploy a sensor' })).toHaveAttribute('href', '/probes/P1?tab=sensors')
    // The enrollment job names its probe by NATS account, not record id -
    // the link still has to reach the probe's page.
    const link = screen.getByRole('link', { name: 'Open the probe' })
    expect(link).toHaveAttribute('href', '/probes/P1')
  })

  it('uses the token path for a 4.x probe not yet found in PRTG', async () => {
    await changeLanguage('de')
    server.use(http.get('/api/v1/probes', () => HttpResponse.json([{
      ...PROBES[0], status: 'healthy', package_version: '4.3.0',
      prtg: { source: 'api', state: 'not_found' },
    }])))
    wrap(job({}))
    expect(await screen.findByText(/Multi-Platform Probes > Access Tokens/)).toBeVisible()
    expect(screen.queryByText(/Access Key/i)).toBeNull()
  })

  it('reports a refused probe listing instead of waiting for the probe', async () => {
    await changeLanguage('en')
    server.use(http.get('/api/v1/probes', () => HttpResponse.json(
      { error: { code: 'auth.permission_denied', params: { permission: 'probe.read' } } },
      { status: 403 },
    )))
    wrap(job({}))
    expect(await screen.findByText('The probe is enrolled locally')).toBeVisible()
    expect(await screen.findByRole('button', { name: en.common.retry })).toBeVisible()
    expect(screen.queryByText(en.probes.enroll.step3.waiting)).toBeNull()
  })

  it('says the probe is out of reach without probe.read', async () => {
    await changeLanguage('en')
    server.use(
      http.get('/api/v1/auth/state', () => HttpResponse.json({
        authenticated: true, setup_required: false, dev_auth: false,
        principal: {
          user_id: 'U2', username: 'auditor', display_name: 'auditor', roles: ['auditor'],
          permissions: ['job.read'], locale: 'en', is_development: false,
          must_change_password: false,
        },
      })),
      http.get('/api/v1/probes', () => HttpResponse.json([], { status: 403 })),
    )
    wrap(job({}))
    expect(await screen.findByText(en.probes.enroll.step3.noProbeAccess)).toBeVisible()
    expect(screen.queryByRole('link', { name: 'To the probe list' })).toBeNull()
    expect(screen.queryByRole('button', { name: en.common.retry })).toBeNull()
  })

  it('points a finished rollout at PRTG and renders its outcome', async () => {
    await changeLanguage('en')
    wrap(
      job({
        type: 'sensor.deploy',
        target_type: 'deployment',
        target_id: 'D1',
        target_label: 'wlan-auth → 2 probe(s)',
        result: {
          sensor: 'wlan-auth',
          version: '6',
          succeeded: ['mpp-berlin'],
          // The shape the worker really writes. A bare name here once hid that
          // the page rendered this object as a React child and crashed.
          failed: [
            { probe: 'mpp-hamburg', code: 'probe.unreachable', details: 'timed out' },
          ],
          dry_run: false,
        },
      }),
    )

    expect(await screen.findByText('The sensor is on the probes')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'To the sensor' })).toHaveAttribute(
      'href',
      '/sensors/wlan-auth',
    )
    // The outcome is rendered, not dumped: one probe per line, not a JSON blob.
    expect(screen.getByText('1 probe succeeded')).toBeInTheDocument()
    expect(screen.getByText('1 probe failed')).toBeInTheDocument()
    expect(screen.getByText('mpp-hamburg')).toBeInTheDocument()
    expect(
      screen.getByText('The probe "mpp-hamburg" did not answer over the management channel.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/"succeeded"/)).not.toBeInTheDocument()
  })

  it('still lists a failed probe recorded by name only', async () => {
    await changeLanguage('en')
    wrap(
      job({
        type: 'sensor.deploy',
        target_type: 'deployment',
        target_id: 'D1',
        target_label: 'wlan-auth → 1 probe(s)',
        result: { sensor: 'wlan-auth', succeeded: [], failed: ['mpp-hamburg'], dry_run: false },
      }),
    )

    expect(await screen.findByText('1 probe failed')).toBeInTheDocument()
    expect(screen.getByText('mpp-hamburg')).toBeInTheDocument()
  })

  it('marks a dry run as one instead of celebrating it', async () => {
    await changeLanguage('en')
    wrap(
      job({
        type: 'sensor.deploy',
        target_type: 'deployment',
        target_id: 'D1',
        target_label: 'wlan-auth → 2 probe(s)',
        result: { sensor: 'wlan-auth', succeeded: [], failed: [], dry_run: true },
      }),
    )

    expect(await screen.findByText('That was a dry run')).toBeInTheDocument()
    expect(screen.queryByText('The sensor is on the probes')).not.toBeInTheDocument()
  })

  it('keeps the raw result reachable for job types without a renderer', async () => {
    await changeLanguage('en')
    wrap(
      job({
        type: 'system.backup',
        target_type: null,
        target_id: null,
        target_label: null,
        result: { archive: 'backup-2026.tar.gz' },
      }),
    )

    expect(await screen.findByText('Raw result')).toBeInTheDocument()
  })

  it('asks for the foreign password again instead of retrying without it', async () => {
    await changeLanguage('en')
    wrap(
      job({
        type: 'iperf.update_foreign_credentials',
        status: 'partially_successful',
        target_type: 'iperf_endpoint',
        target_id: 'provider',
        target_label: 'provider → 2 probe(s)',
        error_code: 'job.partial_failure',
        error_params: { failed: 1 },
      }),
    )

    expect(
      await screen.findByRole('link', { name: 'Enter password again' }),
    ).toHaveAttribute('href', '/infrastructure/iperf/provider')
    expect(screen.queryByRole('button', { name: 'Run again' })).not.toBeInTheDocument()
  })

  it('does not ask for the foreign password again after a successful update', async () => {
    await changeLanguage('en')
    wrap(
      job({
        type: 'iperf.update_foreign_credentials',
        target_type: 'iperf_endpoint',
        target_id: 'provider',
        target_label: 'provider → 2 probe(s)',
      }),
    )

    expect(await screen.findByText('iperf.update_foreign_credentials')).toBeInTheDocument()
    expect(
      screen.queryByRole('link', { name: 'Enter password again' }),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Run again' })).not.toBeInTheDocument()
  })
})
