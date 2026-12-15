import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'

/** Where a probe's radio interfaces are, for the step after a rollout. */
export const INTERFACES_ANCHOR = 'interfaces'

/**
 * Scrolls to the element with this id when the address names it.
 *
 * The router leaves the fragment alone, and the cards a follow-up step points
 * at - a probe's endpoints, its radio interfaces - sit below a table that can
 * fill the screen. `ready` is for a card that appears only once its data is
 * in: scrolling before it is rendered finds nothing.
 */
export function useScrollToAnchor(id: string, ready: boolean) {
  const { hash } = useLocation()
  useEffect(() => {
    if (!ready || hash !== `#${id}`) return
    // jsdom has no scrollIntoView; a browser always does.
    document.getElementById(id)?.scrollIntoView?.({ block: 'start' })
  }, [hash, id, ready])
}
