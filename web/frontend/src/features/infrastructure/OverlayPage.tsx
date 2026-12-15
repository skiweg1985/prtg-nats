import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Plus,
  Power,
  PowerOff,
  RefreshCw,
  SlidersHorizontal,
  Trash2,
} from 'lucide-react'

import {
  useOverlay,
  useOverlayAttach,
  useOverlayDetach,
  useOverlayDisable,
  useOverlayEnable,
  useOverlayJob,
  useOverlayMode,
  useOverlayRefresh,
} from '@/api/hooks'
import type { JobAccepted, OverlayMode, OverlayPeer, ProbeSummary } from '@/api/types'
import { PermissionGate } from '@/app/providers'
import { DataTable } from '@/components/ui/DataTable'
import type { Column } from '@/components/ui/DataTable'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import { ProbeLink } from '@/components/ui/ProbeLink'
import { useProbeNames } from '@/features/probes/probeName'
import {
  ActionMenu,
  Banner,
  Button,
  ButtonLink,
  Card,
  DetailRow,
  Dialog,
  Dot,
  EmptyState,
  Field,
  Input,
  Mono,
  PageHeader,
} from '@/components/ui/primitives'
import { formatRelative } from '@/utils/format'

import {
  OverlayAttachDialog,
  OverlayModeDialog,
  pathTone,
  stateIsStale,
} from './overlayMode'

/**
 * The tunnel between this installation and the probes.
 *
 * The list answers the question the overlay exists for, which is not "who is a
 * peer" but "which path is each probe actually on right now". A probe in auto
 * that is on the tunnel means somebody's ordinary route is down - it looks
 * healthy everywhere else, so it is called out here.
 */
