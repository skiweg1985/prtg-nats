import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Download, Hammer, RefreshCw, ScrollText, Settings2 } from 'lucide-react'

import {
  keys,
  useCheckForUpdate,
  useJob,
  useJobLog,
  useSetUpdateChannel,
  useStackVersion,
  useStartUpdate,
} from '@/api/hooks'
import type { StackReleaseNote, StackVersion, UpdateChannel } from '@/api/types'
import { PermissionGate } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import { JobSteps, LiveLog } from '@/components/ui/JobProgress'
import { Markdown } from '@/components/ui/Markdown'
import {
  Badge,
  Banner,
  Button,
  ButtonLink,
  Card,
  ConfirmDialog,
  DetailRow,
  Dialog,
  EmptyState,
  Mono,
  PageHeader,
  RowActions,
  Skeleton,
  Summary,
} from '@/components/ui/primitives'
import { formatDateTime, formatRelative } from '@/utils/format'

/**
 * Where the page keeps the job id across the gap.
 *
 * The update replaces the API, and an operator who reloads while waiting would
 * otherwise land on a page that has forgotten what it was watching - with the
 * update still running and nothing on screen saying so.
 */
const WATCHED_JOB_KEY = 'prtg-nats:update-job'

/** How often to knock while the API is away. */
const HEALTH_POLL_MS = 3000
/** After this long without an answer, stop reassuring and start explaining. */
const GIVE_UP_MS = 15 * 60 * 1000

type Phase = 'idle' | 'running' | 'waiting' | 'settled'

