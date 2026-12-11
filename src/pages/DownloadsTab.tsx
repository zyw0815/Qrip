import { apiFetch } from '../api'
import { useState, useEffect, useRef } from 'react'
import { CircleCheck, Clock3, Download, ShieldCheck, TriangleAlert } from 'lucide-react'
import ProgressBar from '../components/ProgressBar'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'
import { sourceName, type MusicSource } from '../providers'
import { canOfferRecovery, RecoveryAction, QualityRecoveries, type QualityRecoveryRecord } from '../components/QualityRecovery'
import DownloadFailureDetails, { downloadFailureSummary, type AppleDownloadFailure } from '../components/DownloadFailureDetails'
import { downloadWarnings } from '../downloadWarnings'
import DownloadBatch, { DownloadBatchHeader, runBatchActions, batchLabel, type DownloadBatchSummary, type BatchAction } from '../components/DownloadBatch'

interface CleanupResult {
  files: Array<{ path: string; status: string; reason?: string }>
  directories: Array<{ path: string; status: string; reason?: string }>
}

interface DownloadItem extends AppleDownloadFailure {
  batch_id?: string
  batch_title?: string
  batch_paused?: boolean
  media_type?: string
  max_parallel_tracks?: number
  active_track_count?: number
  tracks_downloaded?: number
  current_track?: string
  source?: MusicSource
  actual_quality?: unknown
  files?: Array<{ id?: string; title?: string; path?: string; codec?: string; bit_depth?: number; sample_rate?: number; verified?: boolean; verification_status?: string; warnings?: unknown }>
  error_code?: string
  progress_percent?: number
  track_index?: number
  track_count?: number
  verification_checked?: number
  verification_total?: number
  verification_index?: number
  verification_count?: number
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
  phase?: string
  recovery?: { eligible: boolean; reason_code: string }
  quality_recoveries?: QualityRecoveryRecord[]
  cd_fallbacks?: { path: string; title: string }[]
  cleanup?: CleanupResult
}

export function CleanupNotice({ cleanup }: { cleanup?: CleanupResult }) {
  const { t } = useI18n()
  const pending = [...(cleanup?.files || []), ...(cleanup?.directories || [])]
    .filter((row) => row.status === 'retained' || row.status === 'failed')
  if (!pending.length) return null
  const reasons = new Set(['active_download', 'file_changed', 'unsafe_path', 'snapshot_missing', 'delete_failed'])
  return <div role="status" className="mt-2 rounded-lg border border-danger/20 bg-danger/5 px-3 py-2 text-xs text-text-secondary">
    <p>{t('dl.cleanupPending', { n: pending.length })}</p>
    <details className="mt-1">
      <summary className="cursor-pointer font-medium text-purple-light">{t('dl.cleanupDetails')}</summary>
      <ul className="mt-2 space-y-1">
        {pending.map((row, index) => <li key={`${row.path}-${index}`} className="break-words">
          {row.path.split(/[\\/]/).pop()} · {t(`dl.cleanup.${reasons.has(row.reason || '') ? row.reason : 'delete_failed'}`)}
        </li>)}
      </ul>
    </details>
  </div>
}

export function MetadataWarnings({ files }: { files?: DownloadItem['files'] }) {
  const { t } = useI18n()
  const warnings = downloadWarnings(files)
  if (!warnings.length) return null
  return <details className="mt-2 text-xs text-text-secondary" role="status">
    <summary className="cursor-pointer text-purple-light">{t('dl.metadataNotices', { n: warnings.length })}</summary>
    <ul className="mt-1 space-y-1">{warnings.map((warning, index) => <li key={index}>
      {warning.title && <span>{warning.title} · </span>}{t(`dl.warning.${warning.code}`)}
    </li>)}</ul>
  </details>
}

export function verificationProgress(item: Pick<DownloadItem, 'verification_checked' | 'verification_total' | 'verification_index' | 'verification_count'>) {
  const total = item.verification_total ?? item.verification_count
  const checked = item.verification_checked ?? item.verification_index
  if (typeof total !== 'number' || !Number.isFinite(total) || total <= 0 || typeof checked !== 'number' || !Number.isFinite(checked)) return null
  return { checked: Math.max(0, Math.min(Math.floor(checked), Math.floor(total))), total: Math.floor(total) }
}

export interface DownloadActivity {
  active: number
  queued: number
  busyIds: ReadonlySet<string>
}