export function OverlayPage() {
  const { t } = useTranslation()
  const { data, isLoading, error, refetch } = useOverlay()
  const { probes, nameOf } = useProbeNames()
  const attach = useOverlayAttach()
  const mode = useOverlayMode()
  const detach = useOverlayDetach()
  const refresh = useOverlayRefresh()
  const enable = useOverlayEnable()
  const disable = useOverlayDisable()

  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [dialog, setDialog] = useState<
    'add' | 'mode' | 'remove' | 'enable' | 'disable' | null
  >(null)
  const [endpoint, setEndpoint] = useState('')
  // The last job an action here started. The page stays on the list and
  // follows it, because the list is where its outcome shows.
  const [jobId, setJobId] = useState<string | null>(null)
  const [actionError, setActionError] = useState<Error | null>(null)

  const idFor = useMemo(() => {
    const byName = new Map<string, string>()
    for (const probe of probes) byName.set(probe.nats_username, probe.id)
    return byName
  }, [probes])

  const offOverlay = useMemo(() => {
    const peers = new Set((data?.peers ?? []).map((peer) => peer.nats_username))
    return probes.filter((probe: ProbeSummary) => !peers.has(probe.nats_username))
  }, [data?.peers, probes])

  const onTunnel = (data?.peers ?? []).filter((peer) => peer.last_state === 'tunnel')
  const pinnedOn = (data?.peers ?? []).filter(
    (peer) => peer.mode === 'on' && peer.last_state !== 'tunnel',
  )

  if (error) return <ErrorDetails error={error} onRetry={() => void refetch()} />

  const selectedIds = () =>
    [...selected].map((name) => idFor.get(name)).filter((id): id is string => !!id)

  const close = () => {
    setDialog(null)
    enable.reset()
  }

  // A refused request closes its dialog and says why on the page; a job that
  // started is followed. The table selection is kept on a refusal, so trying
  // again does not mean picking the probes again.
  const follow = ({ clearSelection }: { clearSelection: boolean }) => {
    setActionError(null)
    return {
      onSuccess: (accepted: JobAccepted) => {
        setJobId(accepted.job_id)
        if (clearSelection) setSelected(new Set())
        close()
      },
      onError: (failure: Error) => {
        setActionError(failure)
        close()
      },
    }
  }

  // The dialog starts on what the selected probes already share, so applying
  // it unchanged changes nothing.
  const selectedModes = new Set(
    (data?.peers ?? [])
      .filter((peer) => selected.has(peer.nats_username))
      .map((peer) => peer.mode),
  )
  const commonMode: OverlayMode =
    selectedModes.size === 1 ? [...selectedModes][0] : (data?.default_mode ?? 'auto')

  const columns: Column<OverlayPeer>[] = [
    {
      key: 'probe',
      header: t('infrastructure.overlay.columns.probe'),
      sortValue: (row) => nameOf(row.nats_username),
      searchValue: (row) =>
        `${nameOf(row.nats_username)} ${row.nats_username} ${row.address}`,
      // The account as a second line: the overlay's peer list is keyed by it,
      // and the hub's WireGuard config names peers that way.
      cell: (row) => <ProbeLink username={row.nats_username} account />,
    },
    {
      key: 'address',
      header: t('infrastructure.overlay.columns.address'),
      sortValue: (row) => row.address,
      cell: (row) => <Mono>{row.address}</Mono>,
    },
    {
      key: 'mode',
      header: t('infrastructure.overlay.columns.mode'),
      sortValue: (row) => row.mode,
      // Configuration, not state: plain text. A blue badge made "Auto" look
      // like something to act on.
      cell: (row) => (
        <span className="text-ink-2 text-sm">
          {t(`infrastructure.overlay.modes.${row.mode}.name`)}
        </span>
      ),
    },
    {
      key: 'path',
      header: t('infrastructure.overlay.columns.path'),
      sortValue: (row) => row.last_state ?? '',
      cell: (row) => {
        const state = row.last_state ?? 'unknown'
        const tone = pathTone(row.mode, state)
        // An "auto" probe on the tunnel says why, so the amber explains itself.
        const label =
          row.mode === 'auto' && state === 'tunnel'
            ? t('infrastructure.overlay.paths.tunnelFallback')
            : t(`infrastructure.overlay.paths.${state}`, { defaultValue: state })
        // A path nobody has confirmed for a while is what the probe was
        // doing then, not now: still shown, but greyed and dated.
        const stale = stateIsStale(row)
        return (
          <span className="text-sm">
            <span
              className={`${stale ? 'text-ink-3' : 'text-ink-2'} inline-flex items-center gap-1.5`}
            >
              {tone !== 'neutral' && <Dot tone={tone} />}
              {label}
            </span>
            {stale && (
              <span className="text-ink-3 block text-xs">
                {row.last_state_at
                  ? t('common.stale', { time: formatRelative(row.last_state_at) })
                  : t('infrastructure.overlay.asOfUnknown')}
              </span>
            )}
          </span>
        )
      },
    },
  ]

  return (
    <div className="space-y-4">
      {/* The only nav destination that had no title of its own - every other
          page names itself, and this one starts mid-thought with a card. */}
      <PageHeader title={t('infrastructure.overlay.title')} subtitle={t('infrastructure.overlay.subtitle')} />
      {data && !data.enabled && (
        <Banner
          tone="warn"
          title={t('infrastructure.overlay.disabled.title')}
          action={
            <PermissionGate permission="overlay.enable">
              <Button size="sm" icon={Power} onClick={() => setDialog('enable')}>
                {t('infrastructure.overlay.enable.action')}
              </Button>
            </PermissionGate>
          }
        >
          {t('infrastructure.overlay.disabled.body')}
        </Banner>
      )}
      {data?.enabled && data.interface_up === false && (
        <Banner tone="danger" title={t('infrastructure.overlay.hubDown.title')}>
          {t('infrastructure.overlay.hubDown.body')}
        </Banner>
      )}
      {actionError && <ErrorDetails error={actionError} />}
      {jobId && <OverlayJobNotice key={jobId} jobId={jobId} />}

      <Card
        title={t('infrastructure.overlay.hub')}
        action={
          data?.enabled ? (
            <PermissionGate permission="overlay.enable">
              <Button size="sm" variant="ghost" icon={PowerOff} onClick={() => setDialog('disable')}>
                {t('infrastructure.overlay.disable.action')}
              </Button>
            </PermissionGate>
          ) : undefined
        }
      >
        <dl className="grid gap-x-8 gap-y-1 sm:grid-cols-2">
          <DetailRow label={t('infrastructure.overlay.endpoint')}>
            {data?.endpoint ? <Mono>{data.endpoint}</Mono> : '—'}
          </DetailRow>
          <DetailRow label={t('infrastructure.overlay.hubAddress')}>
            <Mono>{data?.hub_address ?? '—'}</Mono>
          </DetailRow>
          <DetailRow label={t('infrastructure.overlay.subnet')}>
            <Mono>{data?.subnet ?? '—'}</Mono>
          </DetailRow>
          <DetailRow label={t('infrastructure.overlay.defaultMode')}>
            {data ? t(`infrastructure.overlay.modes.${data.default_mode}.name`) : '—'}
          </DetailRow>
        </dl>
      </Card>

      <DataTable
        rows={data?.peers}
        columns={columns}
        rowKey={(row) => row.nats_username}
        isLoading={isLoading}
        emptyTitle={t('infrastructure.overlay.empty.title')}
        emptyHint={t('infrastructure.overlay.empty.hint')}
        searchPlaceholder={t('infrastructure.overlay.search')}
        selection={{
          selected,
          onChange: setSelected,
          actions: (
            <PermissionGate permission="overlay.manage">
              <Button
                size="sm"
                variant="ghost"
                icon={RefreshCw}
                disabled={refresh.isPending}
                onClick={() =>
                  refresh.mutate(
                    { probe_ids: selectedIds() },
                    follow({ clearSelection: false }),
                  )
                }
              >
                {t('infrastructure.overlay.actions.refresh')}
              </Button>
              {/* With the overlay off there is no tunnel to choose; the
                  probe's own page leaves the switch out for the same reason. */}
              {data?.enabled && (
                <Button size="sm" icon={SlidersHorizontal} onClick={() => setDialog('mode')}>
                  {t('infrastructure.overlay.actions.mode')}
                </Button>
              )}
              {/* Taking probes off the tunnel is destructive: in the menu, in
                  danger text, behind its own confirmation. */}
              <ActionMenu
                label={t('common.moreActions')}
                variant="secondary"
                actions={[
                  {
                    key: 'remove',
                    label: t('infrastructure.overlay.actions.remove'),
                    icon: Trash2,
                    tone: 'danger',
                    onSelect: () => setDialog('remove'),
                  },
                ]}
              />
            </PermissionGate>
          ),
        }}
      />

      <PermissionGate permission="overlay.manage">
        <Card title={t('infrastructure.overlay.add.title')}>
          {offOverlay.length === 0 ? (
            <EmptyState
              title={t('infrastructure.overlay.add.allOn')}
              hint={t('infrastructure.overlay.add.allOnHint')}
            />
          ) : (
            <>
              <p className="text-ink-3 mb-3 text-sm">
                {t('infrastructure.overlay.add.body', {
                  count: offOverlay.length,
                })}
              </p>
              <Button icon={Plus} onClick={() => setDialog('add')} disabled={!data?.enabled}>
                {t('infrastructure.overlay.add.action')}
              </Button>
            </>
          )}
        </Card>
      </PermissionGate>

      {dialog === 'add' && data && (
        <AddProbesDialog
          candidates={offOverlay}
          initial={data.default_mode}
          pending={attach.isPending}
          onConfirm={(probeIds, chosen) =>
            attach.mutate(
              { probe_ids: probeIds, mode: chosen },
              follow({ clearSelection: false }),
            )
          }
          onClose={close}
        />
      )}

      {dialog === 'mode' && (
        <OverlayModeDialog
          initial={commonMode}
          pending={mode.isPending}
          onApply={(chosen) =>
            mode.mutate(
              { probe_ids: selectedIds(), mode: chosen },
              follow({ clearSelection: true }),
            )
          }
          onClose={close}
        />
      )}

      {dialog === 'remove' && (
        <Dialog onClose={close} title={t('infrastructure.overlay.actions.remove')}>
          <p className="text-sm">
            {t('infrastructure.overlay.removeBody', { count: selected.size })}
          </p>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="ghost" onClick={close}>
              {t('common.cancel')}
            </Button>
            <Button
              variant="danger"
              disabled={detach.isPending}
              onClick={() =>
                detach.mutate(
                  { probe_ids: selectedIds() },
                  follow({ clearSelection: true }),
                )
              }
            >
              {t('infrastructure.overlay.actions.remove')}
            </Button>
          </div>
        </Dialog>
      )}

      {dialog === 'enable' && (
        <Dialog onClose={close} title={t('infrastructure.overlay.enable.title')}>
          <p className="text-ink-3 mb-3 text-sm">
            {t('infrastructure.overlay.enable.body')}
          </p>
          <Field
            label={t('infrastructure.overlay.endpoint')}
            hint={t('infrastructure.overlay.enable.endpointHint')}
            error={enable.error ? String(enable.error.message) : undefined}
          >
            <Input
              value={endpoint}
              onChange={(event) => setEndpoint(event.target.value)}
              placeholder="nats.example.com"
            />
          </Field>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="ghost" onClick={close}>
              {t('common.cancel')}
            </Button>
            <Button
              disabled={!endpoint.trim() || enable.isPending}
              onClick={() =>
                enable.mutate({ endpoint_host: endpoint.trim() }, { onSuccess: close })
              }
            >
              {t('infrastructure.overlay.enable.confirm')}
            </Button>
          </div>
        </Dialog>
      )}

      {dialog === 'disable' && (
        <Dialog onClose={close} title={t('infrastructure.overlay.disable.title')}>
          <p className="text-sm">{t('infrastructure.overlay.disable.body')}</p>
          {/* The general sentence is not enough to decide on: the probes
              that are on the tunnel right now drop off this host, and those
              set to "on" lose the path they were pinned to. */}
          <AffectedPeers
            peers={onTunnel}
            text={t('infrastructure.overlay.disable.onTunnel', { count: onTunnel.length })}
            tone="danger"
          />
          <AffectedPeers
            peers={pinnedOn}
            text={t('infrastructure.overlay.disable.modeOn', { count: pinnedOn.length })}
            tone="warn"
          />
          {onTunnel.length === 0 && pinnedOn.length === 0 && (
            <p className="text-ink-3 mt-3 text-sm">
              {t('infrastructure.overlay.disable.noneAffected')}
            </p>
          )}
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="ghost" onClick={close}>
              {t('common.cancel')}
            </Button>
            <Button
              variant="danger"
              disabled={disable.isPending}
              onClick={() => disable.mutate(undefined, { onSuccess: close })}
            >
              {t('infrastructure.overlay.disable.action')}
            </Button>
          </div>
        </Dialog>
      )}
    </div>
  )
}