export function UpdatesPage() {
  const { t } = useTranslation()
  const client = useQueryClient()
  const version = useStackVersion()
  const check = useCheckForUpdate()
  const start = useStartUpdate()

  const [jobId, setJobId] = useState<string | null>(() =>
    sessionStorage.getItem(WATCHED_JOB_KEY),
  )
  const [phase, setPhase] = useState<Phase>(jobId ? 'running' : 'idle')
  const [awaySince, setAwaySince] = useState<number | null>(null)

  // While the API is gone every request fails, and React Query would turn that
  // into a page full of red. The job query is switched off for the duration
  // and the plain health poll below takes over.
  //
  // The poll is not optional, which cost an evening to learn. The log arrives
  // over the event stream, but the step list and the final status come from
  // this query - so without it the log scrolls while the steps sit still, and
  // the run appears to hang on whatever step was current when the page
  // rendered. Worse, the reload that ends a successful update waits for a
  // terminal status here, so it never fires and the page stays on a finished
  // job forever.
  const job = useJob(phase === 'waiting' ? undefined : (jobId ?? undefined), {
    refetchInterval: (query) =>
      query.state.data && !isTerminal(query.state.data.status) ? 3_000 : false,
  })
  const log = useJobLog(jobId ?? undefined)

  const onStart = useCallback(
    async (mode: 'update' | 'rebuild' = 'update') => {
    const accepted = await start.mutateAsync(mode)
    sessionStorage.setItem(WATCHED_JOB_KEY, accepted.job_id)
    setJobId(accepted.job_id)
    setPhase('running')
    },
    [start],
  )

  const goAway = useCallback(() => {
    setPhase('waiting')
    setAwaySince(Date.now())
  }, [])

  // The handover: the server marks the job detached just before it stops
  // existing, which is the last thing this page hears from it.
  useEffect(() => {
    if (job.data?.status === 'detached' && phase === 'running') goAway()
  }, [job.data?.status, phase, goAway])

  // A dropped connection during the recreate is expected, not an error. If the
  // job query fails while we are watching one, assume the swap has begun.
  useEffect(() => {
    if (phase === 'running' && jobId && job.isError) goAway()
  }, [phase, jobId, job.isError, goAway])

  // The server announces every step change on the stream. Acting on it is
  // what makes the tiles move in step with the run rather than at whatever
  // interval something happens to be polling - a preflight that takes two
  // seconds is otherwise over before anything asks about it.
  const onStatusChange = useCallback(() => {
    void client.invalidateQueries({ queryKey: keys.job(jobId ?? '') })
  }, [client, jobId])

  const onBack = useCallback(() => {
    setPhase('settled')
    setAwaySince(null)
  }, [])
  useHealthPoll(phase === 'waiting', onBack)

  // Once the outcome is on record the page has to reload, not just re-render:
  // the interface itself was replaced, and the code in this browser is the old
  // build talking to the new API.
  //
  // Keyed off the job ending rather than off the page having noticed an
  // outage. An update whose restart is quick enough to miss still replaced the
  // build - and waiting for a "settled" phase that never came left the page
  // stuck on a finished run, with the check button gone.
  //
  // Only on success. A failed run has something to read, and reloading would
  // throw away the error the operator came here for.
  const reloaded = useRef(false)
  useEffect(() => {
    if (reloaded.current || !job.data || !isTerminal(job.data.status)) return
    reloaded.current = true
    sessionStorage.removeItem(WATCHED_JOB_KEY)
    if (job.data.status !== 'successful') return
    // A moment on the result first, so the reload does not read as a crash.
    const timer = window.setTimeout(() => window.location.reload(), 2500)
    return () => window.clearTimeout(timer)
  }, [job.data])

  if (version.isLoading) return <Skeleton className="h-64" />
  if (version.error)
    return (
      <ErrorDetails error={version.error} onRetry={() => void version.refetch()} />
    )

  const data = version.data
  if (!data) return null

  const tooLong = awaySince !== null && Date.now() - awaySince > GIVE_UP_MS

  // Whether a run is still going, asked of the job rather than of the phase.
  // The phase tracks how this page is coping with the API disappearing, which
  // is a different question and answers it wrongly once the run has ended: a
  // finished job left the page in "running" forever, with no check button and
  // no way back except a manual reload.
  const running = Boolean(
    jobId && (phase === 'waiting' || (job.data && !isTerminal(job.data.status))),
  )

  return (
    <div className="space-y-4">
      <PageHeader
        title={t('updates.title')}
        subtitle={t('updates.subtitle')}
        action={
          data.available && !running ? (
            <Button
              icon={RefreshCw}
              onClick={() => void check.mutateAsync()}
              disabled={check.isPending}
            >
              {t('updates.check_now')}
            </Button>
          ) : undefined
        }
      />

      {!data.available && (
        <Banner tone="warn" title={t('updates.unavailable.title')}>
          {t(`updates.unavailable.${data.unavailable_reason ?? 'unknown'}`)}
        </Banner>
      )}

      {phase === 'waiting' && (
        <Banner
          tone={tooLong ? 'danger' : 'accent'}
          title={tooLong ? t('updates.away.stuck_title') : t('updates.away.title')}
        >
          {tooLong ? t('updates.away.stuck') : t('updates.away.body')}
        </Banner>
      )}

      <VersionCard data={data} canChangeChannel={data.available && !running} />

      {data.available && !running && (
        <PermissionGate permission="system.update">
          <ActionCard data={data} onStart={onStart} busy={start.isPending} />
        </PermissionGate>
      )}

      {jobId && job.data && (
        <Card title={t('updates.progress')} className="[&>div]:space-y-4">
          <JobSteps job={job.data} />
          {phase !== 'waiting' && (
            <LiveLog
              key={jobId}
              jobId={jobId}
              initialEvents={log.data ?? []}
              live={!isTerminal(job.data.status)}
              onStatusChange={onStatusChange}
            />
          )}
        </Card>
      )}
    </div>
  )
}

const CHANNELS: UpdateChannel[] = ['stable', 'preview', 'development']

