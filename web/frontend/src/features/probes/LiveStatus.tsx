import { useState } from 'react'
import clsx from 'clsx'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import { Network, Radio, RefreshCw, ScrollText, Server, type LucideIcon } from 'lucide-react'

import { useProbeLiveStatus, useProbePrtgName } from '@/api/hooks'
import type { LiveStatus, PrtgName } from '@/api/types'
import { ApiError } from '@/api/client'
import {
  Button,
  Card,
  DetailRow,
  Dialog,
  Dot,
  Mono,
  RowActions,
  Skeleton,
  StatusText,
} from '@/components/ui/primitives'
import { formatBytes, formatDateTime, formatNumber, formatRelative } from '@/utils/format'

type Tone = 'ok' | 'warn' | 'danger' | 'neutral'

// The watcher's own limit: a tunnel whose last handshake is older than this
// is not a path it falls back to, so the page does not call it connected.
const HANDSHAKE_MAX_AGE = 180
// syslog's scale - 0 emergency to 7 debug - so 4 and below is a warning.
const WARNING_PRIORITY = 4

/**
 * Path, system and service of one probe, asked live when the page opens.
 *
 * The path is drawn because the question somebody opens the page with is
 * "which way does this probe measure right now, and why": a list of rows
 * answered it only after reading all of them. Nothing here is stored; a
 * second answer is one click on "Neu messen".
 */
export function LiveStatusCards({
  probeId,
  unreachable = false,
}: {
  probeId: string
  unreachable?: boolean
}) {
  const { t } = useTranslation()
  const status = useProbeLiveStatus(probeId)
  const prtg = useProbePrtgName(probeId)

  const action = (
    <span className="flex items-center gap-3">
      {status.data && (
        <span className="text-ink-3 text-xs">
          {t('probes.live.measured', {
            time: formatRelative(status.data.measured_at),
          })}
        </span>
      )}
      <Button
        size="sm"
        variant="ghost"
        icon={RefreshCw}
        loading={status.isFetching}
        onClick={() => void status.refetch()}
      >
        {t('probes.live.measure')}
      </Button>
    </span>
  )

  if (status.error) {
    // The banner already explains this outage. Its state check retries the
    // live measurement too. Other failures still need their own explanation.
    if (
      unreachable &&
      status.error instanceof ApiError &&
      status.error.code === 'probe.unreachable'
    ) {
      return null
    }
    return (
      <Card title={t('probes.live.connection')} action={action} className="xl:col-span-2">
        <dl className="px-4 py-1">
          <MeasurementFailed error={status.error} />
        </dl>
      </Card>
    )
  }
  if (!status.data) {
    return (
      <Card title={t('probes.live.connection')} action={action} className="xl:col-span-2">
        <div className="space-y-3 p-4">
          <Skeleton className="h-16" />
          <Skeleton className="h-24" />
        </div>
      </Card>
    )
  }

  const { path, system, service } = status.data
  return (
    <>
      <Card title={t('probes.live.connection')} action={action} className="xl:col-span-2">
        <PathLine status={status.data} />
        <dl className="px-4 pb-1">
          <PathRows status={status.data} />
          <PrtgStatusRow name={prtg.data} />
        </dl>
      </Card>
      <SystemCard system={system} />
      <ServiceCard service={service} targetKind={path.kind} />
    </>
  )
}

/**
 * One row, not the full error panel: the page header already reports a probe
 * that does not answer, and the usual reason here - a helper too old for the
 * request - needs one sentence and the action that fixes it.
 */
function MeasurementFailed({ error }: { error: Error }) {
  const { t, i18n } = useTranslation()
  const api = error instanceof ApiError ? error : null
  const message = t(api?.body.message_key ?? 'errors.internal.unexpected', api?.body.params ?? {})
  // This is a synchronous read. The job log's retry instructions don't apply.
  const actionKey = api ? `probes.live.actions.${api.code}` : null
  return (
    <DetailRow label={t('probes.live.measurement')}>
      {/* Not StatusText: that one never wraps, and an error sentence must. */}
      <span className="text-ink-2 flex items-baseline gap-1.5">
        <span className="relative top-px">
          <Dot tone="warn" />
        </span>
        {message}
      </span>
      {actionKey && i18n.exists(actionKey) && (
        <span className="text-ink-3 block text-xs">{t(actionKey, api?.body.params ?? {})}</span>
      )}
    </DetailRow>
  )
}

function tunnelTone(path: LiveStatus['path']): Tone {
  if (!path.overlay_interface_up) return 'danger'
  if (path.handshake_age === null || path.handshake_age > HANDSHAKE_MAX_AGE) return 'warn'
  return 'ok'
}

