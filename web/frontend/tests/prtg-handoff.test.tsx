import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import type { PrtgStatus } from '@/api/types'
import { AppProviders } from '@/app/providers'
import { EnrollmentResult, PrtgHandoff } from '@/features/probes/PrtgHandoff'
import { changeLanguage } from '@/i18n'
import en from '@/i18n/locales/en.json'
import { prtgStatus } from './fixtures/prtg'

/**
 * The result of a finished enrollment, right after the job: the probe has
 * not been observed yet, so it is "pending" and reports no package. The job
 * itself has already proven a 3.x package, and the handoff has to read that
 * instead of the empty version.
 */

const ALL = ['probe.read', 'probe.update', 'credential.read', 'deployment.create']
let permissions = ALL
let detailRequests = 0
let probesResponse: () => Response = () => HttpResponse.json([summary()])
let keyPresent = true
let reportedToken: string | null = null

function summary(overrides: Record<string, unknown> = {}) {
  return {
    id: 'P9',
    nats_username: 'mpp-berlin',
    display_name: null,
    host: '192.0.2.10',
    probe_name: 'berlin',
    status: 'pending',
    service: 'unknown',
    package_version: null,
    ca_state: 'unknown',
    nats_connection: 'unknown',
    sensor_count: 0,
    deviation_count: 0,
    observed_at: null,
    stale: false,
    running_job_id: null,
    error_code: null,
    helper_version: null,
    helper_outdated: false,
    prtg_registered: false,
    managed_over_tunnel: false,
    prtg: prtgStatus({ state: 'not_registered' }),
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
        roles: ['operator'],
        permissions,
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/probes', () => probesResponse()),
  http.get('/api/v1/probes/P9', () => {
    detailRequests++
    return HttpResponse.json({
      summary: summary(),
      inventory: { access_key_present: keyPresent },
      observed: reportedToken === null ? null : { prtg_identity: reportedToken },
    })
  }),
  http.get('/api/v1/probes/P9/prtg-name', () =>
    HttpResponse.json({ state: 'ok', name_in_prtg: 'Berlin Office' }),
  ),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => {
  server.resetHandlers()
  permissions = ALL
  detailRequests = 0
  keyPresent = true
  reportedToken = null
  probesResponse = () => HttpResponse.json([summary()])
})
afterAll(() => server.close())

function wrap(major?: number) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter>
        <EnrollmentResult account="mpp-berlin" jobId="JOB1" major={major} />
      </MemoryRouter>
    </AppProviders>,
  )
}

function respondWith(prtg: PrtgStatus, overrides: Record<string, unknown> = {}) {
  probesResponse = () => HttpResponse.json([summary({ prtg, ...overrides })])
}

const tokenHint = /Access Tokens/

