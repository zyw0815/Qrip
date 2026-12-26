import { useI18n } from '../i18n'
import { sanitizeQobuzDiagnostic } from '../../electron/qobuz-session-diagnostics.cts'
import DiagnosticExportButton from './DiagnosticExportButton'

export default function QobuzSessionDetails({ value, retrying = false }: { value: unknown; retrying?: boolean }) {
  const { t } = useI18n()
  const d = sanitizeQobuzDiagnostic(value)
  if (!d || d.outcome !== 'failed') return null
  return <div className="mt-4 rounded-xl border border-danger/20 bg-danger/10 px-3 py-2.5 text-left text-sm leading-relaxed">
    <p role={retrying ? 'status' : 'alert'} className="text-danger">{t(`qobuz.error.${d.code.slice(6)}`)}</p>
    {retrying && <p className="mt-1 text-xs text-text-secondary">{t('qobuz.retrying')}</p>}
    <details className="mt-3 text-xs text-text-secondary">
      <summary className="cursor-pointer font-medium text-purple-light">{t('apple.session.details')}</summary>
      <div className="mt-2 space-y-1.5 [overflow-wrap:anywhere]">
        <p>{t('apple.session.stage')}: {t(`qobuz.stage.${d.stage}`)}</p>
        <p className="font-mono">{d.code}</p>
        {d.automatic && <p>{t('qobuz.automatic', { n: d.attempt || 1 })}</p>}
        {d.direct_probe && <p>{t('qobuz.directProbe')}: {t('qobuz.probe.' + d.direct_probe)}{d.direct_probe_http && ' · HTTP ' + d.direct_probe_http}</p>}
        {d.proxy_probe && <p>{t('qobuz.proxyProbe')}: {t('qobuz.probe.' + d.proxy_probe)}{d.proxy_probe_http && ' · HTTP ' + d.proxy_probe_http}</p>}
        {d.route && <p>{t('qobuz.route')}: {t(`qobuz.route.${d.route}`)}</p>}
        {d.proxy_fallback && <p>{t('qobuz.fallback')}</p>}
        {d.browser_error !== undefined && <p>{t('qobuz.browserError')}: {d.browser_error}</p>}
        {d.upstream_http_status && <p>{t('qobuz.upstream')}: HTTP {d.upstream_http_status}</p>}
        {d.local_http_status && <p>{t('qobuz.local')}: HTTP {d.local_http_status}</p>}
        {d.duration_ms !== undefined && <p>{t('login.duration', { ms: d.duration_ms })}</p>}
        <p>{t('qobuz.exportHint')}</p>
      </div>
    </details>
    <div className="mt-3"><DiagnosticExportButton key={d.timestamp_ms ?? d.code} request={{ source: 'qobuz', diagnostic: d }} /></div>
  </div>
}