function VersionCard({
  data,
  canChangeChannel,
}: {
  data: StackVersion
  canChangeChannel: boolean
}) {
  const { t } = useTranslation()
  const [choosing, setChoosing] = useState(false)
  return (
    <Card title={t('updates.state.title')} action={<StateBadge state={data.state} />}>
      <dl className="space-y-1">
        <DetailRow label={t('updates.running')}>
          {data.running_commit ? (
            <>
              {/* The name when there is one, and the commit either way: a
                  tag says which release this is, the hash says exactly
                  which build, and during a release they are worth seeing
                  together. */}
              {data.running_version && (
                <span className="mr-2 font-medium">{data.running_version}</span>
              )}
              <Mono className={data.running_version ? 'text-ink-3' : undefined}>
                {short(data.running_commit)}
              </Mono>
            </>
          ) : (
            <span className="text-ink-3">{t('updates.running_unknown')}</span>
          )}
        </DetailRow>
        <DetailRow label={t('updates.checkout')}>
          <Mono>{short(data.checkout_commit) || '—'}</Mono>
          {data.checkout_dirty && (
            <Badge tone="warn" className="ml-2">
              {t('updates.dirty')}
            </Badge>
          )}
        </DetailRow>
        <DetailRow
          label={t('updates.channel')}
          actions={
            canChangeChannel && (
              <PermissionGate permission="system.update">
                <RowActions>
                  <Button icon={Settings2} onClick={() => setChoosing(true)}>
                    {t('updates.channel_change')}
                  </Button>
                </RowActions>
              </PermissionGate>
            )
          }
        >
          {data.channel ? t(`updates.channels.${data.channel}.name`) : '—'}
        </DetailRow>
        {data.remote_commit && (
          <DetailRow label={t('updates.offered')}>
            {/* The tag when the channel has one, and always the commit and
                the branch it sits on - the same pairing as the running
                version above, so the two can be compared at a glance. */}
            {data.remote_version && (
              <span className="mr-2 font-medium">{data.remote_version}</span>
            )}
            <Mono className="text-ink-3">{short(data.remote_commit)}</Mono>
            {data.branch && <Mono className="text-ink-3 ml-2">({data.branch})</Mono>}
          </DetailRow>
        )}
        {data.checkout_dir && (
          <DetailRow label={t('updates.checkout_dir')}>
            <Mono className="text-ink-3">{data.checkout_dir}</Mono>
          </DetailRow>
        )}
        <DetailRow label={t('updates.checked_at')}>
          {data.checked_at ? (
            <span title={formatDateTime(data.checked_at)}>
              {formatRelative(data.checked_at)}
            </span>
          ) : (
            '—'
          )}
        </DetailRow>
        {/* Only once there is one. An empty row would read as "never
            updated", when the truth is that updates from the host leave no
            record here. */}
        {data.last_update_at && (
          <DetailRow
            label={t('updates.last_update')}
            actions={
              data.last_update_job_id && (
                <RowActions>
                  <ButtonLink to={`/jobs/${data.last_update_job_id}`} icon={ScrollText}>
                    {t('updates.view_log')}
                  </ButtonLink>
                </RowActions>
              )
            }
          >
            <span title={formatDateTime(data.last_update_at)}>
              {formatRelative(data.last_update_at)}
            </span>
            {data.last_update_commit && (
              <Mono className="text-ink-3 ml-2">
                {short(data.last_update_commit)}
              </Mono>
            )}
          </DetailRow>
        )}
      </dl>

      {/* Collapsed: the card answers "where do I stand" first. Open, it is
          what the confirmation dialog showed before this version came in. */}
      {data.installed_release_note && (
        <details className="border-rule mt-4 border-t pt-3">
          <Summary className="text-ink text-sm font-medium">
            {t('updates.installed_notes', { version: data.installed_release_note.version })}
          </Summary>
          <div className="border-rule rounded-inset mt-3 max-h-96 overflow-y-auto border p-4">
            <h4 className="text-ink mb-1 text-sm font-semibold">
              {data.installed_release_note.title}
            </h4>
            <Markdown relativeLinksAsText>{data.installed_release_note.body}</Markdown>
          </div>
        </details>
      )}

      {!data.reachable && data.error && (
        <Banner tone="danger" title={t('updates.unreachable')}>
          <Mono className="text-xs">{data.error}</Mono>
        </Banner>
      )}
      {choosing && (
        <ChannelDialog
          initial={data.channel || 'stable'}
          onClose={() => setChoosing(false)}
        />
      )}
    </Card>
  )
}

