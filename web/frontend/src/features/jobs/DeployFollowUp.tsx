import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { RotateCw } from 'lucide-react'

import { useProbeDetails, useProbes, useSensors } from '@/api/hooks'
import type { JobDetail, ProbeDetail, ProbeSummary } from '@/api/types'
import { useAuth } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import { Banner, Button, ButtonLink } from '@/components/ui/primitives'
import { ENDPOINTS_ANCHOR } from '@/features/probes/ProbeEndpointsCard'
import { probeName, useProbeNames } from '@/features/probes/probeName'
import { INTERFACES_ANCHOR } from '@/utils/anchor'

type Step = 'interface' | 'endpoint'

/**
 * How long after the job the page waits for the probes' own report.
 *
 * The job runner asks every probe it touched once the job has ended, over
 * SSH and a few at a time; ninety seconds cover a large rollout, and a probe that
 * has not answered by then is not going to answer this page.
 */
export const SETTLE_MS = 90_000
const POLL_MS = 3_000

/** Whether the probe reported its state after the given moment. */
export function observedSince(detail: ProbeDetail | undefined, since: number): boolean {
  return !!detail?.observed && Date.parse(detail.observed.observed_at) >= since
}

/**
 * What a sensor still needs on a probe after a green rollout.
 *
 * Exported for the tests. Only for a detail read after the job: the
 * reservations come from the probe's own report, and the one cached from
 * before the rollout describes a sensor that was not there yet.
 */
export function openSteps(
  sensor: string,
  needs: { interface: boolean; endpoint: boolean },
  detail: ProbeDetail,
): Step[] {
  const steps: Step[] = []
  if (needs.interface) {
    const state = detail.sensors.find((entry) => entry.name === sensor)
    if (!state || state.interfaces.length === 0) steps.push('interface')
  }
  if (needs.endpoint && detail.inventory.known_iperf_endpoints.length === 0) {
    steps.push('endpoint')
  }
  return steps
}

/**
 * The step after the rollout, on the job page.
 *
 * The rollout dialog said before the start that a radio sensor needs an
 * interface and an iperf sensor an endpoint - and then the job page, where
 * everybody lands afterwards, offered only the way to the sensor. Now it names
 * the probes still missing the step and links to the card that takes it.
 * Only for the probes that succeeded: on the others there is nothing yet to
 * reserve or assign.
 *
 * Nothing is judged from what the cache held before: a step named on old data
 * is either a false alarm or, worse, a missing one left out. What could not be
 * read is said as such, with a way to ask again.
 */
export function DeployFollowUp({ job, sensor }: { job: JobDetail; sensor: string }) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const mayRead = can('probe.read')
  const catalogue = useSensors()
  const probes = useProbes({ enabled: mayRead })
  const entry = catalogue.data?.find((candidate) => candidate.name === sensor)
  const needs = { interface: !!entry?.needs_interface, endpoint: !!entry?.iperf_kind }
  const finishedAt = job.finished_at ? Date.parse(job.finished_at) : 0
  const [now, setNow] = useState(() => Date.now())
  const settling = now - finishedAt < SETTLE_MS

  const succeeded = Array.isArray(job.result?.succeeded)
    ? (job.result.succeeded as string[])
    : []
  const targets =
    needs.interface || needs.endpoint
      ? (probes.data ?? []).filter((probe) => succeeded.includes(probe.nats_username))
      : []
  // The endpoints are read from the runtime on every request; the
  // reservations only from the probe's report, which the job runner renews
  // after the job has ended - so for those, ask until it is in.
  const details = useProbeDetails(mayRead ? targets.map((probe) => probe.id) : [], (detail) =>
    needs.interface && settling && !observedSince(detail, finishedAt) ? POLL_MS : false,
  )

  // One re-render when the wait is over, so a probe that never answered is
  // named rather than waited on for good.
  useEffect(() => {
    if (!settling) return
    const timer = setTimeout(() => setNow(Date.now()), finishedAt + SETTLE_MS - now)
    return () => clearTimeout(timer)
  }, [settling, finishedAt, now])

  if (!mayRead) return null
  if (catalogue.error) {
    return <Unchecked sensor={sensor} error={catalogue.error} onRetry={() => void catalogue.refetch()} />
  }
  if (!(needs.interface || needs.endpoint)) return null
  if (probes.error) {
    return <Unchecked sensor={sensor} error={probes.error} onRetry={() => void probes.refetch()} />
  }

  const open = new Map<Step, ProbeSummary[]>([
    ['interface', []],
    ['endpoint', []],
  ])
  const failed: ProbeSummary[] = []
  const unconfirmed: ProbeSummary[] = []
  let pending = false
  targets.forEach((probe, index) => {
    const query = details[index]
    if (!query || query.isError) {
      failed.push(probe)
    } else if (!query.isSuccess || !query.isFetchedAfterMount) {
      pending = true
    } else if (needs.interface && !observedSince(query.data, finishedAt)) {
      if (settling) pending = true
      else unconfirmed.push(probe)
    } else {
      for (const step of openSteps(sensor, needs, query.data)) open.get(step)?.push(probe)
    }
  })

  // Nothing until every answer is in: a banner that grows probe by probe, or
  // shows and then vanishes, reads as two different outcomes.
  if (targets.length === 0 || pending) return null

  const retryDetails = (subset: ProbeSummary[]) => () => {
    for (const probe of subset) void details[targets.indexOf(probe)]?.refetch()
  }
  const firstError = details.find((query) => query.error)?.error

  return (
    <>
      {failed.length > 0 && firstError && (
        <Unchecked
          sensor={sensor}
          probes={failed}
          error={firstError}
          onRetry={retryDetails(failed)}
        />
      )}
      {unconfirmed.length > 0 && (
        <Unconfirmed probes={unconfirmed} onRetry={retryDetails(unconfirmed)} label={t('common.retry')} />
      )}
      <StepBanner
        step="interface"
        sensor={sensor}
        probes={open.get('interface') ?? []}
        anchor={INTERFACES_ANCHOR}
        mayAct={can('sensor.configure')}
      />
      <StepBanner
        step="endpoint"
        sensor={sensor}
        probes={open.get('endpoint') ?? []}
        anchor={ENDPOINTS_ANCHOR}
        mayAct={can('sensor.deploy') && can('iperf.read')}
      />
    </>
  )
}

