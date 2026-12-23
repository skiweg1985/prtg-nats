import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'

import {
  useAuditEvents,
  useCapabilities,
  useCertificates,
  useRenewServerCertificate,
  useSystemStatus,
} from '@/api/hooks'
import type {
  AuditEvent,
  Certificate,
  ContainerState,
} from '@/api/types'
import {
  ArrowRight,
  RotateCcw,
} from 'lucide-react'
import { auditIcon } from '@/app/icons'
import { PermissionGate, useAuth, useTheme } from '@/app/providers'
import { DataTable, type Column } from '@/components/ui/DataTable'
import { ErrorDetails } from '@/components/ui/ErrorDetails'
import {
  Badge,
  Banner,
  Button,
  Card,
  DetailRow,
  Dialog,
  Dot,
  EmptyState,
  Mono,
  ButtonLink,
  PageHeader,
  Select,
  Skeleton,
  StatusText,
} from '@/components/ui/primitives'
import { CertificateStatusBadge } from '@/components/ui/status'
import {
  LANGUAGE_LABELS,
  SUPPORTED_LANGUAGES,
  changeLanguage,
  currentLanguage,
  type Language,
} from '@/i18n'
import { TrustedCasSection } from '@/features/infrastructure/TrustedCas'
import { PrtgCard } from '@/features/settings/PrtgCard'
import { UsersCard } from '@/features/settings/UsersCard'
import { formatBytes, formatDateTime } from '@/utils/format'

// --- Audit ------------------------------------------------------------------

export function AuditPage() {
  const { t } = useTranslation()
  const { data, isLoading, error, refetch } = useAuditEvents()

  if (error) return <ErrorDetails error={error} onRetry={() => void refetch()} />

  const columns: Column<AuditEvent>[] = [
    {
      key: 'time',
      header: t('audit.columns.time'),
      sortValue: (row) => row.ts,
      cell: (row) => (
        <span className="text-ink-2 text-xs whitespace-nowrap">
          {formatDateTime(row.ts)}
        </span>
      ),
    },
    {
      key: 'actor',
      header: t('audit.columns.actor'),
      sortValue: (row) => row.actor_name,
      searchValue: (row) => row.actor_name,
      cell: (row) => <span className="text-ink text-sm">{row.actor_name}</span>,
    },
    {
      key: 'action',
      header: t('audit.columns.action'),
      sortValue: (row) => row.action,
      // Both spellings stay searchable: the reader knows the German word,
      // the runbook quotes the code.
      searchValue: (row) => `${row.action} ${t(`audit.actions.${row.action}`, '')}`,
      cell: (row) => {
        const Icon = auditIcon(row.object_type, row.action)
        return (
          <span title={row.action} className="text-ink inline-flex items-center gap-2 text-sm">
            <Icon aria-hidden size={14} strokeWidth={1.75} className="text-ink-3 shrink-0" />
            {t(`audit.actions.${row.action}`, row.action)}
          </span>
        )
      },
    },
    {
      key: 'object',
      header: t('audit.columns.object'),
      searchValue: (row) => `${row.object_type} ${row.object_label ?? ''}`,
      cell: (row) => (
        <span className="text-ink-2 text-sm">
          {row.object_label ?? row.object_type}
        </span>
      ),
    },
    {
      key: 'result',
      header: t('audit.columns.result'),
      sortValue: (row) => row.result,
      cell: (row) => (
        <StatusText
          tone={row.result === 'success' ? 'ok' : row.result === 'denied' ? 'warn' : 'danger'}
        >
          {t(`status.audit.${row.result}`)}
        </StatusText>
      ),
    },
    {
      key: 'source',
      header: t('audit.columns.source'),
      cell: (row) => <Mono className="text-ink-3">{row.source_ip ?? '—'}</Mono>,
    },
  ]

  return (
    <div className="space-y-4">
      <PageHeader title={t('audit.title')} subtitle={t('audit.subtitle')} />
      <DataTable
        rows={data}
        columns={columns}
        rowKey={(row) => row.id}
        isLoading={isLoading}
        emptyTitle={t('audit.empty')}
      />
      <p className="text-ink-3 text-xs">{t('audit.immutable')}</p>
    </div>
  )
}

