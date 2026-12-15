import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import {
  useCreateInvitation,
  useInvitation,
  useInvitations,
  useJob,
  useJobLog,
  useMpp4Readiness,
  useNatsAccounts,
  useOverlay,
  useRetryJob,
  useRevokeInvitation,
} from '@/api/hooks'
import type {
  Invitation,
  InvitationRequest,
  IssuedInvitation,
  MppMajor,
  NatsAccount,
} from '@/api/types'
import { useAuth } from '@/app/providers'
import { CopyBlock, useCountdown } from '@/components/ui/CopyBlock'
import { Breadcrumb } from '@/components/ui/Breadcrumb'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import { JobSteps, LiveLog } from '@/components/ui/JobProgress'
import {
  Badge,
  Banner,
  Button,
  Card,
  CheckboxField,
  DetailRow,
  EmptyState,
  Field,
  Input,
  Label,
  Mono,
  Select,
  Skeleton,
  Spinner,
  Summary,
} from '@/components/ui/primitives'
import { JobStatusBadge } from '@/components/ui/status'
import { MppGenerationChoice } from './MppGenerationChoice'
import { EnrollmentResult } from './PrtgHandoff'

/**
 * Adding a probe, from the operator's side.
 *
 * Nothing here reaches the probe. The platform hands out a command; a person
 * runs it on the host; the host reports back and the platform takes over. So
 * the wizard is three states, not three forms: describe the probe, show the
 * command, watch what happens.
 *
 * The waiting step polls the invitation rather than the probe. There is
 * nothing to ask the probe - it has no management access until the command has
 * run, which is the whole point of doing it this way.
 */
export function EnrollWizard() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { can, isLoading } = useAuth()

  const accounts = useNatsAccounts()
  const open = useInvitations(can('probe.create'))
  const createInvitation = useCreateInvitation()
  const revokeInvitation = useRevokeInvitation()

  const [issued, setIssued] = useState<IssuedInvitation | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  // The last request survives the invitation: an expired one used to mean
  // typing the name a second time.
  const [lastRequest, setLastRequest] = useState<InvitationRequest | null>(null)

  // Only while an invitation is out and has not started a job yet. Once the
  // job exists there is nothing left to ask about the invitation.
  const invitation = useInvitation(issued && !jobId ? issued.id : null, {
    refetchInterval: 3000,
  })

  // Redeeming the invitation is what writes the job id, so the job id
  // appearing is the host reporting in. Watched on the invitation itself and
  // not on the open list: redemption takes it out of that list in the same
  // request, which would drop the record exactly when it becomes interesting.
  useEffect(() => {
    const started = invitation.data?.job_id
    if (started) setJobId(started)
  }, [invitation.data])

  if (accounts.error) {
    return <ErrorDetails error={accounts.error} onRetry={() => void accounts.refetch()} />
  }

  // The route is reachable by URL; the buttons that lead here are gated. A
  // full form that fails on submit with a 403 is the worse version of no.
  if (isLoading) return <Skeleton className="h-64" />
  if (!can('probe.create')) {
    return (
      <Card>
        <EmptyState
          title={t('probes.enroll.noPermissionTitle')}
          hint={t('probes.enroll.noPermission')}
        />
      </Card>
    )
  }

  return (
    <div className="mx-auto w-full max-w-3xl space-y-4">
      <header>
        {/* The only page under /probes without one. From step two on, the
            browser's own button was the way out. */}
        <Breadcrumb trail={[{ to: '/probes', label: t('probes.title') }]} />
        <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h1 className="text-lg">{t('probes.enroll.title')}</h1>
          <p className="text-ink-3 text-sm">{t('probes.enroll.subtitle')}</p>
        </div>
      </header>

      {!issued && (
        <>
          <OpenInvitations
            invitations={open.data ?? []}
            onReissue={(request) => {
              setLastRequest(request)
              createInvitation.mutate(request, { onSuccess: setIssued })
            }}
          />
          <InvitationForm
            accounts={accounts.data ?? []}
            initial={lastRequest}
            pending={createInvitation.isPending}
            error={createInvitation.error}
            onSubmit={(request) => {
              setLastRequest(request)
              createInvitation.mutate(request, { onSuccess: setIssued })
            }}
            onCancel={() => navigate('/probes')}
          />
        </>
      )}

      {issued && !jobId && (
        <CommandStep
          invitation={issued}
          revoked={invitation.data?.revoked_at != null}
          revokeError={revokeInvitation.error}
          onCancel={() =>
            // Back to the form only once the server confirms - jumping back
            // regardless would claim an invitation is dead that is not.
            revokeInvitation.mutate(issued.id, {
              onSuccess: () => setIssued(null),
            })
          }
          onRestart={() => setIssued(null)}
        />
      )}

      {issued && jobId && (
        <ProgressStep jobId={jobId} invitation={issued} reported={invitation.data} />
      )}
    </div>
  )
}

