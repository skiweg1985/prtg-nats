import { Component, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { CircleCheck, CircleDashed, CircleX, Crosshair, Maximize, Minus, Pause, Play, Plus, RotateCcw, TriangleAlert } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useSystemStatus } from '@/api/hooks'
import type { ProbeStatus, ProbeSummary } from '@/api/types'
import { useAuth, useTheme } from '@/app/providers'
import { IconButton, Input, Select } from '@/components/ui/primitives'
import { useUrlState } from '@/utils/urlState'
import TopologyScene, { type CameraRequest, type SceneColors } from './TopologyScene'
import { TopologyPanel } from './TopologyPanel'
import { clusterPlan, clusterSeat, probeLink, type Group, type TopologyNode } from './layout'
import { useMessageRates } from './traffic'

const marks = { healthy: CircleCheck, degraded: TriangleAlert, unreachable: CircleX, pending: CircleDashed, enrolled: CircleDashed }
const tones = { healthy: 'text-ok', degraded: 'text-warn', unreachable: 'text-danger', pending: 'text-neutral', enrolled: 'text-accent' }

function gpuColors(dark: boolean): SceneColors {
  // CSS can resolve OKLCH tokens; WebGL needs sRGB values.
  const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })
  const style = getComputedStyle(document.documentElement)
  /** A token, optionally moved in lightness and chroma. */
  function color(key: string, lighter = 0, richer = 0) {
    if (!ctx) return '#818c96'
    const raw = style.getPropertyValue(`--color-${key}`).trim()
    ctx.fillStyle = raw
    // A browser without relative colours ignores this and keeps the token.
    if (lighter || richer) ctx.fillStyle = `oklch(from ${raw} calc(l + ${lighter}) calc(c + ${richer}) h)`
    ctx.fillRect(0, 0, 1, 1)
    const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data
    return `rgb(${r}, ${g}, ${b})`
  }
  return {
    dark, ground: color('paper'), card: color('surface'), inset: color('surface-2'), ink: color('ink'), line: color('ink-3'), rule: color('rule-2'),
    accent: color('accent'), neutral: color('neutral'),
    // The status tokens are tuned for text: dark on white, pale on graphite.
    // As the fill of a lit ball they need the middle of their ramp.
    fill: dark
      ? { healthy: color('ok'), degraded: color('warn'), unreachable: color('danger', -0.16, 0.07) }
      : { healthy: color('ok', 0.14, 0.02), degraded: color('warn', 0.19, 0.015), unreachable: color('danger', 0.08) },
  }
}

export class SceneBoundary extends Component<{ children: ReactNode; onFailure: () => void }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  componentDidCatch() { this.props.onFailure() }
  render() { return this.state.failed ? null : this.props.children }
}

interface Props {
  fleet: ProbeSummary[]
  nameOf: (p: ProbeSummary) => string
  onFailure: () => void
}

