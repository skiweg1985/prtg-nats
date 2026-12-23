import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { CircleMinus, CirclePlus, Plus, Trash2, Upload } from 'lucide-react'

import {
  useChangeTrustedCas,
  useRemoveTrustedCa,
  useTrustedCas,
  useUpdateTrustedCa,
  useUploadTrustedCas,
} from '@/api/hooks'
import type { TrustedCa } from '@/api/types'
import { PermissionGate, useAuth } from '@/app/providers'
import { DataTable, type Column } from '@/components/ui/DataTable'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  ActionMenu,
  Badge,
  Button,
  ConfirmDialog,
  Dialog,
  FilePicker,
  Mono,
} from '@/components/ui/primitives'
import { CertificateStatusBadge } from '@/components/ui/status'
import { useProbeNames } from '@/features/probes/probeName'
import { formatDateTime, shortFingerprint } from '@/utils/format'

/**
 * The CAs from outside this platform that probe hosts are to trust.
 *
 * On the certificates page because that is where somebody looks for a CA, but
 * a section of its own with a name of its own: the cards above are the
 * platform's certificates for NATS, and nothing here touches them.
 *
 * Rows are selected rather than rolled out one by one, because a company PKI
 * is usually two certificates that belong on a host together.
 */
export function TrustedCasSection() {
  const { t } = useTranslation()
  const { can } = useAuth()
  const { data, isLoading, error, refetch } = useTrustedCas()
  const update = useUpdateTrustedCa()
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [uploading, setUploading] = useState(false)
  const [assigning, setAssigning] = useState<TrustedCa[] | null>(null)
  const [removing, setRemoving] = useState<TrustedCa | null>(null)

  const chosen = (data ?? []).filter((entry) => selected.has(entry.sha256))

  const columns: Column<TrustedCa>[] = [
    {
      key: 'subject',
      header: t('infrastructure.subject'),
      sortValue: (row) => row.subject,
      searchValue: (row) => `${row.subject} ${row.issuer} ${row.sha256}`,
      cell: (row) => <span className="text-ink font-medium">{row.subject}</span>,
    },
    {
      key: 'issuer',
      header: t('infrastructure.issuer'),
      cell: (row) =>
        row.issuer === row.subject ? (
          <Badge>{t('infrastructure.trustedCas.rootCa')}</Badge>
        ) : (
          row.issuer
        ),
    },
    {
      key: 'not_after',
      header: t('infrastructure.notAfter'),
      sortValue: (row) => row.not_after,
      cell: (row) => (
        <span className="flex items-center gap-2 whitespace-nowrap">
          {formatDateTime(row.not_after)}
          {row.status !== 'valid' && <CertificateStatusBadge status={row.status} />}
        </span>
      ),
    },
    {
      key: 'sha256',
      header: t('infrastructure.fingerprint'),
      cell: (row) => (
        <span title={row.sha256}>
          <Mono>{shortFingerprint(row.sha256)}</Mono>
        </span>
      ),
    },
    {
      key: 'probes',
      header: t('infrastructure.iperf.columns.deployedTo'),
      align: 'right',
      sortValue: (row) => row.probes.length,
      cell: (row) => (
        <button
          type="button"
          onClick={() => setAssigning([row])}
          aria-label={t('infrastructure.trustedCas.showProbes', {
            subject: row.subject,
            count: row.probes.length,
          })}
          className="text-ink hover:text-accent text-sm underline underline-offset-2"
        >
          {row.probes.length}
        </button>
      ),
    },
    {
      key: 'for_new_probes',
      header: t('infrastructure.trustedCas.newProbes'),
      sortValue: (row) => (row.for_new_probes ? 0 : 1),
      cell: (row) =>
        row.for_new_probes ? (
          <Badge tone="ok">{t('infrastructure.trustedCas.automatic')}</Badge>
        ) : (
          <span className="text-ink-3">—</span>
        ),
    },
    {
      key: 'actions',
      header: '',
      align: 'right',
      cell: (row) => (
        <PermissionGate permission="certificate.trust">
          <span className="flex justify-end">
            <ActionMenu
              label={t('common.moreActions')}
              actions={[
                // An expired one can lose the default, but not become it.
                ...(row.for_new_probes || row.status !== 'expired'
                  ? [
                      {
                        key: 'new-probes',
                        label: row.for_new_probes
                          ? t('infrastructure.trustedCas.newProbesOff')
                          : t('infrastructure.trustedCas.newProbesOn'),
                        icon: row.for_new_probes ? CircleMinus : CirclePlus,
                        onSelect: () =>
                          update.mutate({
                            sha256: row.sha256,
                            forNewProbes: !row.for_new_probes,
                          }),
                      },
                    ]
                  : []),
                {
                  key: 'remove',
                  label: t('common.remove'),
                  icon: Trash2,
                  tone: 'danger',
                  onSelect: () => setRemoving(row),
                },
              ]}
            />
          </span>
        </PermissionGate>
      ),
    },
  ]

  return (
    <section className="space-y-3" aria-labelledby="trusted-cas-title">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="trusted-cas-title" className="text-base font-semibold">
            {t('infrastructure.trustedCas.title')}
          </h2>
          <p className="text-ink-2 max-w-prose text-sm">
            {t('infrastructure.trustedCas.intro')}
          </p>
        </div>
        <PermissionGate permission="certificate.trust">
          <Button size="sm" icon={Plus} onClick={() => setUploading(true)}>
            {t('infrastructure.trustedCas.add')}
          </Button>
        </PermissionGate>
      </div>

      {update.error != null && <ErrorDetails error={update.error} />}

      {error ? (
        <ErrorDetails error={error} onRetry={() => void refetch()} />
      ) : (
        <DataTable
          rows={data}
          columns={columns}
          rowKey={(row) => row.sha256}
          rowLabel={(row) => row.subject}
          urlKey="trusted"
          isLoading={isLoading}
          emptyTitle={t('infrastructure.trustedCas.empty')}
          emptyHint={t('infrastructure.trustedCas.emptyHint')}
          selection={
            can('probe.update')
              ? {
                  selected,
                  onChange: setSelected,
                  actions: (
                    <Button size="sm" icon={Upload} onClick={() => setAssigning(chosen)}>
                      {t('infrastructure.trustedCas.chooseProbes')}
                    </Button>
                  ),
                }
              : undefined
          }
        />
      )}

      {uploading && (
        <UploadDialog
          onClose={() => setUploading(false)}
          // Ticked right away: rolling them out is what comes next.
          onUploaded={(fingerprints) => setSelected(new Set(fingerprints))}
        />
      )}
      {assigning && (
        <TrustedCaProbesDialog cas={assigning} onClose={() => setAssigning(null)} />
      )}
      {removing && <RemoveDialog ca={removing} onClose={() => setRemoving(null)} />}
    </section>
  )
}