/**
 * The invitations that are out. They lived only in the tab that created them:
 * a reload lost the command for good while the invitation stayed usable for
 * up to a day - unfindable, unrevokable, and free to be redeemed.
 */
function OpenInvitations({
  invitations,
  onReissue,
}: {
  invitations: Invitation[]
  onReissue: (request: InvitationRequest) => void
}) {
  const { t } = useTranslation()
  const revoke = useRevokeInvitation()

  if (invitations.length === 0) return null

  return (
    <Card title={t('probes.enroll.open.title')} dense>
      <ul className="divide-rule divide-y">
        {invitations.map((entry) => (
          <li
            key={entry.id}
            className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-sm"
          >
            <div className="min-w-0 flex-1">
              <Mono>{entry.nats_username ?? '—'}</Mono>
              <p className="text-ink-3 text-xs">
                {t('probes.enroll.open.meta', {
                  host: entry.expected_host ?? '—',
                  by: entry.created_by_name ?? '—',
                })}{' '}
                · <InvitationCountdown deadline={entry.expires_at} />
              </p>
              {/* The command was only ever shown at creation; there is no way
                  to show it again, and pretending otherwise would be worse. */}
              <p className="text-ink-3 text-xs">
                {t('probes.enroll.open.commandGone')}
              </p>
            </div>
            <div className="flex gap-2">
              <Button
                size="sm"
                variant="ghost"
                disabled={revoke.isPending}
                onClick={() => revoke.mutate(entry.id)}
              >
                {t('probes.enroll.open.revoke')}
              </Button>
              <Button
                size="sm"
                disabled={revoke.isPending}
                onClick={() =>
                  // A fresh command for the same probe: the old invitation is
                  // withdrawn first, then the same request goes out again.
                  revoke.mutate(entry.id, {
                    onSuccess: () =>
                      onReissue({
                        nats_username: entry.nats_username ?? '',
                        probe_name: entry.probe_name,
                        expected_host: entry.expected_host,
                        mpp_major: entry.mpp_major ?? 3,
                      }),
                  })
                }
              >
                {t('probes.enroll.open.reissue')}
              </Button>
            </div>
          </li>
        ))}
      </ul>
      {revoke.error != null && (
        <div className="px-4 py-2">
          <ErrorDetails error={revoke.error} />
        </div>
      )}
    </Card>
  )
}

function InvitationCountdown({ deadline }: { deadline: string }) {
  const { t } = useTranslation()
  const remaining = useCountdown(deadline)
  return (
    <span>
      {remaining
        ? `${t('probes.enroll.step2.expires')} ${remaining}`
        : t('probes.enroll.step2.expired')}
    </span>
  )
}

// --- Step 1: what the probe should become -----------------------------------

const TTL_CHOICES = [15, 60, 240, 1440] as const

