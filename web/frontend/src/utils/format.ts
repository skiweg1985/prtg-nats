import i18n from '@/i18n'

/** Job summaries (including stored history) carry only a ready-made label. */
export function formatJobTarget(label: string | null): string | null {
  return label?.replace(/\b(\d+) probe\(s\)$/, (_, count: string) =>
    i18n.t('jobs.probeCount', { count: Number(count) }),
  ) ?? null
}

/** Older target results kept the code but not the helper command. */
export function formatError(key: string, params: Record<string, unknown>, fallback: string): string {
  if (!params.command && i18n.exists(`${key}.generic`)) return i18n.t(`${key}.generic`)
  const message = i18n.t(key, { ...params, defaultValue: fallback })
  return /\{\{\w+\}\}/.test(message) ? fallback : message
}

/**
 * Dates, durations and sizes go through Intl, never through translation
 * strings. A locale that formats "2 min" differently is a locale problem, not
 * a wording problem, and Intl already knows the answer.
 */

function locale(): string {
  return i18n.resolvedLanguage ?? 'en'
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  return new Intl.DateTimeFormat(locale(), {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(new Date(value))
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return '—'
  return new Intl.DateTimeFormat(locale(), {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).format(new Date(value))
}

/**
 * The end of a span that started at `from`: the time alone on the same day,
 * the date as well once it crosses midnight.
 */
export function formatSpanEnd(from: string, to: string): string {
  const start = new Date(from)
  const end = new Date(to)
  if (start.toDateString() !== end.toDateString()) return formatDateTime(to)
  return new Intl.DateTimeFormat(locale(), { timeStyle: 'short' }).format(end)
}

/** "3 minutes ago". Falls back to an absolute date beyond a week. */
export function formatRelative(value: string | null | undefined): string {
  if (!value) return '—'
  const then = new Date(value).getTime()
  const seconds = Math.round((then - Date.now()) / 1000)
  const absolute = Math.abs(seconds)

  if (absolute > 7 * 86_400) return formatDateTime(value)

  const format = new Intl.RelativeTimeFormat(locale(), { numeric: 'auto' })
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ['second', 60],
    ['minute', 3600],
    ['hour', 86_400],
    ['day', 7 * 86_400],
  ]
  let previous = 1
  for (const [unit, limit] of units) {
    if (absolute < limit) return format.format(Math.round(seconds / previous), unit)
    previous = limit
  }
  return formatDateTime(value)
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—'
  if (seconds < 1) return '<1s'
  if (seconds < 60) return `${Math.round(seconds)}s`
  const minutes = Math.floor(seconds / 60)
  const rest = Math.round(seconds % 60)
  if (minutes < 60) return `${minutes}m ${rest}s`
  const hours = Math.floor(minutes / 60)
  return `${hours}h ${minutes % 60}m`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  const exponent = Math.min(
    units.length - 1,
    Math.floor(Math.log(bytes) / Math.log(1024)),
  )
  const value = bytes / 1024 ** exponent
  return `${new Intl.NumberFormat(locale(), { maximumFractionDigits: 1 }).format(value)} ${units[exponent]}`
}

/** A share such as 0.25 as "25 %" or "25%", whatever the locale writes. */
export function formatPercent(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined) return '—'
  return new Intl.NumberFormat(locale(), {
    style: 'percent',
    maximumFractionDigits: 0,
  }).format(ratio)
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return new Intl.NumberFormat(locale()).format(value)
}

/** A fingerprint, shortened for a table cell but never silently truncated. */
export function shortFingerprint(value: string | null | undefined): string {
  if (!value) return '—'
  return value.length <= 16 ? value : `${value.slice(0, 8)}…${value.slice(-8)}`
}