function UploadDialog({
  onClose,
  onUploaded,
}: {
  onClose: () => void
  onUploaded: (fingerprints: string[]) => void
}) {
  const { t } = useTranslation()
  const upload = useUploadTrustedCas()
  const [file, setFile] = useState<{ name: string; base64: string } | null>(null)

  function read(picked: File) {
    upload.reset()
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result)
      setFile({ name: picked.name, base64: result.slice(result.indexOf(',') + 1) })
    }
    reader.readAsDataURL(picked)
  }

  return (
    <Dialog title={t('infrastructure.trustedCas.add')} onClose={onClose}>
      <div className="space-y-4">
        <FilePicker
          label={t('infrastructure.trustedCas.file')}
          note={t('infrastructure.trustedCas.fileNote')}
          prompt={t('infrastructure.trustedCas.choose')}
          fileName={file?.name}
          onSelect={read}
        />
        {upload.error != null && <ErrorDetails error={upload.error} />}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button
            variant="primary"
            disabled={!file?.base64 || upload.isPending}
            onClick={() =>
              file &&
              upload.mutate(file.base64, {
                onSuccess: (result) => {
                  onUploaded([...result.added, ...result.known])
                  onClose()
                },
              })
            }
          >
            {t('infrastructure.trustedCas.add')}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

/**
 * Which probes are to trust the chosen CAs.
 *
 * Two buttons rather than one "save", as for the endpoints: adding trust to a
 * host and taking it away are different decisions, and the counts on the
 * buttons say how many probes each of them would really change.
 */
function TrustedCaProbesDialog({
  cas,
  onClose,
}: {
  cas: TrustedCa[]
  onClose: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { probes, nameOfProbe } = useProbeNames()
  const change = useChangeTrustedCas()
  const [selected, setSelected] = useState<Set<string>>(new Set())

  // An expired CA is only ever taken off a probe; the server refuses the rest.
  const assignable = cas.filter((entry) => entry.status !== 'expired')
  const heldBy = (account: string) =>
    cas.filter((entry) => entry.probes.includes(account)).length
  const chosen = probes.filter((probe) => selected.has(probe.id))
  const toAdd = chosen.filter((probe) =>
    assignable.some((entry) => !entry.probes.includes(probe.nats_username)),
  )
  const toRemove = chosen.filter((probe) => heldBy(probe.nats_username) > 0)
  const all = probes.length > 0 && selected.size === probes.length

  function toggle(id: string) {
    const next = new Set(selected)
    if (!next.delete(id)) next.add(id)
    setSelected(next)
  }

  const started = {
    onSuccess: (accepted: { job_id: string }) => {
      onClose()
      navigate(`/jobs/${accepted.job_id}`)
    },
  }

  return (
    <Dialog title={t('infrastructure.trustedCas.chooseProbes')} onClose={onClose}>
      <div className="space-y-4">
        <ul className="text-ink text-sm">
          {cas.map((entry) => (
            <li key={entry.sha256}>{entry.subject}</li>
          ))}
        </ul>
        <p className="text-ink-2 text-sm">{t('infrastructure.trustedCas.scope')}</p>

        {probes.length === 0 ? (
          <p className="text-ink-3 text-sm">{t('infrastructure.iperf.probesEmpty')}</p>
        ) : (
          <ul className="divide-rule border-rule-2 rounded-control max-h-64 divide-y overflow-y-auto border">
            <li>
              <label className="flex cursor-pointer items-center gap-2 px-2.5 py-2 text-sm">
                <input
                  type="checkbox"
                  checked={all}
                  onChange={() =>
                    setSelected(all ? new Set() : new Set(probes.map((probe) => probe.id)))
                  }
                />
                <span className="text-ink-2">{t('infrastructure.trustedCas.allProbes')}</span>
              </label>
            </li>
            {probes.map((probe) => {
              const held = heldBy(probe.nats_username)
              return (
                <li key={probe.id}>
                  <label className="flex cursor-pointer items-center gap-2 px-2.5 py-2 text-sm">
                    <input
                      type="checkbox"
                      checked={selected.has(probe.id)}
                      onChange={() => toggle(probe.id)}
                    />
                    <span className="text-ink min-w-0 flex-1 truncate">
                      {nameOfProbe(probe)}
                    </span>
                    {held > 0 && (
                      <Badge tone={held === cas.length ? 'ok' : 'neutral'}>
                        {t('infrastructure.trustedCas.assigned', {
                          held,
                          total: cas.length,
                        })}
                      </Badge>
                    )}
                  </label>
                </li>
              )
            })}
          </ul>
        )}

        {change.error != null && <ErrorDetails error={change.error} />}

        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <PermissionGate permission="probe.update">
            <Button
              variant="danger"
              disabled={change.isPending || toRemove.length === 0}
              onClick={() =>
                change.mutate(
                  {
                    probeIds: toRemove.map((probe) => probe.id),
                    unassign: cas.map((entry) => entry.sha256),
                  },
                  started,
                )
              }
            >
              {t('infrastructure.trustedCas.removeFrom', { count: toRemove.length })}
            </Button>
            <Button
              variant="primary"
              disabled={change.isPending || toAdd.length === 0}
              onClick={() =>
                change.mutate(
                  {
                    probeIds: toAdd.map((probe) => probe.id),
                    assign: assignable.map((entry) => entry.sha256),
                  },
                  started,
                )
              }
            >
              {t('infrastructure.iperf.deployTo', { count: toAdd.length })}
            </Button>
          </PermissionGate>
        </div>
      </div>
    </Dialog>
  )
}

function RemoveDialog({ ca, onClose }: { ca: TrustedCa; onClose: () => void }) {
  const { t } = useTranslation()
  const remove = useRemoveTrustedCa()

  return (
    <ConfirmDialog
      title={t('infrastructure.trustedCas.removeTitle')}
      body={t('infrastructure.trustedCas.removeBody', { subject: ca.subject })}
      confirmLabel={t('common.remove')}
      cancelLabel={t('common.cancel')}
      pending={remove.isPending}
      error={remove.error ? <ErrorDetails error={remove.error} /> : undefined}
      onConfirm={() => remove.mutate(ca.sha256, { onSuccess: onClose })}
      onClose={onClose}
    />
  )
}