/**
 * The three channels, each with who it is for beside it.
 *
 * Spelled out rather than a select, like the overlay mode: what separates
 * preview from development is the whole decision, and three short words in a
 * dropdown do not carry it.
 */
function ChannelDialog({
  initial,
  onClose,
}: {
  initial: UpdateChannel
  onClose: () => void
}) {
  const { t } = useTranslation()
  const save = useSetUpdateChannel()
  const [channel, setChannel] = useState<UpdateChannel>(initial)

  const apply = async () => {
    await save.mutateAsync(channel)
    onClose()
  }

  return (
    <Dialog onClose={onClose} title={t('updates.channel_dialog.title')}>
      <fieldset className="space-y-2">
        <legend className="mb-1 text-sm font-medium">
          {t('updates.channel_dialog.legend')}
        </legend>
        {CHANNELS.map((option) => (
          <label key={option} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="update-channel"
              className="mt-1"
              checked={channel === option}
              onChange={() => setChannel(option)}
            />
            <span>
              <span className="font-medium">
                {t(`updates.channels.${option}.name`)}
              </span>
              <span className="text-ink-3 block">
                {t(`updates.channels.${option}.hint`)}
              </span>
            </span>
          </label>
        ))}
      </fieldset>
      <p className="text-ink-3 mt-3 text-xs">{t('updates.channel_dialog.note')}</p>
      {save.error && (
        <div className="mt-3">
          <ErrorDetails error={save.error} />
        </div>
      )}
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose} disabled={save.isPending}>
          {t('common.cancel')}
        </Button>
        <Button
          onClick={() => void apply().catch(() => undefined)}
          disabled={save.isPending || channel === initial}
        >
          {t('common.apply')}
        </Button>
      </div>
    </Dialog>
  )
}

function ActionCard({
  data,
  onStart,
  busy,
}: {
  data: StackVersion
  onStart: (mode?: 'update' | 'rebuild') => void
  busy: boolean
}) {
  const { t } = useTranslation()
  // The stack goes away for minutes and the interface with it. One click on
  // a button beside a commit list is too little for that.
  const [confirming, setConfirming] = useState<'update' | 'rebuild' | null>(null)

  const warning =
    confirming === 'update'
      ? `${t('updates.confirm.body', { count: data.commits.length })} ${t('updates.what_happens')}`
      : t('updates.what_happens')
  const notes = data.release_notes
  const dialog = confirming && (
    <ConfirmDialog
      title={t(
        confirming === 'update' ? 'updates.confirm.title' : 'updates.confirm.rebuildTitle',
      )}
      size={notes.length > 0 ? 'lg' : undefined}
      body={
        notes.length > 0 ? (
          <>
            <ReleaseNotes notes={notes} />
            <Banner tone="warn">{warning}</Banner>
          </>
        ) : (
          warning
        )
      }
      confirmLabel={t(confirming === 'update' ? 'updates.confirm.action' : 'updates.rebuild')}
      cancelLabel={t('common.cancel')}
      tone="primary"
      pending={busy}
      onConfirm={() => {
        onStart(confirming)
        setConfirming(null)
      }}
      onClose={() => setConfirming(null)}
    />
  )

  if (data.state === 'current')
    return (
      <Card title={t('updates.changes')}>
        <EmptyState title={t('updates.no_changes')} />
      </Card>
    )

  if (data.state === 'channel_behind')
    return (
      <Card title={t('updates.changes')}>
        <Banner tone="neutral" title={t('updates.channel_behind.title')}>
          {t('updates.channel_behind.body', {
            channel: data.channel ? t(`updates.channels.${data.channel}.name`) : '',
          })}
        </Banner>
      </Card>
    )

  if (data.state === 'rebuild_pending')
    return (
      <>
        <Card
          title={t('updates.changes')}
          action={
            <Button
              variant="primary"
              icon={Hammer}
              onClick={() => setConfirming('rebuild')}
              disabled={busy}
            >
              {t('updates.rebuild')}
            </Button>
          }
        >
          <Banner tone="warn" title={t('updates.rebuild_pending.title')}>
            {t('updates.rebuild_pending.body')}
          </Banner>
        </Card>
        {dialog}
      </>
    )

  if (data.state !== 'update_available') return null

  return (
    <>
      <Card
        title={t('updates.changes')}
        action={
          <Button
            variant="primary"
            icon={Download}
            onClick={() => setConfirming('update')}
            disabled={busy || data.checkout_dirty}
          >
            {t('updates.install')}
          </Button>
        }
      >
        {data.checkout_dirty && (
          <Banner tone="warn" title={t('updates.dirty_blocks.title')}>
            {t('updates.dirty_blocks.body')}
          </Banner>
        )}
        <ul className="divide-rule divide-y">
          {data.commits.map((commit) => (
            <li key={commit.sha} className="flex items-baseline gap-3 py-1.5">
              <Mono className="text-ink-3 shrink-0 text-xs">{short(commit.sha)}</Mono>
              <span className="min-w-0 flex-1 truncate text-sm">{commit.subject}</span>
              <span className="text-ink-3 shrink-0 text-xs">
                {formatRelative(commit.date)}
              </span>
            </li>
          ))}
        </ul>
        <p className="text-ink-3 mt-3 text-xs">{t('updates.what_happens')}</p>
      </Card>
      {dialog}
    </>
  )
}