// --- Infrastructure ---------------------------------------------------------

/**
 * What a container row can honestly say.
 *
 * Without the Docker socket the backend cannot ask, and reports every
 * container as absent - drawn red, that read as a stack that had fallen over.
 * Not knowing is neutral; only a container known to be down is a fault.
 */
export function containerState(
  container: ContainerState,
  dockerAvailable: boolean,
): { tone: 'ok' | 'danger' | 'neutral'; key: 'running' | 'stopped' | 'absent' | 'unknown' } {
  if (container.running) return { tone: 'ok', key: 'running' }
  if (!dockerAvailable) return { tone: 'neutral', key: 'unknown' }
  if (!container.exists) return { tone: 'danger', key: 'absent' }
  return { tone: 'danger', key: 'stopped' }
}

export function NatsPage() {
  const { t } = useTranslation()
  const { can } = useAuth()
  const { data, isLoading, error, refetch } = useSystemStatus()

  if (isLoading) return <Skeleton className="h-64" />
  if (error) return <ErrorDetails error={error} onRetry={() => void refetch()} />
  if (!data) return null

  const { nats, site, containers, capabilities } = data

  return (
    <div className="space-y-4">
      {/* The accounts that belong to no probe live off this page now: a
          probe's own account is on the probe, and the Core account is a NATS
          matter, not a menu entry of its own. */}
      <PageHeader
        title={t('infrastructure.natsTitle')}
        subtitle={t('infrastructure.natsSubtitle')}
        action={
          can('credential.read') ? (
            <ButtonLink to="/infrastructure/credentials" icon={ArrowRight}>
              {t('credentials.title')}
            </ButtonLink>
          ) : undefined
        }
      />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={t('dashboard.natsServer')}>
          <dl>
            <DetailRow label={t('dashboard.endpoint')}>
              <Mono truncate>{site.nats_endpoint ?? '—'}</Mono>
            </DetailRow>
            <DetailRow label={t('infrastructure.serverName')}>
              <Mono>{nats.server_name ?? '—'}</Mono>
            </DetailRow>
            <DetailRow label={t('infrastructure.version')}>
              <Mono>{nats.version ?? '—'}</Mono>
            </DetailRow>
            {/* NATS reports its own duration string ("3d4h12m"); it is a
                measurement, so it stays as NATS spells it. */}
            <DetailRow label={t('infrastructure.uptime')}>
              <Mono>{nats.uptime ?? '—'}</Mono>
            </DetailRow>
            <DetailRow label={t('dashboard.connections')}>{nats.connections}</DetailRow>
            <DetailRow label={t('dashboard.coreAddress')}>
              <Mono>{site.prtg_core_ip ?? '—'}</Mono>
            </DetailRow>
          </dl>
        </Card>

        <Card title={t('dashboard.jetstream')}>
          {nats.jetstream?.enabled ? (
            <dl>
              <DetailRow label={t('dashboard.streams')}>
                {nats.jetstream.streams}
              </DetailRow>
              <DetailRow label={t('infrastructure.consumers')}>{nats.jetstream.consumers}</DetailRow>
              <DetailRow label={t('dashboard.messages')}>
                {nats.jetstream.messages}
              </DetailRow>
              <DetailRow label={t('dashboard.storage')}>
                {formatBytes(nats.jetstream.store_used)}
              </DetailRow>
            </dl>
          ) : (
            <EmptyState title={t('common.none')} />
          )}
        </Card>
      </div>

      <Card title={t('infrastructure.containers')} dense>
        {containers.length === 0 && (
          <div className="px-4 py-3">
            <EmptyState title={t('infrastructure.containersEmpty')} />
          </div>
        )}
        <ul>
          {containers.map((container) => {
            const state = containerState(container, capabilities.docker)
            return (
              <li
                key={container.name}
                className="border-rule flex items-center gap-3 border-b px-4 py-2 last:border-0"
              >
                <Dot tone={state.tone} />
                <Mono className="text-ink flex-1">{container.name}</Mono>
                <span className="text-ink-3 text-xs">
                  {state.key === 'unknown'
                    ? t('common.unknown')
                    : t(`infrastructure.containerState.${state.key}`)}
                  {/* Docker's own words, kept as values: they are what
                      docker ps prints when someone checks on the host. */}
                  {container.health && <Mono className="ml-1">· {container.health}</Mono>}
                </span>
              </li>
            )
          })}
        </ul>
      </Card>
    </div>
  )
}

