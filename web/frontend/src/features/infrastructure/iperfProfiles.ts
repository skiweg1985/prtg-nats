import type { IperfEndpoint } from '@/api/types'

/**
 * How many registered endpoints each probe holds.
 *
 * The number is the whole rule. At one, that probe also carries the "default"
 * profile alias: the sensor reads address, port and user out of it, and a
 * sensor object in PRTG needs no connection parameter at all. From two on the
 * alias is removed, and every object there has to name its own profile.
 *
 * Which makes crossing that threshold the moment worth warning about, and this
 * the function that sees it coming.
 */
export function endpointsHeldByProbe(
  endpoints: IperfEndpoint[] | undefined,
): Map<string, number> {
  const held = new Map<string, number>()
  for (const endpoint of endpoints ?? []) {
    for (const holder of endpoint.holders) {
      // Taken from the holder rather than counted here: the server works the
      // same number out for the alias, and two answers could drift.
      held.set(holder.probe, holder.endpoints_held)
    }
  }
  return held
}

/**
 * Which probes cross the alias threshold if the change goes through.
 *
 * Shared by both ways of changing an assignment - from the endpoint, many
 * probes at once, and from the probe, one endpoint at a time - so the warning
 * cannot say one thing on one page and another on the other. A probe at zero
 * is not affected: it is about to receive the alias, not lose it.
 */
export function aliasChanges(
  adding: string[],
  removing: string[],
  heldByProbe: Map<string, number>,
): { losingAlias: string[]; regainingAlias: string[] } {
  return {
    losingAlias: adding.filter((name) => (heldByProbe.get(name) ?? 0) === 1),
    regainingAlias: removing.filter((name) => (heldByProbe.get(name) ?? 0) === 2),
  }
}