/**
 * Picking the probes to put on the overlay.
 *
 * Its own selection, not the table's: the table holds probes that are on the
 * overlay already, and sending those along re-attached them and quietly set
 * their mode to whatever this dialog said.
 */
function AddProbesDialog({
  candidates,
  initial,
  pending,
  onConfirm,
  onClose,
}: {
  candidates: ProbeSummary[]
  initial: OverlayMode
  pending: boolean
  onConfirm: (probeIds: string[], mode: OverlayMode) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const { nameOfProbe } = useProbeNames()
  const [picked, setPicked] = useState<Set<string>>(new Set())
  return (
    <OverlayAttachDialog
      title={t('infrastructure.overlay.add.dialogTitle')}
      initial={initial}
      pending={pending}
      canConfirm={picked.size > 0}
      onConfirm={(chosen) => onConfirm([...picked], chosen)}
      onClose={onClose}
    >
      <div className="mb-4 space-y-2">
        {candidates.map((probe) => (
          <label key={probe.id} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={picked.has(probe.id)}
              onChange={(event) => {
                const next = new Set(picked)
                if (event.target.checked) next.add(probe.id)
                else next.delete(probe.id)
                setPicked(next)
              }}
            />
            <span>{nameOfProbe(probe)}</span>
          </label>
        ))}
      </div>
    </OverlayAttachDialog>
  )
}

/**
 * Where the last job started here stands.
 *
 * Quiet once it has worked - the list shows the result. A job that failed,
 * fully or for some probes, says so and leads to the job, which is the only
 * place that names the probes and the reason.
 */
function OverlayJobNotice({ jobId }: { jobId: string }) {
  const { t } = useTranslation()
  const job = useOverlayJob(jobId)
  const status = job.data?.status
  if (job.error || status === 'successful' || status === 'cancelled') return null
  const link = (
    <ButtonLink to={`/jobs/${jobId}`} size="sm" variant="secondary">
      {t('infrastructure.overlay.job.open')}
    </ButtonLink>
  )
  if (status === 'failed') {
    return (
      <Banner tone="danger" action={link}>
        {t('infrastructure.overlay.job.failed')}
      </Banner>
    )
  }
  if (status === 'partially_successful') {
    return (
      <Banner tone="warn" action={link}>
        {t('infrastructure.overlay.job.partial')}
      </Banner>
    )
  }
  return (
    <Banner tone="neutral" action={link}>
      {t('infrastructure.overlay.job.running')}
    </Banner>
  )
}

function AffectedPeers({
  peers,
  text,
  tone,
}: {
  peers: OverlayPeer[]
  text: string
  tone: 'danger' | 'warn'
}) {
  const { t } = useTranslation()
  const { nameOf } = useProbeNames()
  if (peers.length === 0) return null
  return (
    <div className="mt-3">
      <p className="text-sm">{text}</p>
      <ul className="mt-1 space-y-0.5">
        {peers.map((peer) => (
          <li key={peer.nats_username} className="flex items-center gap-2 text-sm">
            <Dot tone={tone} />
            {nameOf(peer.nats_username)}
            {/* An old "tunnel" may have recovered since; the date lets the
                reader weigh it instead of the list claiming it is certain. */}
            {stateIsStale(peer) && (
              <span className="text-ink-3 text-xs">
                {peer.last_state_at
                  ? t('common.stale', { time: formatRelative(peer.last_state_at) })
                  : t('infrastructure.overlay.asOfUnknown')}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}
