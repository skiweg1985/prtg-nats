import { Children, useState, type ReactNode } from 'react'
import clsx from 'clsx'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Pencil, Plus, Trash2 } from 'lucide-react'

import {
  useDeleteSensorProfile,
  useProbes,
  useSensorProfile,
  useSensorProfiles,
  useWriteSensorProfile,
} from '@/api/hooks'
import type { FileField, ParameterSchema, ProfileField, SensorProfile } from '@/api/types'
import { PermissionGate } from '@/app/providers'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  ActionMenu,
  Badge,
  Banner,
  Button,
  Card,
  CheckboxField,
  Dialog,
  EmptyState,
  Field,
  FilePicker,
  Input,
  Mono,
  Select,
  Skeleton,
} from '@/components/ui/primitives'
import { CopyButton, InlineCode } from '@/components/ui/CopyBlock'
import { InfoButton, usePopover } from '@/components/ui/Popover'
import { formatBytes, formatDateTime, shortFingerprint } from '@/utils/format'
import { useProbeNames } from '@/features/probes/probeName'

import { choiceLabel, fieldDescription, fieldLabel } from './parameterFields'

/** fieldDescription returns '' where this dialog wants undefined. */
function hintOf(
  t: Parameters<typeof fieldDescription>[0],
  field: Parameters<typeof fieldDescription>[1],
  sensor: string,
) {
  return fieldDescription(t, field, sensor) || undefined
}

/** The profile key as the dialog shows it beside the label: small and muted,
    and not in the capitals that used to be the label itself. */
function keyName(field: { name: string }) {
  return field.name.toLowerCase()
}

/** A variant name has to survive as a file name and as a PRTG parameter. */
const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/

/**
 * The variants of one sensor: one SSID, one measurement endpoint, one site.
 *
 * A variant is the profile the probe has always known, reachable without a
 * terminal. In PRTG it becomes one more sensor object carrying a single
 * parameter - which is what makes several of them practical in the first place.
 */
