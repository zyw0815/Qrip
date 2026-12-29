import { useEffect, useRef, useState } from 'react'
import { Copy, History, RefreshCw, Trash2 } from 'lucide-react'
import { API_BASE, apiFetch } from '../api'
import { useI18n } from '../i18n'
import { ContextDetails, sanitizeFailureContext, type FailureContext } from './DownloadFailureDetails'

export function historyRecords(input: unknown): FailureContext[] {
  const data = input as { schema_version?: unknown; records?: unknown }
  if (data?.schema_version !== 1 || !Array.isArray(data.records)) return []
  return data.records.slice(0, 32).map(sanitizeFailureContext).filter((v): v is FailureContext => !!v)
}

export function HistoryEntry({ value }: { value: unknown }) {
  const { t } = useI18n()
  const [result, setResult] = useState('')
  const row = sanitizeFailureContext(value)
  if (!row) return null
  return <div className="flex flex-wrap items-start justify-between gap-2 py-2">
    <div className="min-w-0 flex-1">
      <p className="mb-1 text-sm font-medium text-text-primary">
        {row.source === 'apple_music' ? 'Apple Music' : 'Qobuz'} · {t('dl.history.' + row.media_type)}
      </p>
      <ContextDetails value={row} />
    </div>
    <div className="text-xs text-text-muted">
      <button type="button" className="secondary-button min-h-9 text-xs" onClick={async () => {
        try {
          await navigator.clipboard.writeText(JSON.stringify({ schema_version: 1, failure_context: row }, null, 2))
          setResult('dl.diagnostic.copied')
        } catch { setResult('dl.diagnostic.copyFailed') }
      }}><Copy size={13} aria-hidden="true" />{t('dl.history.copy')}</button>
      {result && <p role="status">{t(result)}</p>}
    </div>
  </div>
}

export default function DownloadHistory({ latest }: { latest?: string }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<FailureContext[]>([])
  const [refresh, setRefresh] = useState(0)
  const [clearing, setClearing] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)

  useEffect(() => {
    if (!open || clearing) return
    const id = ++generation.current
    setLoading(true)
    apiFetch(API_BASE + '/download/failure-history', { cache: 'no-store' }).then(async res => {
      if (!res.ok) throw new Error()
      const data = await res.json()
      if (id === generation.current) setRows(historyRecords(data))
    }).catch(() => {
      if (id === generation.current) setError('dl.history.readError')
    }).finally(() => {
      if (id === generation.current) setLoading(false)
    })
    return () => { generation.current++ }
  }, [open, latest, refresh, clearing])

  async function clear() {
    if (!window.confirm(t('dl.history.confirm'))) return
    generation.current++
    setClearing(true)
    setError('')
    try {
      const res = await apiFetch(API_BASE + '/download/failure-history', { method: 'DELETE' })
      if (!res.ok) throw new Error()
      setRows([])
    } catch { setError('dl.history.clearError') }
    finally { setClearing(false) }
  }

  return <details className="glass-panel mt-3 w-full px-4 py-3 text-left"
    onToggle={event => { setOpen(event.currentTarget.open); setError('') }}>
    <summary className="cursor-pointer select-none text-sm font-medium text-text-secondary">
      <History className="mr-1 inline" size={15} aria-hidden="true" />{t('dl.history.title')}
    </summary>
    {open && <>
      <div className="my-2 flex flex-wrap items-center gap-2">
        <p className="min-w-[12rem] flex-1 text-xs text-text-muted">{t('dl.history.hint')}</p>
        <button className="secondary-button min-h-9 text-xs" disabled={clearing || loading}
          onClick={() => { setError(''); setRefresh(n => n + 1) }}><RefreshCw size={13} />{t('dl.history.refresh')}</button>
        <button className="secondary-button min-h-9 text-xs" disabled={clearing || loading || !rows.length}
          onClick={clear}><Trash2 size={13} />{t('dl.history.clear')}</button>
      </div>
      {error && <p role="alert" className="text-xs text-danger">{t(error)}</p>}
      {!error && !rows.length && <p className="text-xs text-text-muted" role="status">
        {t(loading || clearing ? 'dl.history.loading' : 'dl.history.empty')}</p>}
      <div className="divide-y divide-white/10">{rows.map((row, i) =>
        <HistoryEntry key={row.started_ms + ':' + row.failed_ms + ':' + i} value={row} />)}</div>
    </>}
  </details>
}
