import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { AppProviders } from '@/app/providers'
import { UpdatesPage } from '@/features/updates/UpdatesPage'
import { changeLanguage } from '@/i18n'

/**
 * The update page has to survive the thing it starts.
 *
 * Recreating the stack takes the API away for minutes, so every request the
 * page has open fails at once. A page that renders that as an error tells the
 * operator the update broke, at the exact moment it is working - and the
 * obvious reaction to that message, reloading or pressing again, is the worst
 * thing to do while containers are being swapped.
 *
 * What the tests pin down is the honesty of the three readings underneath it:
 * a repository that cannot be reached is never "up to date", a checkout ahead
 * of the running image is its own state, and a dropped connection while a job
 * is being watched is a restart rather than a failure.
 */

const BASE = {
  running_commit: 'aaaaaaaaaaaa1111',
  running_version: '',
  checkout_commit: 'aaaaaaaaaaaa1111',
  checkout_dirty: false,
  channel: 'stable',
  remote_commit: 'aaaaaaaaaaaa1111',
  remote_version: 'v0.1.0',
  branch: 'main',
  state: 'current',
  reachable: true,
  error: '',
  commits: [],
  release_notes: [],
  installed_release_note: null,
  checked_at: '2026-08-27T10:00:00Z',
  last_update_at: null,
  last_update_commit: '',
  last_update_job_id: '',
  checkout_dir: '/opt/prtg-nats-server',
  available: true,
  unavailable_reason: null,
}

let version: Record<string, unknown> = { ...BASE }
let permissions = ['system.read', 'system.update']

const server = setupServer(
  http.get('/api/v1/auth/state', () =>
    HttpResponse.json({
      setup_required: false,
      authenticated: true,
      dev_auth: false,
      principal: {
        id: 'U1',
        username: 'admin',
        role: 'administrator',
        permissions,
      },
    }),
  ),
  http.get('/api/v1/system/capabilities', () =>
    HttpResponse.json({
      docker: true,
      runtime_state: 'complete',
      dev_auth: false,
      stack_update: true,
    }),
  ),
  http.get('/api/v1/system/update', () => HttpResponse.json(version)),
)

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))
afterEach(() => {
  server.resetHandlers()
  version = { ...BASE }
  permissions = ['system.read', 'system.update']
  sessionStorage.clear()
})
afterAll(() => server.close())

function renderPage() {
  return render(
    <AppProviders>
      <MemoryRouter>
        <UpdatesPage />
      </MemoryRouter>
    </AppProviders>,
  )
}