function reachTone(reachable: boolean | null): Tone {
  if (reachable === null) return 'neutral'
  return reachable ? 'ok' : 'danger'
}

/** Probe, hub where the tunnel carries the traffic, and the target. */
function PathLine({ status }: { status: LiveStatus }) {
  const { t } = useTranslation()
  const { path, system } = status
  const target = path.kind === 'nats' ? t('probes.live.nats') : t('probes.live.core')
  const address = path.host ? `${path.host}:${path.port ?? ''}` : null
  const protocol = path.protocol?.toUpperCase() ?? null
  const rtt = path.rtt_ms !== null ? t('probes.live.rtt', { ms: path.rtt_ms }) : null
  const last = path.reachable === false ? t('probes.live.noAnswer') : rtt

  return (
    <div
      className="grid items-start gap-y-3 px-4 pt-4 pb-3 md:grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)_auto]"
      aria-label={t('probes.live.pathLabel')}
    >
      <Hop icon={Radio} name={t('probes.live.probe')} value={system.addresses[0] ?? null} />
      {path.via_hub ? (
        <>
          <Link
            tone={tunnelTone(path)}
            left={t('probes.live.tunnel')}
            right={
              path.handshake_age !== null
                ? t('probes.live.handshake', { seconds: path.handshake_age })
                : t('probes.live.noHandshake')
            }
          />
          <Hop icon={Network} name={t('probes.live.hub')} value={path.overlay_endpoint} />
          <Link tone={reachTone(path.reachable)} left={protocol} right={last} />
        </>
      ) : (
        <Link
          tone={reachTone(path.reachable)}
          left={protocol ? `${t('probes.live.direct')} · ${protocol}` : t('probes.live.direct')}
          right={last}
          wide
        />
      )}
      <Hop icon={Server} name={target} value={address} />
    </div>
  )
}

function Hop({
  icon: Icon,
  name,
  value,
}: {
  icon: LucideIcon
  name: string
  value: string | null
}) {
  return (
    <div className="min-w-0 md:w-44">
      <div className="border-rule text-ink-2 bg-surface mb-2 grid size-9 place-items-center rounded-md border">
        <Icon aria-hidden size={16} strokeWidth={1.75} />
      </div>
      <div className="text-sm font-semibold">{name}</div>
      {value && <Mono className="text-ink-3 block truncate">{value}</Mono>}
    </div>
  )
}

function Link({
  tone,
  left,
  right,
  wide,
}: {
  tone: Tone
  left: string | null
  right: string | null
  wide?: boolean
}) {
  const line: Record<Tone, string> = {
    ok: 'bg-ok',
    warn: 'bg-warn',
    danger: 'bg-danger',
    neutral: 'bg-rule-2',
  }
  return (
    <div className={clsx('md:mt-4 md:px-3', wide && 'md:col-span-3')}>
      <div aria-hidden className={clsx('h-0.5 rounded-full', line[tone])} />
      <div className="text-ink-3 mt-1.5 flex justify-between gap-2 text-xs">
        <span>{left}</span>
        <span>{right}</span>
      </div>
    </div>
  )
}

function PathRows({ status }: { status: LiveStatus }) {
  const { t } = useTranslation()
  const { path } = status
  const onOverlay = path.overlay_mode !== 'off'
  const mode = t(`infrastructure.overlay.modes.${path.overlay_mode}.name`, {
    defaultValue: path.overlay_mode,
  })

  return (
    <>
      <DetailRow label={t('probes.live.activePath')}>
        <span className="flex flex-wrap items-center gap-x-2">
          <StatusText tone={path.via_hub ? 'warn' : 'ok'}>
            {path.via_hub ? t('probes.live.viaTunnel') : t('probes.live.directly')}
          </StatusText>
          {onOverlay && (
            <span className="text-ink-3 text-xs">{t('probes.live.mode', { mode })}</span>
          )}
        </span>
      </DetailRow>
      {onOverlay && (
        <>
          <DetailRow label={t('probes.live.tunnel')}>
            <span className="flex flex-wrap items-center gap-x-2">
              <StatusText tone={tunnelTone(path)}>
                {!path.overlay_interface_up
                  ? t('probes.live.tunnelDown')
                  : tunnelTone(path) === 'ok'
                    ? t('probes.live.tunnelUp')
                    : t('probes.live.noHandshake')}
              </StatusText>
              {path.overlay_address && <Mono className="text-ink-3">{path.overlay_address}</Mono>}
            </span>
          </DetailRow>
          <DetailRow label={t('probes.live.direct')}>
            <span className="flex flex-wrap items-center gap-x-2">
              <StatusText tone={reachTone(path.direct_ok)}>
                {path.direct_ok === null
                  ? t('probes.live.unknown')
                  : path.direct_ok
                    ? t('probes.live.reachable')
                    : t('probes.live.unreachable')}
              </StatusText>
              {path.direct_checked_at && (
                <span className="text-ink-3 text-xs">
                  {t('probes.live.checked', {
                    time: formatRelative(path.direct_checked_at),
                  })}
                </span>
              )}
            </span>
          </DetailRow>
        </>
      )}
    </>
  )
}

