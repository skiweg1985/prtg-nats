import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'

import { useProbeDetails, useProbes, useSensors } from '@/api/hooks'
import type { JobDetail, ProbeDetail, ProbeSummary } from '@/api/types'
import { useAuth } from '@/app/providers'
import { Banner, ButtonLink } from '@/components/ui/primitives'
import { ENDPOINTS_ANCHOR } from '@/features/probes/ProbeEndpointsCard'
import { useProbeNames } from '@/features/probes/probeName'
import { INTERFACES_ANCHOR } from '@/utils/anchor'

type Step = 'interface' | 'endpoint'

/**
 * What a sensor still needs on a probe after a green rollout.
 *
 * Exported for the tests. A probe whose details could not be read counts as
 * open: a step shown once too often costs a click, a step left out costs a
 * sensor that never measures.
 */
export function openSteps(
  sensor: string,
  needs: { interface: boolean; endpoint: boolean },
  detail: ProbeDetail | undefined,
): Step[] {
  const steps: Step[] = []
  if (needs.interface) {
    const state = detail?.sensors.find((entry) => entry.name === sensor)
    // No state yet is the usual case right after the rollout: the probe is
    // asked again only once the job has ended.
    if (!state || state.interfaces.length === 0) steps.push('interface')
  }
  if (needs.endpoint && (detail?.inventory.known_iperf_endpoints.length ?? 0) === 0) {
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
 */
export function DeployFollowUp({ job, sensor }: { job: JobDetail; sensor: string }) {
  const { can } = useAuth()
  const mayRead = can('probe.read')
  const { data: catalogue } = useSensors()
  const { data: probes } = useProbes({ enabled: mayRead })
  const entry = catalogue?.find((candidate) => candidate.name === sensor)
  const needs = { interface: !!entry?.needs_interface, endpoint: !!entry?.iperf_kind }

  const succeeded = Array.isArray(job.result?.succeeded)
    ? (job.result.succeeded as string[])
    : []
  const targets =
    needs.interface || needs.endpoint
      ? (probes ?? []).filter((probe) => succeeded.includes(probe.nats_username))
      : []
  const details = useProbeDetails(mayRead ? targets.map((probe) => probe.id) : [])

  // Nothing until every answer is in: a banner that grows probe by probe, or
  // shows and then vanishes, reads as two different outcomes.
  if (!mayRead || targets.length === 0 || details.some((query) => query.isPending)) {
    return null
  }

  const open = new Map<Step, ProbeSummary[]>([
    ['interface', []],
    ['endpoint', []],
  ])
  targets.forEach((probe, index) => {
    for (const step of openSteps(sensor, needs, details[index]?.data)) {
      open.get(step)?.push(probe)
    }
  })

  return (
    <>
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
