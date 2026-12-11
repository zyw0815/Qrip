import { API_BASE, apiFetch } from './api'
import { downloadKey, type MusicSource, type ProviderStatus } from './providers'

type Failure = 'empty' | 'invalid' | 'read_failed' | 'sign_in' | 'restore' | 'resolve_failed' | 'queue_failed' | 'unsupported'
type MediaType = 'track' | 'album' | 'playlist'
export interface ClipboardTarget { id: string; source: MusicSource; type: MediaType; title: string }
export interface ClipboardQueueResult { target: ClipboardTarget; status: 'queued' | 'already_queued' }

export class ClipboardDownloadError extends Error {
  constructor(public code: Failure, public source?: MusicSource) { super(code) }
}

// Called only by the explicit button action, never on focus, polling or mount.
export async function readClipboardText(): Promise<string> {
  try {
    if (window.electronAPI?.readClipboardText) return await window.electronAPI.readClipboardText()
    if (navigator.clipboard?.readText) return await navigator.clipboard.readText()
  } catch { /* OS/browser errors can contain private clipboard information. */ }
  throw new ClipboardDownloadError('read_failed')
}

export function clipboardSource(text: string): MusicSource {
  if (typeof text !== 'string') throw new ClipboardDownloadError('invalid')
  if (!text.trim()) throw new ClipboardDownloadError('empty')
  if (text.length > 4096 || /\s/.test(text.trim())) throw new ClipboardDownloadError('invalid')
  try {
    const url = new URL(text.trim())
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.port) throw Error()
    if (['music.apple.com', 'beta.music.apple.com'].includes(url.hostname)) return 'apple_music'
    if (['qobuz.com', 'www.qobuz.com', 'play.qobuz.com', 'open.qobuz.com'].includes(url.hostname)) return 'qobuz'
  } catch { /* Accept only one complete provider URL, not arbitrary shared text. */ }
  throw new ClipboardDownloadError('invalid')
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new ClipboardDownloadError('resolve_failed')
  return value as Record<string, unknown>
}

export function clipboardTarget(value: unknown, source: MusicSource): ClipboardTarget {
  const outer = object(value), data = outer.data === undefined ? outer : object(outer.data)
  if ([outer.source, data.source].some(value => value !== undefined && value !== source) ||
      (outer.type !== undefined && data.type !== undefined && outer.type !== data.type)) throw new ClipboardDownloadError('resolve_failed')
  const type = data.type || outer.type
  if (typeof type !== 'string' || !['track', 'album', 'playlist'].includes(type)) throw new ClipboardDownloadError('unsupported')
  const id = typeof data.id === 'string' ? data.id.trim()
    : typeof data.id === 'number' && Number.isSafeInteger(data.id) && data.id > 0 ? String(data.id) : ''
  if (!id || id.length > 512) throw new ClipboardDownloadError('resolve_failed')
  const title = typeof data.title === 'string' ? data.title : typeof data.name === 'string' ? data.name : id
  return { id, source, type: type as MediaType, title: title.slice(0, 500) }
}

export async function queueClipboardLink(text: string, providers: Record<MusicSource, ProviderStatus>,
  busyIds: ReadonlySet<string>, signal?: AbortSignal, request = apiFetch): Promise<ClipboardQueueResult> {
  signal?.throwIfAborted()
  const source = clipboardSource(text)
  if (providers[source]?.session_recovery_required) throw new ClipboardDownloadError('restore', source)
  if (!providers[source]?.authenticated) throw new ClipboardDownloadError('sign_in', source)
  const post = async (path: '/search/resolve' | '/download/add', body: object, failure: Failure) => {
    try {
      signal?.throwIfAborted()
      const response = await request(`${API_BASE}${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
      })
      const data = await response.json()
      signal?.throwIfAborted()
      if (!response.ok) throw new ClipboardDownloadError(failure)
      return data
    } catch (error) {
      signal?.throwIfAborted()
      if (error instanceof ClipboardDownloadError) throw error
      throw new ClipboardDownloadError(failure)
    }
  }
  const target = clipboardTarget(await post('/search/resolve', { url: text.trim() }, 'resolve_failed'), source)
  if (busyIds.has(downloadKey(source, target.type, target.id))) return { target, status: 'already_queued' }
  const response = await post('/download/add', { item_id: target.id, media_type: target.type, source }, 'queue_failed')
  if (response?.status !== 'queued' && response?.status !== 'already_queued') throw new ClipboardDownloadError('queue_failed')
  return { target, status: response.status }
}
