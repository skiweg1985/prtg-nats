import { useCallback, useEffect, useSyncExternalStore } from 'react'
import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router-dom'
import { Circle, CircleCheck, CircleHelp, ClipboardCheck, ExternalLink, X } from 'lucide-react'

import type { SetupChecklist as Checklist, SetupStep } from '@/api/types'
import { useAuth } from '@/app/providers'
import { Badge, ButtonLink, Card, IconButton } from '@/components/ui/primitives'
import { formatDateTime } from '@/utils/format'

/**
 * The way from the first sign-in to the first probe PRTG really sees.
 *
 * Shown on the dashboard until the backend records that milestone, and never
 * again after it on its own: a probe that drops out later belongs in the
 * attention list, not in a beginner's checklist. Anyone may put it away
 * earlier; the guide's dashboard article brings it back with ?checklist=open,
 * done or not.
 *
 * Every step leads to the page where it is done. The checklist tells nobody
 * how a probe is doing - that is the probe list's and PRTG's job.
 */

/** The address parameter the guide links with to bring the checklist back. */
export const CHECKLIST_PARAM = 'checklist'
const HIDDEN_KEY = 'prtg-nats.setup-checklist.hidden'

// Per browser, not per installation: putting it away is one person's choice
// for their own screen. localStorage, so it outlives the tab; unavailable
// storage keeps it in memory until the next reload, and nothing throws.
let hiddenInMemory: boolean | null = null
const listeners = new Set<() => void>()

function readHidden(): boolean {
  if (hiddenInMemory !== null) return hiddenInMemory
  try {
    hiddenInMemory = window.localStorage.getItem(HIDDEN_KEY) === '1'
  } catch {
    hiddenInMemory = false
  }
  return hiddenInMemory
}

