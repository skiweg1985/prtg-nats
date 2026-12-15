import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'

import { useFleetAction, type FleetAction } from '@/api/hooks'
import type { ApiError } from '@/api/client'
import type { ProbeSummary } from '@/api/types'
import {
  ArrowUpCircle,
  ArrowUpFromLine,
  FileBadge,
  PackageCheck,
  RefreshCw,
  Settings2,
  ShieldCheck,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import { useAuth } from '@/app/providers'
import {
  ActionMenu,
  Button,
  CheckboxField,
  Dialog,
  Mono,
} from '@/components/ui/primitives'

import { canMoveToMpp4 } from './packageMajor'
import { probeName } from './probeName'

/**
 * The six probe actions, applied to a selection.
 *
 * Each one exists on the detail page as a single button. What is new here is
 * only the reach: the list already knows which rows need a helper and which
 * carry deviations, and this is what lets that knowledge be acted on without
 * one visit per row.
 */

interface Spec {
  action: FleetAction
  labelKey: string
  icon: LucideIcon
  /**
   * Rare actions wait in the overflow menu, as on the probe page. The fleet
   * bar keeps a different set in view than the detail page: renewing helpers
   * and fixing deviations are what a selection is usually made for - the
   * list has a filter for each.
   */
  rare?: boolean
  permission: string
  /**
   * Whether this action can do anything for that probe. An action nothing in
   * the selection matches is not offered at all - a bulk button that queues
   * twelve jobs which fail on arrival is worse than no button.
   */
  appliesTo: (probe: ProbeSummary) => boolean
  /**
   * Asks first even for a single probe, with this note in the dialog. For an
   * action that interrupts the probe's measuring, which one click should
   * not do unannounced.
   */
  confirmNoteKey?: string
  /** One opt-in field the confirmation offers, sent along when ticked. */
  option?: {
    field: string
    labelKey: string
    hintKey: string
    /** Ticked when the confirmation opens, for an option that is the safe way. */
    initial?: boolean
  }
}

const SPECS: Spec[] = [
  {
    action: 'refresh',
    icon: RefreshCw,
    labelKey: 'probes.refreshState',
    permission: 'probe.read',
    appliesTo: () => true,
  },
  {
    action: 'validate',
    icon: ShieldCheck,
    rare: true,
    labelKey: 'probes.validate',
    permission: 'probe.read',
    appliesTo: () => true,
  },
  {
    action: 'install-ca',
    icon: FileBadge,
    rare: true,
    labelKey: 'probes.installCa',
    permission: 'probe.update',
    appliesTo: () => true,
  },
  {
    action: 'helper-update',
    icon: ArrowUpCircle,
    labelKey: 'probes.updateHelper',
    permission: 'probe.update',
    // A helper that reports no version at all predates signed updates, so the
    // management channel cannot reach it - the same test the detail page makes
    // before it enables the button.
    appliesTo: (probe) => probe.helper_version != null,
  },
  {
    action: 'mpp-upgrade',
    icon: PackageCheck,
    labelKey: 'probes.mppUpgrade.action',
    permission: 'probe.update',
    // Only where the fleet knows of a newer package, and only on a helper the
    // channel can renew - the upgrade needs a current one.
    appliesTo: (probe) => probe.package_update != null && probe.helper_version != null,
    confirmNoteKey: 'probes.mppUpgrade.restartNote',
    option: {
      field: 'finish_pending',
      labelKey: 'probes.mppUpgrade.finishPending',
      hintKey: 'probes.mppUpgrade.finishPendingHint',
    },
  },
  {
    action: 'mpp-migrate',
    icon: ArrowUpFromLine,
    rare: true,
    labelKey: 'probes.mppMigrate.action',
    permission: 'probe.update',
    // 3.x probes only, on a helper the channel can renew: the move needs the
    // current one, and a 4.x probe has nothing left to move.
    appliesTo: (probe) =>
      canMoveToMpp4(probe.package_version) && probe.helper_version != null,
    confirmNoteKey: 'probes.mppMigrate.note',
    option: {
      field: 'check_only',
      labelKey: 'probes.mppMigrate.checkOnly',
      hintKey: 'probes.mppMigrate.checkOnlyHint',
      // The check changes nothing and is the step to take first.
      initial: true,
    },
  },
  {
    action: 'configure',
    icon: Settings2,
    labelKey: 'probes.configure',
    permission: 'probe.update',
    appliesTo: () => true,
    // Writing the configuration restarts the probe service; the detail page
    // asks first for the same reason.
    confirmNoteKey: 'probes.planRestartWarning',
  },
  {
    action: 'reconcile',
    icon: Wrench,
    labelKey: 'probes.fixDeviations',
    permission: 'probe.reconcile',
    // Nothing to reconcile is a job that plans, finds nothing and stops.
    appliesTo: (probe) => probe.deviation_count > 0,
  },
]

export function FleetActionBar({
  probes,
  onError,
  onDone,
}: {
  /** The selected probes, as objects - the buttons decide by what they say. */
  probes: ProbeSummary[]
  onError: (error: ApiError | Error | null) => void
  onDone: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const run = useFleetAction()
  const { can } = useAuth()
  const [confirming, setConfirming] = useState<Spec | null>(null)
  const [optionChecked, setOptionChecked] = useState(false)

  function targetsOf(spec: Spec): ProbeSummary[] {
    return probes.filter(spec.appliesTo)
  }

  function close() {
    setConfirming(null)
    setOptionChecked(false)
  }

  function execute(spec: Spec) {
    const targets = targetsOf(spec)
    onError(null)
    run.mutate(
      {
        action: spec.action,
        probeIds: targets.map((probe) => probe.id),
        options: spec.option ? { [spec.option.field]: optionChecked } : undefined,
      },
      {
        onSuccess: (accepted) => {
          close()
          onDone()
          // Into the job, because that is the only place the fan-out reports
          // from: which probe answered, which one did not, and why.
          navigate(`/jobs/${accepted.job_id}`)
        },
        onError: (error) => {
          close()
          onError(error)
        },
      },
    )
  }

  function start(spec: Spec) {
    // One probe on a single click, as on the detail page, unless the action
    // carries a note the operator has to see first. More than one is a
    // decision worth showing the targets for first.
    if (targetsOf(spec).length > 1 || spec.confirmNoteKey) {
      setOptionChecked(spec.option?.initial ?? false)
      setConfirming(spec)
    } else execute(spec)
  }

  const offered = SPECS.filter(
    (spec) => targetsOf(spec).length > 0 && can(spec.permission),
  )

  return (
    <>
      {offered
        .filter((spec) => !spec.rare)
        .map((spec) => (
          <Button
            key={spec.action}
            size="sm"
            icon={spec.icon}
            onClick={() => start(spec)}
            disabled={run.isPending}
          >
            {t(spec.labelKey)}
          </Button>
        ))}
      <ActionMenu
        label={t('common.moreActions')}
        variant="secondary"
        actions={offered
          .filter((spec) => spec.rare)
          .map((spec) => ({
            key: spec.action,
            label: t(spec.labelKey),
            icon: spec.icon,
            disabled: run.isPending,
            onSelect: () => start(spec),
          }))}
      />

      {confirming && (
        <ConfirmFleetAction
          label={t(confirming.labelKey)}
          note={confirming.confirmNoteKey ? t(confirming.confirmNoteKey) : undefined}
          option={
            confirming.option && {
              label: t(confirming.option.labelKey),
              hint: t(confirming.option.hintKey),
              checked: optionChecked,
              onChange: setOptionChecked,
            }
          }
          targets={targetsOf(confirming)}
          skipped={probes.length - targetsOf(confirming).length}
          pending={run.isPending}
          onCancel={close}
          onConfirm={() => execute(confirming)}
        />
      )}
    </>
  )
}

function ConfirmFleetAction({
  label,
  note,
  option,
  targets,
  skipped,
  pending,
  onCancel,
  onConfirm,
}: {
  label: string
  note?: string
  option?: {
    label: string
    hint: string
    checked: boolean
    onChange: (checked: boolean) => void
  }
  targets: ProbeSummary[]
  skipped: number
  pending: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  const { t } = useTranslation()

  return (
    <Dialog
      title={t('probes.fleet.confirmTitle', { action: label })}
      onClose={onCancel}
    >
      <p className="text-ink-2 text-sm">
        {t('probes.fleet.confirmBody', { count: targets.length })}
      </p>
      {/* Named, not counted: "twelve probes" is not something anyone can
          check, and this is the last screen before the job starts. */}
      <ul className="border-rule mt-3 max-h-48 space-y-1 overflow-y-auto border-t pt-3">
        {targets.map((probe) => (
          <li key={probe.id}>
            <span className="text-ink text-sm">{probeName(probe)}</span>
            {probeName(probe) !== probe.nats_username && (
              <Mono className="text-ink-3 ml-2">{probe.nats_username}</Mono>
            )}
          </li>
        ))}
      </ul>
      {note && <p className="text-ink-2 mt-3 text-sm">{note}</p>}
      {option && (
        <div className="mt-3">
          <CheckboxField
            label={option.label}
            hint={option.hint}
            checked={option.checked}
            onChange={option.onChange}
          />
        </div>
      )}
      {skipped > 0 && (
        <p className="text-ink-3 mt-3 text-xs">
          {t('probes.fleet.skipped', { count: skipped })}
        </p>
      )}
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="ghost" onClick={onCancel}>
          {t('common.cancel')}
        </Button>
        <Button variant="primary" onClick={onConfirm} disabled={pending}>
          {t('common.confirm')}
        </Button>
      </div>
    </Dialog>
  )
}