/** A check that could not be made, rather than a check that came out clean. */
function Unchecked({
  sensor,
  probes,
  error,
  onRetry,
}: {
  sensor: string
  probes?: ProbeSummary[]
  error: Error
  onRetry: () => void
}) {
  const { t } = useTranslation()
  // Not useProbeNames: that subscribes to the probe list, and when the list
  // is what failed, a new subscriber asks again on mount - the banner would
  // unmount and remount for as long as the server keeps failing.
  return (
    <Banner tone="warn" title={t('jobs.deploy.followUp.unchecked.title')}>
      <div className="space-y-2">
        <p>
          {probes
            ? t('jobs.deploy.followUp.unchecked.bodyProbes', {
                sensor,
                probes: probes.map((probe) => probeName(probe)).join(', '),
              })
            : t('jobs.deploy.followUp.unchecked.body', { sensor })}
        </p>
        <ErrorDetails error={error} onRetry={onRetry} />
      </div>
    </Banner>
  )
}

/** Probes that have not reported since the rollout: no verdict either way. */
function Unconfirmed({
  probes,
  onRetry,
  label,
}: {
  probes: ProbeSummary[]
  onRetry: () => void
  label: string
}) {
  const { t } = useTranslation()
  const { nameOfProbe } = useProbeNames()
  return (
    <Banner
      tone="neutral"
      title={t('jobs.deploy.followUp.unconfirmed.title')}
      action={
        <Button size="sm" icon={RotateCw} onClick={onRetry}>
          {label}
        </Button>
      }
    >
      <div className="space-y-2">
        <p>{t('jobs.deploy.followUp.unconfirmed.body', { count: probes.length })}</p>
        <ul className="flex flex-wrap gap-x-3 gap-y-1">
          {probes.map((probe) => (
            <li key={probe.id}>
              <Link
                to={`/probes/${probe.id}?tab=sensors#${INTERFACES_ANCHOR}`}
                className="text-accent hover:underline"
              >
                {nameOfProbe(probe)}
              </Link>
            </li>
          ))}
        </ul>
      </div>
    </Banner>
  )
}

function StepBanner({
  step,
  sensor,
  probes,
  anchor,
  mayAct,
}: {
  step: Step
  sensor: string
  probes: ProbeSummary[]
  anchor: string
  /** Whether the reader can take the step, or only see where it is taken. */
  mayAct: boolean
}) {
  const { t } = useTranslation()
  const { nameOfProbe } = useProbeNames()
  if (probes.length === 0) return null

  const href = (probe: ProbeSummary) => `/probes/${probe.id}?tab=sensors#${anchor}`
  const only = probes.length === 1 ? probes[0] : null

  return (
    <Banner
      tone="warn"
      title={t(`jobs.deploy.followUp.${step}.title`)}
      action={
        only && (
          <ButtonLink to={href(only)} size="sm" variant="primary">
            {mayAct ? t(`jobs.deploy.followUp.${step}.action`) : t('jobs.deploy.followUp.toProbe')}
          </ButtonLink>
        )
      }
    >
      <div className="space-y-2">
        <p>
          {t(`jobs.deploy.followUp.${step}.body`, {
            sensor,
            count: probes.length,
            probe: only ? nameOfProbe(only) : '',
          })}
        </p>
        {/* Several probes, several places: one link each, to the same card
            on every probe's page. */}
        {!only && (
          <ul className="flex flex-wrap gap-x-3 gap-y-1">
            {probes.map((probe) => (
              <li key={probe.id}>
                <Link to={href(probe)} className="text-accent hover:underline">
                  {nameOfProbe(probe)}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Banner>
  )
}