describe('the handoff right after enrollment', () => {
  it('treats a pending probe without a version as 3.x and offers manual confirmation', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    expect(await screen.findByText('Hidden')).toBeVisible()
    expect(screen.getByText(/Probe Connection Settings > Access Keys/)).toBeVisible()
    expect(screen.queryByText(tokenHint)).toBeNull()
    expect(screen.getByRole('button', { name: 'Mark as registered' })).toBeEnabled()

    // The dialog is titled like the probe's own page: the name PRTG uses.
    await user.click(screen.getByRole('button', { name: 'Reveal' }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(
      dialog.getByRole('heading', { name: 'PRTG access key for Berlin Office' }),
    ).toBeVisible()
  })

  it('says so when the probe has no access key', async () => {
    await changeLanguage('en')
    keyPresent = false
    wrap()
    expect(await screen.findByText('None')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
  })

  it('does not offer a manual confirmation when PRTG is read over the API', async () => {
    await changeLanguage('en')
    respondWith(prtgStatus({ source: 'api', state: 'not_found' }))
    wrap()
    expect(await screen.findByText('Not found')).toBeVisible()
    expect(screen.getByText(/Probe Connection Settings > Access Keys/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Mark as registered' })).toBeNull()
  })

  it('trusts a version observed since then over the enrollment', async () => {
    await changeLanguage('en')
    respondWith(prtgStatus({ state: 'not_registered' }), { package_version: '4.3.0' })
    wrap()
    expect(await screen.findByText(tokenHint)).toBeVisible()
    expect(screen.queryByText(en.probes.accessKey)).toBeNull()
    // The detail is read for the token the probe reports, not for the key.
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
  })

  it.each(['unreachable', 'rejected'] as const)(
    'shows a %s PRTG reading as dated, without hints that depend on it',
    async (attempt) => {
      await changeLanguage('en')
      respondWith(
        prtgStatus({
          source: 'api',
          state: 'not_found',
          checked_at: '2026-12-15T10:00:00Z',
          last_attempt: attempt,
        }),
      )
      wrap()
      expect(await screen.findByText(new RegExp(en.probes.prtgName.reasons[attempt]))).toBeVisible()
      expect(screen.queryByText(/Probe Connection Settings > Access Keys/)).toBeNull()
    },
  )

  it('shows a stale reading as dated', async () => {
    await changeLanguage('en')
    respondWith(
      prtgStatus({
        source: 'api',
        state: 'connected',
        checked_at: '2026-12-15T10:00:00Z',
        stale: true,
      }),
    )
    wrap()
    expect(await screen.findByText(/Last checked/)).toBeVisible()
    // Dated means no green light, so no push to deploy either.
    expect(screen.getByRole('link', { name: 'Deploy a sensor' })).not.toHaveClass('bg-accent')
  })

  it('keeps the key out of reach without credential.read', async () => {
    await changeLanguage('en')
    permissions = ['probe.read', 'probe.update']
    wrap()
    expect(await screen.findByText('Not registered')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
    expect(screen.queryByText('Hidden')).toBeNull()
    expect(detailRequests).toBe(0)
  })

  it('cannot confirm the registration without probe.update', async () => {
    await changeLanguage('en')
    permissions = ['probe.read', 'credential.read']
    wrap()
    expect(await screen.findByText('Hidden')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Mark as registered' })).toBeNull()
  })
})

describe('the handoff right after a 4.x enrollment', () => {
  const token = `11111111-2222-3333-4444-555555555555:${'K'.repeat(52)}`

  // The probe has not been observed yet, so it reports no version. The job
  // installed 4.x, and nothing on the screen may fall back to the 3.x key.
  it('reads the generation from the job while the probe reports no version', async () => {
    await changeLanguage('en')
    wrap(4)
    expect(await screen.findByText(tokenHint)).toBeVisible()
    expect(screen.queryByText(en.probes.accessKey)).toBeNull()
    expect(screen.queryByText(/Probe Connection Settings > Access Keys/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
  })

  it('shows the token the probe reported, without credential.read', async () => {
    await changeLanguage('en')
    permissions = ['probe.read', 'probe.update']
    reportedToken = token
    wrap(4)
    expect(await screen.findByText(token)).toBeVisible()
    expect(screen.getByText(en.probes.accessToken)).toBeVisible()
    expect(detailRequests).toBeGreaterThan(0)
  })

  it('still trusts a version observed since then', async () => {
    await changeLanguage('en')
    respondWith(prtgStatus({ state: 'not_registered' }), { package_version: '3.10.0-1' })
    wrap(4)
    expect(await screen.findByText('Hidden')).toBeVisible()
    expect(screen.queryByText(tokenHint)).toBeNull()
  })
})

describe('when the fleet listing does not answer', () => {
  it('says the list is closed to the user instead of waiting for it', async () => {
    await changeLanguage('en')
    permissions = ['credential.read']
    wrap()
    expect(await screen.findByText(en.probes.enroll.step3.noProbeAccess)).toBeVisible()
    expect(screen.queryByText(en.probes.enroll.step3.waiting)).toBeNull()
    expect(screen.queryByRole('link', { name: 'To the probe list' })).toBeNull()
    expect(screen.getByRole('link', { name: 'Open the job' })).toBeVisible()
  })

  it('shows a refused listing as an error with a retry', async () => {
    await changeLanguage('en')
    let calls = 0
    probesResponse = () => {
      calls++
      return calls === 1
        ? HttpResponse.json(
            { error: { code: 'auth.permission_denied', params: { permission: 'probe.read' } } },
            { status: 403 },
          )
        : HttpResponse.json([summary()])
    }
    const user = userEvent.setup()
    wrap()
    const retry = await screen.findByRole('button', { name: en.common.retry })
    expect(screen.queryByText(en.probes.enroll.step3.waiting)).toBeNull()
    await user.click(retry)
    expect(await screen.findByText('Hidden')).toBeVisible()
  })

  it('says it is looking while the listing loads', async () => {
    await changeLanguage('en')
    probesResponse = () => new Promise<Response>(() => {}) as unknown as Response
    wrap()
    expect(await screen.findByRole('status')).toHaveTextContent(
      en.probes.enroll.step3.loading,
    )
  })

  it('waits only when the listing answered without the probe', async () => {
    await changeLanguage('en')
    probesResponse = () => HttpResponse.json([])
    wrap()
    expect(await screen.findByText(en.probes.enroll.step3.waiting)).toBeVisible()
  })
})

describe('the handoff on the page of a 4.x probe', () => {
  const token = `11111111-2222-3333-4444-555555555555:${'K'.repeat(52)}`

  function wrapHandoff(accessToken: string | null) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <AppProviders client={client}>
        <MemoryRouter>
          <dl>
            <PrtgHandoff
              probe={summary({ package_version: '4.3.0-1' }) as never}
              accessKeyPresent
              accessToken={accessToken}
            />
          </dl>
        </MemoryRouter>
      </AppProviders>,
    )
  }

  it('shows the access token to enter in PRTG, without a reveal', async () => {
    await changeLanguage('en')
    // Nobody needs credential.read for it: the token holds no secret.
    permissions = ['probe.read']
    wrapHandoff(token)
    expect(await screen.findByText(token)).toBeVisible()
    expect(screen.getByText(en.probes.accessToken)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Copy' })).toBeEnabled()
    expect(screen.queryByText(en.probes.accessKey)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
  })

  it('leaves the row out while the probe has not reported one', async () => {
    await changeLanguage('en')
    wrapHandoff(null)
    expect(await screen.findByText('Not registered')).toBeVisible()
    expect(screen.queryByText(en.probes.accessToken)).toBeNull()
  })
})