/** PRTG's own word for the connection, read through the probe's PRTG link. */
function PrtgStatusRow({ name }: { name: PrtgName | undefined }) {
  const { t } = useTranslation()
  if (!name || name.state !== 'ok' || !name.status_in_prtg) return null
  const known: Record<string, Tone> = {
    CONNECTED: 'ok',
    PENDING_APPROVAL: 'warn',
    PROBE_DISCONNECTED: 'danger',
  }
  const tone = known[name.status_in_prtg] ?? 'neutral'
  return (
    <DetailRow label={t('probes.live.inPrtg')}>
      <span className="flex flex-wrap items-center gap-x-2">
        <StatusText tone={tone}>
          {t(`probes.live.prtgStates.${name.status_in_prtg}`, {
            defaultValue: name.status_in_prtg,
          })}
        </StatusText>
        {name.object_id && (
          <Mono className="text-ink-3">{t('probes.live.objectId', { id: name.object_id })}</Mono>
        )}
      </span>
    </DetailRow>
  )
}

function duration(seconds: number | null, t: TFunction) {
  if (seconds === null) return '—'
  const days = Math.floor(seconds / 86_400)
  const hours = Math.floor((seconds % 86_400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  if (days > 0) return t('probes.live.daysHours', { days, hours })
  if (hours > 0) return t('probes.live.hoursMinutes', { hours, minutes })
  return t('probes.live.minutes', { minutes })
}

function SystemCard({ system }: { system: LiveStatus['system'] }) {
  const { t } = useTranslation()
  const used = (total: number | null, part: number | null) =>
    total !== null && part !== null
      ? t('probes.live.usedOf', {
          used: formatBytes(part * 1024),
          total: formatBytes(total * 1024),
        })
      : '—'
  const memoryUsed =
    system.memory_total_kb !== null && system.memory_available_kb !== null
      ? system.memory_total_kb - system.memory_available_kb
      : null

  return (
    <Card
      title={t('probes.live.system')}
      action={system.hostname && <Mono className="text-ink-3">{system.hostname}</Mono>}
    >
      <dl className="px-4 py-1">
        <DetailRow label={t('probes.live.os')}>
          <span className="flex flex-wrap items-center gap-x-2">
            {system.os ?? '—'}
            {(system.arch || system.kernel) && (
              <Mono className="text-ink-3">
                {[system.arch, system.kernel].filter(Boolean).join(' · ')}
              </Mono>
            )}
          </span>
        </DetailRow>
        <DetailRow label={t('probes.live.uptime')}>{duration(system.uptime_seconds, t)}</DetailRow>
        <DetailRow label={t('probes.live.load')}>
          <span className="flex flex-wrap items-center gap-x-2">
            {system.load.length > 0
              ? system.load.map((value) => formatNumber(value)).join(' · ')
              : '—'}
            {system.cpus !== null && (
              <span className="text-ink-3 text-xs">
                {t('probes.live.cpus', { count: system.cpus })}
              </span>
            )}
          </span>
        </DetailRow>
        <DetailRow label={t('probes.live.memory')}>
          {used(system.memory_total_kb, memoryUsed)}
        </DetailRow>
        <DetailRow label={t('probes.live.disk')}>
          {used(system.disk_total_kb, system.disk_used_kb)}
        </DetailRow>
        {system.temperature_celsius !== null && (
          <DetailRow label={t('probes.live.temperature')}>
            {t('probes.live.celsius', {
              value: formatNumber(system.temperature_celsius),
            })}
          </DetailRow>
        )}
        {system.time_synced !== null && (
          <DetailRow label={t('probes.live.clock')}>
            <StatusText tone={system.time_synced ? 'ok' : 'warn'}>
              {system.time_synced ? t('probes.live.synced') : t('probes.live.notSynced')}
            </StatusText>
          </DetailRow>
        )}
      </dl>
    </Card>
  )
}

// "refused" is the expected state right after a move to 4.x, until the
// token is entered in PRTG: something to do, not something broken.
function sessionTone(session: NonNullable<LiveStatus['service']['core_session']>): Tone {
  if (session === 'up') return 'ok'
  if (session === 'none') return 'neutral'
  return 'warn'
}

function serviceTone(state: string | null): Tone {
  if (state === 'active') return 'ok'
  if (state === 'failed') return 'danger'
  if (state === null) return 'neutral'
  return 'warn'
}

function ServiceCard({
  service,
  targetKind,
}: {
  service: LiveStatus['service']
  targetKind: LiveStatus['path']['kind']
}) {
  const { t } = useTranslation()
  const [journalOpen, setJournalOpen] = useState(false)
  const warnings = service.journal.filter(
    (line) => line.priority !== null && line.priority <= WARNING_PRIORITY,
  )
  const lastWarning = warnings.at(-1)

  return (
    <Card
      title={t('probes.live.service')}
      action={<Mono className="text-ink-3">prtg.mpprobe</Mono>}
    >
      <dl className="px-4 py-1">
        <DetailRow label={t('probes.live.state')}>
          <span className="flex flex-wrap items-center gap-x-2">
            <StatusText tone={serviceTone(service.state)}>
              {t(`probes.live.serviceStates.${service.state ?? 'unknown'}`, {
                defaultValue: service.state ?? '—',
              })}
            </StatusText>
            {service.state === 'active' && service.active_seconds !== null && (
              <span className="text-ink-3 text-xs">
                {t('probes.live.since', {
                  duration: duration(service.active_seconds, t),
                })}
              </span>
            )}
          </span>
        </DetailRow>
        {targetKind && (
          <DetailRow label={t('probes.live.dials')}>
            {targetKind === 'core' ? t('probes.live.core') : t('probes.live.nats')}
          </DetailRow>
        )}
        {service.core_session && (
          <DetailRow label={t('probes.live.prtgSession')}>
            <span className="flex flex-wrap items-center gap-x-2">
              <StatusText tone={sessionTone(service.core_session)}>
                {t(`probes.live.prtgSessions.${service.core_session}`)}
              </StatusText>
              {service.core_session === 'refused' && (
                <span className="text-ink-3 text-xs">
                  {t('probes.live.prtgSessionRefusedHint')}
                </span>
              )}
              {service.core_session !== 'none' && service.core_session_at && (
                <span className="text-ink-3 text-xs">
                  {formatRelative(service.core_session_at)}
                </span>
              )}
            </span>
          </DetailRow>
        )}
        <DetailRow label={t('probes.live.restarts')}>
          {service.restarts !== null ? formatNumber(service.restarts) : '—'}
        </DetailRow>
        <DetailRow label={t('probes.live.serviceMemory')}>
          {service.memory_bytes !== null ? formatBytes(service.memory_bytes) : '—'}
        </DetailRow>
        <DetailRow
          label={t('probes.live.lastWarning')}
          actions={
            service.journal.length > 0 && (
              <RowActions>
                <Button
                  size="sm"
                  variant="ghost"
                  icon={ScrollText}
                  onClick={() => setJournalOpen(true)}
                >
                  {t('probes.live.journal')}
                </Button>
              </RowActions>
            )
          }
        >
          {lastWarning ? (
            <span className="flex min-w-0 items-baseline gap-2">
              <span className="text-warn shrink-0 text-xs">{formatRelative(lastWarning.at)}</span>
              <Mono truncate>{lastWarning.message}</Mono>
            </span>
          ) : (
            <span className="text-ink-3">{t('probes.live.noWarning')}</span>
          )}
        </DetailRow>
      </dl>
      {journalOpen && (
        <Dialog
          title={t('probes.live.journalTitle')}
          size="lg"
          onClose={() => setJournalOpen(false)}
        >
          <ul className="divide-rule divide-y">
            {service.journal.map((line) => {
              const warning = line.priority !== null && line.priority <= WARNING_PRIORITY
              return (
                <li
                  key={`${line.at}-${line.message}`}
                  className="grid grid-cols-[9.5rem_minmax(0,1fr)] gap-3 py-1.5"
                >
                  <Mono className={warning ? 'text-warn' : 'text-ink-3'}>
                    {formatDateTime(line.at)}
                  </Mono>
                  <Mono className={clsx('break-words', warning && 'text-warn')}>
                    {line.message}
                  </Mono>
                </li>
              )
            })}
          </ul>
          <div className="mt-4 flex justify-end">
            <Button variant="secondary" onClick={() => setJournalOpen(false)}>
              {t('common.close')}
            </Button>
          </div>
        </Dialog>
      )}
    </Card>
  )
}
