import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { Check, ExternalLink, Link2, Undo2, Unlink } from 'lucide-react'

import {
  useLinkPrtgObject,
  usePrtgLinkCandidates,
  useUnlinkPrtgObject,
  useUpdateProbe,
} from '@/api/hooks'
import type { ProbeSummary, PrtgStatus } from '@/api/types'
import { useAuth } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  ActionMenu,
  Badge,
  Button,
  ButtonLink,
  ConfirmDialog,
  DetailRow,
  Dialog,
  Dot,
  Field,
  Input,
  Mono,
  RowActions,
  Spinner,
} from '@/components/ui/primitives'
import { formatRelative } from '@/utils/format'
import { handoffMajor } from './packageMajor'
import { candidateLabel, needsPrtgAttention, prtgPresentation } from './prtgStatus'

export function PrtgStatusValue({ status }: { status: PrtgStatus }) {
  const { t } = useTranslation()
  const { tone, label, dated, failure } = prtgPresentation(status)
  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-ink-2 inline-flex items-center gap-1.5 text-sm">
          <Dot tone={tone} />
          {t(label)}
        </span>
        {status.source === 'api' && status.object_id && (
          <Mono>{t('probes.prtgName.objectId', { id: status.object_id })}</Mono>
        )}
      </div>
      {dated && (
        <p className="text-ink-3 text-xs">
          {status.checked_at && t('probes.prtg.asOf', { when: formatRelative(status.checked_at) })}{' '}
          {failure && t(`probes.prtgName.reasons.${failure}`)}
        </p>
      )}
      {!dated && status.state === 'pending_approval' && (
        <p className="text-ink-3 text-xs">{t('probes.prtg.approve')}</p>
      )}
    </div>
  )
}

interface HandoffProps {
  probe: ProbeSummary
  /** A finished enrollment job: see needsPrtgAttention and handoffMajor. */
  enrolled?: boolean
  /** The generation that job installed, for a probe not observed since. */
  enrolledMajor?: number
}

function RegistrationHint({ probe, enrolled = false, enrolledMajor }: HandoffProps) {
  const { t } = useTranslation()
  const { prtg } = probe
  if (prtgPresentation(prtg).dated) return null
  const major = handoffMajor(probe.package_version, enrolled, enrolledMajor)
  let hint
  switch (prtg.state) {
    case 'unknown':
      hint = t('probes.prtg.waiting')
      break
    case 'ambiguous':
      hint = t('probes.prtg.choose')
      break
    case 'disconnected':
      hint = t('probes.prtg.checkService')
      break
    case 'not_found':
    case 'not_registered':
      if (!needsPrtgAttention(probe, { enrolled })) return null
      if (prtg.source === 'api' && prtg.object_id) {
        hint = t('probes.prtg.checkLink')
        break
      }
      if (major === 4) {
        hint = t('probes.prtg.tokenHint')
      } else if (major === 3) {
        hint = (
          <>
            {t('probes.accessKeyHint', { path: t('probes.accessKeyPrtgPath') })}{' '}
            {t('probes.prtg.approve')}
          </>
        )
      } else {
        hint = t('probes.prtg.checkProbe')
      }
      break
    default:
      return null
  }
  return <p className="text-ink-3 max-w-prose text-xs">{hint}</p>
}

function ManualRegistration({ probe, enrolled = false, enrolledMajor }: HandoffProps) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const update = useUpdateProbe()
  const { prtg } = probe
  const registered = prtg.state === 'registered'
  const missing = needsPrtgAttention(probe, { enrolled })
  return (
    <DetailRow
      label={t('probes.prtg.label')}
      actions={
        can('probe.update') && (registered || missing) && (
          <RowActions>
            <Button
              size="sm"
              variant="ghost"
              icon={registered ? Undo2 : Check}
              disabled={update.isPending}
              onClick={() => update.mutate({ id: probe.id, prtg_registered: !registered })}
            >
              {registered ? t('probes.prtg.markUndone') : t('probes.prtg.markDone')}
            </Button>
          </RowActions>
        )
      }
    >
      <PrtgStatusValue status={prtg} />
      {registered && prtg.registered_at && (
        <p className="text-ink-3 text-xs">
          {prtg.registered_by
            ? t('probes.prtg.markedBy', {
                by: prtg.registered_by,
                when: formatRelative(prtg.registered_at),
              })
            : t('probes.prtg.markedByProbe', { when: formatRelative(prtg.registered_at) })}
        </p>
      )}
      <RegistrationHint probe={probe} enrolled={enrolled} enrolledMajor={enrolledMajor} />
      <p className="text-ink-3 text-xs">
        {t('probes.prtg.automatic')}{' '}
        {can('system.read') && (
          <Link className="text-accent underline" to="/settings">{t('nav.settings')}</Link>
        )}
      </p>
      {update.error && <ErrorDetails error={update.error} />}
    </DetailRow>
  )
}

