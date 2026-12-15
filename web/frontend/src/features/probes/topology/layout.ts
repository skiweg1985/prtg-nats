import type { ProbeSummary } from '@/api/types'
import { packageMajor } from '../packageMajor'

export type Point = [number, number, number]
export type EdgeState = 'connected' | 'disconnected' | 'unknown'
export type Group = 'nats' | 'core' | 'none'
export interface TopologyNode {
  id: string
  name: string
  position: Point
  radius: number
  probe?: ProbeSummary
  target?: 'nats' | 'core'
  edge: EdgeState
  /** Radius of the ground a peer's probes take up. */
  reach?: number
}

export function probeLink(probe: ProbeSummary): Pick<TopologyNode, 'edge' | 'target'> {
  if (probe.nats_connection === 'not_used' || packageMajor(probe.package_version) === 4) {
    const p = probe.prtg
    const measured = p.source === 'api' && !p.stale && p.last_attempt === 'ok'
    const edge = measured && (p.state === 'connected' || p.state === 'disconnected') ? p.state : 'unknown'
    return { target: 'core', edge }
  }
  if (packageMajor(probe.package_version) === 3 || probe.nats_connection === 'connected') {
    return { target: 'nats', edge: probe.nats_connection }
  }
  // No version and no session: nothing says whether this probe would talk to
  // NATS or to the Core, so it gets no link rather than a guessed one.
  return { edge: 'unknown' }
}

export interface ClusterPlan { nats: Point; core: Point; natsReach: number; coreReach: number }

const rim = 0.7
const ground = 0.3
export const ringRadius = (ring: number) => 1.9 + ring * 1.1

/** Half the angle a ring leaves open at the back. A peer hangs above its
 * probes, so from the home view it is seen in front of the ground behind it.
 * That lane stays empty and the peer covers no probe. */
export const ringGap = (ring: number) => Math.asin(Math.min(1, 1.05 / ringRadius(ring)))

function seat(index: number) {
  let ring = 0
  let capacity = 8
  while (index >= capacity) {
    index -= capacity
    ring++
    capacity = (ring + 1) * 8
  }
  // A ring fills from the front, alternating right and left, so a few probes
  // sit together where they are seen best.
  const step = (2 * Math.PI - 2 * ringGap(ring)) / capacity
  const side = index % 2 ? -1 : 1
  return { ring, angle: Math.PI / 2 + side * step * (Math.floor(index / 2) + 0.5) }
}

/** Two clusters side by side: probes that talk to NATS lie around NATS, the
 * ones that talk to the Core directly lie around the Core. The sizes come
 * from the highest seat ever given out, so a filter never moves a cluster.
 * A peer hangs higher the wider its cluster is, so the links of the outer
 * rings clear the probes of the inner ones. */
export function clusterPlan(natsSeats: number, coreSeats: number): ClusterPlan {
  const outer = (seats: number) => seats ? ringRadius(seat(seats - 1).ring) : 0
  const reach = (seats: number) => seats ? outer(seats) + rim : 1.5
  const lift = (seats: number) => Math.max(1.05, 0.2 + 0.31 * outer(seats))
  const natsReach = reach(natsSeats), coreReach = reach(coreSeats), gap = 0.6
  return { nats: [coreReach + gap / 2, lift(natsSeats), 0], core: [-natsReach - gap / 2, lift(coreSeats), 0], natsReach, coreReach }
}

export function clusterSeat(plan: ClusterPlan, group: Group, index: number): Point {
  if (group === 'none') {
    // Probes without a known peer wait in a row in front of both clusters.
    return [(index % 12 - 5.5) * 1.1, ground, Math.max(plan.natsReach, plan.coreReach) + 0.9 + Math.floor(index / 12) * 1.1]
  }
  const centre = plan[group]
  const { ring, angle } = seat(index)
  return [centre[0] + Math.cos(angle) * ringRadius(ring), ground, centre[2] + Math.sin(angle) * ringRadius(ring)]
}

/** The rings a cluster of this reach uses, innermost first. */
export const clusterRings = (reach: number) => Array.from({ length: Math.max(0, Math.round((reach - rim - ringRadius(0)) / 1.1) + 1) }, (_, ring) => ring)