function InvitationForm({
  accounts,
  initial,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  accounts: NatsAccount[]
  /** The previous request, so an expired invitation costs a click, not a form. */
  initial: InvitationRequest | null
  pending: boolean
  error: ApiError | Error | null
  onSubmit: (request: InvitationRequest) => void
  onCancel: () => void
}) {
  const { t } = useTranslation()
  const [username, setUsername] = useState(initial?.nats_username ?? '')
  // Empty means "the same as the name". One name for the account, the probe
  // and PRTG is what an operator expects; a different PRTG name is the
  // exception and sits under the further options.
  const [probeName, setProbeName] = useState(
    initial?.probe_name && initial.probe_name !== initial.nats_username
      ? initial.probe_name
      : '',
  )
  const [installPackage, setInstallPackage] = useState(
    initial?.install_package ?? true,
  )
  const [overlayBootstrap, setOverlayBootstrap] = useState(
    initial?.overlay_bootstrap ?? false,
  )
  const [ttl, setTtl] = useState(initial?.ttl_minutes ?? 60)
  // Null until somebody picks one: until then the platform's recommendation
  // applies, which arrives a moment after the form.
  const [chosenMajor, setChosenMajor] = useState<MppMajor | null>(
    initial?.mpp_major ?? null,
  )
  const readiness = useMpp4Readiness()
  // Only offered where there is a tunnel to enrol over. Without an overlay the
  // server refuses the request anyway, and a checkbox that cannot be ticked
  // usefully is a question nobody should be asked.
  const overlay = useOverlay()
  const overlayEnabled = overlay.data?.enabled ?? false
  const tunnelOnly = overlayEnabled && overlayBootstrap
  const adapter = tunnelOnly && readiness.data?.overlay_routes_core === false
    ? 'tunnel_unconfigured'
    : readiness.data?.adapter
  const unavailable = adapter === 'not_configured' || adapter === 'tunnel_unconfigured'
    ? adapter
    : undefined
  const mppMajor: MppMajor = unavailable
    ? 3
    : (chosenMajor ?? readiness.data?.recommended_major ?? 3)

  const existing = accounts.find((account) => account.username === username)
  // An account that belongs to an enrolled probe can be enrolled again - the
  // server keeps probe id and access key so PRTG sees the same probe. Only an
  // account that belongs to something else stays refused. The interface used
  // to recommend re-enrolment in one message and refuse it in this form.
  const reenrolling = existing !== undefined && existing.probe_enrolled
  const taken = existing !== undefined && !existing.probe_enrolled
  // Mirrors NATS_USERNAME_PATTERN and PROBE_NAME_PATTERN on the server. The
  // server refuses these too; saying so here saves a round trip and a
  // half-filled form.
  const usernameOk = /^[a-z0-9][a-z0-9-]{1,63}$/.test(username)
  const probeNameOk = probeName === '' || /^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$/.test(probeName)

  // Not before the recommendation is in, unless somebody chose: a click in
  // the first second would otherwise invite on 3.x where 4.x was meant.
  const deciding = chosenMajor === null && readiness.isPending
  const canSubmit = usernameOk && !taken && probeNameOk && !pending && !deciding

  return (
    <Card title={t('probes.enroll.step1.title')}>
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          if (!canSubmit) return
          onSubmit({
            nats_username: username,
            probe_name: probeName || username,
            // Not asked for any more: the probe reports where it calls from,
            // and the address is kept current on every contact after that -
            // see ADR 0011.
            expected_host: null,
            // 4.x always needs the repository; the bootstrap sets it up
            // either way, and the invitation should not say otherwise.
            install_package: mppMajor === 4 || installPackage,
            overlay_bootstrap: tunnelOnly,
            mpp_major: mppMajor,
            ttl_minutes: ttl,
          })
        }}
      >
        <p className="text-ink-2 text-sm">
          {mppMajor === 4
            ? t('probes.enroll.step1.introMpp4')
            : t('probes.enroll.step1.intro')}
        </p>

        <Field
          label={t('probes.enroll.fields.account')}
          hint={
            mppMajor === 4
              ? t('probes.enroll.fields.accountHintMpp4')
              : t('probes.enroll.fields.accountHint')
          }
          error={
            taken
              ? t('probes.enroll.errors.accountTaken')
              : username && !usernameOk
                ? t('probes.enroll.errors.accountShape')
                : undefined
          }
        >
          <Input
            value={username}
            onChange={(event) => setUsername(event.target.value.trim())}
            placeholder="mpp-berlin-01"
            autoFocus
            spellCheck={false}
            autoComplete="off"
          />
        </Field>

        {reenrolling && (
          <Banner tone="warn" title={t('probes.enroll.reenroll.title')}>
            {t('probes.enroll.reenroll.body')}
            {mppMajor === 4 && <> {t('probes.enroll.reenroll.mpp4')}</>}
          </Banner>
        )}

        <MppGenerationChoice
          unavailable={unavailable}
          value={deciding ? null : mppMajor}
          onChange={setChosenMajor}
          readiness={readiness.data}
          pending={readiness.isPending}
        />

        {overlayEnabled ? (
          <CheckboxField
            label={t('probes.enroll.fields.overlayBootstrap')}
            hint={t('probes.enroll.fields.overlayBootstrapHint')}
            checked={overlayBootstrap}
            onChange={setOverlayBootstrap}
          />
        ) : null}
        {tunnelOnly ? (
          <Banner tone="warn">
            {t('probes.enroll.fields.overlayBootstrapWarning')}
          </Banner>
        ) : null}

        <details className="border-rule-2 rounded-card border p-3">
          <Summary className="text-ink text-sm font-medium">
            {t('probes.enroll.moreOptions')}
          </Summary>
          <div className="mt-3 space-y-4">
            <Field
              label={t('probes.enroll.fields.probeName')}
              hint={t('probes.enroll.fields.probeNameHint')}
              optional
              error={probeNameOk ? undefined : t('probes.enroll.errors.probeNameShape')}
            >
              <Input
                value={probeName}
                onChange={(event) => setProbeName(event.target.value)}
                placeholder={username || undefined}
                spellCheck={false}
                autoComplete="off"
              />
            </Field>

        <Field
          label={t('probes.enroll.fields.ttl')}
          hint={t('probes.enroll.fields.ttlHint')}
        >
          <Select
            value={ttl}
            onChange={(event) => setTtl(Number(event.target.value))}
            className="rounded-control border-rule-2 bg-surface text-ink border px-2.5 py-1.5 text-sm"
          >
            {TTL_CHOICES.map((minutes) => (
              <option key={minutes} value={minutes}>
                {minutes < 60
                  ? t('probes.enroll.fields.ttlMinutes', { count: minutes })
                  : t('probes.enroll.fields.ttlHours', { count: minutes / 60 })}
              </option>
            ))}
          </Select>
        </Field>

        {/* On 4.x the platform installs the release it checked against the
            core, so there is nothing for the bootstrap to install or skip. */}
        {mppMajor === 3 && (
          <CheckboxField
            label={t('probes.enroll.fields.installPackage')}
            hint={t('probes.enroll.fields.installPackageHint')}
            checked={installPackage}
            onChange={(checked) => setInstallPackage(checked)}
          />
        )}

          </div>
        </details>

        {error != null && <ErrorDetails error={error} />}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onCancel}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" variant="primary" disabled={!canSubmit}>
            {pending
              ? t('probes.enroll.step1.creating')
              : t('probes.enroll.step1.submit')}
          </Button>
        </div>
      </form>
    </Card>
  )
}