export function SensorVariants({
  sensorName,
  schema,
  needsInterface = false,
}: {
  sensorName: string
  schema: ParameterSchema | null
  /** The sensor also takes --interface, which is per probe - the copied
   *  profile line alone is not the whole PRTG line then. */
  needsInterface?: boolean
}) {
  const { t } = useTranslation()
  const supported = Boolean(schema?.supports_profiles)
  const { data, isLoading, error, refetch } = useSensorProfiles(sensorName, supported)
  const remove = useDeleteSensorProfile(sensorName)
  const navigate = useNavigate()
  const [editing, setEditing] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [removing, setRemoving] = useState<SensorProfile | null>(null)

  if (!supported || !schema) return null
  if (error) return <ErrorDetails error={error} onRetry={() => void refetch()} />
  const siteCheck = sensorName === 'site-check'
  const hasDefault = data?.some((variant) => variant.name === 'default')

  return (
    <Card
      title={siteCheck ? t('siteCheck.settings') : t('sensors.variants.title')}
      action={
        <PermissionGate permission="sensor.configure">
          <Button
            size="sm"
            disabled={siteCheck && isLoading}
            icon={siteCheck && hasDefault ? Pencil : Plus}
            onClick={() => siteCheck && hasDefault ? setEditing('default') : setCreating(true)}
          >
            {siteCheck ? t('siteCheck.settings') : t('sensors.variants.add')}
          </Button>
          {siteCheck && hasDefault && (
            <Button size="sm" variant="ghost" icon={Plus} onClick={() => setCreating(true)}>
              {t('sensors.variants.add')}
            </Button>
          )}
        </PermissionGate>
      }
    >
      <p className="text-ink-3 mb-3 text-sm">
        {sensorName === 'site-check' ? t('siteCheck.profile') : t('sensors.variants.intro')}
      </p>

      {isLoading ? (
        <Skeleton className="h-24" />
      ) : !data || data.length === 0 ? (
        <EmptyState title={t('sensors.variants.empty')} />
      ) : (
        <ul className="divide-rule divide-y">
          {data.map((variant) => (
            <li key={variant.name} className="flex flex-wrap gap-3 py-3 first:pt-0">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-ink font-medium">{variant.name}</span>
                  {/* A state only; deploying the variant is the row's Edit. */}
                  {variant.probes.length === 0 && (
                    <Badge tone="warn">{t('sensors.variants.notDeployed')}</Badge>
                  )}
                </div>
                <p className="text-ink-3 mt-0.5 text-xs">
                  {variant.updated_at ? formatDateTime(variant.updated_at) : '—'}
                  {variant.probes.length > 0 && ` · ${variant.probes.join(', ')}`}
                </p>
                {variant.files.length > 0 && (
                  <ul className="mt-1 space-y-0.5">
                    {variant.files.map((file) => (
                      <li key={file.key} className="text-ink-3 text-xs">
                        <Mono>{file.filename}</Mono> · {formatBytes(file.size_bytes)} ·{' '}
                        {shortFingerprint(file.sha256)}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="flex items-start gap-2">
                {/* What to paste into PRTG - the point where the variant
                    actually arrives at the sensor. */}
                {sensorName === 'site-check' && variant.name === 'default' ? (
                  <span className="text-ink-3 text-sm">{t('siteCheck.empty')}</span>
                ) : <><span>
                  <InlineCode>
                    {variant.parameter_line}
                  </InlineCode>
                  {needsInterface && (
                    <span className="text-ink-3 block text-right text-xs">
                      {t('sensors.variants.interfaceSuffix')}
                    </span>
                  )}
                </span>
                <CopyButton value={variant.parameter_line} /></>}
                <PermissionGate permission="sensor.configure">
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={Pencil}
                    onClick={() => setEditing(variant.name)}
                  >
                    {t('common.edit')}
                  </Button>
                  {/* Removing a variant can take it from probes that use it:
                      in the menu, behind the confirmation below. */}
                  <ActionMenu
                    label={t('common.moreActions')}
                    actions={[
                      {
                        key: 'remove',
                        label: t('common.remove'),
                        icon: Trash2,
                        tone: 'danger',
                        onSelect: () => setRemoving(variant),
                      },
                    ]}
                  />
                </PermissionGate>
              </div>
            </li>
          ))}
        </ul>
      )}

      {remove.error && <ErrorDetails error={remove.error} />}

      {removing && (
        <Dialog
          title={t('sensors.variants.confirmDeleteTitle', { name: removing.name })}
          onClose={() => setRemoving(null)}
        >
          <div className="space-y-4">
            {/* Named, not counted: the deletion reaches into every probe that
                holds the variant, and this is the last moment to see which. */}
            <p className="text-ink-2 text-sm">
              {removing.probes.length > 0
                ? t('sensors.variants.confirmDeleteBody', {
                    probes: removing.probes.join(', '),
                  })
                : t('sensors.variants.confirmDeleteUnused')}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setRemoving(null)}>
                {t('common.cancel')}
              </Button>
              <Button
                variant="danger"
                disabled={remove.isPending}
                onClick={() =>
                  remove.mutate(removing.name, {
                    onSuccess: (job) => {
                      setRemoving(null)
                      if (job.job_id) navigate(`/jobs/${job.job_id}`)
                    },
                  })
                }
              >
                {t('common.remove')}
              </Button>
            </div>
          </div>
        </Dialog>
      )}

      {(creating || editing) && (
        <VariantDialog
          sensorName={sensorName}
          schema={schema}
          existing={editing}
          initialDefault={siteCheck && !hasDefault}
          onClose={() => {
            setCreating(false)
            setEditing(null)
          }}
        />
      )}
    </Card>
  )
}

function VariantDialog({
  sensorName,
  schema,
  existing,
  initialDefault,
  onClose,
}: {
  sensorName: string
  schema: ParameterSchema
  existing: string | null
  initialDefault: boolean
  onClose: () => void
}) {
  const { t } = useTranslation()
  const { nameOfProbe } = useProbeNames()
  const navigate = useNavigate()
  const { data: probes, isLoading: loadingProbes, error: probeError } = useProbes()
  const { data: stored, isLoading, error: profileError } = useSensorProfile(
    sensorName,
    existing ?? undefined,
  )
  const write = useWriteSensorProfile(sensorName)

  const [name, setName] = useState(existing ?? (initialDefault ? 'default' : ''))
  const standard = sensorName === 'site-check' && (initialDefault || existing === 'default')
  const loadError = profileError ?? (standard ? probeError : null)
  const [values, setValues] = useState<Record<string, string>>(() =>
    existing || sensorName !== 'site-check' ? {} : Object.fromEntries(
      schema.settings.filter((field) => field.default != null).map((field) => [field.name, String(field.default)]),
    ),
  )
  const [selected, setSelected] = useState<Set<string> | null>(null)
  const [files, setFiles] = useState<Record<string, { name: string; base64: string }>>({})
  const [touched, setTouched] = useState(false)

  // The stored settings fill the form once they arrive; credentials never do,
  // because the API does not return them.
  if (existing && stored && !touched) {
    if (Object.keys(values).length === 0 && Object.keys(stored.values).length > 0) {
      setValues(stored.values)
    }
  }

  const chosen = selected ?? new Set(
    (probes ?? [])
      .filter((probe) => stored?.probes.includes(probe.nats_username))
      .map((probe) => probe.id),
  )
  const nameIsValid = NAME_PATTERN.test(name)

  /**
   * The schema's own conditionality. A choice setting whose options are the
   * group names used by other fields (wlan-auth's AUTH: psk/peap/eap-tls) is
   * the switch that decides which of them apply - showing a PSK variant the
   * three certificate fields only invites filling in the wrong half.
   */
  const groups = new Set(
    [...schema.settings, ...schema.credentials, ...schema.files].flatMap(
      (field) => field.groups ?? [],
    ),
  )
  const groupSelector =
    groups.size > 0
      ? schema.settings.find(
          (field) =>
            field.type === 'choice' &&
            [...groups].every((group) => field.choices?.includes(group)),
        )
      : undefined
  const activeGroup = groupSelector
    ? values[groupSelector.name]?.trim() || String(groupSelector.default ?? '')
    : null

  function applies(field: { groups?: string[] }): boolean {
    if (!field.groups?.length || !groupSelector) return true
    return activeGroup !== null && field.groups.includes(activeGroup)
  }

  const visibleSettings = schema.settings.filter(applies)
  const visibleCredentials = schema.credentials.filter(applies)
  const visibleFiles = schema.files.filter(applies)

  // Required means "required while its group applies" - and a credential the
  // server already holds, or a file already uploaded, counts as filled in.
  /**
   * Required, unless the variant holds the decision that makes the field
   * pointless: the CA certificate verifies the RADIUS server, and
   * NO_VERIFY_SERVER is the decision not to verify it.
   */
  function required(field: { required?: boolean; required_unless?: string }) {
    if (!field.required) return false
    if (field.required_unless && isSwitchedOn(values[field.required_unless]))
      return false
    return true
  }

  const missing = [
    ...visibleSettings.filter(
      (field) => required(field) && !values[field.name]?.trim(),
    ),
    ...visibleCredentials.filter(
      (field) =>
        required(field) &&
        !values[field.name]?.trim() &&
        !stored?.secrets_set.includes(field.name),
    ),
    ...visibleFiles.filter(
      (field) =>
        required(field) &&
        !files[field.name] &&
        !stored?.files.some((entry) => entry.key === field.name),
    ),
  ].map((field) => fieldLabel(t, field, sensorName))

  function update(key: string, value: string) {
    setTouched(true)
    setValues((current) => ({ ...current, [key]: value }))
  }

  /**
   * Read the upload as base64 - the encoding it keeps all the way to the
   * probe. FileReader rather than arrayBuffer(): it hands the base64 over
   * directly, so a certificate never passes through a byte-by-byte loop here.
   */
  function readFile(field: FileField, file: File) {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result)
      setFiles((current) => ({
        ...current,
        [field.name]: { name: file.name, base64: result.slice(result.indexOf(',') + 1) },
      }))
    }
    reader.readAsDataURL(file)
  }

  function submit() {
    write.mutate(
      {
        profile: name,
        values,
        probeIds: [...chosen],
        files: Object.entries(files).map(([key, file]) => ({
          key,
          contentBase64: file.base64,
        })),
      },
      {
        onSuccess: (job) => {
          onClose()
          if (job.job_id) navigate(`/jobs/${job.job_id}`)
        },
      },
    )
  }

  return (
    <Dialog
      title={
        standard ? t('siteCheck.settings') : existing
          ? t('sensors.variants.editTitle', { name: existing })
          : t('sensors.variants.addTitle')
      }
      onClose={onClose}
      size="lg"
    >
      {loadError ? (
        <ErrorDetails error={loadError} />
      ) : (existing && isLoading) || (standard && loadingProbes) ? (
        <Skeleton className="h-48" />
      ) : (
        <div className="space-y-4">
          {!standard && <Field
            label={t('sensors.variants.name')}
            hint={t('sensors.variants.nameHint')}
            error={
              name && !nameIsValid ? t('sensors.variants.nameInvalid') : undefined
            }
          >
            <Input
              value={name}
              disabled={Boolean(existing)}
              placeholder="standort-nord"
              onChange={(event) => setName(event.target.value)}
            />
          </Field>}

          {visibleSettings.length > 0 && (
            <FieldGroup title={standard ? t('siteCheck.targets') : t('sensors.variants.settings')}>
              {visibleSettings.map((field) => (
                <ProfileInput
                  key={field.name}
                  sensorName={sensorName}
                  field={field}
                  value={values[field.name] ?? ''}
                  required={required(field)}
                  onChange={(value) => update(field.name, value)}
                />
              ))}
            </FieldGroup>
          )}

          {visibleCredentials.length > 0 && (
            <FieldGroup title={t('sensors.variants.credentials')}>
              {visibleCredentials.map((field) => (
                <Field
                  key={field.name}
                  label={fieldLabel(t, field, sensorName)}
                  technicalName={keyName(field)}
                  optional={!required(field)}
                  hint={hintOf(t, field, sensorName)}
                  note={
                    stored?.secrets_set.includes(field.name)
                      ? t('sensors.variants.secretStored')
                      : undefined
                  }
                >
                  <Input
                    type="password"
                    autoComplete="new-password"
                    value={values[field.name] ?? ''}
                    placeholder={
                      stored?.secrets_set.includes(field.name)
                        ? '••••••••'
                        : undefined
                    }
                    onChange={(event) => update(field.name, event.target.value)}
                  />
                </Field>
              ))}
            </FieldGroup>
          )}

          {visibleFiles.length > 0 && (
            <FieldGroup title={t('sensors.variants.files')}>
              {visibleFiles.map((field) => {
                const uploaded = stored?.files.find(
                  (entry) => entry.key === field.name,
                )
                return (
                  <FilePicker
                    key={field.name}
                    label={fieldLabel(t, field, sensorName)}
                    technicalName={keyName(field)}
                    optional={!required(field)}
                    fileName={files[field.name]?.name}
                    prompt={t('sensors.variants.fileChoose')}
                    hint={hintOf(t, field, sensorName)}
                    note={
                      !files[field.name] && uploaded
                        ? t('sensors.variants.fileStored', {
                            fingerprint: shortFingerprint(uploaded.sha256),
                          })
                        : undefined
                    }
                    onSelect={(file) => readFile(field, file)}
                  />
                )
              })}
            </FieldGroup>
          )}

          <FieldGroup
            title={t('sensors.variants.probes')}
            hint={t('sensors.variants.probesHint')}
            stacked
          >
            <div className="max-h-40 space-y-1 overflow-auto">
              {(probes ?? []).map((probe) => (
                <label key={probe.id} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={chosen.has(probe.id)}
                    onChange={(event) => {
                      const next = new Set(chosen)
                      if (event.target.checked) next.add(probe.id)
                      else next.delete(probe.id)
                      setSelected(next)
                    }}
                  />
                  <span>{nameOfProbe(probe)}</span>
                </label>
              ))}
            </div>
          </FieldGroup>

          {write.error && <ErrorDetails error={write.error} />}

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="primary"
              size="sm"
              disabled={!nameIsValid || missing.length > 0 || write.isPending}
              onClick={submit}
            >
              {t('common.save')}
            </Button>
            <Button size="sm" variant="ghost" onClick={onClose}>
              {t('common.cancel')}
            </Button>
            {missing.length > 0 && (
              <span className="text-ink-3 text-xs">
                {t('sensors.variants.missing', { fields: missing.join(', ') })}
              </span>
            )}
          </div>
        </div>
      )}
    </Dialog>
  )
}

function FieldGroup({
  title,
  hint,
  stacked = false,
  children,
}: {
  title: string
  /** What the group decides, behind the (i) beside its heading. */
  hint?: ReactNode
  /** One column: for a list, which a two-column grid would set beside
      whatever else the group holds. */
  stacked?: boolean
  children: ReactNode
}) {
  const { t } = useTranslation()
  const popover = usePopover({ content: hint })
  // Which fields apply depends on the chosen method, so a section lands on an
  // odd number often enough: EAP-TLS leaves BSSID alone in its row and the key
  // passphrase alone in the next. The empty half then reads as a field that
  // failed to render. Letting the last one take the whole row makes every row
  // a full one.
  const odd = Children.count(children) % 2 === 1
  return (
    <section className="space-y-2">
      {/* A quiet heading in sentence case: tracked capitals are for table
          heads only (DESIGN.md), and here they shouted over the fields. */}
      <div className="flex items-center gap-1.5">
        <h3 className="text-ink text-sm font-semibold">{title}</h3>
        {hint && (
          <InfoButton label={t('common.helpFor', { label: title })} popover={popover} />
        )}
      </div>
      {popover.inline}
      <div
        className={clsx(
          'grid gap-3',
          !stacked && 'sm:grid-cols-2',
          !stacked && odd && 'sm:[&>*:last-child]:col-span-2',
        )}
      >
        {children}
      </div>
    </section>
  )
}

/** Whether a stored profile value reads as a switch that is on.

    A variant is lines of text on the probe, so a boolean travels as one.
    The helper on the probe reads the same spellings. */
function isSwitchedOn(value: string | undefined): boolean {
  return ['true', '1', 'yes', 'on'].includes((value ?? '').trim().toLowerCase())
}

function ProfileInput({
  sensorName,
  field,
  value,
  required,
  onChange,
}: {
  sensorName: string
  field: ProfileField
  value: string
  /** Decided by the form, because it can depend on the other values. */
  required: boolean
  onChange: (value: string) => void
}) {
  const { t } = useTranslation()
  // A switch carries its own label, so it does not go through Field: a
  // checkbox under a heading of its own reads as a second, nameless control.
  if (field.type === 'boolean') {
    const checked = isSwitchedOn(value)
    const checkbox = (
      <CheckboxField
        label={fieldLabel(t, field, sensorName)}
        technicalName={keyName(field)}
        hint={hintOf(t, field, sensorName)}
        checked={checked}
        onChange={(checked) => onChange(checked ? 'true' : '')}
      />
    )
    if (sensorName === 'site-check' && field.name.endsWith('_SKIP_TLS_VERIFY')) {
      return (
        <div className="space-y-2">
          {checkbox}
          {checked && <Banner tone="warn">{t('siteCheck.unverifiedTarget')}</Banner>}
        </div>
      )
    }
    return checkbox
  }
  return (
    <Field
      label={fieldLabel(t, field, sensorName)}
      technicalName={keyName(field)}
      optional={!required}
      hint={hintOf(t, field, sensorName)}
    >
      {field.type === 'choice' ? (
        <Select value={value} onChange={(event) => onChange(event.target.value)}>
          <option value="">—</option>
          {field.choices?.map((choice) => (
            <option key={choice} value={choice}>
              {choiceLabel(t, field, choice, sensorName)}
            </option>
          ))}
        </Select>
      ) : (
        <Input
          type={field.type === 'integer' ? 'number' : 'text'}
          placeholder={field.default == null ? undefined : String(field.default)}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </Field>
  )
}
