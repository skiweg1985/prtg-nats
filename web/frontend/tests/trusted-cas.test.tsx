import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import type { ProbeDetail, ProbeTrustedCa, TrustedCa } from '@/api/types'
import { AppProviders } from '@/app/providers'
import { TrustedCasSection } from '@/features/infrastructure/TrustedCas'
import { ProbeTrustedCasCard } from '@/features/probes/ProbeTrustedCasCard'
import { changeLanguage } from '@/i18n'

/**
 * Trusting a CA reaches every program on a host, so what the interface sends
 * matters more than how it looks: which probes, which certificates, and never
 * an expired one.
 */

const ROOT = 'a'.repeat(64)
const ISSUING = 'b'.repeat(64)
const OLD = 'c'.repeat(64)

function ca(sha256: string, subject: string, overrides: Partial<TrustedCa> = {}): TrustedCa {
  return {
    sha256,
    subject,
    issuer: 'CN=Example Root',
    not_before: '2026-01-01T00:00:00Z',
    not_after: '2036-01-01T00:00:00Z',
    status: 'valid',
    probes: [],
    for_new_probes: false,
    ...overrides,
  }
}

let permissions: string[]
let stored: TrustedCa[]
let sent: { path: string; body: unknown }[]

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
        permissions,
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/trusted-cas', () => HttpResponse.json(stored)),
  http.get('/api/v1/probes', () =>
    HttpResponse.json(
      ['mpp-berlin-01', 'mpp-kiel-01'].map((name, index) => ({
        id: `P${index + 1}`,
        nats_username: name,
        display_name: name,
      })),
    ),
  ),
  http.post('/api/v1/trusted-cas', async ({ request }) => {
    sent.push({ path: 'upload', body: await request.json() })
    return HttpResponse.json(
      {
        error: {
          code: 'trusted_ca.private_key',
          message_key: 'errors.trusted_ca.private_key',
          params: {},
          details: null,
          correlation_id: 'C1',
        },
      },
      { status: 422 },
    )
  }),
  http.patch('/api/v1/trusted-cas/:sha256', async ({ request, params }) => {
    sent.push({ path: `update ${String(params.sha256)}`, body: await request.json() })
    stored = stored.map((entry) => ({ ...entry, for_new_probes: true }))
    return new HttpResponse(null, { status: 204 })
  }),
  http.post('/api/v1/probes/actions/trusted-cas', async ({ request }) => {
    sent.push({ path: 'change', body: await request.json() })
    return HttpResponse.json({ job_id: 'J1' }, { status: 202 })
  }),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
beforeEach(async () => {
  await changeLanguage('en')
  permissions = ['certificate.read', 'certificate.trust', 'probe.read', 'probe.update']
  stored = [ca(ROOT, 'CN=Example Root', { probes: ['mpp-berlin-01'] })]
  sent = []
})
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function Location() {
  return <p>at {useLocation().pathname}</p>
}

function wrap(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AppProviders client={client}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={page} />
          <Route path="*" element={<Location />} />
        </Routes>
      </MemoryRouter>
    </AppProviders>,
  )
}