function writeHidden(hidden: boolean) {
  hiddenInMemory = hidden
  try {
    if (hidden) window.localStorage.setItem(HIDDEN_KEY, '1')
    else window.localStorage.removeItem(HIDDEN_KEY)
  } catch {
    // The in-memory value carries on.
  }
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** For the tests: forget what this module read, as a new page load would. */
export function resetChecklistMemory() {
  hiddenInMemory = null
}

/**
 * Whether the checklist is shown. An explicit request from the guide wins
 * over everything; otherwise a completed setup or a choice to hide it keeps
 * it away. A backend without the checklist shows none.
 */
export function checklistVisible(
  checklist: Checklist | undefined,
  { requested, hidden }: { requested: boolean; hidden: boolean },
): boolean {
  if (!checklist) return false
  if (requested) return true
  return checklist.completed_at === null && !hidden
}

export function useSetupChecklist(checklist: Checklist | undefined) {
  const [params, setParams] = useSearchParams()
  const hidden = useSyncExternalStore(subscribe, readHidden)
  const requested = params.get(CHECKLIST_PARAM) === 'open'
  const visible = checklistVisible(checklist, { requested, hidden })

  const completed = Boolean(checklist?.completed_at)
  const hide = useCallback(() => {
    // A finished checklist stays away on its own; only an unfinished one
    // needs the browser to remember the choice.
    if (!completed) writeHidden(true)
    if (params.has(CHECKLIST_PARAM)) {
      const next = new URLSearchParams(params)
      next.delete(CHECKLIST_PARAM)
      setParams(next, { replace: true })
    }
  }, [completed, params, setParams])

  // Asked for again: the earlier "hide" no longer stands, so the checklist
  // stays after the parameter is gone, until it is hidden again or done.
  // Only once there is a checklist to show, so a request that meets an
  // older backend leaves the choice alone.
  const present = checklist !== undefined
  useEffect(() => {
    if (present && requested && hidden) writeHidden(false)
  }, [present, requested, hidden])

  return { visible, hide }
}

interface StepAction {
  /** Where the step is done. Absent where it is done elsewhere - on the
      host, or by the setup banner above - and only who may do it is said. */
  to?: string
  label?: string
  /** What doing the step needs, not merely opening the page: a viewer gets
      a note on who does it instead of a link to a page with nothing to do. */
  permission: string
}

/** Permissions only the administrator role holds; the rest the operator
    has as well. Decides which note a reader without them gets. */
const ADMINISTRATOR_ONLY = new Set(['system.settings', 'system.restart', 'probe.create'])

function stepAction(step: SetupStep, t: TFunction): StepAction | null {
  switch (step.key) {
    case 'sign_in':
      return null
    case 'stack':
      // Not configured: "prtg-nats setup" on the host, which the hint
      // names. Runtime incomplete: the banner above this card runs it.
      // NATS down: the maintenance page restarts it.
      return step.detail === 'nats_unavailable'
        ? {
            to: '/infrastructure/maintenance',
            label: t('dashboard.setup.actions.stack'),
            permission: 'system.restart',
          }
        : { permission: 'system.settings' }
    case 'prtg_core':
      return {
        to: '/settings',
        label: t('dashboard.setup.actions.prtgCore'),
        permission: 'system.settings',
      }
    case 'probe_enrolled':
      return step.probe_id
        ? {
            to: `/probes/${step.probe_id}`,
            label: t('dashboard.setup.actions.openProbe'),
            permission: 'probe.update',
          }
        : {
            to: '/probes/new',
            label: t('dashboard.setup.actions.enroll'),
            permission: 'probe.create',
          }
    case 'probe_connected':
      // Nothing to open before there is a probe: the step above leads.
      return step.probe_id
        ? {
            to: `/probes/${step.probe_id}`,
            label: t('dashboard.setup.actions.openProbe'),
            permission: 'probe.update',
          }
        : null
    case 'first_sensor':
      return {
        to: '/sensors',
        label: t('dashboard.setup.actions.sensors'),
        permission: 'deployment.create',
      }
  }
}

/** Where PRTG's own page for the probe helps: approving it, or seeing why
    PRTG lost it. */
const PRTG_PAGE_DETAILS = new Set(['pending_approval', 'disconnected'])

/** The step's own line under its title, or none where the title says it. */
function stepHint(step: SetupStep, t: TFunction): string | null {
  const base = `dashboard.setup.steps.${step.key}`
  if (step.state === 'done') {
    return step.detail ? t(`${base}.done.${step.detail}`, { defaultValue: '' }) || null : null
  }
  return t(`${base}.${step.detail ?? 'open'}`, { defaultValue: '' }) || null
}

export function SetupChecklistCard({
  checklist,
  onHide,
}: {
  checklist: Checklist
  onHide: () => void
}) {
  const { t } = useTranslation()
  const { can } = useAuth()
  const required = checklist.steps.filter((step) => !step.optional)
  const done = required.filter((step) => step.state === 'done').length
  // The one step to do next is the first required one not done; it carries
  // the primary action, the others stay quiet.
  const next = required.find((step) => step.state !== 'done')

  return (
    <Card
      title={
        <>
          {t('dashboard.setup.title')}
          <span className="text-ink-3 text-sm font-normal tabular-nums">
            {t('dashboard.setup.progress', { done, total: required.length })}
          </span>
        </>
      }
      icon={ClipboardCheck}
      action={<IconButton icon={X} label={t('dashboard.setup.hide')} onClick={onHide} />}
      dense
    >
      {checklist.completed_at && (
        <p className="text-ink-2 border-rule border-b px-4 py-2 text-sm">
          {t('dashboard.setup.completedOn', { date: formatDateTime(checklist.completed_at) })}
        </p>
      )}
      <ol className="divide-rule divide-y">
        {checklist.steps.map((step) => {
          const action = step.state === 'done' ? null : stepAction(step, t)
          const allowed = action ? can(action.permission) : false
          const link = action?.to && allowed ? action : null
          const hint = stepHint(step, t)
          const prtgPage =
            step.key === 'probe_connected' &&
            step.state !== 'done' &&
            step.detail !== null &&
            PRTG_PAGE_DETAILS.has(step.detail)
              ? step.object_url
              : null
          return (
            <li
              key={step.key}
              className="flex min-h-11 flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5 sm:flex-nowrap"
            >
              <StepIcon state={step.state} />
              <div className="min-w-0 flex-1">
                <p className="text-ink flex flex-wrap items-center gap-2 text-sm">
                  <span className={step.state === 'done' ? 'text-ink-2' : undefined}>
                    {t(`dashboard.setup.steps.${step.key}.title`)}
                  </span>
                  {step.optional && <Badge tone="neutral">{t('dashboard.setup.optional')}</Badge>}
                  <span className="sr-only">{t(`dashboard.setup.state.${step.state}`)}</span>
                </p>
                {hint && <p className="text-ink-3 mt-0.5 text-xs">{hint}</p>}
                {action && !allowed && (
                  <p className="text-ink-3 mt-0.5 text-xs">
                    {t(
                      ADMINISTRATOR_ONLY.has(action.permission)
                        ? 'dashboard.setup.notAllowed.administrator'
                        : 'dashboard.setup.notAllowed.operator',
                    )}
                  </p>
                )}
              </div>
              {(prtgPage || link) && (
                <div className="flex w-full shrink-0 flex-wrap gap-2 pl-7 sm:w-auto sm:pl-0">
                  {prtgPage && (
                    <ButtonLink
                      to={prtgPage}
                      target="_blank"
                      rel="noopener noreferrer"
                      icon={ExternalLink}
                    >
                      {t('dashboard.setup.actions.openInPrtg')}
                    </ButtonLink>
                  )}
                  {link?.to && (
                    <ButtonLink to={link.to} variant={step === next ? 'primary' : 'ghost'}>
                      {link.label}
                    </ButtonLink>
                  )}
                </div>
              )}
            </li>
          )
        })}
      </ol>
    </Card>
  )
}

function StepIcon({ state }: { state: SetupStep['state'] }) {
  const common = { 'aria-hidden': true, size: 16, strokeWidth: 1.75 } as const
  if (state === 'done') return <CircleCheck {...common} className="text-ok shrink-0" />
  if (state === 'unknown') return <CircleHelp {...common} className="text-ink-3 shrink-0" />
  return <Circle {...common} className="text-ink-3 shrink-0" />
}