export function PrtgStatusRow({ probe, enrolled = false, enrolledMajor }: HandoffProps) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const unlink = useUnlinkPrtgObject()
  const [linking, setLinking] = useState(false)
  // Unlinking drops the name the page is titled by; it asks first.
  const [confirmUnlink, setConfirmUnlink] = useState(false)
  const { id: probeId, prtg } = probe
  if (prtg.source === 'manual') {
    return (
      <ManualRegistration probe={probe} enrolled={enrolled} enrolledMajor={enrolledMajor} />
    )
  }
  const linked = Boolean(prtg.object_id)

  return (
    <DetailRow
      label={t('probes.prtg.label')}
      actions={
        (prtg.object_url || can('probe.update')) && (
          <RowActions>
            {prtg.object_url && (
              <ButtonLink to={prtg.object_url} target="_blank" rel="noopener" icon={ExternalLink}>
                {t('probes.prtg.open')}
              </ButtonLink>
            )}
            {can('probe.update') && !linked && (
              <Button size="sm" variant="ghost" icon={Link2} onClick={() => setLinking(true)}>
                {t('probes.prtgName.link')}
              </Button>
            )}
            {can('probe.update') && linked && (
              <ActionMenu
                label={t('common.moreActions')}
                actions={[
                  {
                    key: 'relink',
                    label: t('probes.prtgName.relink'),
                    icon: Link2,
                    onSelect: () => setLinking(true),
                  },
                  {
                    key: 'unlink',
                    label: t('probes.prtgName.unlink'),
                    icon: Unlink,
                    tone: 'danger',
                    onSelect: () => setConfirmUnlink(true),
                  },
                ]}
              />
            )}
          </RowActions>
        )
      }
    >
      <PrtgStatusValue status={prtg} />
      <RegistrationHint probe={probe} enrolled={enrolled} enrolledMajor={enrolledMajor} />
      {linking && <PrtgLinkDialog probeId={probeId} onClose={() => setLinking(false)} />}
      {confirmUnlink && (
        <ConfirmDialog
          title={t('probes.prtgName.unlinkTitle')}
          body={t('probes.prtgName.unlinkConfirm', { id: prtg.object_id })}
          confirmLabel={t('probes.prtgName.unlink')}
          cancelLabel={t('common.cancel')}
          pending={unlink.isPending}
          error={unlink.error ? <ErrorDetails error={unlink.error} /> : undefined}
          onConfirm={() =>
            unlink.mutate(probeId, { onSuccess: () => setConfirmUnlink(false) })
          }
          onClose={() => setConfirmUnlink(false)}
        />
      )}
    </DetailRow>
  )
}

/** A manual choice can override the automatic match by enrollment name. */
function PrtgLinkDialog({ probeId, onClose }: { probeId: string; onClose: () => void }) {
  const { t } = useTranslation()
  const { data, isLoading, error } = usePrtgLinkCandidates(probeId, true)
  const link = useLinkPrtgObject()
  const [picked, setPicked] = useState<string | null>(null)
  const [manual, setManual] = useState('')

  const chosen = manual.trim() || picked || data?.suggested_object_id || ''

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!chosen) return
    link.mutate({ id: probeId, objectId: chosen }, { onSuccess: onClose })
  }

  return (
    <Dialog title={t('probes.prtgName.dialogTitle')} onClose={onClose} size="md">
      <form onSubmit={submit} className="space-y-4">
        <p className="text-ink-3 text-sm">{t('probes.prtgName.dialogIntro')}</p>
        {isLoading && <Spinner />}
        {error && <ErrorDetails error={error} />}
        {data && data.candidates.length === 0 && (
          <p className="text-ink-3 text-sm">{t('probes.prtgName.noCandidates')}</p>
        )}
        {data && data.candidates.length > 0 && (
          <fieldset className="max-h-64 space-y-1 overflow-auto">
            {data.candidates.map((candidate) => {
              const suggested = candidate.object_id === data.suggested_object_id
              return (
                <label key={candidate.object_id} className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="prtg-object"
                    value={candidate.object_id}
                    checked={!manual.trim() && chosen === candidate.object_id}
                    onChange={() => {
                      setPicked(candidate.object_id)
                      setManual('')
                    }}
                  />
                  <span>{candidate.name}</span>
                  <Mono className="text-ink-3">{candidate.object_id}</Mono>
                  {candidate.status && (
                    <span className="text-ink-3 text-xs">{t(candidateLabel(candidate.status))}</span>
                  )}
                  {suggested && <Badge tone="accent">{t('probes.prtgName.suggested')}</Badge>}
                </label>
              )
            })}
          </fieldset>
        )}
        <Field label={t('probes.prtgName.manual')} hint={t('probes.prtgName.manualHint')}>
          <Input
            value={manual}
            onChange={(event) => setManual(event.target.value)}
            inputMode="numeric"
            autoComplete="off"
          />
        </Field>
        {link.error && <ErrorDetails error={link.error} />}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" variant="primary" disabled={!chosen || link.isPending}>
            {t('probes.prtgName.link')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
