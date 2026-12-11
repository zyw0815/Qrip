import { sourceName, type MusicSource } from '../providers'
import { useI18n } from '../i18n'

export interface DownloadBatchSummary {
  batch_id: string
  title: string
  source: MusicSource
  paused: boolean
  queued: number
  downloading: number
  completed: number
  failed: number
  cancelled: number
}

export type BatchAction = 'pause' | 'resume' | 'cancel' | 'retry'

export function batchLabel(batch: { batch_id: string; title?: string }) {
  return `${batch.title ? `${batch.title} · ` : ''}#${batch.batch_id.slice(0, 6)}`
}

export function batchTargets(batches: DownloadBatchSummary[], action: BatchAction) {
  return batches.filter((batch) => {
    if (action === 'retry') return batch.failed > 0
    if (action === 'resume') return batch.paused
    return batch.queued + batch.downloading > 0 && (action === 'cancel' || !batch.paused)
  })
}

export async function runBatchActions(batches: DownloadBatchSummary[], action: BatchAction,
  perform: (id: string, action: BatchAction) => Promise<boolean>) {
  let updated = 0, failed = 0
  // One unavailable batch must not prevent the rest from being controlled.
  for (const batch of batchTargets(batches, action)) {
    try {
      if (await perform(batch.batch_id, action)) updated++
      else failed++
    } catch { failed++ }
  }
  return { updated, failed }
}

export function DownloadBatchHeader({ batches, busy, onAction }: {
  batches: DownloadBatchSummary[]
  busy: boolean
  onAction: (action: BatchAction) => void
}) {
  const { t } = useI18n()
  const toggle = batchTargets(batches, 'pause').length ? 'pause' : 'resume'
  return <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
    <h2 className="text-sm font-semibold text-text-secondary">{t('batch.heading')}</h2>
    <div className="ml-auto flex flex-wrap gap-2" role="group" aria-label={t('batch.allControls')} aria-busy={busy}>
      <button className="secondary-button" disabled={busy || !batchTargets(batches, toggle).length}
        onClick={() => onAction(toggle)}>{t(toggle === 'pause' ? 'batch.pauseAll' : 'batch.resumeAll')}</button>
      <button className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
        disabled={busy || !batchTargets(batches, 'cancel').length} title={t('batch.cancelAllHint')}
        onClick={() => onAction('cancel')}>{t('batch.cancelAll')}</button>
      <button className="secondary-button" disabled={busy || !batchTargets(batches, 'retry').length}
        title={t('batch.retryAllHint')} onClick={() => onAction('retry')}>{t('batch.retryAll')}</button>
    </div>
  </div>
}

export default function DownloadBatch({ batch, busy, notice, onAction }: {
  batch: DownloadBatchSummary
  busy: boolean
  notice?: string
  onAction: (action: BatchAction) => void
}) {
  const { t } = useI18n()
  const unfinished = batch.queued + batch.downloading
  return <section aria-label={t('batch.label', { name: batchLabel(batch) })} aria-busy={busy}
    className="glass-panel mb-2.5 px-4 py-3.5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0 flex-1">
        <p className="break-words text-sm font-semibold text-text-primary">{batchLabel(batch)}</p>
        <p className="mt-1 text-xs text-text-muted">{sourceName(batch.source)} · {t('batch.counts', {
          queued: batch.queued, active: batch.downloading, completed: batch.completed, failed: batch.failed,
        })}{batch.cancelled > 0 ? ` · ${t('batch.cancelledCount', { n: batch.cancelled })}` : ''}</p>
        {batch.paused && <p className="mt-1 text-xs text-purple-light">{t('batch.paused')}</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        <button className="secondary-button" disabled={busy || (!unfinished && !batch.paused)}
          onClick={() => onAction(batch.paused ? 'resume' : 'pause')}>
          {t(batch.paused ? 'batch.resume' : 'batch.pause')}
        </button>
        <button className="secondary-button" disabled={busy || !batch.failed}
          title={t('batch.retryHint')} onClick={() => onAction('retry')}>{t('batch.retry')}</button>
        <button className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
          disabled={busy || !unfinished} title={t('batch.cancelHint')} onClick={() => onAction('cancel')}>
          {t('batch.cancel')}
        </button>
      </div>
    </div>
    {notice && <p role="status" className="mt-2 text-xs text-text-secondary">{notice}</p>}
  </section>
}