export function CertificatesPage() {
  const { t } = useTranslation()
  const { data, isLoading, error, refetch } = useCertificates()

  if (isLoading) return <Skeleton className="h-48" />
  if (error) return <ErrorDetails error={error} onRetry={() => void refetch()} />

  return (
    <div className="space-y-4">
      <PageHeader
        title={t('infrastructure.certificatesTitle')}
        subtitle={t('infrastructure.certificatesSubtitle')}
      />
      {data && data.length === 0 ? (
        <Card>
          <EmptyState title={t('infrastructure.certificatesEmpty')} />
        </Card>
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          {data?.map((certificate) => (
            <CertificateCard key={certificate.kind} certificate={certificate} />
          ))}
        </div>
      )}
      <TrustedCasSection />
    </div>
  )
}

function CertificateCard({ certificate }: { certificate: Certificate }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const renew = useRenewServerCertificate()
  const [confirming, setConfirming] = useState(false)

  return (
    <Card
      title={t(`infrastructure.certificateKind.${certificate.kind}`)}
      action={
        <span className="flex items-center gap-2">
          {/* Renewal existed as an endpoint and a CLI command; the page that
              shows the expiry date had no way to act on it. A certificate that
              was never created has nothing to renew - initialisation makes it. */}
          {certificate.kind === 'server' && certificate.status !== 'missing' && (
            <PermissionGate permission="certificate.renew">
              <Button size="sm" icon={RotateCcw} onClick={() => setConfirming(true)}>
                {t('infrastructure.renewServer')}
              </Button>
            </PermissionGate>
          )}
          <CertificateStatusBadge status={certificate.status} />
        </span>
      }
    >
      <dl>
        <DetailRow label={t('infrastructure.subject')}>
          <Mono truncate>{certificate.subject ?? '—'}</Mono>
        </DetailRow>
        <DetailRow label={t('infrastructure.issuer')}>
          <Mono truncate>{certificate.issuer ?? '—'}</Mono>
        </DetailRow>
        <DetailRow label={t('infrastructure.notAfter')}>
          {certificate.not_after ? formatDateTime(certificate.not_after) : '—'}
          {certificate.days_remaining !== null && (
            <span className="text-ink-3 ml-2 text-xs">
              {certificate.days_remaining >= 0
                ? t('infrastructure.expiresIn', { count: certificate.days_remaining })
                : t('infrastructure.expired')}
            </span>
          )}
        </DetailRow>
        <DetailRow label={t('infrastructure.fingerprint')}>
          <Mono truncate>{certificate.sha256 ?? '—'}</Mono>
        </DetailRow>
        {certificate.subject_alt_names.length > 0 && (
          <DetailRow label={t('infrastructure.subjectAltNames')}>
            <Mono>{certificate.subject_alt_names.join(', ')}</Mono>
          </DetailRow>
        )}
      </dl>
      {certificate.status === 'missing' && (
        <p className="text-ink-2 mt-3 text-sm">
          {t('infrastructure.certificateMissing')}{' '}
          <Link to="/" className="text-accent hover:underline">
            {t('infrastructure.toSetup')}
          </Link>
        </p>
      )}
      {certificate.key_matches === false && (
        <p className="text-danger mt-3 text-sm">{t('infrastructure.keyMismatch')}</p>
      )}
      {confirming && (
        <Dialog
          title={t('infrastructure.renewServer')}
          onClose={() => setConfirming(false)}
        >
          <div className="space-y-4">
            <Banner tone="warn">{t('infrastructure.renewServerConfirm')}</Banner>
            {renew.error != null && <ErrorDetails error={renew.error} />}
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setConfirming(false)}>
                {t('common.cancel')}
              </Button>
              <Button
                variant="danger"
                disabled={renew.isPending}
                onClick={() =>
                  renew.mutate(undefined, {
                    onSuccess: (accepted) => navigate(`/jobs/${accepted.job_id}`),
                  })
                }
              >
                {t('infrastructure.renewServer')}
              </Button>
            </div>
          </div>
        </Dialog>
      )}
    </Card>
  )
}

