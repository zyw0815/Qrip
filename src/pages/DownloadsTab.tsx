import { useState, useEffect } from 'react'
import { CircleCheck, Clock3, Download, ShieldCheck, TriangleAlert } from 'lucide-react'
import ProgressBar from '../components/ProgressBar'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'

interface DownloadItem {
  item_id: string
  name: string
  album: string
  downloaded: number
  total: number
  speed: string
  status: 'downloading' | 'queued' | 'paused' | 'completed' | 'failed'
  paused?: boolean
  error?: string
  failure_id?: string
  phase?: 'verifying' | 'retrying' | 'cd_retry'
  cd_fallbacks?: { path: string; title: string }[]
}

export interface DownloadActivity {
  active: number
  queued: number
  busyIds: ReadonlySet<string>
}

function CdFallbacks({ tracks }: { tracks: NonNullable<DownloadItem['cd_fallbacks']> }) {
  const { t } = useI18n()
  return (
    <ul className="mt-1.5 space-y-0.5 text-sm text-purple-light">
      {tracks.map((track, index) => (
        <li key={`${track.path}-${index}`} className="break-words">
          {t('dl.cdFallback', { track: track.title })}
        </li>
      ))}
    </ul>
  )
}

export default function DownloadsTab({ refreshKey, onActivityChange, onRefresh }: {
  refreshKey: number
  onActivityChange: (activity: DownloadActivity) => void
  onRefresh: () => void
}) {
  const { t } = useI18n()
  const [downloading, setDownloading] = useState<DownloadItem[]>([])
  const [queued, setQueued] = useState<DownloadItem[]>([])
  const [failed, setFailed] = useState<DownloadItem[]>([])
  const [completed, setCompleted] = useState<DownloadItem[]>([])
  const [deleteFilesOnClear, setDeleteFilesOnClear] = useState(false)
  const [acting, setActing] = useState(false)
  const [actionError, setActionError] = useState<{ id: string; message: string } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const r = await fetch(`${API_BASE}/download/status`, { signal: controller.signal })
        if (!r.ok) return
        const data = await r.json()
        if (controller.signal.aborted) return
        const current: DownloadItem[] = (data.downloading || []).filter(
          (item: DownloadItem) => item.status === 'downloading' || item.status === 'paused',
        )
        const waiting: DownloadItem[] = data.queue || []
        setDownloading(current)
        setQueued(waiting)
        setFailed(data.failed || [])
        setCompleted(data.completed || [])
        onActivityChange({
          active: current.filter((item) => !item.paused && item.status !== 'paused').length,
          queued: waiting.length,
          busyIds: new Set([...current, ...waiting].map((item) => item.item_id)),
        })
      } catch {
        // backend might not be ready yet
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 1000)
      }
    }
    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [refreshKey, onActivityChange])

  const pause = async (id: string) => {
    await fetch(`${API_BASE}/download/${id}/pause`, { method: 'POST' })
  }
  const resume = async (id: string) => {
    await fetch(`${API_BASE}/download/${id}/resume`, { method: 'POST' })
  }
  const cancel = async (id: string) => {
    await fetch(`${API_BASE}/download/${id}/cancel`, { method: 'POST' })
  }
  const actOnFailure = async (id: string, action: 'retry' | 'delete') => {
    setActing(true)
    setActionError(null)
    try {
      const url = action === 'retry' ? `${id}/retry` : `failed/${id}`
      const response = await fetch(`${API_BASE}/download/${url}`, {
        method: action === 'retry' ? 'POST' : 'DELETE',
      })
      if (!response.ok && response.status !== 404) throw new Error()
      if (action === 'retry' && (await response.json()).status === 'already_queued') {
        setActionError({ id, message: t('dl.alreadyQueued') })
      }
      onRefresh()
    } catch {
      setActionError({ id, message: t(action === 'delete' ? 'dl.deleteFailedError' : 'dl.retryError') })
    } finally {
      setActing(false)
    }
  }
  const clearCompleted = async () => {
    await fetch(`${API_BASE}/download/completed/clear`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ delete_files: deleteFilesOnClear }),
    }).catch(() => {})
    setCompleted([])
  }

  if (downloading.length === 0 && queued.length === 0 && failed.length === 0 && completed.length === 0) {
    return (
      <div className="page-content flex h-full max-w-none animate-fade-in">
        <div className="glass-panel flex flex-1 flex-col items-center justify-center px-5 py-8 text-center">
          <span className="mb-4 grid h-12 w-12 place-items-center rounded-2xl bg-purple-ghost text-purple-light">
            <Download size={22} aria-hidden="true" />
          </span>
          <h2 className="text-lg font-semibold text-text-primary">{t('dl.empty')}</h2>
          <p className="mt-2 text-sm text-text-muted">
            {t('dl.emptyHint')}
          </p>
        </div>
      </div>
    )
  }

  return (
    <div className="page-content animate-fade-in">
      {/* Active downloads */}
      {downloading.length > 0 && (
        <>
          <h2 className="mb-2.5 text-sm font-semibold text-text-secondary">
            {t('dl.downloading', { n: downloading.length })}
          </h2>
          {downloading.map((d) => (
            <div
              key={d.item_id}
              className="glass-panel mb-2.5 p-4"
            >
              <div className="flex justify-between items-center mb-2">
                <span className="mr-2 truncate font-semibold text-text-primary">
                  {d.name}
                </span>
                <span className="shrink-0 text-sm font-medium tabular-nums text-purple-light">
                  {d.total > 0 ? `${d.downloaded} MB / ${d.total} MB` : `${d.downloaded} MB`}
                </span>
              </div>
              {d.phase === 'verifying' ? (
                <div
                  role="progressbar"
                  aria-label={t('dl.verifying')}
                  className="h-1.5 overflow-hidden rounded-full bg-purple-ghost"
                >
                  <div className="h-full rounded-full bg-gradient-to-r from-purple via-purple-light to-purple motion-safe:animate-pulse" />
                </div>
              ) : (
                <ProgressBar percent={d.total > 0 ? (d.downloaded / d.total) * 100 : 0} />
              )}
              <div className="flex justify-between mt-2.5 items-center">
                <span className={`inline-flex items-center gap-2 text-base ${d.phase ? 'text-purple-light' : 'text-text-muted'}`}>
                  {d.phase === 'verifying' && <ShieldCheck aria-hidden="true" className="h-4 w-4 motion-safe:animate-pulse" />}
                  {d.phase === 'verifying' ? t('dl.verifying') : d.paused ? t('dl.pausedLabel')
                    : d.phase === 'cd_retry' ? t('dl.retryingCd')
                    : d.phase === 'retrying' ? t('dl.retrying') : `${d.speed} MB/s`}
                </span>
                <div className="flex gap-2">
                  {d.phase !== 'verifying' && (
                    <button
                      onClick={() => (d.paused ? resume(d.item_id) : pause(d.item_id))}
                      className="secondary-button"
                    >
                      {d.paused ? t('dl.resume') : t('dl.pause')}
                    </button>
                  )}
                  <button
                    onClick={() => cancel(d.item_id)}
                    className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
                  >
                    {t('dl.delete')}
                  </button>
                </div>
              </div>
            </div>
          ))}
        </>
      )}

      {/* Queued */}
      {queued.length > 0 && (
        <>
          <h2 className="mb-2.5 mt-5 text-sm font-semibold text-text-secondary">
            {t('dl.queued')}
          </h2>
          {queued.map((q, i) => (
            <div
              key={q.item_id}
              className="glass-panel mb-2 flex items-center gap-3 px-4 py-3.5"
            >
              <Clock3 size={19} aria-hidden="true" className="shrink-0 text-purple-light" />
              <div className="flex-1 min-w-0">
                <div className="truncate font-semibold text-text-primary">{q.name}</div>
                <div className="mt-0.5 truncate text-sm text-text-muted">{q.album}</div>
              </div>
              <span className="text-base text-text-muted flex-shrink-0">
                #{downloading.length + i + 1}
              </span>
              <button
                onClick={() => cancel(q.item_id)}
                className="secondary-button shrink-0 enabled:hover:border-danger/45 enabled:hover:text-danger"
              >
                {t('dl.delete')}
              </button>
            </div>
          ))}
        </>
      )}
      {/* Failed — shown with the reason so failures are never silent */}
      {failed.length > 0 && (
        <>
          <h2 className="mb-2.5 mt-5 text-sm font-semibold text-text-secondary">
            {t('dl.failed')}
          </h2>
          {failed.map((f) => (
            <div
              key={f.failure_id || f.item_id}
              className="glass-panel mb-2 flex items-center gap-3 border-danger/30 px-4 py-3.5"
            >
              <TriangleAlert size={19} aria-hidden="true" className="shrink-0 text-danger" />
              <div className="flex-1 min-w-0">
                <div className="truncate font-semibold text-text-primary">{f.name}</div>
                <div className="mt-0.5 truncate text-sm text-danger">
                  {f.error || t('dl.failed')}
                </div>
                {f.error && (
                  <details className="mt-1 text-sm text-danger">
                    <summary className="cursor-pointer select-none">{t('dl.errorDetails')}</summary>
                    <div className="mt-2 whitespace-pre-wrap break-words">{f.error}</div>
                  </details>
                )}
                {!!f.cd_fallbacks?.length && <CdFallbacks tracks={f.cd_fallbacks} />}
                {actionError?.id === (f.failure_id || f.item_id) && (
                  <p role="alert" className="mt-2 text-sm text-danger">{actionError.message}</p>
                )}
              </div>
              <div className="flex gap-2 flex-shrink-0">
                <button
                  onClick={() => actOnFailure(f.failure_id || f.item_id, 'retry')}
                  disabled={acting}
                  className="secondary-button"
                >
                  {t('dl.retry')}
                </button>
                {f.failure_id && (
                  <button
                    onClick={() => actOnFailure(f.failure_id!, 'delete')}
                    disabled={acting}
                    title={t('dl.deleteFailedHint')}
                    className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
                  >
                    {t('dl.delete')}
                  </button>
                )}
              </div>
            </div>
          ))}
        </>
      )}

      {/* Completed (this session) */}
      {completed.length > 0 && (
        <>
          <div className="flex justify-between items-center mb-2.5 mt-5">
            <h2 className="text-sm font-semibold text-text-secondary">
              {t('dl.completed')}
            </h2>
            <div className="flex items-center gap-2.5">
              <label className="flex items-center gap-1.5 text-[13px] text-text-muted select-none cursor-pointer">
                <input
                  type="checkbox"
                  checked={deleteFilesOnClear}
                  onChange={(e) => setDeleteFilesOnClear(e.target.checked)}
                  className="w-3.5 h-3.5 accent-purple cursor-pointer"
                />
                {t('dl.deleteFilesToo')}
              </label>
              <button
                onClick={clearCompleted}
                className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
              >
                {t('dl.clearCompleted')}
              </button>
            </div>
          </div>
          {completed.map((c) => (
            <div
              key={c.item_id}
              className="glass-panel mb-2 flex items-center gap-3 px-4 py-3.5"
            >
              <CircleCheck size={19} aria-hidden="true" className="shrink-0 text-green-quality" />
              <div className="flex-1 min-w-0">
                <div className="truncate font-semibold text-text-primary">{c.name}</div>
                <div className="mt-0.5 truncate text-sm text-text-muted">{c.album}</div>
                {!!c.cd_fallbacks?.length && <CdFallbacks tracks={c.cd_fallbacks} />}
              </div>
            </div>
          ))}
        </>
      )}
    </div>
  )
}
