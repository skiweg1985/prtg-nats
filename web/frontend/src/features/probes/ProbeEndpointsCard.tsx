import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Network, Unlink } from 'lucide-react'

import { useEndpointDeployment, useIperfEndpoints, useSensors } from '@/api/hooks'
import type { IperfEndpoint, ProbeDetail } from '@/api/types'
import { useAuth } from '@/app/providers'
import { InlineCode } from '@/components/ui/CopyBlock'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  ActionMenu,
  Badge,
  Banner,
  Button,
  ButtonLink,
  Card,
  ConfirmDialog,
  Dialog,
  Mono,
} from '@/components/ui/primitives'
import { aliasChanges, endpointsHeldByProbe } from '@/features/infrastructure/iperfProfiles'
import { useScrollToAnchor } from '@/utils/anchor'

/** The anchor the overview and the job page link to. */
export const ENDPOINTS_ANCHOR = 'endpoints'

/**
 * Which endpoints the probe holds, and whether the card about them is shown.
 *
 * Asked by the card and by the overview's line about it, so the overview never
 * links to a card that is not there.
 */
export function useProbeEndpoints(detail: ProbeDetail) {
  const catalogue = useSensors()
  const held = detail.inventory.known_iperf_endpoints
  const iperfSensors = new Set(
    (catalogue.data ?? []).filter((entry) => entry.iperf_kind).map((entry) => entry.name),
  )
  const hasIperfSensor = detail.sensors.some(
    (entry) => entry.status !== 'absent' && iperfSensors.has(entry.name),
  )
  // Without the catalogue there is no telling whether an installed sensor
  // measures against an endpoint - and a card left out for that reason hides
  // exactly the warning it exists for. Shown, then, with the failure in it.
  const catalogueError =
    catalogue.error && detail.sensors.some((entry) => entry.status !== 'absent')
      ? catalogue.error
      : null
  return {
    held,
    hasIperfSensor,
    catalogueError,
    retryCatalogue: () => void catalogue.refetch(),
    shown: held.length > 0 || hasIperfSensor || catalogueError !== null,
  }
}

/**
 * The endpoints this probe holds, and the place to change that.
 *
 * Assigning used to happen only from the endpoint's side: leave the probe,
 * find the endpoint, pick the probe out of the fleet again. The same two jobs
 * run from here, one endpoint at a time, under the same permission as on the
 * endpoint's page - writing a credential to a probe is the deployer's call.
 */
