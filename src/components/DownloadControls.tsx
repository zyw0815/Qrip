import { useI18n } from '../i18n'

export type DownloadControlAction = 'pause' | 'resume' | 'cancel' | 'retry'
export interface PendingDownload {
  paused?: boolean
  status: string
}

export function downloadControlState(items: PendingDownload[], failedCount: number) {
  return {
    toggle: items.some((item) => !item.paused && item.status !== 'paused') ? 'pause' as const : 'resume' as const,
    pending: items.length > 0,
    canDelete: items.length > 0 || failedCount > 0,
    retry: failedCount > 0,
  }
}

export default function DownloadControls({ items, failedCount, busy, onAction }: {
  items: PendingDownload[]
  failedCount: number
  busy: boolean
  onAction: (action: DownloadControlAction) => void
}) {
  const { t } = useI18n()
  const state = downloadControlState(items, failedCount)
  return <div className="mb-3 flex flex-wrap justify-end gap-2" role="group" aria-label={t('dl.allControls')} aria-busy={busy}>
    <button className="secondary-button" disabled={busy || !state.pending}
      onClick={() => onAction(state.toggle)}>{t(state.toggle === 'pause' ? 'dl.pauseAll' : 'dl.resumeAll')}</button>
    <button className="secondary-button enabled:hover:border-danger/45 enabled:hover:text-danger"
      disabled={busy || !state.canDelete} title={t('dl.cancelAllHint')}
      onClick={() => onAction('cancel')}>{t('dl.cancelAll')}</button>
    <button className="secondary-button" disabled={busy || !state.retry} title={t('dl.retryAllHint')}
      onClick={() => onAction('retry')}>{t('dl.retryAll')}</button>
  </div>
}
