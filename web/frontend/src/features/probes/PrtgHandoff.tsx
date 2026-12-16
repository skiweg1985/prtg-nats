import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Eye } from 'lucide-react'

import { useProbe, useProbes, useRevealAccessKey, useSensorProfiles, useUpdateProbe } from '@/api/hooks'
import { DeployDialog } from '@/features/deployments/DeployDialog'
import type { ProbeSummary } from '@/api/types'
import { useAuth } from '@/app/providers'
import { CopyButton } from '@/components/ui/CopyBlock'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  Badge,
  Button,
  ButtonLink,
  Card,
  CheckboxField,
  DetailRow,
  Dialog,
  Mono,
  RowActions,
  Spinner,
} from '@/components/ui/primitives'
import { handoffMajor } from './packageMajor'
import { useShownProbeName } from './probeName'
import { PrtgStatusRow, PrtgStatusValue } from './PrtgName'
import { needsPrtgAttention, prtgPresentation } from './prtgStatus'

/**
 * The result of a successful enrollment job, in the wizard and on the job.
 *
 * The job names the probe by its NATS account, so the fleet listing has to
 * place it. That listing can still be loading, fail, or be closed to the
 * user; each says so here, because "not in the list yet" would be wrong in
 * all three. Only the detail supplies the key's presence flag, and for 4.x
 * the access token the probe reported.
 */
export function EnrollmentResult({
  account,
  jobId,
  major = 3,
}: {
  account: string | null
  jobId?: string
  /** The generation the invitation asked for, and the job installed. */
  major?: number
}) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const mayRead = can('probe.read')
  const probes = useProbes({ enabled: mayRead })
  const probe = account ? probes.data?.find((row) => row.nats_username === account) : undefined
  const handoff = probe ? handoffMajor(probe.package_version, true, major) : null
  // The 3.x key is a secret and needs its own permission; the 4.x token is
  // the probe id and a public key, which anybody who may see the probe sees.
  const detail = useProbe(
    probe && ((handoff === 3 && can('credential.read')) || handoff === 4)
      ? probe.id
      : undefined,
  )
  const ready = probe && prtgPresentation(probe.prtg).tone === 'ok'
  const [deploy, setDeploy] = useState(false)
  const [includeSiteCheck, setIncludeSiteCheck] = useState(true)
  const profiles = useSensorProfiles('site-check', Boolean(probe && can('deployment.create') && can('sensor.read')))
  const configured = profiles.data?.some((profile) => profile.name === 'default')

  let body
  if (!mayRead) {
    body = <p className="text-ink-2 text-sm">{t('probes.enroll.step3.noProbeAccess')}</p>
  } else if (probe) {
    body = (
      <dl>
        <PrtgHandoff
          key={probe.id}
          probe={probe}
          accessKeyPresent={detail.data?.inventory.access_key_present}
          accessToken={detail.data?.observed?.prtg_identity}
          enrolled
          enrolledMajor={major}
        />
      </dl>
    )
  } else if (probes.error) {
    body = <ErrorDetails error={probes.error} onRetry={() => void probes.refetch()} />
  } else if (probes.isPending) {
    body = (
      <p className="text-ink-2 inline-flex items-center gap-2 text-sm" role="status">
        <Spinner />
        {t('probes.enroll.step3.loading')}
      </p>
    )
  } else {
    body = <p className="text-ink-2 text-sm" role="status">{t('probes.enroll.step3.waiting')}</p>
  }

  return (
    <Card title={t('probes.enroll.step3.doneTitle')}>
      {body}
      {probe && configured && can('deployment.create') && (
        <div className="mt-3">
          <CheckboxField label={t('siteCheck.deploy')} checked={includeSiteCheck} onChange={setIncludeSiteCheck} />
          {deploy && <DeployDialog probeIds={[probe.id]} sensorName="site-check" onClose={() => setDeploy(false)} />}
        </div>
      )}
      {detail.error && (
        <ErrorDetails error={detail.error} onRetry={() => void detail.refetch()} />
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {probe && can('deployment.create') && (configured && includeSiteCheck ? (
          <Button onClick={() => setDeploy(true)} variant={jobId && ready ? 'primary' : 'secondary'}>
            {t('probes.enroll.step3.toDeploy')}
          </Button>
        ) : (
          <ButtonLink
            to={`/probes/${probe.id}?tab=sensors`}
            variant={jobId && ready ? 'primary' : 'secondary'}
          >
            {t('probes.enroll.step3.toDeploy')}
          </ButtonLink>
        ))}
        {mayRead && (
          <ButtonLink to={probe ? `/probes/${probe.id}` : '/probes'} variant="secondary">
            {probe ? t('probes.enroll.step3.toProbe') : t('probes.enroll.step3.toProbes')}
          </ButtonLink>
        )}
        {jobId && <ButtonLink to={`/jobs/${jobId}`}>{t('probes.enroll.step3.toJob')}</ButtonLink>}
      </div>
    </Card>
  )
}

export function PrtgHandoff({
  probe,
  accessKeyPresent,
  accessToken,
  enrolled = false,
  enrolledMajor,
}: {
  probe: ProbeSummary
  accessKeyPresent?: boolean
  /**
   * What a 4.x probe signs in to PRTG with, as the probe last reported it.
   * The probe id and the public half of its key, so shown as it is - no
   * reveal, no audit record, unlike the 3.x key.
   */
  accessToken?: string | null
  /** Set where a finished enrollment job is the context. */
  enrolled?: boolean
  /** The generation that job installed, for a probe not observed since. */
  enrolledMajor?: number
}) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  const major = handoffMajor(probe.package_version, enrolled, enrolledMajor)
  // A migrated probe can still have a 3.x key in the inventory, so a 4.x
  // version hides it. A probe not observed yet has no version to go by; a key
  // in its inventory is then the better guess than hiding it.
  const usesKey = major === 3 || (major === null && accessKeyPresent === true)
  const mayReveal = accessKeyPresent && can('credential.read')

  return (
    <>
      <PrtgStatusRow probe={probe} enrolled={enrolled} enrolledMajor={enrolledMajor} />
      {usesKey && accessKeyPresent !== undefined && (
        <DetailRow
          label={t('probes.accessKey')}
          actions={
            mayReveal && (
              <RowActions>
                <Button size="sm" variant="ghost" icon={Eye} onClick={() => setOpen(true)}>
                  {t('common.reveal')}
                </Button>
              </RowActions>
            )
          }
        >
          {accessKeyPresent ? (
            <span className="text-ink-3">{t('common.hidden')}</span>
          ) : (
            <Badge tone="warn">{t('common.none')}</Badge>
          )}
          {mayReveal && open && (
            <AccessKeyDialog probe={probe} enrolled={enrolled} onClose={() => setOpen(false)} />
          )}
        </DetailRow>
      )}
      {major === 4 && accessToken && (
        <DetailRow
          label={t('probes.accessToken')}
          actions={
            <RowActions>
              <CopyButton value={accessToken} />
            </RowActions>
          }
        >
          <Mono truncate>{accessToken}</Mono>
        </DetailRow>
      )}
    </>
  )
}

