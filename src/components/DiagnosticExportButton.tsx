import { useState } from 'react'
import { FileDown } from 'lucide-react'
import { useI18n } from '../i18n'

export default function DiagnosticExportButton({ request }: {
  request?: { source: 'qobuz'; diagnostic?: unknown } | { source: 'app' }
} = {}) {
  const { t } = useI18n()
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<'saved' | 'failed' | null>(null)
  const globalReport = request?.source === 'app'
  const available = !!window.electronAPI?.exportDiagnostics
  if (!available && !globalReport) return null
  return <div className={globalReport ? 'max-w-full sm:max-w-64' : undefined}>
    <button type="button" disabled={busy || !available} aria-busy={busy || undefined}
      title={available ? undefined : t('set.diagnosticsDesktop')}
      className="secondary-button min-h-11 text-sm disabled:cursor-not-allowed disabled:opacity-70"
      onClick={async () => {
        if (busy) return
        setBusy(true); setResult(null)
        try {
          const value = await window.electronAPI.exportDiagnostics(request)
          if (value.code !== 'cancelled') setResult(value.saved ? 'saved' : 'failed')
        } catch { setResult('failed') }
        finally { setBusy(false) }
      }}>{globalReport && <FileDown size={16} aria-hidden="true" />}{t(busy ? 'set.exporting' : 'apple.exportDiagnostics')}</button>
    {result && <p role="status" className="mt-2 text-xs text-text-muted">{t(result === 'saved' ? 'apple.diagnosticsSaved' : 'apple.error.diagnostics_failed')}</p>}
  </div>
}