// --- Settings ---------------------------------------------------------------

export function SettingsPage() {
  const { t } = useTranslation()
  const { principal } = useAuth()
  const { choice, setChoice } = useTheme()
  const { data: capabilities } = useCapabilities()

  return (
    <div className="space-y-4">
      <PageHeader title={t('settings.title')} subtitle={t('settings.subtitle')} />

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={t('settings.general')}>
          <dl>
            <DetailRow label={t('settings.language')}>
              <Select
                value={currentLanguage()}
                onChange={(event) => changeLanguage(event.target.value as Language)}
                className="rounded-control border-rule-2 bg-surface text-ink border px-2 py-1 text-sm"
              >
                {SUPPORTED_LANGUAGES.map((language) => (
                  <option key={language} value={language}>
                    {LANGUAGE_LABELS[language]}
                  </option>
                ))}
              </Select>
              <p className="text-ink-3 mt-1 text-xs">{t('settings.languageHint')}</p>
            </DetailRow>
            <DetailRow label={t('settings.theme')}>
              <Select
                value={choice}
                onChange={(event) =>
                  setChoice(event.target.value as 'light' | 'dark' | 'system')
                }
                className="rounded-control border-rule-2 bg-surface text-ink border px-2 py-1 text-sm"
              >
                <option value="system">{t('settings.themeSystem')}</option>
                <option value="light">{t('settings.themeLight')}</option>
                <option value="dark">{t('settings.themeDark')}</option>
              </Select>
            </DetailRow>
          </dl>
        </Card>

        <Card title={t('settings.capabilities')}>
          <dl>
            <DetailRow label="Docker">
              <span className="inline-flex items-center gap-2">
                <Dot tone={capabilities?.docker ? 'ok' : 'neutral'} />
                {capabilities?.docker
                  ? t('settings.dockerAvailable')
                  : t('settings.dockerUnavailable')}
              </span>
            </DetailRow>
            <DetailRow label={t('settings.runtimeState')}>
              {capabilities
                ? t(`settings.runtimeStates.${capabilities.runtime_state}`, {
                    defaultValue: capabilities.runtime_state,
                  })
                : '—'}
            </DetailRow>
          </dl>
        </Card>
      </div>

      <PermissionGate permission="system.read">
        <PrtgCard />
      </PermissionGate>

      <PermissionGate permission="user.manage">
        <UsersCard />
      </PermissionGate>

      {principal && (
        <Card title={t('settings.roles')}>
          <dl>
            <DetailRow label={t('auth.username')}>
              <Mono>{principal.username}</Mono>
            </DetailRow>
            <DetailRow label={t('settings.role')}>
              <span className="flex flex-wrap gap-1">
                {principal.roles.map((role) => (
                  <Badge key={role} tone="accent">
                    {t(`roles.${role}`, role)}
                  </Badge>
                ))}
              </span>
            </DetailRow>
          </dl>
          <ul className="mt-3 space-y-1">
            {principal.roles.map((role) => (
              <li key={role} className="text-ink-3 text-sm">
                {t(`roles.${role}.description`, '')}
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  )
}

export function NotFoundPage() {
  const { t } = useTranslation()
  return (
    <Card>
      <EmptyState
        title={t('notFound.title', { path: location.pathname })}
        action={
          <Link to="/" className="text-accent text-sm">
            {t('nav.dashboard')}
          </Link>
        }
      />
    </Card>
  )
}