export function ProbeEndpointsCard({ detail }: { detail: ProbeDetail }) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const navigate = useNavigate()
  const mayRead = can('iperf.read')
  const {
    data: endpoints,
    error: endpointsError,
    refetch: refetchEndpoints,
  } = useIperfEndpoints(mayRead)
  const { held, hasIperfSensor, shown, catalogueError, retryCatalogue } = useProbeEndpoints(detail)
  const revoke = useEndpointDeployment('revoke')
  const [assigning, setAssigning] = useState(false)
  const [removing, setRemoving] = useState<string | null>(null)
  useScrollToAnchor(ENDPOINTS_ANCHOR, shown)

  const username = detail.summary.nats_username
  // Picking needs the list of endpoints, and the jobs need sensor.deploy; the
  // server checks the second either way, the button only follows.
  const mayAssign = mayRead && can('sensor.deploy')
  const heldByProbe = endpointsHeldByProbe(endpoints)

  if (!shown) return null

  const assignButton = mayAssign && (
    <Button size="sm" icon={Network} disabled={!endpoints} onClick={() => setAssigning(true)}>
      {t('probes.iperf.assign')}
    </Button>
  )

  const known = new Map((endpoints ?? []).map((entry) => [entry.name, entry]))

  // A failed list leaves the button greyed out for a reason the reader has to
  // see, and the rows without their address - so the failure is said here,
  // with the way to ask again.
  const failures = (
    <>
      {catalogueError && <ErrorDetails error={catalogueError} onRetry={retryCatalogue} />}
      {mayRead && endpointsError && (
        <ErrorDetails error={endpointsError} onRetry={() => void refetchEndpoints()} />
      )}
    </>
  )

  return (
    <div id={ENDPOINTS_ANCHOR} className="scroll-mt-4">
      {held.length === 0 && !hasIperfSensor ? (
        // Here only because the catalogue failed: no claim about the sensor,
        // only that it could not be checked.
        <Card title={t('probes.iperf.title')}>
          <div className="space-y-2">
            <p className="text-ink-2 text-sm">{t('probes.iperf.catalogueFailed')}</p>
            {failures}
          </div>
        </Card>
      ) : held.length === 0 ? (
        // An iperf sensor with nothing to measure against is exactly the
        // state the rollout dialog warns about - but the warning has to live
        // where the state does, not only in the dialog that caused it.
        <Banner
          tone="warn"
          title={t('probes.iperf.noneHeldTitle')}
          action={
            assignButton ||
            (mayRead && (
              <ButtonLink to="/infrastructure/iperf" size="sm" variant="primary">
                {t('probes.iperf.toEndpoints')}
              </ButtonLink>
            ))
          }
        >
          <div className="space-y-2">
            <p>{t('probes.iperf.noneHeldBody')}</p>
            {failures}
          </div>
        </Banner>
      ) : (
        <Card title={t('probes.iperf.title')} action={assignButton}>
          {failures}
          <ul className="divide-rule divide-y">
            {held.map((name) => {
              const endpoint = known.get(name)
              const holder = endpoint?.holders.find((entry) => entry.probe === username)
              return (
                <li
                  key={name}
                  className="flex flex-wrap items-center justify-between gap-2 py-2"
                >
                  <span className="flex min-w-0 flex-wrap items-center gap-2">
                    {endpoint ? (
                      <Link
                        to={`/infrastructure/iperf/${name}`}
                        className="text-ink hover:underline"
                      >
                        <Mono>{name}</Mono>
                      </Link>
                    ) : (
                      <Mono>{name}</Mono>
                    )}
                    {endpoint ? (
                      <span className="text-ink-3 text-xs">
                        {endpoint.host}:{endpoint.port}
                      </span>
                    ) : (
                      // Only once the registry has answered: without iperf.read
                      // there is no answer, and every name would look orphaned.
                      endpoints && (
                        <Badge tone="warn">{t('infrastructure.iperf.unknownEndpoint')}</Badge>
                      )
                    )}
                  </span>
                  <span className="flex min-w-0 items-center gap-2">
                    {holder &&
                      (holder.uses_default_alias ? (
                        <Badge tone="ok">{t('infrastructure.iperf.noParameterNeeded')}</Badge>
                      ) : (
                        <InlineCode>{holder.parameter_line}</InlineCode>
                      ))}
                    {/* A name the registry no longer knows cannot be revoked
                        through it - the job reads the endpoint first. */}
                    {mayAssign && endpoint && (
                      <ActionMenu
                        label={t('common.moreActions')}
                        actions={[
                          {
                            key: 'unassign',
                            label: t('probes.iperf.unassign'),
                            icon: Unlink,
                            tone: 'danger',
                            disabled: revoke.isPending,
                            onSelect: () => setRemoving(name),
                          },
                        ]}
                      />
                    )}
                  </span>
                </li>
              )
            })}
          </ul>
        </Card>
      )}

      {assigning && endpoints && (
        <AssignEndpointDialog
          username={username}
          endpoints={endpoints}
          held={new Set(held)}
          heldByProbe={heldByProbe}
          onClose={() => setAssigning(false)}
        />
      )}
      {removing !== null && (
        <ConfirmDialog
          title={t('probes.iperf.unassignTitle', { name: removing })}
          body={
            <div className="space-y-3">
              <Banner tone="warn">{t('probes.iperf.unassignBody', { name: removing })}</Banner>
              {aliasChanges([], [username], heldByProbe).regainingAlias.length > 0 && (
                <Banner tone="neutral">
                  {t('infrastructure.iperf.aliasReturnsBody', { probes: username })}
                </Banner>
              )}
            </div>
          }
          confirmLabel={t('probes.iperf.unassign')}
          cancelLabel={t('common.cancel')}
          pending={revoke.isPending}
          error={revoke.error ? <ErrorDetails error={revoke.error} /> : undefined}
          onConfirm={() =>
            revoke.mutate(
              { name: removing, probes: [username] },
              {
                onSuccess: (accepted) => {
                  setRemoving(null)
                  navigate(`/jobs/${accepted.job_id}`)
                },
              },
            )
          }
          onClose={() => {
            revoke.reset()
            setRemoving(null)
          }}
        />
      )}
    </div>
  )
}

