import { useMutation } from '@tanstack/react-query'
import { createContext, useContext, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { RotateCcw } from 'lucide-react'

import { ApiError } from '@/api/client'
import { applyRestore, previewBackup, uploadExport, type RestorePreview } from '@/api/restore'
import type { BackupFile } from '@/api/types'
import { useAuth } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  Banner,
  Button,
  ConfirmDialog,
  DetailRow,
  Field,
  Input,
  Mono,
  Select,
} from '@/components/ui/primitives'
import { formatDateTime } from '@/utils/format'

// The auth gate owns the wait: neither the maintenance page nor the setup
// wizard survives the session change after the API restarts.
export const RestoreAccepted = createContext<(mode: 'setup' | 'maintenance') => void>(() => {})

function Preview({ preview }: { preview: RestorePreview }) {
  const { t } = useTranslation()
  return (
    <div className="space-y-3">
      <Mono className="block break-all">{preview.archive}</Mono>
      <dl>
        <DetailRow label={t('system.restore.created')}>
          {formatDateTime(preview.created_at)}
        </DetailRow>
        <DetailRow label={t('system.restore.version')}>
          <Mono className="break-all">
            {[preview.app_version, preview.git_commit].filter(Boolean).join(' · ') || '—'}
          </Mono>
        </DetailRow>
        <DetailRow label={t('probes.title')}>{preview.probe_count ?? '—'}</DetailRow>
        <DetailRow label={t('system.restore.accounts')}>
          {preview.account_count ?? '—'}
        </DetailRow>
        <DetailRow label={t('system.restore.users')}>{preview.web_user_count ?? '—'}</DetailRow>
        <DetailRow label={t('probes.enroll.step2.caFingerprint')}>
          <Mono className="break-all">{preview.ca_sha256 ?? '—'}</Mono>
        </DetailRow>
        <DetailRow label={t('system.restore.checksum')}>
          <Mono className="break-all">{preview.sha256}</Mono>
        </DetailRow>
      </dl>
      {preview.ca_differs && (
        <Banner tone="warn" title={t('system.restore.caChanged')}>
          {t('system.restore.caTrust')}
        </Banner>
      )}
    </div>
  )
}

type RestoreSource =
  { backups: BackupFile[]; setupCode?: never } | { setupCode: string; backups?: never }

export function RestoreForm({ backups, setupCode }: RestoreSource) {
  const { t } = useTranslation()
  const maxBytes = useAuth().state?.restore_max_upload_bytes
  const accepted = useContext(RestoreAccepted)
  const [backup, setBackup] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [progress, setProgress] = useState(0)
  const [confirming, setConfirming] = useState(false)
  const [confirmation, setConfirmation] = useState('')
  const stored = backups?.filter((item) => item.kind === 'runtime') ?? []
  const code = setupCode?.trim()
  const stage = useMutation({
    mutationFn: () => (file ? uploadExport(file, setProgress, code) : previewBackup(backup)),
  })
  const staged = stage.data
  const apply = useMutation({
    mutationFn: (id: string) => applyRestore(id, confirmation, code),
    onSuccess: () => accepted(code === undefined ? 'maintenance' : 'setup'),
    onError: () => setConfirming(false),
  })

  if (staged) {
    const { preview } = staged
    const missingUsers = code !== undefined && !preview.web_user_count
    const error = apply.error instanceof ApiError ? apply.error : null
    const expired = error?.code === 'common.not_found'
    const busy = error?.code === 'common.conflict' && error.body.params.resource === 'jobs'
    return (
      <div className="space-y-4">
        <Preview preview={preview} />
        {missingUsers && <Banner tone="danger">{t('system.restore.missingUsers')}</Banner>}
        {expired && <Banner>{t('system.restore.expired')}</Banner>}
        {busy && <Banner>{t('system.restore.busy')}</Banner>}
        {!busy && !expired && apply.error && <ErrorDetails error={apply.error} />}
        <div className="flex flex-wrap justify-end gap-2">
          <Button
            variant="ghost"
            onClick={() => {
              stage.reset()
              apply.reset()
              setFile(null)
            }}
          >
            {t('system.restore.change')}
          </Button>
          <Button
            icon={RotateCcw}
            disabled={missingUsers || expired || code === ''}
            onClick={() => {
              setConfirmation('')
              setConfirming(true)
            }}
          >
            {t('system.restore.run')}
          </Button>
        </div>
        {confirming && (
          <ConfirmDialog
            title={t('system.restore.confirmTitle')}
            body={
              <>
                <Banner tone="warn">{t('system.restore.replace')}</Banner>
                <p className="text-ink-2 text-sm">{t('system.restore.restart')}</p>
                <Mono className="block break-all select-all">{preview.archive}</Mono>
                <Field label={t('system.restore.confirmName')}>
                  <Input
                    value={confirmation}
                    autoComplete="off"
                    spellCheck={false}
                    autoCapitalize="none"
                    className="min-w-0 font-mono"
                    onChange={(event) => setConfirmation(event.target.value)}
                  />
                </Field>
              </>
            }
            pending={apply.isPending || confirmation !== preview.archive}
            onConfirm={() => apply.mutate(staged.upload_id)}
            onClose={() => {
              if (!apply.isPending) setConfirming(false)
            }}
            confirmLabel={t('system.restore.run')}
            cancelLabel={t('common.cancel')}
          />
        )}
      </div>
    )
  }

  // The server also checks the multipart overhead and the extracted files.
  const tooLarge = !!file && maxBytes !== undefined && file.size > maxBytes
  const canPreview = !!(backup || file) && !tooLarge && code !== ''
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault()
        if (!canPreview || stage.isPending) return
        setProgress(0)
        stage.mutate()
      }}
    >
      {stored.length > 0 && (
        <Field label={t('system.restore.source')}>
          <Select
            className="w-full min-w-0"
            value={backup}
            disabled={stage.isPending}
            onChange={(event) => {
              setBackup(event.target.value)
              setFile(null)
              stage.reset()
            }}
          >
            <option value="">{t('system.restore.upload')}</option>
            {stored.map(({ name }) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </Select>
        </Field>
      )}
      {!backup && (
        <Field
          label={t('system.restore.file')}
          error={tooLarge ? t('errors.restore.too_large') : undefined}
        >
          <Input
            type="file"
            accept=".tar.gz,.tgz"
            disabled={stage.isPending}
            className="w-full min-w-0 truncate file:mr-2 file:cursor-pointer file:font-medium"
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null)
              stage.reset()
            }}
          />
        </Field>
      )}
      {stage.error && <ErrorDetails error={stage.error} />}
      {stage.isPending && file && (
        <progress
          className="accent-accent w-full"
          value={progress}
          max={100}
          aria-label={t('system.restore.upload')}
        />
      )}
      <Button type="submit" loading={stage.isPending} disabled={!canPreview}>
        {stage.isPending && (!file || progress === 100)
          ? t('system.restore.checking')
          : t('system.restore.preview')}
      </Button>
    </form>
  )
}