describe('UpdatesPage', () => {
  it('says which commit is running, not just that something is', async () => {
    await changeLanguage('en')
    renderPage()

    expect(await screen.findByText('Up to date')).toBeInTheDocument()
    // All three readings show it, which is the point: running, checkout and
    // branch are separate answers that happen to agree here.
    expect(screen.getAllByText('aaaaaaaaaaaa')).toHaveLength(3)
  })

  it('never reports an unreachable repository as up to date', async () => {
    /**
     * A deploy key that stopped working. Folding this into "current" would
     * leave an installation sitting on an old version, reporting itself
     * healthy, for as long as nobody read the log.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'unreachable',
      reachable: false,
      remote_commit: '',
      error: 'Permission denied (publickey)',
    }
    renderPage()

    expect(await screen.findByText('Repository unreachable')).toBeInTheDocument()
    expect(screen.getByText(/Permission denied/)).toBeInTheDocument()
    expect(screen.queryByText('Up to date')).not.toBeInTheDocument()
  })

  it('offers a rebuild instead of sending the operator to a console', async () => {
    /**
     * The state a `git pull` on the host leaves behind. Everything needed to
     * resolve it is already here - the checkout holds the code, the platform
     * can build and replace - so pointing at a shell was a gap, not a policy.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'rebuild_pending',
      checkout_commit: 'bbbbbbbbbbbb2222',
      remote_commit: 'bbbbbbbbbbbb2222',
    }
    renderPage()

    expect(
      await screen.findByRole('button', { name: 'Rebuild now' }),
    ).toBeEnabled()
  })

  it('tells a pulled-but-unbuilt checkout apart from a current one', async () => {
    /**
     * `git pull` on the host without a rebuild. The checkout matches the
     * branch, so a single version comparison would call this up to date -
     * while the stack still runs the older code.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'rebuild_pending',
      checkout_commit: 'bbbbbbbbbbbb2222',
      remote_commit: 'bbbbbbbbbbbb2222',
    }
    renderPage()

    expect(await screen.findByText('Rebuild pending')).toBeInTheDocument()
    expect(
      screen.getByText(/pulled on this host without rebuilding/),
    ).toBeInTheDocument()
    // And it no longer sends the reader to a console for something the page
    // can do itself.
    expect(screen.queryByText(/prtg-nats update on the host/)).toBeNull()
  })

  it('offers no button while the checkout has uncommitted changes', async () => {
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'update_available',
      checkout_dirty: true,
      remote_commit: 'cccccccccccc3333',
      commits: [{ sha: 'cccccccccccc3333', subject: 'A new sensor', date: '2026-08-26T09:00:00Z' }],
    }
    renderPage()

    const button = await screen.findByRole('button', { name: 'Install the update' })
    expect(button).toBeDisabled()
    expect(screen.getByText(/Commit or discard them/)).toBeInTheDocument()
  })

  it('names what the update would bring in', async () => {
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'update_available',
      remote_commit: 'cccccccccccc3333',
      commits: [
        { sha: 'cccccccccccc3333', subject: 'A new sensor', date: '2026-08-26T09:00:00Z' },
        { sha: 'dddddddddddd4444', subject: 'Fix the lookup', date: '2026-08-25T09:00:00Z' },
      ],
    }
    renderPage()

    expect(await screen.findByText('A new sensor')).toBeInTheDocument()
    expect(screen.getByText('Fix the lookup')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Install the update' }),
    ).toBeEnabled()
  })

  it('asks before it takes the stack down', async () => {
    /**
     * The update recreates every container, the interface included. The
     * button sits beside a commit list; a click there must not be the whole
     * decision.
     */
    await changeLanguage('en')
    const starts: unknown[] = []
    server.use(
      http.post('/api/v1/system/update', async ({ request }) => {
        starts.push(await request.json())
        return HttpResponse.json({ job_id: 'J1' }, { status: 202 })
      }),
    )
    version = {
      ...BASE,
      state: 'update_available',
      remote_commit: 'cccccccccccc3333',
      commits: [
        { sha: 'cccccccccccc3333', subject: 'A new sensor', date: '2026-08-26T09:00:00Z' },
        { sha: 'dddddddddddd4444', subject: 'Fix the lookup', date: '2026-08-25T09:00:00Z' },
      ],
    }
    const user = userEvent.setup()
    renderPage()

    await user.click(await screen.findByRole('button', { name: 'Install the update' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/2 changes will be installed/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(starts).toEqual([])

    await user.click(screen.getByRole('button', { name: 'Install the update' }))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(starts).toEqual([{ mode: 'update' }]))
  })

  it('shows the release notes of what the update brings before it starts', async () => {
    /**
     * A commit list says what changed for whoever wrote it. The changelog says
     * what it means for whoever runs it - and the dialog is where somebody
     * decides whether to take the stack down for it now.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'update_available',
      remote_commit: 'cccccccccccc3333',
      commits: [
        { sha: 'cccccccccccc3333', subject: 'A new sensor', date: '2026-08-26T09:00:00Z' },
      ],
      release_notes: [
        {
          version: '0.3.0',
          title: '0.3.0 - minor release (2027-02-01)',
          body: 'A new page.\n\n- See [the guide](docs/guide.md) or [the site](https://example.test/).',
        },
        { version: '0.2.1', title: '0.2.1 - patch release (2027-01-15)', body: '- A fix.' },
      ],
    }
    const user = userEvent.setup()
    renderPage()

    await user.click(await screen.findByRole('button', { name: 'Install the update' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: 'Release notes' })).toBeInTheDocument()
    expect(within(dialog).getByText('0.3.0 - minor release (2027-02-01)')).toBeInTheDocument()
    expect(within(dialog).getByText('A fix.')).toBeInTheDocument()
    // A path into the repository leads nowhere in this interface.
    expect(within(dialog).queryByRole('link', { name: 'the guide' })).toBeNull()
    expect(within(dialog).getByText('the guide')).toBeInTheDocument()
    expect(within(dialog).getByRole('link', { name: 'the site' })).toHaveAttribute(
      'href',
      'https://example.test/',
    )
    expect(within(dialog).getByText(/1 change will be installed/)).toBeInTheDocument()
  })

  it('keeps the notes of the installed version on the page', async () => {
    /**
     * The dialog that listed them is gone once the update ran. Whoever comes
     * back afterwards still wants to know what came in.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      running_version: 'v0.3.0-2-gaaaaaaa',
      installed_release_note: {
        version: '0.3.0',
        title: '0.3.0 - minor release (2027-02-01)',
        body: '- A new page.',
      },
    }
    const user = userEvent.setup()
    renderPage()

    await user.click(await screen.findByText('Release notes for 0.3.0'))
    expect(screen.getByText('0.3.0 - minor release (2027-02-01)')).toBeVisible()
    expect(screen.getByText('A new page.')).toBeVisible()
  })

  it('explains itself instead of offering a button it cannot honour', async () => {
    /**
     * The bootstrap case: an installation updating *to* the version that
     * introduces this has no updater image yet. A button here would fail on
     * press; the page says which single command fixes it instead.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      available: false,
      unavailable_reason: 'updater_image_missing',
    }
    renderPage()

    expect(
      await screen.findByText(/The updater image does not exist yet/),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Install the update' }),
    ).not.toBeInTheDocument()
  })

  it('keeps asking for the job, so the steps move while it runs', async () => {
    /**
     * The log arrives over the event stream; the step list and the final
     * status come from the job query. Without a poll the log scrolls while
     * the steps sit still, and the run looks stuck on whatever step was
     * current when the page rendered - which is exactly how it looked on the
     * first real update.
     */
    await changeLanguage('en')
    sessionStorage.setItem('prtg-nats:update-job', 'J5')

    let step = 'backup'
    let asked = 0
    server.use(
      http.get('/api/v1/jobs/J5', () => {
        asked += 1
        // The job moves on between two requests. A page that asks once would
        // never learn about it.
        if (asked > 1) step = 'build'
        return HttpResponse.json({
          id: 'J5',
          type: 'stack.update',
          status: 'running',
          current_step: step,
          progress: 50,
          steps: [
            { name: 'backup', status: asked > 1 ? 'succeeded' : 'running', position: 1 },
            { name: 'build', status: asked > 1 ? 'running' : 'pending', position: 2 },
          ],
          target_label: 'dev',
          created_at: '2026-08-28T08:00:00Z',
          started_at: '2026-08-28T08:00:00Z',
          finished_at: null,
          error_code: null,
          error_params: {},
          error_details: null,
          result: null,
          retry_of_job_id: null,
          blocked_reason_key: null,
          blocked_by_job_id: null,
          cancel_requested: false,
          requested_by_username: 'admin',
        })
      }),
      http.get('/api/v1/jobs/J5/log', () => HttpResponse.json([])),
    )

    renderPage()

    // The step list renders every step from the start, pending ones included,
    // so its text proves nothing. What has to be true is that the page keeps
    // asking - that is the thing whose absence made the run look stuck.
    await waitFor(() => expect(asked).toBeGreaterThan(1), { timeout: 8000 })
  }, 15_000)

  it('is usable again once a run has ended', async () => {
    /**
     * A finished job used to leave the page in its running state forever: no
     * check button, no action card, and the reload that would have reset it
     * only fired if the page had noticed an outage first. An update whose
     * restart is quick enough to miss therefore stranded the page.
     */
    await changeLanguage('en')
    sessionStorage.setItem('prtg-nats:update-job', 'J7')
    version = { ...BASE, state: 'update_available', remote_commit: 'ffff0000ffff' }

    server.use(
      http.get('/api/v1/jobs/J7', () =>
        HttpResponse.json({
          id: 'J7',
          type: 'stack.update',
          // Failed rather than successful: a successful one reloads the page,
          // which jsdom cannot do, and the point here is the controls coming
          // back rather than which outcome it was.
          status: 'failed',
          current_step: 'build',
          progress: 100,
          steps: [{ name: 'build', status: 'failed', position: 1 }],
          target_label: 'dev',
          created_at: '2026-08-28T08:00:00Z',
          started_at: '2026-08-28T08:00:00Z',
          finished_at: '2026-08-28T08:05:00Z',
          error_code: 'stack.update_blocked',
          error_params: {},
          error_details: null,
          result: null,
          retry_of_job_id: null,
          blocked_reason_key: null,
          blocked_by_job_id: null,
          cancel_requested: false,
          requested_by_username: 'admin',
        }),
      ),
      http.get('/api/v1/jobs/J7/log', () => HttpResponse.json([])),
    )

    renderPage()

    // The controls are back, and the finished run is still on screen to read.
    expect(await screen.findByRole('button', { name: 'Check now' })).toBeEnabled()
    expect(screen.getByText('Progress')).toBeInTheDocument()
  }, 15_000)

  it('treats the API going away mid-job as a restart, not a failure', { timeout: 20_000 }, async () => {
    /**
     * The heart of it. The job is being watched, the recreate begins, and
     * every request starts failing. The page must switch to waiting and keep
     * knocking on /health - not render the connection error it is getting.
     */
    await changeLanguage('en')
    sessionStorage.setItem('prtg-nats:update-job', 'J1')

    const health = vi.fn(() => HttpResponse.json({ status: 'ok' }))
    server.use(
      // The job request fails the way it does when the container is gone.
      http.get('/api/v1/jobs/J1', () => HttpResponse.error()),
      http.get('/api/v1/jobs/J1/log', () => HttpResponse.error()),
      http.get('/health', health),
    )

    renderPage()

    // The generous timeout is the retry policy, not slowness: a failed request
    // is retried twice with backoff before the page concludes anything. In
    // practice the detached status arrives first and this path is the safety
    // net for a connection that drops before it does.
    expect(
      await screen.findByText('The stack is being replaced', undefined, {
        timeout: 10_000,
      }),
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/The service has not come back/),
    ).not.toBeInTheDocument()

    // And it keeps asking, rather than settling into the error state.
    await waitFor(() => expect(health).toHaveBeenCalled(), { timeout: 6000 })
  })

  it('shows the release name next to the commit, once there is one', async () => {
    /**
     * A tag says which release this is; the hash says exactly which build.
     * During a release both matter, so neither replaces the other.
     */
    await changeLanguage('en')
    version = { ...BASE, running_version: 'v0.2.0-3-gaaaaaaa' }
    renderPage()

    expect(await screen.findByText('v0.2.0-3-gaaaaaaa')).toBeInTheDocument()
    expect(screen.getAllByText('aaaaaaaaaaaa').length).toBeGreaterThan(0)
  })

  it('says when it was last updated, once it has been', async () => {
    /**
     * The question still open once the state reads current. An installation
     * is up to date either because it was updated an hour ago or because
     * nothing has changed in months, and those are different situations.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      last_update_at: '2026-08-27T09:00:00Z',
      last_update_commit: 'eeeeeeeeeeee5555',
      last_update_job_id: 'J9',
    }
    renderPage()

    expect(await screen.findByText('Last updated from here')).toBeInTheDocument()
    expect(screen.getByText('eeeeeeeeeeee')).toBeInTheDocument()
    // The way back to the log the reload took away.
    expect(screen.getByRole('link', { name: 'view log' })).toHaveAttribute(
      'href',
      '/jobs/J9',
    )
  })

  it('leaves the row out when nothing was updated from here', async () => {
    /**
     * An empty row would read as "never updated". The truth is narrower:
     * updates run from the host leave no record in this database.
     */
    await changeLanguage('en')
    renderPage()

    expect(await screen.findByText('Up to date')).toBeInTheDocument()
    expect(screen.queryByText('Last updated from here')).not.toBeInTheDocument()
  })
})

describe('UpdatesPage update channel', () => {
  it('names the channel and the version it offers', async () => {
    await changeLanguage('en')
    renderPage()

    expect(await screen.findByText('Stable')).toBeInTheDocument()
    expect(screen.getByText('v0.1.0')).toBeInTheDocument()
  })

  it('does not offer a channel that is behind as an update', async () => {
    /**
     * Switched from development to stable: the newest release is older than
     * what is installed. Installing it would be a downgrade, so the page says
     * the channel is catching up and offers no button.
     */
    await changeLanguage('en')
    version = {
      ...BASE,
      state: 'channel_behind',
      remote_commit: 'cccccccccccc3333',
    }
    renderPage()

    expect(await screen.findByText('Channel catching up')).toBeInTheDocument()
    expect(screen.getByText('The channel has no newer version yet')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /install/i })).not.toBeInTheDocument()
  })

  it('saves another channel and shows what it offers', async () => {
    await changeLanguage('en')
    let sent: unknown = null
    server.use(
      http.put('/api/v1/system/update/channel', async ({ request }) => {
        sent = await request.json()
        version = { ...BASE, channel: 'preview', remote_version: 'v0.2.0-dev.2' }
        return HttpResponse.json(version)
      }),
    )
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: 'Change channel' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByLabelText(/Preview/))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Apply' }))

    await waitFor(() => expect(sent).toEqual({ channel: 'preview' }))
    expect(await screen.findByText('v0.2.0-dev.2')).toBeInTheDocument()
  })

  it('hides the channel choice from someone who may not update', async () => {
    await changeLanguage('en')
    permissions = ['system.read']
    renderPage()

    expect(await screen.findByText('Stable')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Change channel' })).not.toBeInTheDocument()
  })
})
