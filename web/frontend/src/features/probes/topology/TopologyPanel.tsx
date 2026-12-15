import { ArrowUpRight, Route, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useProbe, useProbeLiveStatus, useSensorLogTimeline } from '@/api/hooks'
import type { ProbeSummary, SystemStatus } from '@/api/types'
import { useAuth } from '@/app/providers'
import { Button, ButtonLink, IconButton, Mono } from '@/components/ui/primitives'
import { ProbeStatusText } from '@/components/ui/status'
import { MiniTimeline } from '@/features/sensorLogs/SensorTimeline'
import { formatBytes, formatDateTime, formatRelative } from '@/utils/format'
import type { TopologyNode } from './layout'
import type { Rate } from './traffic'

function Metric({ label, value }: { label: string; value?: string | number | null }) {
  if (value == null || value === '') return null
  return <div className="border-rule flex items-baseline justify-between gap-3 border-b py-2.5 last:border-0">
    <dt className="text-ink-2 text-xs">{label}</dt><dd className="text-right text-xs break-all"><Mono>{value}</Mono></dd>
  </div>
}

function ProbeMetrics({ probe, node }: { probe: ProbeSummary; node: TopologyNode }) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const live = useProbeLiveStatus(probe.id)
  const detail = useProbe(probe.id)
  const history = useSensorLogTimeline(can('sensor_log.read') ? probe.nats_username : undefined, undefined, '24h')
  const timeline = history.data?.probe === probe.nats_username ? history.data : undefined
  const sensor = timeline?.streams[0]?.sensor
  const sys = live.data?.system
  const path = live.data?.path
  const elapsed = sys?.uptime_seconds
  const mem = sys?.memory_total_kb
  const available = sys?.memory_available_kb
  const contact = detail.data?.return_channel?.last_contact_at
  return <>
    <ProbeStatusText status={probe.status} />
    <dl className="mt-3">
      <Metric label={t('probes.columns.host')} value={sys?.hostname ?? detail.data?.observed?.hostname ?? probe.host} />
      <Metric label={t('topology.addresses')} value={sys?.addresses.join(', ')} />
      <Metric label={t('probes.live.dials')} value={node.target ? t(`topology.${node.target}`) : t('probes.live.unknown')} />
      <Metric label={t('probes.live.connection')} value={t(`status.nats.${node.edge}`)} />
      <Metric label={t('topology.rtt')} value={path?.rtt_ms != null ? t('probes.live.rtt', { ms: path.rtt_ms }) : null} />
      <Metric label={t('probes.columns.version')} value={probe.package_version} />
      <Metric label={t('probes.columns.sensors')} value={probe.observed_at ? probe.sensor_count : null} />
      <Metric label={t('probes.columns.deviations')} value={probe.deviation_count || null} />
      <Metric label={t('probes.live.uptime')} value={elapsed == null ? null : t('probes.live.daysHours', { days: Math.floor(elapsed / 86400), hours: Math.floor(elapsed / 3600) % 24 })} />
      <Metric label={t('probes.live.load')} value={sys?.load.join(' / ')} />
      <Metric label={t('probes.live.memory')} value={mem && available != null ? t('probes.live.usedOf', { used: formatBytes((mem - available) * 1024), total: formatBytes(mem * 1024) }) : null} />
      <Metric label={t('topology.contact')} value={contact ? formatRelative(contact) : null} />
      <Metric label={t('probes.columns.observed')} value={probe.observed_at && formatDateTime(probe.observed_at)} />
    </dl>
    {live.isError && <p className="text-warn my-2 text-xs">{t('topology.noMeasurement')}</p>}
    {timeline && sensor && <div className="border-rule my-3 space-y-2 border-t pt-3">
      <p className="text-ink-2 text-xs">{t('topology.history', { sensor })}</p>
      <MiniTimeline timeline={timeline} sensor={sensor} />
    </div>}
    <ButtonLink className="mt-4" to={`/probes/${probe.id}`} icon={ArrowUpRight}>{t('topology.openProbe')}</ButtonLink>
  </>
}

export function TopologyPanel({ node, system, coreCount, onClose, rate, onTrace }: { node: TopologyNode; system?: SystemStatus; coreCount: number; onClose: () => void; rate?: Rate; onTrace?: () => void }) {
  const { t, i18n } = useTranslation()
  const hub = system?.nats
  return <aside aria-label={node.name} className="border-rule bg-surface min-w-0 overflow-y-auto border-t p-4 lg:w-72 lg:shrink-0 lg:border-t-0 lg:border-l">
    <div className="mb-1 flex items-start justify-between gap-3"><h2 className="font-display text-ink text-lg font-semibold break-words">{node.name}</h2><IconButton icon={X} label={t('common.close')} onClick={onClose} /></div>
    {onTrace && <div className="my-2"><Button size="sm" icon={Route} onClick={onTrace}>{t('topology.trace')}</Button></div>}
    {rate && <dl className="mb-2"><Metric label={t('topology.toHub')} value={rate.tx.toLocaleString(i18n.language, { maximumFractionDigits: 1 })} /><Metric label={t('topology.fromHub')} value={rate.rx.toLocaleString(i18n.language, { maximumFractionDigits: 1 })} /></dl>}
    {node.probe ? <ProbeMetrics key={node.id} node={node} probe={node.probe} /> : <dl>
      <Metric label={t('probes.columns.host')} value={node.id === 'core' ? system?.site.prtg_core_ip : system?.site.nats_endpoint} />
      {node.id === 'nats' && <>
        <Metric label={t('probes.columns.status')} value={hub?.available ? t(hub.healthy ? 'status.probe.healthy' : 'status.probe.degraded') : t('probes.live.unknown')} />
        {hub?.available && <>
          <Metric label={t('probes.columns.version')} value={hub.version} />
          <Metric label={t('probes.live.uptime')} value={hub.uptime} />
          <Metric label={t('dashboard.connections')} value={hub.connections} />
        </>}
      </>}
      {node.id === 'core' && <Metric label={t('topology.directProbes')} value={coreCount} />}
    </dl>}
  </aside>
}
