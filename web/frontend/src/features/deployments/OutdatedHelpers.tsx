import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { ArrowUpCircle, X } from 'lucide-react'

import { keys, useFleetAction, useJob } from '@/api/hooks'
import type { JobDetail, ProbeSummary } from '@/api/types'
import { useAuth } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import { Banner, Button } from '@/components/ui/primitives'
import { probeName } from '@/features/probes/probeName'

const TERMINAL = new Set(['successful', 'failed', 'cancelled', 'partially_successful'])

/**
 * The probes a helper update has renewed, read from its job.
 *
 * Exported for the tests. Taken from the job rather than from the probe list:
 * the probes are asked again only after the job has ended, and until that
 * answer is in the list still calls them outdated - the rollout would wait on
 * a warning that is no longer true.
 */
export function renewedBy(job: JobDetail | undefined): Set<string> {
  if (!job || !TERMINAL.has(job.status)) return new Set()
  const result = job.result ?? {}
  if (Array.isArray(result.succeeded)) return new Set(result.succeeded as string[])
  // One probe runs without the fan-out and returns its own result.
  if (job.status === 'successful' && typeof result.probe === 'string') {
    return new Set([result.probe])
  }
  return new Set()
}

/**
 * Outdated helpers among the chosen probes, and what to do about them here.
 *
 * Two kinds, told apart because they end differently. A signed helper is
 * renewed by the rollout itself before it touches the sensor; renewing it
 * first, as a job of its own, keeps a failure there apart from a failure of
 * the sensor. A helper that reports no version cannot take a signed update at
 * all, and the rollout fails on that probe. The note used to claim the second
 * for both and send the reader out of the dialog, selection lost, to fix it.
 * Now the update and the way out of this rollout are both here.
 */
export function OutdatedHelpers({
  probes,
  dryRun,
  onDeselect,
  onRunningChange,
}: {
  /** The selected probes whose helper is outdated, as the probe list says. */
  probes: ProbeSummary[]
  /** A dry run asks the helper nothing it could refuse, and renews nothing. */
  dryRun: boolean
  onDeselect: (ids: string[]) => void
  /** While the update runs, the rollout waits - it would race the helper. */
  onRunningChange: (running: boolean) => void
}) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const client = useQueryClient()
  const update = useFleetAction()
  const [jobId, setJobId] = useState<string | null>(null)
  // The probes the job was started for. A probe ticked after it ended was
  // never its target, and must not read as one it failed on.
  const [targets, setTargets] = useState<string[]>([])
  // Renewed by an earlier run of this dialog's button, for a second run on
  // probes ticked after the first one ended.
  const [earlier, setEarlier] = useState<Set<string>>(new Set())
  const { data: job } = useJob(jobId ?? undefined, {
    refetchInterval: (query) =>
      query.state.data && TERMINAL.has(query.state.data.status) ? false : 2_000,
  })
  const finished = !!job && TERMINAL.has(job.status)
  const running = update.isPending || (jobId !== null && !finished)

  useEffect(() => {
    onRunningChange(running)
  }, [running, onRunningChange])

  // The list catches up once the probes have been asked again; until then
  // the job's own answer decides.
  useEffect(() => {
    if (finished) void client.invalidateQueries({ queryKey: keys.probes })
  }, [finished, client])

  const renewed = new Set([...earlier, ...renewedBy(job)])
  const remaining = probes.filter((probe) => !renewed.has(probe.nats_username))
  // A helper reporting no version predates signed updates: the channel
  // cannot reach it, and only a new enrollment replaces it.
  const updatable = remaining.filter((probe) => probe.helper_version != null)
  const unsigned = remaining.filter((probe) => probe.helper_version == null)
  const names = (list: ProbeSummary[]) => list.map((probe) => probeName(probe)).join(', ')
  // Targets of the finished job still in the selection and not renewed -
  // failed, or never reached because the job was cancelled.
  const missed = finished ? remaining.filter((probe) => targets.includes(probe.nats_username)) : []

  // Once started, the update stays in view whatever the box says.
  if (dryRun && jobId === null) return null

  if (remaining.length === 0) {
    return renewed.size > 0 ? (
      <Banner tone="ok">{t('deployments.helper.renewed', { count: renewed.size })}</Banner>
    ) : null
  }

  function start() {
    setEarlier(renewed)
    update.mutate(
      { action: 'helper-update', probeIds: updatable.map((probe) => probe.id) },
      {
        onSuccess: (accepted) => {
          setTargets(updatable.map((probe) => probe.nats_username))
          setJobId(accepted.job_id)
        },
      },
    )
  }

  const jobLink = jobId && (
    <Link to={`/jobs/${jobId}`} className="text-accent hover:underline">
      {t('deployments.helper.toJob')}
    </Link>
  )

  return (
    <Banner
      tone={unsigned.length > 0 ? 'warn' : 'neutral'}
      title={t('deployments.helper.title')}
    >
      <div className="space-y-2">
        {updatable.length > 0 && (
          <p>{t('deployments.helper.body', { probes: names(updatable) })}</p>
        )}
        {unsigned.length > 0 && (
          <p>{t('deployments.helper.unsigned', { probes: names(unsigned) })}</p>
        )}
        {running && jobId && (
          <p>
            {t('deployments.helper.running')} {jobLink}
          </p>
        )}
        {/* What renewed has left the list above; what the job was meant to
            renew and did not is named here - the job says why. */}
        {job?.status === 'cancelled' ? (
          <p>
            {missed.length > 0
              ? t('deployments.helper.cancelledMissed', { probes: names(missed) })
              : t('deployments.helper.cancelled')}{' '}
            {jobLink}
          </p>
        ) : (
          missed.length > 0 && (
            <p>
              {t('deployments.helper.notRenewed', { probes: names(missed) })} {jobLink}
            </p>
          )
        )}
        {update.error != null && <ErrorDetails error={update.error} />}
        {/* Under the text rather than beside it: two buttons with these
            labels would squeeze the explanation into a column of words. */}
        <div className="flex flex-wrap gap-2 pt-1">
          {can('probe.update') && updatable.length > 0 && (
            <Button
              size="sm"
              variant="primary"
              icon={ArrowUpCircle}
              disabled={running}
              onClick={start}
            >
              {t('deployments.helper.update', { count: updatable.length })}
            </Button>
          )}
          <Button
            size="sm"
            icon={X}
            disabled={running}
            onClick={() => onDeselect(remaining.map((probe) => probe.id))}
          >
            {t('deployments.helper.deselect', { count: remaining.length })}
          </Button>
        </div>
      </div>
    </Banner>
  )
}
