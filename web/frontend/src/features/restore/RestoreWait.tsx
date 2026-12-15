import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { request } from '@/api/client'
import { keys } from '@/api/hooks'
import type { AuthState } from '@/api/types'
import { Banner, Button, Spinner } from '@/components/ui/primitives'

export function RestoreWait({
  fromSetup,
  onReady,
}: {
  fromSetup: boolean
  onReady: (state: 'returned' | 'idle') => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [timedOut, setTimedOut] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let delay = 1000
    let timer = window.setTimeout(poll, delay)
    const deadline = window.setTimeout(() => {
      controller.abort()
      window.clearTimeout(timer)
      setTimedOut(true)
    }, 180_000)

    async function poll() {
      try {
        const state = await request<AuthState>('/auth/state', {
          signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
        })
        // A 200 can still be the old process. Setup requires an export with
        // users, whereas maintenance can also restore a pre-account export.
        if (
          !signal.aborted &&
          state.authenticated === false &&
          (!fromSetup || !state.setup_required)
        ) {
          client.removeQueries({ type: 'inactive' })
          client.setQueryData(keys.auth, state)
          onReady(state.setup_required ? 'idle' : 'returned')
          return
        }
      } catch {
        // Both the proxy and the API go away during the swap.
      }
      delay = Math.min(delay * 2, 8000)
      if (!signal.aborted) timer = window.setTimeout(poll, delay)
    }
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.clearTimeout(deadline)
    }
  }, [client, fromSetup, onReady])

  return (
    <div className="mx-auto flex min-h-screen max-w-md items-center justify-center p-4">
      {timedOut ? (
        <Banner
          action={
            <Button onClick={() => window.location.reload()}>
              {t('system.restore.reload')}
            </Button>
          }
        >
          {t('system.restore.timeout')}
        </Banner>
      ) : (
        <p role="status" className="flex items-center gap-2 text-sm">
          <Spinner /> {t('system.restore.waiting')}
        </p>
      )}
    </div>
  )
}
