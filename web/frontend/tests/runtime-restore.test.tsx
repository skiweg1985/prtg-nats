import { QueryClient } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse, http } from 'msw'
import { setupServer } from 'msw/node'
import { MemoryRouter } from 'react-router-dom'
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'

import { AppProviders } from '@/app/providers'
import { AuthGate } from '@/features/auth/AuthGate'
import { SystemPage } from '@/features/infrastructure/SystemPage'
import { changeLanguage } from '@/i18n'

const archive = 'runtime-20261215.tar.gz'
const staged = {
  upload_id: 'a'.repeat(32),
  preview: {
    archive,
    sha256: 'ae'.repeat(32),
    format_version: 1,
    app_version: 'v1.2.3',
    git_commit: 'aabbccd',
    created_at: '2026-12-15T12:00:00Z',
    schema_revision: null,
    probe_count: 0,
    account_count: 3,
    web_user_count: 2,
    ca_sha256: 'ab'.repeat(32),
    ca_differs: true,
  },
}
const fresh = { authenticated: false, setup_required: true, principal: null }
const accepted = { job_id: 'J1', status: 'detached', events_url: '/api/v1/jobs/J1/events' }
const server = setupServer(
  http.get('/api/v1/auth/state', () =>
    HttpResponse.json({
      authenticated: true,
      setup_required: false,
      principal: { permissions: ['system.restore'] },
    }),
  ),
  http.get('/api/v1/system/capabilities', () => HttpResponse.json({ docker: true })),
  http.get('/api/v1/system/backups', () =>
    HttpResponse.json(
      ['runtime', 'jetstream'].map((kind) => ({
        kind,
        name: kind === 'runtime' ? archive : 'jetstream.tar.gz',
        size_bytes: 1234,
        created_at: staged.preview.created_at,
      })),
    ),
  ),
)

beforeAll(async () => {
  await changeLanguage('en')
  server.listen({ onUnhandledRequest: 'error' })
})
afterEach(() => server.resetHandlers())
afterAll(() => server.close())

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <AppProviders client={client}>
      <MemoryRouter>
        <AuthGate>
          <SystemPage />
        </AuthGate>
      </MemoryRouter>
    </AppProviders>,
  )
  return userEvent.setup()
}