// --- Step 2: the command, and waiting ---------------------------------------

function CommandStep({
  invitation,
  revoked,
  revokeError,
  onCancel,
  onRestart,
}: {
  invitation: IssuedInvitation
  revoked: boolean
  revokeError: ApiError | Error | null
  onCancel: () => void
  onRestart: () => void
}) {
  const { t } = useTranslation()
  const remaining = useCountdown(invitation.expires_at)
  // The preparation an outpost needs, then the one-liner - which is the same
  // command every other probe gets, only pointed at the address.
  const steps = [
    ...(invitation.setup_steps ?? []),
    { key: 'enroll', command: invitation.command },
  ]
  // Expired here, revoked elsewhere - either way the command on screen would
  // be refused, and waiting for a host that can no longer report in is the
  // wrong thing to show.
  const dead = remaining === null || revoked

  return (
    <div className="space-y-4">
      <Card title={t('probes.enroll.step2.title')}>
        <div className="space-y-3">
          <p className="text-ink-2 text-sm">{t('probes.enroll.step2.intro')}</p>

          {/* Numbered where there is more than one, because then the order
              is the whole point: nothing can be fetched before the tunnel
              carrying the fetch exists. A single command needs no number. */}
          {steps.map((step, index) => (
            <div key={step.key} className="space-y-1.5">
              <div className="flex items-baseline gap-2">
                {steps.length > 1 ? (
                  <span className="bg-surface-2 text-ink-2 flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-xs font-medium">
                    {index + 1}
                  </span>
                ) : null}
                <span className="text-ink text-sm font-medium">
                  {t(`probes.enroll.step2.steps.${step.key}.title`)}
                </span>
              </div>
              <CopyBlock value={step.command} label={t('probes.enroll.step2.copy')} />
              <p className="text-ink-3 text-xs">
                {t(`probes.enroll.step2.steps.${step.key}.note`)}
              </p>
              {step.carries_secret ? (
                <Banner tone="warn">{t('probes.enroll.step2.stepSecret')}</Banner>
              ) : null}
            </div>
          ))}

          <div className="border-rule space-y-1 border-t pt-3">
            <DetailRow
              label={
                invitation.mpp_major === 4
                  ? t('probes.enroll.fields.account')
                  : t('probes.enroll.step2.account')
              }
            >
              <Mono>{invitation.nats_username}</Mono>
            </DetailRow>
            <DetailRow label={t('probes.enroll.generation.legend')}>
              <span className="text-sm">
                {t(`probes.enroll.generation.options.${invitation.mpp_major ?? 3}.name`)}
              </span>
            </DetailRow>
            <DetailRow label={t('probes.enroll.step2.caFingerprint')}>
              <Mono truncate>{invitation.ca_fingerprint}</Mono>
            </DetailRow>
            <DetailRow label={t('probes.enroll.step2.expires')}>
              {remaining === null ? (
                <Badge tone="danger">{t('probes.enroll.step2.expired')}</Badge>
              ) : (
                <span className="text-sm">{remaining}</span>
              )}
            </DetailRow>
          </div>

          {/* The command carries the invitation. Anyone who can read it can
              enrol a host as this account until it is used or expires. */}
          <Banner tone="warn" title={t('probes.enroll.step2.secretTitle')}>
            {t('probes.enroll.step2.secretBody')}
          </Banner>
        </div>
      </Card>

      {dead ? (
        <Banner tone="warn" title={t('probes.enroll.step2.deadTitle')}>
          <div className="space-y-2">
            <p>{t('probes.enroll.step2.deadBody')}</p>
            <Button variant="primary" size="sm" onClick={onRestart}>
              {t('probes.enroll.step2.restart')}
            </Button>
          </div>
        </Banner>
      ) : (
        <Card>
          <div className="flex items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <Spinner />
              <div>
                <p className="text-ink text-sm font-medium">
                  {t('probes.enroll.step2.waiting')}
                </p>
                <p className="text-ink-3 text-xs">
                  {t('probes.enroll.step2.waitingHint')}
                </p>
              </div>
            </div>
            <Button variant="ghost" onClick={onCancel}>
              {t('probes.enroll.step2.revoke')}
            </Button>
          </div>
        </Card>
      )}

      {/* A failed withdrawal used to vanish: the form came back as if the
          invitation were dead, while it was still out there. */}
      {revokeError != null && <ErrorDetails error={revokeError} />}
    </div>
  )
}