/**
 * One endpoint for this probe.
 *
 * One at a time because the job is the endpoint's: assigning two would be two
 * jobs that can fail independently, and one button would report one outcome.
 */
function AssignEndpointDialog({
  username,
  endpoints,
  held,
  heldByProbe,
  onClose,
}: {
  username: string
  endpoints: IperfEndpoint[]
  held: Set<string>
  heldByProbe: Map<string, number>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const deploy = useEndpointDeployment('deploy')
  const offered = endpoints.filter((endpoint) => !held.has(endpoint.name))
  const [picked, setPicked] = useState(offered[0]?.name ?? '')
  const { losingAlias } = aliasChanges(picked ? [username] : [], [], heldByProbe)

  function submit() {
    deploy.mutate(
      { name: picked, probes: [username] },
      {
        onSuccess: (accepted) => {
          onClose()
          navigate(`/jobs/${accepted.job_id}`)
        },
      },
    )
  }

  return (
    <Dialog title={t('probes.iperf.assignTitle')} onClose={onClose}>
      <div className="space-y-4">
        {endpoints.length === 0 ? (
          <p className="text-ink-3 text-sm">{t('probes.iperf.noneRegistered')}</p>
        ) : offered.length === 0 ? (
          <p className="text-ink-3 text-sm">{t('probes.iperf.noneToAssign')}</p>
        ) : (
          <>
            <p className="text-ink-2 text-sm">{t('probes.iperf.assignBody')}</p>
            <fieldset className="divide-rule border-rule-2 rounded-control max-h-64 divide-y overflow-y-auto border">
              <legend className="sr-only">{t('probes.iperf.assignTitle')}</legend>
              {offered.map((endpoint) => (
                <label
                  key={endpoint.name}
                  className="flex cursor-pointer items-center gap-2 px-2.5 py-2 text-sm"
                >
                  <input
                    type="radio"
                    name="iperf-endpoint"
                    value={endpoint.name}
                    checked={picked === endpoint.name}
                    onChange={() => setPicked(endpoint.name)}
                  />
                  <Mono className="text-ink min-w-0 flex-1 truncate">{endpoint.name}</Mono>
                  <span className="text-ink-3 text-xs">
                    {endpoint.host}:{endpoint.port}
                  </span>
                </label>
              ))}
            </fieldset>
          </>
        )}

        {/* Before the button, not after the job: the sensor on the probe gives
            no warning of its own when its alias goes away. */}
        {losingAlias.length > 0 && (
          <Banner tone="danger" title={t('infrastructure.iperf.aliasLostTitle')}>
            {t('infrastructure.iperf.aliasLostBody', { probes: username })}
          </Banner>
        )}

        {deploy.error != null && <ErrorDetails error={deploy.error} />}

        <div className="flex flex-wrap justify-end gap-2">
          {offered.length === 0 && (
            <ButtonLink to="/infrastructure/iperf" size="sm">
              {t('probes.iperf.toEndpoints')}
            </ButtonLink>
          )}
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button
            variant="primary"
            disabled={!picked || deploy.isPending}
            onClick={submit}
          >
            {t('probes.iperf.assignSubmit')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