export default function TopologyView({ fleet, nameOf, onFailure }: Props) {
  const { t } = useTranslation()
  const { resolved } = useTheme()
  const { can } = useAuth()
  const system = useSystemStatus(can('system.read'))
  const { params, update } = useUrlState()
  const q = params.get('q') ?? ''
  // Search and status are the filters this view can show. The list has more;
  // applying those here would thin out the graph without saying why.
  const status = params.getAll('status').filter((s): s is ProbeStatus => s in marks)
  const statusKey = status.join(' ')
  const [selected, setSelected] = useState<string | null>(null)
  const [hover, setHover] = useState<string | null>(null)
  const [command, send] = useState<CameraRequest>({ action: 'reset' })
  const [full, setFull] = useState(false)
  const [visible, setVisible] = useState(!document.hidden)
  const [reduced, setReduced] = useState(() => window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  const [paused, setPaused] = useState(false)
  const [trace, setTrace] = useState<{ id: string; sequence: number } | null>(null)
  const rates = useMessageRates(visible && can('probe.read'))
  const host = useRef<HTMLDivElement>(null)
  const labels = useRef(new Map<string, HTMLButtonElement>())
  const [colors, setColors] = useState(() => gpuColors(resolved === 'dark'))
  useEffect(() => {
    const frame = requestAnimationFrame(() => setColors(gpuColors(resolved === 'dark')))
    return () => cancelAnimationFrame(frame)
  }, [resolved])
  const seats = useRef({ taken: new Map<string, number>(), next: { nats: 0, core: 0, none: 0 } })
  const nodes = useMemo(() => {
    const sorted = [...fleet].sort((a, b) => a.id.localeCompare(b.id))
    // A probe has one seat in every cluster it has been in. It moves when its
    // peer changes, e.g. after a 4.x migration, and returns to its old seat if
    // it changes back, so a flapping connection cannot grow a cluster.
    const seatOf = (p: ProbeSummary) => {
      const group: Group = probeLink(p).target ?? 'none'
      const key = `${group}/${p.id}`
      if (!seats.current.taken.has(key)) seats.current.taken.set(key, seats.current.next[group]++)
      return { group, index: seats.current.taken.get(key)! }
    }
    const seated = new Map(sorted.map((p) => [p.id, seatOf(p)]))
    const plan = clusterPlan(seats.current.next.nats, seats.current.next.core)
    const result: TopologyNode[] = [
      { id: 'nats', name: t('topology.nats'), position: plan.nats, radius: 0.44, edge: 'unknown', reach: plan.natsReach },
      { id: 'core', name: t('topology.core'), position: plan.core, radius: 0.44, edge: 'unknown', reach: plan.coreReach },
    ]
    const term = q.trim().toLowerCase()
    for (const p of sorted) {
      const name = nameOf(p)
      const searchable = [name, p.host, p.nats_username, p.probe_name, p.display_name].join(' ')
      if ((statusKey && !statusKey.split(' ').includes(p.status)) || !searchable.toLowerCase().includes(term)) continue
      const seat = seated.get(p.id)!
      result.push({ id: p.id, name, probe: p, position: clusterSeat(plan, seat.group, seat.index), radius: 0.32, ...probeLink(p) })
    }
    return result
  }, [fleet, statusKey, nameOf, q, t])
  const picked = nodes.find((n) => n.id === selected)
  const hot = nodes.find((n) => n.id === hover)
  // A trace belongs to one selection. Kept past it, it would play again
  // whenever its probe is picked the next time.
  const choose = useCallback((id: string | null) => { setSelected(id); setTrace(null) }, [])
  const select = useCallback((id: string, focus = false) => {
    choose(id)
    send({ action: focus ? 'focus' : 'select', id })
  }, [choose])
  useEffect(() => {
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
    const updateMotion = () => setReduced(motion.matches)
    const onVisibility = () => setVisible(!document.hidden)
    const onFull = () => setFull(document.fullscreenElement === host.current)
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { choose(null); setHover(null) } }
    updateMotion()
    motion.addEventListener('change', updateMotion)
    document.addEventListener('keydown', onKey)
    document.addEventListener('visibilitychange', onVisibility)
    document.addEventListener('fullscreenchange', onFull)
    return () => {
      motion.removeEventListener('change', updateMotion)
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('visibilitychange', onVisibility)
      document.removeEventListener('fullscreenchange', onFull)
    }
  }, [choose])
  const count = nodes.length - 2
  return <div ref={host} className="border-rule rounded-card bg-surface flex min-h-0 flex-col overflow-hidden border fullscreen:h-screen">
    <div className="border-rule flex flex-wrap items-center gap-2 border-b px-3 py-2">
      <div className="min-w-24 max-w-48 flex-1"><Input className="w-full min-w-0" type="search" aria-label={t('common.search')} placeholder={t('common.search')} value={q} onChange={(e) => update({ q: e.target.value })} /></div>
      <div className="max-w-44"><Select aria-label={t('probes.columns.status')} value={status.length > 1 ? '*' : status[0] ?? ''} onChange={(e) => { if (e.target.value !== '*') update({ status: e.target.value || null }) }}>
        <option value="">{t('topology.allStates')}</option>
        {/* Several states can come along from the list; the choice names them. */}
        {status.length > 1 && <option value="*">{status.map((s) => t(`status.probe.${s}`)).join(', ')}</option>}
        {(Object.keys(marks) as ProbeStatus[]).map((s) => <option key={s} value={s}>{t(`status.probe.${s}`)}</option>)}
      </Select></div>
      <span className="text-ink-2 ml-auto text-xs">{t('topology.count', { count })}</span>
      {!reduced && <IconButton icon={paused ? Play : Pause} label={t(paused ? 'topology.resume' : 'topology.pause')} aria-pressed={paused} onClick={() => setPaused(!paused)} />}
      {document.fullscreenEnabled && <IconButton icon={Maximize} label={t('topology.fullscreen')} aria-pressed={full} onClick={() => { void (full ? document.exitFullscreen() : host.current?.requestFullscreen())?.catch(() => {}) }} />}
    </div>
    <div className={`flex min-h-0 flex-col lg:flex-row ${full ? 'flex-1 overflow-y-auto' : 'lg:h-[clamp(24rem,65vh,52rem)]'}`}>
      <div className="relative min-h-80 min-w-0 flex-1 isolate lg:min-h-0">
        <div className="absolute inset-0"><SceneBoundary onFailure={onFailure}><TopologyScene nodes={nodes} rates={rates} trace={trace?.id === picked?.id ? trace : null} selected={picked?.id ?? null} hover={hover} labels={labels} colors={colors} onSelect={select} onHover={setHover} command={command} visible={visible} reduced={reduced || paused} onFailure={onFailure} /></SceneBoundary></div>
        <div className="pointer-events-none absolute inset-0 overflow-hidden">
          {nodes.map((n) => {
            const p = n.probe
            const Mark = p ? marks[p.status] : null
            const state = p ? t(`status.probe.${p.status}`) : ''
            return <button key={n.id} ref={(el) => { if (el) labels.current.set(n.id, el); else labels.current.delete(n.id) }}
              className={`pointer-events-auto absolute top-0 left-0 flex max-w-48 cursor-pointer items-center gap-1 whitespace-nowrap border-rule bg-surface/90 text-ink rounded-inset border px-1.5 py-0.5 text-sm ${p ? 'font-medium' : 'font-display font-semibold'}`}
              style={{ visibility: 'hidden' }} aria-label={[n.name, state].filter(Boolean).join(', ')} aria-pressed={n.id === selected}
              onMouseEnter={() => setHover(n.id)} onMouseLeave={() => setHover(null)} onFocus={() => setHover(n.id)} onBlur={() => setHover(null)} onClick={() => select(n.id)} onDoubleClick={() => select(n.id, true)}>
              {Mark && p && <Mark size={13} className={tones[p.status]} />}<span className="truncate">{n.name}</span>
            </button>
          })}
        </div>
        {!count && <p className="bg-surface text-ink-2 absolute top-3 left-3 rounded-control px-2 py-1 text-sm">{t(fleet.length ? 'probes.filters.empty' : 'probes.empty')}</p>}
        {hot?.probe && <div role="tooltip" className="bg-surface border-rule absolute top-3 right-3 rounded-control border px-3 py-2 text-xs"><strong>{hot.name}</strong><div>{t(`status.probe.${hot.probe.status}`)} · {hot.probe.host}</div></div>}
        <div className="border-rule bg-surface absolute bottom-3 left-3 flex items-center gap-1 rounded-control border p-1">
          <IconButton icon={Plus} label={t('topology.zoomIn')} onClick={() => send({ action: 'in' })} />
          <IconButton icon={Minus} label={t('topology.zoomOut')} onClick={() => send({ action: 'out' })} />
          <span className="bg-rule mx-0.5 h-4 w-px" />
          <IconButton icon={Crosshair} label={t('topology.fit')} onClick={() => send({ action: 'fit' })} />
          <IconButton icon={RotateCcw} label={t('topology.reset')} onClick={() => send({ action: 'reset' })} />
        </div>
      </div>
      {picked && <TopologyPanel node={picked} system={system.data} rate={picked.probe && picked.target === 'nats' ? rates?.get(picked.probe.nats_username) : undefined}
        onTrace={picked.target ? () => { setTrace({ id: picked.id, sequence: performance.now() }); send({ action: 'select', id: picked.id }) } : undefined}
        coreCount={fleet.filter((p) => probeLink(p).target === 'core').length} onClose={() => choose(null)} />}
    </div>
  </div>
}