// --- Step 3: what the platform did ------------------------------------------

function ProgressStep({
  jobId,
  invitation,
  reported,
}: {
  jobId: string
  invitation: IssuedInvitation
  reported: Invitation | undefined
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const retry = useRetryJob()
  const job = useJob(jobId, {
    refetchInterval: (query) =>
      query.state.data?.status === 'running' || query.state.data?.status === 'queued'
        ? 2000
        : false,
  })
  const log = useJobLog(jobId)
  const live = job.data?.status === 'running' || job.data?.status === 'queued'

  return (
    <div className="space-y-4">
      <Card
        title={t('probes.enroll.step3.title')}
        action={job.data && <JobStatusBadge status={job.data.status} />}
      >
        <div className="space-y-3">
          {live && <p className="text-ink-2 text-sm">{t('probes.enroll.step3.intro')}</p>}
          {job.data && <JobSteps job={job.data} />}
        </div>
      </Card>

      {job.data?.status === 'successful' && (
        <EnrollmentResult
          account={invitation.nats_username}
          jobId={jobId}
          major={invitation.mpp_major ?? 3}
        />
      )}

      {job.data?.status === 'failed' && (
        <Banner tone="danger" title={t('probes.enroll.step3.failedTitle')}>
          <div className="space-y-2">
            {/* The invitation is spent either way. Retrying the job is the
                right move when the cause was transient; a new invitation is
                needed only if the host itself has to run again. */}
            <p>{t('probes.enroll.step3.failedBody')}</p>
            <Link to={`/jobs/${jobId}`}>
              <Button size="sm">{t('probes.enroll.step3.toJob')}</Button>
            </Link>
          </div>
        </Banner>
      )}

      {/* The cause and the recommended action are already written - showing
          only a generic banner here meant reading the thinnest version of the
          answer at the moment it mattered most. */}
      {job.data?.status === 'failed' && job.data.error_code && (
        <ErrorDetails
          error={
            new ApiError(
              {
                code: job.data.error_code,
                message_key: `errors.${job.data.error_code}`,
                params: job.data.error_params ?? {},
                fields: [],
                details: job.data.error_details,
                correlation_id: null,
                retryable: true,
              },
              500,
            )
          }
          step={job.data.current_step}
          onRetry={() =>
            retry.mutate(jobId, {
              onSuccess: (accepted) => navigate(`/jobs/${accepted.job_id}`),
            })
          }
        />
      )}

      <Card title={t('jobs.log')} dense>
        <LiveLog jobId={jobId} initialEvents={log.data ?? []} live={live} />
      </Card>

      <p className="text-ink-3 text-xs">
        <Label>{t('probes.enroll.step3.reportedBy')}</Label>{' '}
        {/* The issued snapshot only knows what was typed; when the address
            field stayed empty - the documented normal case - the server took
            the caller's own address, and that is the one that matters for
            NAT and firewall rules. */}
        <Mono>{reported?.source_ip ?? invitation.expected_host ?? '—'}</Mono>
      </p>
    </div>
  )
}

// --- Bits --------------------------------------------------------------------

