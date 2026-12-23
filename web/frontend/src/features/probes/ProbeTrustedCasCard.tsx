import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ListChecks } from 'lucide-react'

import { useChangeTrustedCas, useTrustedCas } from '@/api/hooks'
import type { ProbeDetail, ProbeTrustedCa, TrustedCaState } from '@/api/types'
import { useAuth } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  Button,
  Card,
  CheckboxField,
  Dialog,
  Mono,
  StatusText,
} from '@/components/ui/primitives'
import { formatDateTime, shortFingerprint } from '@/utils/format'

const STATE_TONE: Record<TrustedCaState, 'ok' | 'warn' | 'neutral'> = {
  installed: 'ok',
  missing: 'warn',
  unexpected: 'warn',
  expired: 'warn',
  unknown: 'neutral',
}

/** Whether another rollout would change something on the probe. */
const needsRollout = (row: ProbeTrustedCa) =>
  row.state === 'missing' || row.state === 'unexpected'

/**
 * The outside CAs of this probe's host: what should be there against what is.
 *
 * Left out where the installation knows no such CA and the probe holds none,
 * which is every installation that does not use this.
 */
export function ProbeTrustedCasCard({ detail }: { detail: ProbeDetail }) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const { data: known } = useTrustedCas(can('certificate.read'))
  const [choosing, setChoosing] = useState(false)
  const rows = detail.trusted_cas ?? []

  if (rows.length === 0 && !known?.length) return null

  return (
    <Card
      title={t('infrastructure.trustedCas.title')}
      className="xl:col-span-2"
      action={
        can('probe.update') &&
        known && (
          <Button size="sm" icon={ListChecks} onClick={() => setChoosing(true)}>
            {t('probes.trustedCas.choose')}
          </Button>
        )
      }
    >
      {rows.length === 0 ? (
        <p className="text-ink-3 text-sm">{t('probes.trustedCas.none')}</p>
      ) : (
        <ul className="divide-rule divide-y">
          {rows.map((row) => (
            <li
              key={row.sha256}
              className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2"
            >
              <span className="min-w-0">
                <span className="text-ink block text-sm wrap-anywhere">
                  {row.subject ?? t('probes.trustedCas.unnamed')}
                </span>
                <span className="text-ink-3 text-xs" title={row.sha256}>
                  <Mono>{shortFingerprint(row.sha256)}</Mono>
                  {row.not_after &&
                    ` · ${t('infrastructure.notAfter')} ${formatDateTime(row.not_after)}`}
                </span>
              </span>
              <StatusText tone={STATE_TONE[row.state]}>
                {t(`probes.trustedCas.state.${row.state}`)}
              </StatusText>
            </li>
          ))}
        </ul>
      )}
      {choosing && known && (
        <ChooseDialog
          probeId={detail.summary.id}
          rows={rows}
          known={known}
          onClose={() => setChoosing(false)}
        />
      )}
    </Card>
  )
}

/**
 * The whole set of one probe, as checkboxes.
 *
 * One button here, unlike the dialog for many probes: on a single host the
 * ticks are the result, and one job brings the host to it.
 */
function ChooseDialog({
  probeId,
  rows,
  known,
  onClose,
}: {
  probeId: string
  rows: ProbeTrustedCa[]
  known: { sha256: string; subject: string; status: string }[]
  onClose: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const change = useChangeTrustedCas()
  const assigned = new Set(
    rows.filter((row) => row.state !== 'unexpected').map((row) => row.sha256),
  )
  const [ticked, setTicked] = useState<Set<string>>(assigned)
  const assign = [...ticked].filter((sha256) => !assigned.has(sha256))
  const unassign = [...assigned].filter((sha256) => !ticked.has(sha256))
  const nothingToDo =
    assign.length === 0 && unassign.length === 0 && !rows.some(needsRollout)

  return (
    <Dialog title={t('infrastructure.trustedCas.title')} onClose={onClose}>
      <div className="space-y-4">
        <p className="text-ink-2 text-sm">{t('infrastructure.trustedCas.scope')}</p>
        <div className="max-h-64 space-y-2 overflow-y-auto">
          {known.map((entry) => (
            <CheckboxField
              key={entry.sha256}
              label={entry.subject}
              checked={ticked.has(entry.sha256)}
              // An expired one can be taken off, but not put on.
              disabled={entry.status === 'expired' && !assigned.has(entry.sha256)}
              onChange={(checked) => {
                const next = new Set(ticked)
                if (checked) next.add(entry.sha256)
                else next.delete(entry.sha256)
                setTicked(next)
              }}
            />
          ))}
        </div>
        {change.error != null && <ErrorDetails error={change.error} />}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button
            variant="primary"
            disabled={change.isPending || nothingToDo}
            onClick={() =>
              change.mutate(
                { probeIds: [probeId], assign, unassign },
                { onSuccess: (accepted) => navigate(`/jobs/${accepted.job_id}`) },
              )
            }
          >
            {t('probes.trustedCas.apply')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}
