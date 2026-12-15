import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'

import type { Mpp4Readiness, MppMajor } from '@/api/types'
import { useAuth } from '@/app/providers'
import { Spinner } from '@/components/ui/primitives'

const MAJORS: MppMajor[] = [4, 3]
type Unavailable = 'tunnel_unconfigured' | 'not_configured' | undefined

/**
 * Which prtgmpprobe generation a new probe starts on, with the reason beside
 * it.
 *
 * 4.x is the default only where the platform has connected to the PRTG
 * core's probe adapter itself and the overlay carries the core, so every new
 * probe has a way there. Everywhere else 3.x stays the default and the text
 * says what 4.x would need: the operator may still choose it, and the
 * enrolment checks the way from the probe before it installs anything.
 */
export function MppGenerationChoice({
  value,
  onChange,
  readiness,
  pending,
  unavailable,
}: {
  /** Null while the recommendation is still out and nobody has chosen. */
  value: MppMajor | null
  onChange: (major: MppMajor) => void
  readiness: Mpp4Readiness | undefined
  pending: boolean
  unavailable: Unavailable
}) {
  const { t } = useTranslation()

  return (
    <fieldset className="space-y-2">
      <legend className="mb-1 text-sm font-medium">
        {t('probes.enroll.generation.legend')}
      </legend>
      {MAJORS.map((major) => {
        const disabled = major === 4 && unavailable !== undefined
        return (
          <label
            key={major}
            className={`flex items-start gap-2 text-sm ${disabled ? 'text-ink-3' : ''}`}
          >
            <input
              type="radio"
              name="mpp-generation"
              className="mt-1"
              checked={value === major}
              disabled={disabled}
              onChange={() => onChange(major)}
            />
            <span>
              <span className="font-medium">
                {t(`probes.enroll.generation.options.${major}.name`)}
              </span>
              <span className="text-ink-3 block">
                {t(`probes.enroll.generation.options.${major}.hint`)}
              </span>
            </span>
          </label>
        )
      })}
      <ReadinessNote readiness={readiness} pending={pending} chosen={value} unavailable={unavailable} />
    </fieldset>
  )
}

function ReadinessNote({
  readiness,
  pending,
  chosen,
  unavailable,
}: {
  readiness: Mpp4Readiness | undefined
  pending: boolean
  chosen: MppMajor | null
  unavailable: Unavailable
}) {
  const { t } = useTranslation()
  const { can } = useAuth()

  if (pending) {
    return (
      <p className="text-ink-3 flex items-center gap-2 text-xs" role="status">
        <Spinner />
        {t('probes.enroll.generation.checking')}
      </p>
    )
  }
  // The check failed as a request (permission, network): nothing to say
  // about the core, and 3.x stays the default. Whoever picks 4.x anyway still
  // learns what follows the enrolment.
  if (!readiness) {
    return chosen === 4 ? (
      <p className="text-ink-3 text-xs">{t('probes.enroll.generation.afterwards')}</p>
    ) : null
  }

  const lines: string[] = []
  if (unavailable === 'tunnel_unconfigured') {
    return (
      <p className="text-ink-3 text-xs">
        {t('errors.probe.tunnel_core_missing')} {t('errors.probe.tunnel_core_missing.action')}
      </p>
    )
  }
  if (unavailable === 'not_configured') {
    return (
      <p className="text-ink-3 text-xs">
        {t('probes.enroll.generation.notConfigured')}{' '}
        {can('system.read') && (
          <Link className="text-accent underline" to="/settings">
            {t('probes.enroll.generation.toSettings')}
          </Link>
        )}
      </p>
    )
  }
  if (readiness.recommended_major === 4) {
    lines.push(t('probes.enroll.generation.recommended'))
  } else if (readiness.adapter === 'ready') {
    lines.push(t('probes.enroll.generation.readyWithoutOverlay'))
  } else {
    lines.push(t(`probes.enroll.generation.adapter.${readiness.adapter}`))
  }
  if (chosen === 4) lines.push(t('probes.enroll.generation.afterwards'))

  return (
    <div className="text-ink-3 space-y-1 text-xs">
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
      {readiness.adapter_details && readiness.adapter !== 'ready' && (
        <p className="break-words font-mono">{readiness.adapter_details}</p>
      )}
    </div>
  )
}
