/**
 * The major version of a prtgmpprobe package string such as "3.11.0-1", or
 * null when there is none to read.
 *
 * 3.x speaks NATS and 4.x talks to the PRTG core directly, so the major
 * version decides which actions a probe is offered - the move to 4.x only to
 * a 3.x probe.
 */
export function packageMajor(version: string | null | undefined): number | null {
  // A Debian epoch ("1:3.11.0-1") precedes the upstream version; the backend
  // skips it the same way when it refuses a 4.x package at enrollment.
  const match = version?.match(/^(?:\d+:)?(\d+)\./)
  return match ? Number(match[1]) : null
}

/**
 * The major version the PRTG handoff is written for.
 *
 * Until its first observation a probe reports no package at all. A finished
 * enrollment already settles it: the invitation named the generation, and
 * the job installed that one or failed. 3 where nothing says otherwise - a
 * job from before 4.x could be chosen only ever enrolled 3.x. A version seen
 * since then still wins, because the probe may have been moved in the
 * meantime.
 */
export function handoffMajor(
  version: string | null | undefined,
  enrolled: boolean,
  enrolledMajor: number = 3,
): number | null {
  return packageMajor(version) ?? (enrolled ? enrolledMajor : null)
}

/** The generation a finished enrollment job installed, from its result. */
export function enrolledMajorOf(result: Record<string, unknown> | null | undefined): 3 | 4 {
  return result?.mpp_major === 4 ? 4 : 3
}

/** A probe that can still be moved from 3.x to 4.x. */
export function canMoveToMpp4(version: string | null | undefined): boolean {
  return packageMajor(version) === 3
}
