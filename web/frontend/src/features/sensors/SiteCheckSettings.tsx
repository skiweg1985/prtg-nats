import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Globe, Network, Router, TriangleAlert, X } from 'lucide-react'

import type { ProfileField } from '@/api/types'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  Button,
  CheckboxField,
  Dialog,
  Field,
  IconButton,
  Input,
  Select,
  Tabs,
  Textarea,
} from '@/components/ui/primitives'
import { choiceLabel, fieldDescription, fieldLabel, isSwitchedOn } from './parameterFields'

const tabs = ['targets', 'limits', 'probes'] as const
const scopes = ['LAN', 'INTERNAL', 'INTERNET'] as const
const metrics = ['PING', 'TCP', 'LOSS', 'DNS', 'HTTPS'] as const
const examples = {
  PRIMARY: '192.0.2.1:443',
  SECONDARY: '192.0.2.2:443',
  NAME: 'monitor.example.test',
  URL: 'https://monitor.example.test/health',
  STATUS: '200',
}

interface Settings {
  fields: ProfileField[]
  values: Record<string, string>
  onChange: (key: string, value: string) => void
}

interface ProbeSelection {
  probes: { id: string; name: string }[]
  selected: Set<string>
  onToggle: (id: string, checked: boolean) => void
}

interface Props extends Settings, ProbeSelection {
  title: string
  nameField: ReactNode
  missingCount: number
  disabled: boolean
  pending: boolean
  error: Error | null
  onSave: () => void
  onClose: () => void
}

export function SiteCheckSettings(props: Props) {
  const { t } = useTranslation()
  const panelId = useId()
  const panel = useRef<HTMLDivElement>(null)
  const [tab, setTab] = useState<(typeof tabs)[number]>('targets')
  const count = props.selected.size

  useEffect(() => {
    if (props.error && panel.current) panel.current.scrollTop = 0
  }, [props.error])

  function showMissing() {
    setTab('targets')
    requestAnimationFrame(() => {
      const inputs = panel.current?.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(':required')
      const first = Array.from(inputs ?? []).find(
        (input) => !input.value.trim() || input.getAttribute('aria-invalid') === 'true',
      )
      first?.focus()
    })
  }

  return (
    <Dialog title={props.title} size="xl" framed={false} onClose={props.onClose}>
      <section className="surface-card flex min-h-0 flex-col overflow-hidden">
        <header className="shrink-0">
          <div className="flex items-center justify-between gap-3 px-4 pt-3 sm:px-5">
            <h2 className="min-w-0 text-base wrap-anywhere">{props.title}</h2>
            <IconButton icon={X} size="md" label={t('common.close')} onClick={props.onClose} />
          </div>
          <div className="[&>nav]:px-1 sm:[&>nav]:px-2 [&_button]:focus-visible:-outline-offset-4">
            <Tabs
              panelId={panelId}
              tabs={tabs}
              active={tab}
              onSelect={setTab}
              renderLabel={(key) => t(`siteCheck.${key}`)}
            />
          </div>
        </header>

        <div
          key={tab}
          ref={panel}
          id={panelId}
          role="tabpanel"
          aria-labelledby={`${panelId}-${tab}`}
          className="min-h-0 scroll-pt-12 overflow-y-auto overscroll-contain"
        >
          {/* Keep the help buttons' expanded hit areas clear of the controls 6px below. */}
          <div className="space-y-4 p-4 sm:p-5 [&_button[aria-expanded]]:after:-inset-1.5">
            {props.error && <div role="alert"><ErrorDetails error={props.error} /></div>}
            {tab === 'targets' && (
              <>
                {props.nameField}
                <LanTargets {...props} />
                <Targets {...props} scope="INTERNAL" />
                <Targets {...props} scope="INTERNET" />
              </>
            )}
            {tab === 'limits' && <Limits {...props} />}
            {tab === 'probes' && <ProbeSelectionList {...props} />}
          </div>
        </div>

        <footer className="border-rule flex shrink-0 flex-wrap items-center justify-between gap-2 border-t px-4 py-3 sm:px-5">
          <div className="text-ink-3 text-xs" aria-live="polite">
            {props.missingCount ? (
              <button type="button" className="text-accent hover:underline" onClick={showMissing}>
                {t('siteCheck.missing', { count: props.missingCount })}
              </button>
            ) : count ? t('siteCheck.recipients', { count }) : t('siteCheck.storeOnly')}
          </div>
          <div className="ml-auto flex gap-2">
            <Button variant="ghost" onClick={props.onClose}>{t('common.cancel')}</Button>
            <Button variant="primary" disabled={props.disabled} loading={props.pending} onClick={props.onSave}>
              {t('common.save')}
            </Button>
          </div>
        </footer>
      </section>
    </Dialog>
  )
}

