import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Eye } from 'lucide-react'

import { useProbe, useRevealAccessKey, useUpdateProbe } from '@/api/hooks'
import type { ProbeSummary } from '@/api/types'
import { useAuth } from '@/app/providers'
import { CopyButton } from '@/components/ui/CopyBlock'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  Badge,
  Button,
  ButtonLink,
  Card,
  DetailRow,
  Dialog,
  Mono,
  RowActions,
} from '@/components/ui/primitives'
import { packageMajor } from './packageMajor'
import { probeName } from './probeName'
import { PrtgStatusRow, PrtgStatusValue } from './PrtgName'
import { needsPrtgAttention, prtgPresentation } from './prtgStatus'

/** The fleet poll resolves the account even if the job finished before the
 * inventory caught up. Only the detail supplies the key's presence flag. */
export function EnrollmentResult({ probe, jobId }: { probe?: ProbeSummary; jobId?: string }) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const detail = useProbe(
    probe && packageMajor(probe.package_version) === 3 && can('credential.read')
      ? probe.id
      : undefined,
  )
  const ready = probe?.prtg && prtgPresentation(probe.prtg).tone === 'ok'

  return (
    <Card title={t('probes.enroll.step3.doneTitle')}>
      {probe ? (
        <dl>
          <PrtgHandoff
            key={probe.id}
            probe={probe}
            accessKeyPresent={detail.data?.inventory.access_key_present}
          />
        </dl>
      ) : (
        <p className="text-ink-2 text-sm" role="status">{t('probes.enroll.step3.waiting')}</p>
      )}
      {detail.error && (
        <ErrorDetails error={detail.error} onRetry={() => void detail.refetch()} />
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {probe && can('deployment.create') && (
          <ButtonLink
            to={`/probes/${probe.id}?tab=sensors`}
            variant={jobId && ready ? 'primary' : 'secondary'}
          >
            {t('probes.enroll.step3.toDeploy')}
          </ButtonLink>
        )}
        <ButtonLink to={probe ? `/probes/${probe.id}` : '/probes'} variant="secondary">
          {probe ? t('probes.enroll.step3.toProbe') : t('probes.enroll.step3.toProbes')}
        </ButtonLink>
        {jobId && <ButtonLink to={`/jobs/${jobId}`}>{t('probes.enroll.step3.toJob')}</ButtonLink>}
      </div>
    </Card>
  )
}

export function PrtgHandoff({
  probe,
  accessKeyPresent,
}: {
  probe: ProbeSummary
  accessKeyPresent?: boolean
}) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  // A migrated probe can still have a 3.x key in the inventory.
  const usesKey = packageMajor(probe.package_version) === 3
  const mayReveal = accessKeyPresent && can('credential.read')

  return (
    <>
      {probe.prtg && <PrtgStatusRow probe={probe} />}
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
          {mayReveal && open && <AccessKeyDialog probe={probe} onClose={() => setOpen(false)} />}
        </DetailRow>
      )}
    </>
  )
}

/** The mutation belongs to the dialog: reopening always requires confirmation. */
function AccessKeyDialog({ probe, onClose }: { probe: ProbeSummary; onClose: () => void }) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const reveal = useRevealAccessKey()
  const update = useUpdateProbe()
  const { id, prtg } = probe
  return (
    <Dialog
      title={t('probes.accessKeyRevealTitle', { probe: probeName(probe) })}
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
            {prtg?.source === 'manual' && needsPrtgAttention(probe) && can('probe.update') ? (
              <Button
                size="sm"
                variant="primary"
                disabled={update.isPending}
                onClick={() => update.mutate({ id, prtg_registered: true })}
              >
                {t('probes.prtg.markDone')}
              </Button>
            ) : (
              prtg && <PrtgStatusValue status={prtg} />
            )}
            <Button onClick={onClose}>{t('common.close')}</Button>
          </div>
        </>
      )}
    </Dialog>
  )
}
