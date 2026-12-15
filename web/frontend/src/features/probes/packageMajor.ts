/**
 * The major version of a prtgmpprobe package string such as "3.11.0-1", or
 * null when there is none to read.
 *
 * 3.x speaks NATS and 4.x talks to the PRTG core directly, so the major
 * version decides which actions a probe is offered - the move to 4.x only to
 * a 3.x probe.
 */
export function packageMajor(version: string | null | undefined): number | null {
  const match = version?.match(/^(\d+)\./)
  return match ? Number(match[1]) : null
}

/** A probe that can still be moved from 3.x to 4.x. */
export function canMoveToMpp4(version: string | null | undefined): boolean {
  return packageMajor(version) === 3
}
