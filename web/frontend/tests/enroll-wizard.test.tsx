import { FIELD } from './field-query'
import { QueryClient } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { keys } from '@/api/hooks'
import { EnrollWizard } from '@/features/probes/EnrollWizard'
import { changeLanguage } from '@/i18n'

/**
 * What the wizard has to get right is not layout, it is the order of events:
 * a name the server would reject must not become an invitation, the command
 * has to be the one the operator is meant to paste, and the page has to move
 * on by itself when the host reports in.
 */

const INVITATION = {
  id: '01ABC',
  kind: 'probe',
  nats_username: 'mpp-berlin',
  probe_name: 'berlin',
  expected_host: '192.0.2.10',
  expires_at: new Date(Date.now() + 3_600_000).toISOString(),
  created_by_name: 'admin',
  redeemed_at: null,
  revoked_at: null,
  source_ip: null,
  job_id: null,
}

const ISSUED = {
  ...INVITATION,
  token: 'a-token',
  command: 'curl -fsSL http://nats.example.test/nats-ca.pem -o /tmp/ca.pem && …',
  setup_steps: [] as unknown[],
  ca_sha256: 'e7b40c61ca52b201eb3a6b7d57083067283d42a9265c828cebea574796df35a2',
  ca_fingerprint: 'ab'.repeat(32),
}

/** What a tunnel enrollment adds: two commands before the one-liner. */
const TUNNEL_STEPS = [
  { key: 'install_wireguard', command: 'sudo apt-get install -y wireguard-tools' },
  {
    key: 'build_tunnel',
    command: "sudo sh -c 'set -e\numask 077\nip link add prtgnats0 …'",
    carries_secret: true,
  },
]

/**
 * The server's view of the one invitation, which is not the open list.
 *
 * The callback redeems the invitation and writes its job id in one request:
 * the record leaves the open list exactly when it gains the job. So the
 * handlers below keep the two apart - a redeemed invitation is readable by id
 * and absent from the list, the way the API actually behaves.
 */
let invitation: Record<string, unknown> | null = null
let openInvitations: unknown[] = []
let createdBodies: Record<string, unknown>[] = []
let overlay: Record<string, unknown> = { enabled: false, peers: [] }
/** Set where a test needs the invitation to come back with setup steps. */
let issuedOverride: Record<string, unknown> | null = null

const server = setupServer(
  // The wizard now refuses to render its form without probe.create - the
  // route is reachable by URL, and a form that 403s on submit is the worse
  // version of no.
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
        permissions: [
          'probe.read', 'probe.create', 'job.read', 'job.retry', 'probe.update',
          'credential.read', 'deployment.create',
        ],
        locale: 'en',
        is_development: false,
        must_change_password: false,
      },
    }),
  ),
  http.get('/api/v1/credentials', () =>
    HttpResponse.json([
      {
        username: 'prtg-nats',
        is_shared: true,
        has_auth_entry: true,
        probe_enrolled: false,
      },
    ]),
  ),
  http.get('/api/v1/probes', () =>
    HttpResponse.json([
      {
        id: 'P1',
        nats_username: 'mpp-hamburg',
        display_name: null,
        host: '192.0.2.10',
        probe_name: 'hamburg',
        status: 'healthy',
        service: 'active',
        package_version: '3.10.0-1',
        ca_state: 'ok',
        nats_connection: 'connected',
        sensor_count: 0,
        deviation_count: 0,
        observed_at: null,
        stale: false,
        running_job_id: null,
        error_code: null,
      },
    ]),
  ),
  http.get('/api/v1/probes/enrollment/tokens', () =>
    HttpResponse.json(openInvitations),
  ),
  http.get('/api/v1/probes/enrollment/tokens/:id', () =>
    invitation === null
      ? HttpResponse.json(
          { error: { code: 'enrollment.token_invalid' } },
          { status: 404 },
        )
      : HttpResponse.json(invitation),
  ),
  http.post('/api/v1/probes/enrollment/tokens', async ({ request }) => {
    createdBodies.push((await request.json()) as Record<string, unknown>)
    invitation = { ...INVITATION }
    openInvitations = [INVITATION]
    return HttpResponse.json(issuedOverride ?? ISSUED, { status: 201 })
  }),
  http.get('/api/v1/jobs/:id', ({ params }) =>
    HttpResponse.json({
      id: params.id,
      type: 'probe.enroll',
      status: 'running',
      steps: [{ name: 'pin_host_key', status: 'succeeded' }],
      created_at: new Date().toISOString(),
    }),
  ),
  http.get('/api/v1/jobs/:id/log', () => HttpResponse.json([])),
  http.get('/api/v1/overlay', () => HttpResponse.json(overlay)),
)

