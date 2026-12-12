import { useEffect, useRef, useState } from 'react'
import { ClipboardPaste, LoaderCircle } from 'lucide-react'
import { ClipboardDownloadError, queueClipboardLink, readClipboardText, type ClipboardQueueResult } from '../clipboardDownload'
import { sourceName, useAccounts, type MusicSource } from '../providers'
import { useI18n } from '../i18n'

export default function ClipboardDownload({ busyIds, onQueued, onSource }: {
  busyIds: ReadonlySet<string>
  onQueued: (origin?: DOMRect) => void
  onSource: (source: MusicSource) => void
}) {
  const { providers } = useAccounts()
  const { t } = useI18n()
  const request = useRef<AbortController>()
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<ClipboardQueueResult | null>(null)
  const [error, setError] = useState<ClipboardDownloadError | null>(null)

  useEffect(() => () => { request.current?.abort(); request.current = undefined }, [])

  const download = async (origin: DOMRect) => {
    // A ref closes the same-event double-click gap before React re-renders (#142).
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setResult(null); setError(null)
    try {
      const text = await readClipboardText()
      const queued = await queueClipboardLink(text, providers, busyIds, controller.signal)
      if (request.current !== controller || controller.signal.aborted) return
      setResult(queued)
      onSource(queued.target.source)
      onQueued(queued.status === 'queued' ? origin : undefined)
    } catch (error) {
      if (request.current === controller && !controller.signal.aborted) {
        setError(error instanceof ClipboardDownloadError ? error : new ClipboardDownloadError('queue_failed'))
      }
    } finally {
      if (request.current === controller) { request.current = undefined; setBusy(false) }
    }
  }

  return <>
    <button type="button" disabled={busy} aria-busy={busy} title={t('clipboard.hint')}
      className="secondary-button shrink-0"
      onClick={event => { void download(event.currentTarget.getBoundingClientRect()) }}>
      {busy ? <LoaderCircle size={16} aria-hidden="true" className="motion-safe:animate-spin" /> : <ClipboardPaste size={16} aria-hidden="true" />}
      {t(busy ? 'clipboard.working' : 'clipboard.download')}
    </button>
    {error && <p role="alert" className="basis-full rounded-xl border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger">
      {t(`clipboard.error.${error.code}`, { platform: error.source ? sourceName(error.source) : '' })}
    </p>}
    {result && <p role="status" className="basis-full min-w-0 break-words rounded-xl border border-purple/20 bg-purple-ghost/60 px-4 py-3 text-sm text-text-secondary">
      {t(result.status === 'queued' ? 'clipboard.queued' : 'clipboard.alreadyQueued', { title: `${sourceName(result.target.source)} · ${result.target.title}` })}
    </p>}
  </>
}