/** The mutation belongs to the dialog: reopening always requires confirmation. */
function AccessKeyDialog({
  probe,
  enrolled,
  onClose,
}: {
  probe: ProbeSummary
  enrolled: boolean
  onClose: () => void
}) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const reveal = useRevealAccessKey()
  const update = useUpdateProbe()
  const name = useShownProbeName(probe)
  const { id, prtg } = probe
  return (
    <Dialog
      title={t('probes.accessKeyRevealTitle', { probe: name })}
      onClose={onClose}
      size="md"
    >
      {!reveal.data ? (
        <>
          <p className="text-ink-2 text-sm">{t('probes.accessKeyIntro')}</p>
          {reveal.error && <ErrorDetails error={reveal.error} />}
          <div className="mt-4 flex flex-wrap justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              icon={Eye}
              disabled={reveal.isPending}
              onClick={() => reveal.mutate(id)}
            >
              {t('probes.accessKeyShow')}
            </Button>
          </div>
        </>
      ) : (
        <>
          <p className="text-ink-2 mb-3 text-sm">{t('probes.accessKeyAudited')}</p>
          <div className="bg-surface-2 rounded-inset flex items-center gap-2 p-3">
            <Mono className="min-w-0 flex-1 break-all">{reveal.data.access_key}</Mono>
            <CopyButton value={reveal.data.access_key} />
          </div>
          <p className="text-ink-3 mt-3 text-xs">
            {t('probes.accessKeyPrtgPath')}
          </p>
          {update.error && <ErrorDetails error={update.error} />}
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
            {prtg.source === 'manual' &&
            needsPrtgAttention(probe, { enrolled }) &&
            can('probe.update') ? (
              <Button
                size="sm"
                variant="primary"
                disabled={update.isPending}
                onClick={() => update.mutate({ id, prtg_registered: true })}
              >
                {t('probes.prtg.markDone')}
              </Button>
            ) : (
              <PrtgStatusValue status={prtg} />
            )}
            <Button onClick={onClose}>{t('common.close')}</Button>
          </div>
        </>
      )}
    </Dialog>
  )
}