describe('runtime restore', () => {
  it('previews only stored runtime exports and requires the exact name before applying', async () => {
    let source, applied
    server.use(
      http.post('/api/v1/system/restore/preview', async ({ request }) => {
        source = await request.json()
        return HttpResponse.json(staged)
      }),
      http.post('/api/v1/system/restore', async ({ request }) => {
        applied = await request.json()
        return HttpResponse.json(accepted, { status: 202 })
      }),
    )
    const user = show()
    const select = await screen.findByRole('combobox')
    expect(within(select).queryByText('jetstream.tar.gz')).toBeNull()
    await user.selectOptions(select, archive)
    await user.click(screen.getByText('Preview archive'))
    expect(await screen.findByText(/Every probe and the PRTG core/)).toBeInTheDocument()
    expect(source).toEqual({ backup: archive })
    expect(screen.getByText('v1.2.3 · aabbccd')).toBeInTheDocument()
    expect(screen.getByText(staged.preview.ca_sha256)).toBeInTheDocument()
    for (const [label, count] of [
      ['Probes', '0'],
      ['NATS accounts', '3'],
      ['Web users', '2'],
    ]) {
      expect(screen.getByText(label).nextElementSibling).toHaveTextContent(count)
    }
    await user.click(screen.getByRole('button', { name: 'Restore' }))
    const dialog = within(screen.getByRole('dialog'))
    const confirm = dialog.getByRole('button', { name: 'Restore' })
    expect(confirm).toBeDisabled()
    await user.type(dialog.getByRole('textbox'), `${archive} `)
    expect(confirm).toBeDisabled()
    await user.keyboard('{Backspace}')
    await user.click(confirm)
    expect(await screen.findByText(/restarting the platform/)).toBeInTheDocument()
    expect(applied).toEqual({ upload_id: staged.upload_id, confirmation: archive })
  })

  it('uses the setup code for both steps, then waits for the restored login', async () => {
    const codes: (string | null)[] = []
    let done = false
    server.use(
      http.get('/api/v1/auth/state', () =>
        HttpResponse.json({ ...fresh, setup_required: !done }),
      ),
      http.post('/api/v1/auth/setup/restore/uploads', ({ request }) => {
        codes.push(request.headers.get('X-Setup-Code'))
        return HttpResponse.json(staged)
      }),
      http.post('/api/v1/auth/setup/restore', ({ request }) => {
        codes.push(request.headers.get('X-Setup-Code'))
        done = true
        return HttpResponse.json(accepted, { status: 202 })
      }),
    )
    const user = show()
    await user.click(await screen.findByText('Restore from backup'))
    expect(screen.queryByText('Create account')).toBeNull()
    await user.click(screen.getByText('Set up new'))
    expect(screen.getByText('Create account')).toBeInTheDocument()
    await user.click(screen.getByText('Restore from backup'))
    await user.upload(screen.getByLabelText(/Runtime export/), new File(['test'], archive))
    expect(screen.getByText('Preview archive')).toBeDisabled()
    await user.type(screen.getByLabelText('Setup code'), 'TEST-CODE')
    await user.click(screen.getByText('Preview archive'))
    await user.click(await screen.findByRole('button', { name: 'Restore' }))
    const dialog = within(screen.getByRole('dialog'))
    await user.type(dialog.getByRole('textbox'), archive)
    await user.click(dialog.getByRole('button', { name: 'Restore' }))
    expect(await screen.findByText(/restarting the platform/)).toBeInTheDocument()
    expect(codes).toEqual(['TEST-CODE', 'TEST-CODE'])
    expect(
      await screen.findByText(/account from the archive/, {}, { timeout: 3000 }),
    ).toBeVisible()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeVisible()
  })

  it('uses the installation upload limit before sending an archive', async () => {
    server.use(
      http.get('/api/v1/auth/state', () =>
        HttpResponse.json({ ...fresh, restore_max_upload_bytes: 10 }),
      ),
    )
    const user = show()
    await user.click(await screen.findByText('Restore from backup'))
    await user.type(screen.getByLabelText('Setup code'), 'TEST-CODE')
    const input = screen.getByLabelText(/Runtime export/)
    await user.upload(input, new File(['larger than ten bytes'], archive))
    expect(screen.getByText(/archive is too large/)).toBeVisible()
    expect(screen.getByText('Preview archive')).toBeDisabled()
    await user.upload(input, new File(['small'], archive))
    expect(screen.getByText('Preview archive')).toBeEnabled()
  })

  it.each([
    ['restore.jetstream', /This is a JetStream backup/],
    ['restore.invalid_archive', /does not contain a valid runtime export/],
    ['restore.checksum_mismatch', /does not match its SHA-256 checksum/],
    ['restore.unsupported_version', /cannot read the archive/],
    ['restore.too_large', /archive is too large/],
  ] as const)('shows a translated upload error for %s', async (code, message) => {
    server.use(
      http.post('/api/v1/system/restore/uploads', ({ request }) => {
        expect(request.headers.get('X-Requested-With')).toBe('XMLHttpRequest')
        return HttpResponse.json(
          {
            error: { code, message_key: `errors.${code}`, params: {} },
          },
          { status: code === 'restore.too_large' ? 413 : 422 },
        )
      }),
    )
    const user = show()
    await user.upload(
      await screen.findByLabelText(/Runtime export \(/),
      new File(['test'], archive),
    )
    await user.click(screen.getByText('Preview archive'))
    expect(await screen.findByText(message)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Restore' })).toBeNull()
  })
})