beforeAll(() => {
  server.listen({ onUnhandledRequest: 'bypass' })
})
afterEach(() => {
  server.resetHandlers()
  invitation = null
  openInvitations = []
  createdBodies = []
  overlay = { enabled: false, peers: [] }
  issuedOverride = null
})
afterAll(() => server.close())

function wrap(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <AppProviders client={client}>
      <MemoryRouter>
        <EnrollWizard />
      </MemoryRouter>
    </AppProviders>,
  )
}

describe('EnrollWizard', () => {
  it('refuses a probe name the server would reject, without asking it', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByText(/more options/i))
    await user.type(screen.getByLabelText(/different name in prtg/i, FIELD), 'Testprobe 191')

    // The space is the whole point: on a real installation this reached the
    // job and failed after five successful steps.
    expect(await screen.findByText(/and no spaces/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /create the command/i })).toBeDisabled()
    expect(createdBodies).toHaveLength(0)
  })

  it('shows the command and the fingerprint once an invitation exists', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))

    expect(await screen.findByText(ISSUED.command)).toBeInTheDocument()
    expect(screen.getByText(ISSUED.ca_fingerprint)).toBeInTheDocument()
    expect(screen.getByText(/waiting for the probe/i)).toBeInTheDocument()
    expect(createdBodies[0]).toMatchObject({ nats_username: 'mpp-berlin' })
  })

  it('moves on by itself when the host reports in', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))
    await screen.findByText(/waiting for the probe/i)

    // The host ran the command: the invitation is spent, carries the job it
    // started, and is out of the open list - which is where the wizard used
    // to look, and why this page waited forever on a real installation.
    invitation = {
      ...INVITATION,
      redeemed_at: new Date().toISOString(),
      job_id: 'JOB1',
    }
    openInvitations = []

    await waitFor(
      () => expect(screen.getByText(/the platform takes over/i)).toBeInTheDocument(),
      { timeout: 6000 },
    )
  })

  it('stops waiting once the invitation can no longer be used', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))
    await screen.findByText(/waiting for the probe/i)

    // Cancelled from somewhere else - a second operator, a second tab. The
    // command on screen would be refused, so a spinner is the wrong thing to
    // keep showing.
    invitation = { ...INVITATION, revoked_at: new Date().toISOString() }
    openInvitations = []

    await waitFor(
      () =>
        expect(screen.getByText(/no longer be used/i)).toBeInTheDocument(),
      { timeout: 6000 },
    )
    expect(screen.queryByText(/waiting for the probe/i)).not.toBeInTheDocument()
  })

  it('warns that the command is a secret', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))

    expect(await screen.findByText(/treat the command as a secret/i)).toBeInTheDocument()
  })

  it('asks for one name and uses it for PRTG too', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))
    await screen.findByText(ISSUED.command)

    // The account, the probe here and the probe in PRTG used to be three
    // fields. The address is not asked for at all any more: the probe reports
    // where it calls from, and ADR 0011 keeps it current after that.
    expect(createdBodies[0]).toMatchObject({
      nats_username: 'mpp-berlin',
      probe_name: 'mpp-berlin',
      expected_host: null,
    })
    expect(screen.queryByPlaceholderText('probe.example.com')).not.toBeInTheDocument()
  })

  it('takes a different PRTG name only where one is given', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByText(/more options/i))
    await user.type(screen.getByLabelText(/different name in prtg/i, FIELD), 'berlin-office')
    await user.click(screen.getByRole('button', { name: /create the command/i }))
    await screen.findByText(ISSUED.command)

    expect(createdBodies[0]).toMatchObject({ probe_name: 'berlin-office' })
  })

  async function reachTheEnd(user: ReturnType<typeof userEvent.setup>) {
    server.use(
      http.get('/api/v1/jobs/:id', ({ params }) =>
        HttpResponse.json({
          id: params.id,
          type: 'probe.enroll',
          status: 'successful',
          steps: [{ name: 'pin_host_key', status: 'succeeded' }],
          created_at: new Date().toISOString(),
        }),
      ),
    )
    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))
    await screen.findByText(/waiting for the probe/i)

    invitation = {
      ...INVITATION,
      redeemed_at: new Date().toISOString(),
      job_id: 'JOB1',
    }
    openInvitations = []
    await screen.findByText(/the probe is enrolled/i, {}, { timeout: 6000 })
  }

  it('waits for the right account and follows PRTG approval without a manual mark', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    wrap(client)

    await reachTheEnd(user)
    expect(screen.getByText(/not in the list yet/)).toBeVisible()
    expect(screen.getByRole('link', { name: 'To the probe list' })).toHaveAttribute('href', '/probes')
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Deploy a sensor' })).toBeNull()

    let state = 'pending_approval'
    server.use(http.get('/api/v1/probes', () => HttpResponse.json([{
      id: 'P9', nats_username: 'mpp-berlin', package_version: '4.3.0', status: 'healthy',
      prtg_registered: true, prtg: { source: 'api', state, object_id: '2045' },
    }])))
    await act(() => client.refetchQueries({ queryKey: keys.probes }))
    expect(await screen.findByText('Pending approval')).toBeVisible()
    expect(screen.getByText(/Approve the probe/)).toBeVisible()
    expect(screen.queryByText(/access key/i)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Mark as registered' })).toBeNull()
    state = 'connected'
    await act(() => client.refetchQueries({ queryKey: keys.probes }))
    expect(await screen.findByText('Connected')).toBeVisible()
    expect(screen.queryByText(/Approve the probe/)).toBeNull()
    expect(screen.getByRole('link', { name: 'Open the probe' })).toHaveAttribute('href', '/probes/P9')
    expect(screen.getByRole('link', { name: 'Deploy a sensor' })).toHaveAttribute('href', '/probes/P9?tab=sensors')
  })

  it('reveals only on confirmation and records manual registration in the wizard', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    let reveals = 0
    let registered = false
    const summary = () => ({
      id: 'P9',
      nats_username: 'mpp-berlin',
      probe_name: 'berlin',
      status: 'healthy',
      package_version: '3.10.0-1',
      prtg: { source: 'manual', state: registered ? 'registered' : 'not_registered' },
    })
    const detail = () => ({
      summary: summary(), prtg: summary().prtg, inventory: { access_key_present: true },
    })
    server.use(
      http.get('/api/v1/probes', () => HttpResponse.json([summary()])),
      http.get('/api/v1/probes/P9', () => HttpResponse.json(detail())),
      http.get('/api/v1/probes/P9/access-key', () => {
        reveals++
        return HttpResponse.json({ nats_username: 'mpp-berlin', access_key: 'demo-berlin' })
      }),
      http.patch('/api/v1/probes/P9', async ({ request }) => {
        const body = await request.json() as { prtg_registered: boolean }
        registered = body.prtg_registered
        return HttpResponse.json(detail())
      }),
    )
    wrap()

    await reachTheEnd(user)

    expect(await screen.findByText(/Probe Connection Settings > Access Keys/)).toBeVisible()
    await user.click(await screen.findByRole('button', { name: 'Reveal' }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText(/recorded in the audit trail/)).toBeVisible()
    expect(reveals).toBe(0)
    await user.click(dialog.getByRole('button', { name: 'Show the access key' }))
    expect(await dialog.findByText('demo-berlin')).toBeVisible()
    expect(reveals).toBe(1)
    await user.click(dialog.getByRole('button', { name: 'Close' }))
    expect(screen.queryByText('demo-berlin')).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Mark as registered' }))
    expect(await screen.findByText('Registered')).toBeVisible()
    expect(screen.getByRole('link', { name: 'Open the job' })).toHaveAttribute('href', '/jobs/JOB1')
    expect(reveals).toBe(1)
  })

  it('shows the cause and the recommended action when the job fails', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    server.use(
      http.get('/api/v1/jobs/:id', ({ params }) =>
        HttpResponse.json({
          id: params.id,
          type: 'probe.enroll',
          status: 'failed',
          steps: [{ name: 'verify_access', status: 'failed' }],
          error_code: 'probe.package_missing',
          error_params: {},
          error_details: 'apt reported: unable to locate package prtgmpprobe',
          current_step: 'verify_access',
          created_at: new Date().toISOString(),
        }),
      ),
    )
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByRole('button', { name: /create the command/i }))
    await screen.findByText(/waiting for the probe/i)
    invitation = {
      ...INVITATION,
      redeemed_at: new Date().toISOString(),
      job_id: 'JOB1',
    }
    openInvitations = []

    // The full panel, not the thin banner: cause and action are written for
    // exactly this code, and this is the moment they are needed.
    expect(
      await screen.findByText(/likely cause/i, {}, { timeout: 6000 }),
    ).toBeInTheDocument()
    expect(screen.getByText(/what to do/i)).toBeInTheDocument()
  }, 10_000)

  it('lists an open invitation, and reissues it as a fresh one', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    openInvitations = [INVITATION]
    let revoked = 0
    server.use(
      http.delete('/api/v1/probes/enrollment/tokens/:id', () => {
        revoked += 1
        openInvitations = []
        return new HttpResponse(null, { status: 204 })
      }),
    )
    wrap()

    // The invitation is out; a closed tab used to mean nobody remembered it.
    expect(await screen.findByText('Open invitations')).toBeInTheDocument()
    expect(
      screen.getByText(/The command was only visible when it was issued/),
    ).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Reissue' }))

    // Withdrawn first, then the same request again - and the new command is
    // on screen without retyping anything.
    expect(await screen.findByText(ISSUED.command)).toBeInTheDocument()
    expect(revoked).toBe(1)
    expect(createdBodies[0]).toMatchObject({ nats_username: 'mpp-berlin' })
  })

  it('sends the chosen validity along', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(screen.getByText(/more options/i))
    await user.selectOptions(screen.getByLabelText(/valid for/i, FIELD), '240')
    await user.click(screen.getByRole('button', { name: /create the command/i }))

    expect(await screen.findByText(ISSUED.command)).toBeInTheDocument()
    expect(createdBodies[0]).toMatchObject({ ttl_minutes: 240 })
  })

  it('allows enrolling a known probe again, with a warning instead of a wall', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    server.use(
      http.get('/api/v1/credentials', () =>
        HttpResponse.json([
          {
            username: 'mpp-rebuilt',
            is_shared: false,
            has_auth_entry: true,
            probe_enrolled: true,
          },
        ]),
      ),
    )
    wrap()

    // The interface used to recommend re-enrollment in one message and refuse
    // it in this form; the server always could.
    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-rebuilt')
    expect(
      await screen.findByText('Enrolling a known probe again'),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: /create the command/i }),
    ).toBeEnabled()
  })

  it('names an account that already exists instead of failing later', async () => {
    await changeLanguage('en')
    const user = userEvent.setup()
    wrap()

    await screen.findByPlaceholderText('mpp-berlin-01')
    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'prtg-nats')

    expect(await screen.findByText(/already exists/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /create the command/i })).toBeDisabled()
  })

  // --- Enrolling over the tunnel -------------------------------------------

  it('does not offer the tunnel option without an overlay', async () => {
    await changeLanguage('en')
    wrap()

    await screen.findByPlaceholderText('mpp-berlin-01')
    // Nothing to enroll over, and the server would refuse the request - so the
    // question is not asked.
    expect(
      screen.queryByLabelText(/cannot reach the platform directly/i, FIELD),
    ).not.toBeInTheDocument()
  })

  it('warns that the script is a secret before it is created', async () => {
    await changeLanguage('en')
    overlay = { enabled: true, peers: [] }
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(
      await screen.findByLabelText(/cannot reach the platform directly/i, FIELD),
    )

    // The script carries the probe's private key in this case, which an
    // ordinary invitation does not. Saying so afterwards would be too late.
    expect(await screen.findByText(/private WireGuard key/i)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /create the command/i }))
    expect(createdBodies[0]).toMatchObject({ overlay_bootstrap: true })
  })

  it('shows a tunnel enrollment as numbered steps, warning only where it belongs', async () => {
    await changeLanguage('en')
    overlay = { enabled: true, peers: [] }
    issuedOverride = { ...ISSUED, setup_steps: TUNNEL_STEPS }
    const user = userEvent.setup()
    wrap()

    await user.type(await screen.findByPlaceholderText('mpp-berlin-01'), 'mpp-berlin')
    await user.click(
      await screen.findByLabelText(/cannot reach the platform directly/i, FIELD),
    )
    await user.click(screen.getByRole('button', { name: /create the command/i }))

    // Three headings in the order they have to be run - the tunnel cannot be
    // built by the script that is fetched over it.
    expect(await screen.findByText(/Provide WireGuard/i)).toBeInTheDocument()
    expect(screen.getByText(/Build the tunnel/i)).toBeInTheDocument()
    expect(screen.getByText(/Start the enrollment/i)).toBeInTheDocument()

    // The key warning sits on the one command that carries a key, not over
    // the whole page.
    const warnings = screen.getAllByText(/private WireGuard key/i)
    expect(warnings).toHaveLength(1)
  })
})