function LanTargets({ fields, values, onChange }: Settings) {
  const { t } = useTranslation()
  const target = fields.find((field) => field.name === 'LAN_TCP_TARGET')
  const port = fields.find((field) => field.name === 'LAN_TCP_PORT')
  const missing = fields.find((field) => field.name === 'LAN_TCP_MISSING')
  const ip = fields.find((field) => field.name === 'LAN_TCP_IP')
  const service = fields.find((field) => field.name === 'LAN_TCP_SERVICE')
  if (!target || !port || !missing) return null

  const mode = values[target.name] || String(target.default)
  const defaultPort = (choice: string) => choice === 'dns' ? '53' : String(port.default)
  const defaultService = mode === 'gateway' ? 'optional' : 'required'
  const portValue = values[port.name] ?? defaultPort(mode)

  function choice(field: ProfileField) {
    return (
      <Field label={fieldLabel(t, field, 'site-check')} hint={fieldDescription(t, field, 'site-check')}>
        <Select
          name={field.name}
          className="h-9 w-full min-w-0"
          value={values[field.name] || (field === service ? defaultService : String(field.default))}
          onChange={(event) => {
            const next = event.target.value
            if (field === target && (!portValue || portValue === defaultPort(mode))) {
              onChange('LAN_TCP_PORT', defaultPort(next))
            }
            // Unset follows the target, also when that changes later.
            onChange(field.name, field === service && next === defaultService ? '' : next)
          }}
        >
          {field.choices?.map((value) => (
            <option key={value} value={value}>{choiceLabel(t, field, value, 'site-check')}</option>
          ))}
        </Select>
      </Field>
    )
  }

  return (
    <section className="border-rule border-b pb-4">
      <h3 className="text-ink mb-3 flex items-center gap-2 text-sm">
        <Router size={16} strokeWidth={1.75} className="text-ink-3" aria-hidden />
        {t('siteCheck.localNetwork')}
      </h3>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_8rem_minmax(0,1fr)] sm:gap-x-4">
        {choice(target)}
        <Field label={fieldLabel(t, port, 'site-check')} hint={fieldDescription(t, port, 'site-check')}>
          <Input
            name={port.name}
            type="number"
            min={1}
            max={65535}
            inputMode="numeric"
            className="h-9 w-full min-w-0 font-mono"
            value={portValue}
            placeholder={defaultPort(mode)}
            onChange={(event) => onChange(port.name, event.target.value)}
          />
        </Field>
        {ip ? (
          <Field label={fieldLabel(t, ip, 'site-check')} hint={fieldDescription(t, ip, 'site-check')}>
            <Input
              name={ip.name}
              required={ip.required}
              className="h-9 w-full min-w-0 font-mono"
              value={values[ip.name] ?? ''}
              placeholder="192.0.2.10"
              spellCheck={false}
              onChange={(event) => onChange(ip.name, event.target.value)}
            />
          </Field>
        ) : choice(missing)}
        {service && choice(service)}
      </div>
    </section>
  )
}

function Targets({ scope, fields, values, onChange }: Settings & { scope: 'INTERNAL' | 'INTERNET' }) {
  const { t } = useTranslation()
  const Icon = scope === 'INTERNAL' ? Network : Globe
  const get = (suffix: string) => fields.find((field) => field.name === `${scope}_${suffix}`)
  const tls = get('SKIP_TLS_VERIFY')
  const skip = tls && isSwitchedOn(values[tls.name])
  const plainHttp = /^\s*http:\/\//i.test(values[`${scope}_URL`] ?? '')

  function help(field: ProfileField) {
    return (
      <>
        {fieldDescription(t, field, 'site-check')}
        <code className="text-ink-3 mt-1 block text-xs wrap-anywhere">{field.name}</code>
      </>
    )
  }

  function target(suffix: keyof typeof examples) {
    const field = get(suffix)
    if (!field) return null
    const label = suffix === 'URL' && scope === 'INTERNAL'
      ? t('siteCheck.internalUrl')
      : t(`siteCheck.target.${suffix}`)
    const input = {
      name: field.name,
      required: field.required,
      value: values[field.name] ?? '',
      placeholder: String(field.default ?? examples[suffix]),
      'aria-label': `${t(`siteCheck.scope.${scope}`)} ${label}`,
    }
    return (
      <Field label={label} hint={help(field)}>
        {field.type === 'string' ? (
          <Textarea
            {...input}
            rows={1}
            spellCheck={false}
            inputMode={suffix === 'URL' ? 'url' : 'text'}
            autoCapitalize="none"
            autoCorrect="off"
            className="field-sizing-content min-h-9 w-full resize-none text-sm! leading-5 break-all"
            onChange={(event) => onChange(field.name, event.target.value.replace(/[\r\n]/g, ''))}
          />
        ) : (
          <Input
            {...input}
            type="number"
            inputMode="numeric"
            className="h-9 min-w-0 w-full font-mono"
            spellCheck={false}
            onChange={(event) => onChange(field.name, event.target.value)}
          />
        )}
      </Field>
    )
  }

  return (
    <section className={scope === 'INTERNET' ? 'border-rule border-t pt-4' : ''}>
      <h3 className="text-ink mb-3 flex items-center gap-2 text-sm">
        <Icon size={16} strokeWidth={1.75} className="text-ink-3" aria-hidden />
        {t(`siteCheck.scope.${scope}`)}
      </h3>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.25fr)] sm:gap-x-4">
        {target('PRIMARY')}
        {target('SECONDARY')}
        {target('NAME')}
      </div>
      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_9rem] sm:gap-x-4">
        {target('URL')}
        {target('STATUS')}
      </div>
      {tls && !plainHttp && (
        <div className="mt-3 space-y-2 [&_input]:size-4 [&_input]:shrink-0">
          <CheckboxField
            label={fieldLabel(t, tls, 'site-check')}
            checked={Boolean(skip)}
            hint={help(tls)}
            onChange={(checked) => onChange(tls.name, checked ? 'true' : '')}
          />
          {skip && (
            <p role="status" className="rounded-control bg-warn-soft text-warn flex items-start gap-2 px-3 py-2 text-xs">
              <TriangleAlert size={16} strokeWidth={1.75} className="shrink-0" aria-hidden />
              {t('siteCheck.unverifiedTarget')}
            </p>
          )}
        </div>
      )}
    </section>
  )
}

