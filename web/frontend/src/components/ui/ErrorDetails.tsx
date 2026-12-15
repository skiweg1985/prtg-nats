import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import { formatError } from '@/utils/format'

import { Button, Mono } from './primitives'

/**
 * The six questions an administrator has when something fails.
 *
 * 1. What failed?  2. Which target?  3. At which step?  4. Likely cause?
 * 5. What can I do?  6. What are the technical details?
 *
 * Cause and action come from optional `<code>.cause` and `<code>.action`
 * translation keys. A code without them still renders the first three answers,
 * so adding an error never produces an empty panel.
 */
export function ErrorDetails({
  error,
  step,
  target,
  guidance,
  extraAction,
  onRetry,
}: {
  error: ApiError | Error
  step?: string | null
  target?: string | null
  guidance?: ReactNode
  extraAction?: ReactNode
  onRetry?: () => void
}) {
  const { t, i18n } = useTranslation()
  const [showRaw, setShowRaw] = useState(false)

  const api = error instanceof ApiError ? error : null
  const messageKey = api?.body.message_key ?? 'errors.internal.unexpected'
  const params = api?.body.params ?? {}
  const details = api ? api.body.details : error.message

  const causeKey = api ? `errors.${api.code}.cause` : null
  const actionKey = api ? `errors.${api.code}.action` : null
  const cause = !guidance && causeKey && i18n.exists(causeKey) && formatError(causeKey, params, '')
  const action = !guidance && actionKey && i18n.exists(actionKey) && formatError(actionKey, params, '')

  return (
    <div className="rounded-card border-danger/30 bg-danger-soft overflow-hidden border">
      <div className="space-y-3 p-4">
        <div>
          <p className="text-danger text-xs font-medium">{t('errors.whatFailed')}</p>
          <p className="text-ink mt-0.5 text-sm font-medium">
            {formatError(messageKey, params, api?.code ?? messageKey)}
          </p>
        </div>

        {target && (
          <div>
            <p className="text-ink-3 text-xs font-medium">{t('errors.affected')}</p>
            <Mono>{target}</Mono>
          </div>
        )}

        {step && (
          <div>
            <p className="text-ink-3 text-xs font-medium">{t('errors.atStep')}</p>
            <p className="text-ink-2 text-sm">{t(`jobs.steps.${step}`, step)}</p>
          </div>
        )}

        {guidance}
        {cause && (
          <div>
            <p className="text-ink-3 text-xs font-medium">{t('errors.likelyCause')}</p>
            <p className="text-ink-2 text-sm">{cause}</p>
          </div>
        )}

        {action && (
          <div>
            <p className="text-ink-3 text-xs font-medium">{t('errors.recommendedAction')}</p>
            <p className="text-ink-2 text-sm">{action}</p>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 pt-1">
          {extraAction}
          {onRetry && api?.retryable !== false && (
            <Button size="sm" variant="secondary" onClick={onRetry}>
              {t('common.retry')}
            </Button>
          )}
          {(details || api?.body.correlation_id) && (
            <Button size="sm" variant="ghost" onClick={() => setShowRaw(!showRaw)}>
              {showRaw
                ? t('common.hideTechnicalDetails')
                : t('common.showTechnicalDetails')}
            </Button>
          )}
        </div>
      </div>

      {showRaw && (details || api?.body.correlation_id) && (
        <div className="border-danger/20 bg-surface-2 border-t px-4 py-3">
          {/* Never translated: this is the machine's own words. */}
          {details && (
            <pre className="text-ink-2 max-h-64 overflow-auto font-mono text-xs whitespace-pre-wrap">
              {details}
            </pre>
          )}
          {api?.body.correlation_id && (
            <p className="text-ink-3 mt-2 font-mono text-[0.6875rem]">
              {t('errors.correlationId')}: {api.body.correlation_id}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