describe('the trusted CAs of the installation', () => {
  it('rolls the chosen CAs out only where one of them is not assigned yet', async () => {
    const user = userEvent.setup()
    stored.push(ca(OLD, 'CN=Retired Root', { status: 'expired', probes: ['mpp-berlin-01'] }))
    wrap(<TrustedCasSection />)

    await screen.findByText('CN=Retired Root')
    await user.click(screen.getByRole('checkbox', { name: /Example Root/ }))
    await user.click(screen.getByRole('checkbox', { name: /Retired Root/ }))
    await user.click(screen.getByRole('button', { name: 'Choose probes' }))

    const dialog = await screen.findByRole('dialog')
    await user.click(await within(dialog).findByRole('checkbox', { name: 'All probes' }))
    // Berlin holds both already, Kiel holds neither.
    expect(within(dialog).getByRole('button', { name: 'Remove from 1' })).toBeEnabled()
    await user.click(within(dialog).getByRole('button', { name: 'Deploy to 1' }))

    expect(await screen.findByText('at /jobs/J1')).toBeInTheDocument()
    // The expired one is never sent for assignment.
    expect(sent).toEqual([
      { path: 'change', body: { probe_ids: ['P2'], assign: [ROOT], unassign: [] } },
    ])
  })

  it('takes a CA off the probes that hold it', async () => {
    const user = userEvent.setup()
    wrap(<TrustedCasSection />)

    await user.click(
      await screen.findByRole('button', { name: 'CN=Example Root: on 1 probe' }),
    )
    const dialog = await screen.findByRole('dialog')
    await user.click(await within(dialog).findByRole('checkbox', { name: 'All probes' }))
    await user.click(within(dialog).getByRole('button', { name: 'Remove from 1' }))

    expect(await screen.findByText('at /jobs/J1')).toBeInTheDocument()
    expect(sent).toEqual([
      { path: 'change', body: { probe_ids: ['P1'], assign: [], unassign: [ROOT] } },
    ])
  })

  it('uploads the file as it is and says when it holds a private key', async () => {
    const user = userEvent.setup()
    wrap(<TrustedCasSection />)

    await user.click(await screen.findByRole('button', { name: 'Add CA' }))
    const dialog = await screen.findByRole('dialog')
    await user.upload(
      within(dialog).getByLabelText('Certificate file'),
      new File(['content'], 'ca.pem'),
    )
    await within(dialog).findByText('ca.pem')
    await user.click(within(dialog).getByRole('button', { name: 'Add CA' }))

    expect(
      await within(dialog).findByText('The file holds a private key and was not stored.'),
    ).toBeInTheDocument()
    expect(sent).toEqual([{ path: 'upload', body: { content_base64: btoa('content') } }])
  })

  it('marks a CA for the probes that are enrolled from now on', async () => {
    const user = userEvent.setup()
    wrap(<TrustedCasSection />)

    await user.click(await screen.findByRole('button', { name: 'More actions' }))
    await user.click(
      screen.getByRole('menuitem', { name: 'Assign to new probes automatically' }),
    )

    expect(await screen.findByText('Automatic')).toBeInTheDocument()
    expect(sent).toEqual([{ path: `update ${ROOT}`, body: { for_new_probes: true } }])
  })

  it('offers nothing to change without the permissions', async () => {
    permissions = ['certificate.read', 'probe.read']
    wrap(<TrustedCasSection />)

    expect(await screen.findByText('Trusted CAs')).toBeInTheDocument()
    await screen.findByRole('button', { name: 'CN=Example Root: on 1 probe' })
    expect(screen.queryByRole('button', { name: 'Add CA' })).not.toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })
})

describe('the trusted CAs of one probe', () => {
  const row = (sha256: string, overrides: Partial<ProbeTrustedCa> = {}): ProbeTrustedCa => ({
    sha256,
    state: 'installed',
    subject: 'CN=Example Root',
    not_after: '2036-01-01T00:00:00Z',
    ...overrides,
  })
  const card = (rows: ProbeTrustedCa[]) => (
    <ProbeTrustedCasCard
      detail={{ summary: { id: 'P1' }, trusted_cas: rows } as unknown as ProbeDetail}
    />
  )

  it('stays away while the installation does not use them', async () => {
    stored = []
    wrap(
      <>
        {card([])}
        <p>rest of the page</p>
      </>,
    )
    await screen.findByText('rest of the page')
    expect(screen.queryByText('Trusted CAs')).not.toBeInTheDocument()
  })

  it('says per CA what is there, what is missing and what does not belong', async () => {
    wrap(
      card([
        row(ROOT),
        row(ISSUING, { state: 'missing', subject: 'CN=Example Issuing' }),
        row(OLD, { state: 'unexpected', subject: null, not_after: null }),
      ]),
    )
    expect(await screen.findByText('Present')).toBeInTheDocument()
    expect(screen.getByText('Missing')).toBeInTheDocument()
    expect(screen.getByText('Not assigned')).toBeInTheDocument()
    expect(screen.getByText('CA not on record')).toBeInTheDocument()
  })

  it('sends only what changed', async () => {
    const user = userEvent.setup()
    stored.push(
      ca(ISSUING, 'CN=Example Issuing'),
      ca(OLD, 'CN=Retired Root', { status: 'expired' }),
    )
    wrap(card([row(ROOT)]))

    await user.click(await screen.findByRole('button', { name: 'Choose CAs' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Apply' })).toBeDisabled()
    expect(within(dialog).getByRole('checkbox', { name: 'CN=Retired Root' })).toBeDisabled()

    await user.click(within(dialog).getByRole('checkbox', { name: 'CN=Example Root' }))
    await user.click(within(dialog).getByRole('checkbox', { name: 'CN=Example Issuing' }))
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }))

    expect(await screen.findByText('at /jobs/J1')).toBeInTheDocument()
    expect(sent).toEqual([
      { path: 'change', body: { probe_ids: ['P1'], assign: [ISSUING], unassign: [ROOT] } },
    ])
  })

  it('lets a deviation be rolled out again without changing the set', async () => {
    const user = userEvent.setup()
    wrap(card([row(ROOT, { state: 'missing' })]))

    await user.click(await screen.findByRole('button', { name: 'Choose CAs' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }))

    expect(await screen.findByText('at /jobs/J1')).toBeInTheDocument()
    expect(sent).toEqual([
      { path: 'change', body: { probe_ids: ['P1'], assign: [], unassign: [] } },
    ])
  })
})