function Limits({ fields, values, onChange }: Settings) {
  const { t } = useTranslation()
  function number(field: ProfileField) {
    return (
      <Input
        type="number"
        inputMode="numeric"
        name={field.name}
        aria-label={fieldLabel(t, field, 'site-check')}
        title={`${field.name} · ${fieldDescription(t, field, 'site-check')}`}
        className="h-9 w-full min-w-0 max-sm:px-2! max-sm:[appearance:textfield] max-sm:[&::-webkit-inner-spin-button]:appearance-none"
        placeholder={String(field.default ?? '')}
        value={values[field.name] ?? ''}
        onChange={(event) => onChange(field.name, event.target.value)}
      />
    )
  }

  return (
    <>
      <section>
        <h3 className="mb-3 text-sm">{t('siteCheck.timeouts')}</h3>
        <div className="grid grid-cols-3 gap-2 sm:gap-3">
          {fields.filter((field) => field.name.endsWith('_TIMEOUT')).map((field) => (
            <Field key={field.name} label={t(`siteCheck.time.${field.name}`)}>
              {number(field)}
            </Field>
          ))}
        </div>
      </section>
      <section className="border-rule border-t pt-4">
        <h3 className="text-sm">{t('siteCheck.warnings')}</h3>
        <p className="text-ink-3 mt-1 text-xs">{t('siteCheck.warningHint')}</p>
        <div className="mt-3 grid grid-cols-3 items-center gap-x-2 gap-y-2 sm:grid-cols-[10rem_repeat(3,minmax(0,1fr))] sm:gap-x-3">
          <div className="bg-surface text-ink-3 sticky top-0 z-10 col-span-full grid grid-cols-subgrid items-end py-1 text-xs font-medium">
            <div className="hidden sm:block" />
            {scopes.map((scope) => (
              <span key={scope}>
                {scope === 'INTERNAL' ? t('siteCheck.internalColumn') : t(`siteCheck.scope.${scope}`)}
              </span>
            ))}
          </div>
          {metrics.map((metric) => (
            <div key={metric} className="contents">
              <span className="text-ink col-span-3 mt-1 text-sm font-medium sm:col-auto sm:mt-0">
                {t(`siteCheck.metric.${metric}`)}
              </span>
              {scopes.map((scope) => {
                const field = fields.find((item) => item.name === `WARN_${scope}_${metric}`)
                return field ? (
                  <div key={scope}>{number(field)}</div>
                ) : (
                  <span key={scope} aria-hidden className="text-ink-3 px-3">—</span>
                )
              })}
            </div>
          ))}
        </div>
      </section>
    </>
  )
}

function ProbeSelectionList({ probes, selected, onToggle }: ProbeSelection) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const visible = probes.filter(({ name }) => name.toLowerCase().includes(query.trim().toLowerCase()))
  return (
    <>
      <p className="text-ink-2 text-sm">{t('sensors.variants.probesHint')}</p>
      {probes.length > 6 && (
        <Input
          type="search"
          className="w-full"
          placeholder={t('common.search')}
          aria-label={t('common.search')}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      )}
      <div className="divide-rule divide-y">
        {visible.map(({ id, name }) => (
          <label key={id} className="hover:bg-hover flex min-h-10 cursor-pointer items-center gap-3 px-1 py-2">
            <input
              type="checkbox"
              className="size-4 shrink-0"
              checked={selected.has(id)}
              onChange={(event) => onToggle(id, event.target.checked)}
            />
            <span className="wrap-anywhere">{name}</span>
          </label>
        ))}
        {!visible.length && (
          <p className="text-ink-3 wrap-anywhere">{probes.length ? t('common.noMatches', { query }) : t('probes.empty')}</p>
        )}
      </div>
    </>
  )
}
