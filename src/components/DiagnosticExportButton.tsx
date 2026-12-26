import { useState } from 'react'
import { useI18n } from '../i18n'

export default function DiagnosticExportButton({ request }: {
  request?: { source: 'qobuz'; diagnostic?: unknown }
} = {}) {
  const { t } = useI18n()
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<'saved' | 'failed' | null>(null)
  if (!window.electronAPI?.exportDiagnostics) return null
  return <div>
    <button type="button" disabled={busy} className="secondary-button min-h-11 text-sm disabled:opacity-50"
      onClick={async () => {
        if (busy) return
        setBusy(true); setResult(null)
        try {
          const value = await window.electronAPI.exportDiagnostics(request)
          if (value.code !== 'cancelled') setResult(value.saved ? 'saved' : 'failed')
        } catch { setResult('failed') }
        finally { setBusy(false) }
      }}>{t('apple.exportDiagnostics')}</button>
    {result && <p role="status" className="mt-2 text-xs text-text-muted">{t(result === 'saved' ? 'apple.diagnosticsSaved' : 'apple.error.diagnostics_failed')}</p>}
  </div>
}