export function formatDownloadQuality(value: unknown): string {
  if (typeof value === 'string') return value
  if (!value || typeof value !== 'object') return ''
  const audio = value as { codec?: string; bit_depth?: number; bitrate?: number; sample_rate?: number; sampling_rate?: number }
  return [audio.codec?.toUpperCase(),
    audio.codec === 'aac' ? audio.bitrate ? `${Math.round(audio.bitrate / 1000)} kbps` : '' : audio.bit_depth ? `${audio.bit_depth}-bit` : '',
    audio.sample_rate ? `${audio.sample_rate / 1000} kHz` : audio.sampling_rate ? `${audio.sampling_rate} kHz` : ''].filter(Boolean).join(' / ')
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
  const [batches, setBatches] = useState<DownloadBatchSummary[]>([])
  const [batchBusy, setBatchBusy] = useState<string | null>(null)
  const batchRequest = useRef(false)
  const [batchNotice, setBatchNotice] = useState<Record<string, string>>({})
  const [allBatchNotice, setAllBatchNotice] = useState('')
  const [downloading, setDownloading] = useState<DownloadItem[]>([])
  const [queued, setQueued] = useState<DownloadItem[]>([])
  const [failed, setFailed] = useState<DownloadItem[]>([])
  const [completed, setCompleted] = useState<DownloadItem[]>([])
  const [deleteFilesOnClear, setDeleteFilesOnClear] = useState(false)
  const [clearingCompleted, setClearingCompleted] = useState(false)
  const [acting, setActing] = useState(false)
  const [controlError, setControlError] = useState('')
  const [actionError, setActionError] = useState<{ id: string; message: string } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const r = await apiFetch(`${API_BASE}/download/status`, { signal: controller.signal })
        if (!r.ok) return
        const data = await r.json()
        if (controller.signal.aborted) return
        const current: DownloadItem[] = (data.downloading || []).filter(
          (item: DownloadItem) => item.status === 'downloading' || item.status === 'paused',
        )
        const waiting: DownloadItem[] = data.queue || []
        setBatches(data.batches || [])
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

  const requestBatchAction = async (id: string, action: BatchAction) => {
    setBatchNotice((previous) => ({ ...previous, [id]: '' }))
    const response = await apiFetch(`${API_BASE}/download/batch/${encodeURIComponent(id)}/${action}`, { method: 'POST' })
    if (!response.ok) throw new Error()
    const result = await response.json()
    if (action === 'retry') {
      if (!Array.isArray(result.results)) throw new Error()
      const failed = result.results.filter((row: { status: string }) => row.status === 'failed').length
      setBatchNotice((previous) => ({ ...previous, [id]: t('batch.retryResult', {
        queued: result.results.filter((row: { status: string }) => row.status === 'queued').length,
        skipped: result.results.filter((row: { status: string }) => row.status === 'already_queued' || row.status === 'not_found').length,
        failed,
      }) }))
      return failed === 0
    }
    if (action === 'cancel') {
      setBatchNotice((previous) => ({ ...previous, [id]: t('batch.cancelResult', { n: result.cancelled, finishing: result.finishing }) }))
    }
    return true
  }

  const controlBatch = async (id: string, action: BatchAction) => {
    if (batchRequest.current) return
    batchRequest.current = true; setBatchBusy(id); setControlError(''); setAllBatchNotice('')
    try { await requestBatchAction(id, action) }
    catch { setControlError('batch.controlError') }
    finally { batchRequest.current = false; setBatchBusy(null); onRefresh() }
  }

  const controlAllBatches = async (action: BatchAction) => {
    if (batchRequest.current) return
    batchRequest.current = true; setBatchBusy('all'); setControlError(''); setAllBatchNotice('')
    try {
      const result = await runBatchActions(batches, action, requestBatchAction)
      setAllBatchNotice(t('batch.allResult', result))
      if (result.failed) setControlError('batch.controlError')
    } finally { batchRequest.current = false; setBatchBusy(null); onRefresh() }
  }

  const control = async (id: string, action: 'pause' | 'resume' | 'cancel') => {
    setControlError('')
    try {
      const response = await apiFetch(`${API_BASE}/download/${encodeURIComponent(id)}/${action}`, { method: 'POST' })
      if (!response.ok) throw new Error()
      onRefresh()
    } catch { setControlError('dl.controlError') }
  }
  const pause = (id: string) => control(id, 'pause')
  const resume = (id: string) => control(id, 'resume')
  const cancel = (id: string) => control(id, 'cancel')
  const actOnFailure = async (id: string, action: 'retry' | 'delete') => {
    setActing(true)
    setActionError(null)
    try {
      const url = action === 'retry' ? `${encodeURIComponent(id)}/retry` : `failed/${encodeURIComponent(id)}`
      const response = await apiFetch(`${API_BASE}/download/${url}`, {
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
    if (clearingCompleted) return
    setClearingCompleted(true)
    setControlError('')
    try {
      const response = await apiFetch(`${API_BASE}/download/completed/clear`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ delete_files: deleteFilesOnClear }),
      })
      if (!response.ok) throw new Error()
      const result = await response.json()
      if (result.status === 'cleared') setCompleted([])
      else if (result.status === 'partial') setControlError('dl.clearPartial')
      else throw new Error()
      onRefresh()
    } catch { setControlError('dl.clearError') }
    finally { setClearingCompleted(false) }
  }

  const qualityText = (value: unknown): string => {
    const text = formatDownloadQuality(value)
    return value && typeof value === 'object' && (value as { codec?: string }).codec === 'aac'
      ? `${text} / ${t('quality.lossy')}` : text
  }
  const providerInfo = (item: DownloadItem) => [sourceName(item.source || 'qobuz'),
    item.media_type && item.media_type !== 'track' && item.actual_quality ? `${t('dl.latestTrack')}: ${qualityText(item.actual_quality)}` : qualityText(item.actual_quality),
    item.batch_id ? t('batch.label', { name: batchLabel({ batch_id: item.batch_id, title: item.batch_title }) }) : ''].filter(Boolean).join(' · ')
  const verificationText = (item: DownloadItem) => {
    const progress = verificationProgress(item)
    return progress ? t('dl.verifyingCount', { n: progress.checked, total: progress.total }) : t('dl.verifying')
  }
  const failureText = (item: DownloadItem) => {
    if (item.source === 'apple_music') {
      return downloadFailureSummary(item, t)
    }
    return item.error || t('dl.failed')
  }

  if (batches.length === 0 && downloading.length === 0 && queued.length === 0 && failed.length === 0 && completed.length === 0) {
    return (
      <div className="page-content flex h-full animate-fade-in">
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
      {controlError && <p role="alert" className="mb-3 rounded-xl bg-danger/10 p-3 text-sm text-danger">{t(controlError)}</p>}
      {batches.length > 0 && <div className="mb-5">
        <DownloadBatchHeader batches={batches} busy={batchBusy !== null} onAction={(action) => void controlAllBatches(action)} />
        {allBatchNotice && <p role="status" className="mb-2.5 text-xs text-text-secondary">{allBatchNotice}</p>}
        {batches.map((batch) => <DownloadBatch key={batch.batch_id} batch={batch} busy={batchBusy !== null}
          notice={batchNotice[batch.batch_id]} onAction={(action) => void controlBatch(batch.batch_id, action)} />)}
        <p className="text-xs text-text-muted">{t('batch.serialHint')}</p>
      </div>}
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
              <p className="mb-2 text-xs text-text-muted">{providerInfo(d)}{d.track_count ? ` · ${d.max_parallel_tracks && d.max_parallel_tracks > 1 ? d.tracks_downloaded || 0 : d.track_index || 0}/${d.track_count}` : ''}{d.current_track ? ` · ${d.current_track}` : ''}{d.active_track_count && d.max_parallel_tracks && d.max_parallel_tracks > 1 ? ` · ${t('dl.parallelActive').replace('{count}', String(d.active_track_count))}` : ''}</p>
              {d.phase === 'verifying' && !d.paused ? (
                <div
                  role="progressbar"
                  aria-label={verificationText(d)}
                  aria-valuemin={verificationProgress(d) ? 0 : undefined}
                  aria-valuemax={verificationProgress(d)?.total}
                  aria-valuenow={verificationProgress(d)?.checked}
                  className="h-1.5 overflow-hidden rounded-full bg-purple-ghost"
                >
                  <div className="h-full rounded-full bg-gradient-to-r from-purple via-purple-light to-purple motion-safe:animate-pulse" />
                </div>
              ) : (
                <ProgressBar percent={d.total > 0 ? (d.downloaded / d.total) * 100 : d.progress_percent || 0} />
              )}
              <div className="flex justify-between mt-2.5 items-center">
                <span className={`inline-flex items-center gap-2 text-base ${d.phase && !d.paused ? 'text-purple-light' : 'text-text-muted'}`}>
                  {d.phase === 'verifying' && !d.paused && <ShieldCheck aria-hidden="true" className="h-4 w-4 motion-safe:animate-pulse" />}
                  {d.paused ? t('dl.pausedLabel') : d.phase === 'verifying' ? verificationText(d)
                    : d.phase === 'recovering' ? t('recovery.inProgress')
                    : d.phase === 'cd_retry' ? t('dl.retryingCd')
                    : d.phase === 'retrying' ? t('dl.retrying')
                    : d.phase && ['resolving', 'muxing', 'tagging', 'converting'].includes(d.phase) ? t(`dl.phase.${d.phase}`) : `${d.speed} MB/s`}
                </span>
                <div className="flex gap-2">
                  {(d.phase !== 'verifying' || d.paused) && (
                    <button
                      onClick={() => (d.paused ? resume(d.item_id) : pause(d.item_id))}
                      disabled={d.batch_paused}
                      title={d.batch_paused ? t('batch.resumeHint') : undefined}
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
                <div className="mt-0.5 truncate text-sm text-text-muted">{providerInfo(q)}{q.album ? ` · ${q.album}` : ''}{q.paused ? ` · ${t('dl.pausedLabel')}` : ''}</div>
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
              className="glass-panel mb-2 flex items-start gap-3 border-danger/30 px-4 py-3.5"
            >
              <TriangleAlert size={19} aria-hidden="true" className="shrink-0 text-danger" />
              <div className="flex-1 min-w-0">
                <div className="truncate font-semibold text-text-primary">{f.name}</div>
                <p className="mt-0.5 truncate text-xs text-text-muted">{providerInfo(f)}</p>
                <div className="mt-0.5 truncate text-sm text-danger">
                  {failureText(f)}
                </div>
                {(f.error || f.failure_diagnostic || !!f.failed_tracks?.length) && (
                  <details className="mt-1 text-sm text-danger">
                    <summary className="cursor-pointer select-none">{t('dl.errorDetails')}</summary>
                    {f.source === 'apple_music' ? <DownloadFailureDetails item={f} />
                      : <div className="mt-2 whitespace-pre-wrap break-words">{failureText(f)}</div>}
                  </details>
                )}
                {!!f.quality_recoveries?.length && <QualityRecoveries records={f.quality_recoveries} />}
                <MetadataWarnings files={f.files} />
                {!f.quality_recoveries?.length && !!f.cd_fallbacks?.length && <CdFallbacks tracks={f.cd_fallbacks} />}
                {actionError?.id === (f.failure_id || f.item_id) && (
                  <p role="alert" className="mt-2 text-sm text-danger">{actionError.message}</p>
                )}
                {canOfferRecovery(f) && <RecoveryAction failureId={f.failure_id!} disabled={acting}
                  onBusyChange={setActing} onQueued={onRefresh} />}
              </div>
              <div className="flex gap-2 flex-shrink-0">
                <button
                  onClick={() => actOnFailure(f.failure_id || f.item_id, 'retry')}
                  title={t('recovery.originalRetryHint')}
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
                disabled={clearingCompleted}
                className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
              >
                {t('dl.clearCompleted')}
              </button>
            </div>
          </div>
          {completed.map((c, index) => (
            <div
              key={`${c.item_id}-${index}`}
              className="glass-panel mb-2 flex items-center gap-3 px-4 py-3.5"
            >
              <CircleCheck size={19} aria-hidden="true" className="shrink-0 text-green-quality" />
              <div className="flex-1 min-w-0">
                <div className="truncate font-semibold text-text-primary">{c.name}</div>
                <div className="mt-0.5 truncate text-sm text-text-muted">{providerInfo(c)}{c.album ? ` · ${c.album}` : ''}</div>
                <CleanupNotice cleanup={c.cleanup} />
                <MetadataWarnings files={c.files} />
                {!!c.quality_recoveries?.length && <QualityRecoveries records={c.quality_recoveries} />}
                {!c.quality_recoveries?.length && !!c.cd_fallbacks?.length && <CdFallbacks tracks={c.cd_fallbacks} />}
                {!!c.files?.length && <details className="mt-2 text-xs text-text-muted">
                  <summary className="cursor-pointer text-purple-light">{t(c.files.every((file) => file.verified || file.verification_status === 'verified') ? 'dl.verifiedFiles' : 'dl.outputFiles', { n: c.files.length })}</summary>
                  <ul className="mt-2 space-y-1.5">
                    {c.files.map((file, fileIndex) => <li key={`${file.id || file.path}-${fileIndex}`} className="break-words">
                      <span className="font-medium text-text-secondary">{file.title || file.path?.split(/[\\/]/).pop()}</span>
                      <span> · {qualityText(file)}</span>
                      {(file.verified || file.verification_status === 'verified') && <span className="text-green-quality"> · {t('dl.fileVerified')}</span>}
                    </li>)}
                  </ul>
                </details>}
              </div>
            </div>
          ))}
        </>
      )}
    </div>
  )
}