/** The changelog sections the update brings, newest first. Scrolls on its
    own so the buttons below stay in view however long the notes are. */
function ReleaseNotes({ notes }: { notes: StackReleaseNote[] }) {
  const { t } = useTranslation()
  return (
    <section aria-labelledby="release-notes-title">
      <h3 id="release-notes-title" className="text-ink mb-2 text-sm font-semibold">
        {t('updates.release_notes')}
      </h3>
      <div className="border-rule rounded-inset max-h-80 space-y-5 overflow-y-auto border p-4">
        {notes.map((note) => (
          <article key={note.version}>
            <h4 className="text-ink mb-1 text-sm font-semibold">{note.title}</h4>
            <Markdown relativeLinksAsText>{note.body}</Markdown>
          </article>
        ))}
      </div>
    </section>
  )
}

function StateBadge({ state }: { state: StackVersion['state'] }) {
  const { t } = useTranslation()
  const tone =
    state === 'current'
      ? 'ok'
      : state === 'update_available'
        ? 'accent'
        : // Catching up is the expected result of choosing a slower
          // channel, not something to fix.
          state === 'unknown' || state === 'channel_behind'
          ? 'neutral'
          : 'warn'
  return <Badge tone={tone}>{t(`updates.states.${state}`)}</Badge>
}

/**
 * Knock on /health until it answers.
 *
 * Deliberately a plain fetch rather than a query: this runs while every other
 * request fails, and the point is to be the one thing that treats a failure as
 * normal. /health is served by the proxy without a session, so it answers as
 * soon as the API is back rather than after a sign-in.
 */
function useHealthPoll(active: boolean, onBack: () => void) {
  useEffect(() => {
    if (!active) return
    let cancelled = false

    const knock = async () => {
      try {
        const response = await fetch('/health', { cache: 'no-store' })
        if (!cancelled && response.ok) onBack()
      } catch {
        // Expected while the container is being replaced.
      }
    }

    const timer = window.setInterval(() => void knock(), HEALTH_POLL_MS)
    // A tab coming back to the front is the most likely moment for good news.
    const onVisible = () => {
      if (document.visibilityState === 'visible') void knock()
    }
    document.addEventListener('visibilitychange', onVisible)

    return () => {
      cancelled = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [active, onBack])
}

function isTerminal(status: string) {
  return ['successful', 'failed', 'cancelled', 'partially_successful'].includes(status)
}

function short(sha: string) {
  return sha ? sha.slice(0, 12) : ''
}
