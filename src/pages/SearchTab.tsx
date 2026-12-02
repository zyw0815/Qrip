import { apiFetch } from '../api'
import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Link2, LoaderCircle, Search } from 'lucide-react'
import SearchResultCard from '../components/SearchResultCard'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'
import { errorMessage } from '../api'
import { downloadKey, sourceName, useAccounts, type MusicSource } from '../providers'

type Mode = 'url' | 'search'
type FilterType = 'all' | 'album' | 'track' | 'playlist'

interface Result {
  id: string
  source: MusicSource
  type: 'album' | 'track' | 'playlist'
  title: string
  artist: string
  meta: string[]
  qualityTags: string[]
  cover?: string
  raw?: Record<string, unknown>
}

interface TrackSummary {
  id: string
  title: string
  artist: string
}

interface TrackList {
  open: boolean
  pending?: boolean
  failed?: boolean
  tracks?: TrackSummary[]
}

const trackListKey = ({ source, type, id }: Result) => `${source}:${type}:${id}`

export function searchPagination(total: number, count: number, hasMore?: boolean, totalIsEstimate = false) {
  return {
    hasMore: typeof hasMore === 'boolean' ? hasMore : count < total,
    remaining: totalIsEstimate ? null : Math.max(0, total - count),
  }
}

function SourceSearchTab({ busyIds, onQueued, source }: {
  source: MusicSource
  busyIds: ReadonlySet<string>
  onQueued: (origin?: DOMRect) => void
}) {
  const { t, lang } = useI18n()
  const [mode, setMode] = useState<Mode>('url')
  // Separate state per mode — switching modes preserves both sides
  const [urlInput, setUrlInput] = useState('')
  const [urlResults, setUrlResults] = useState<Result[]>([])
  const [searchInput, setSearchInput] = useState('')
  const [searchResults, setSearchResults] = useState<Result[]>([])
  const [filter, setFilter] = useState<FilterType>('all')
  const [resolving, setResolving] = useState(false)
  const [searching, setSearching] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [total, setTotal] = useState(0)
  const [totalIsEstimate, setTotalIsEstimate] = useState(false)
  const [moreAvailable, setMoreAvailable] = useState<boolean | undefined>()
  const [error, setError] = useState('')
  const [searchError, setSearchError] = useState('')
  const searchRequest = useRef<AbortController>()
  const submittedQuery = useRef('')

  const input = mode === 'url' ? urlInput : searchInput
  const results = mode === 'url' ? urlResults : searchResults
  const setInput = mode === 'url' ? setUrlInput : setSearchInput
  const loading = mode === 'url' ? resolving : searching
  const visibleError = error || (mode === 'search' ? searchError : '')
  const pagination = searchPagination(total, searchResults.length, moreAvailable, totalIsEstimate)
  const hasMore = mode === 'search' && searchResults.length > 0 && pagination.hasMore

  useEffect(() => () => searchRequest.current?.abort(), [])
  useEffect(() => {
    // Stored search state survives tabs/platform changes; only derived labels localize.
    setUrlResults((items) => items.map((item) => item.raw ? formatResult(item.raw, t, source) : item))
    setSearchResults((items) => items.map((item) => item.raw ? formatResult(item.raw, t, source) : item))
  }, [lang])

  const handleResolve = async () => {
    if (!urlInput.trim()) return
    setResolving(true)
    setError('')
    try {
      const r = await apiFetch(`${API_BASE}/search/resolve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: urlInput.trim() }),
      })
      if (!r.ok) {
        const d = await r.json()
        setError(errorMessage(d, t, 'search.errResolve'))
        return
      }
      const data = await r.json()
      setUrlResults([formatResult(data, t, source)])
    } catch {
      setError(t('search.errConn'))
    } finally {
      setResolving(false)
    }
  }

  const runSearch = async (query: string, selectedFilter: FilterType, offset = 0) => {
    searchRequest.current?.abort()
    setError('')
    setSearchError('')
    const appending = offset > 0
    if (!appending) {
      submittedQuery.current = query
      setSearchResults([])
      setTotal(0)
      setTotalIsEstimate(false)
      setMoreAvailable(undefined)
    }
    setSearching(!!query && !appending)
    setLoadingMore(appending)
    if (!query) return

    const controller = new AbortController()
    searchRequest.current = controller
    try {
      const mediaType = selectedFilter === 'all' ? 'album' : selectedFilter
      const r = await apiFetch(`${API_BASE}/search/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, media_type: mediaType, offset, source }),
        signal: controller.signal,
      })
      const data = await r.json()
      if (controller.signal.aborted) return
      if (!r.ok) {
        setSearchError(errorMessage(data, t, 'search.errSearch'))
        return
      }
      const next = (data.results || []).map((item: Record<string, unknown>) => formatResult(item, t, source))
      setSearchResults((previous) => appending ? [...previous, ...next] : next)
      setTotal(data.total || 0)
      setTotalIsEstimate(data.total_is_estimate === true)
      setMoreAvailable(typeof data.has_more === 'boolean' ? data.has_more : undefined)
    } catch {
      if (!controller.signal.aborted) setSearchError(t('search.errConn'))
    } finally {
      if (!controller.signal.aborted) {
        setSearching(false)
        setLoadingMore(false)
      }
    }
  }

  const loadMore = () => {
    if (loadingMore || !hasMore) return
    void runSearch(submittedQuery.current, filter, searchResults.length)
  }

  const adding = useRef(new Set<string>())
  const [addingIds, setAddingIds] = useState<Set<string>>(new Set())
  const loadingTracks = useRef(new Set<string>())
  const [trackLists, setTrackLists] = useState<Map<string, TrackList>>(new Map())

  const addToQueue = async (id: string, type: Result['type'], origin: DOMRect, itemSource = source) => {
    const key = downloadKey(itemSource, type, id)
    if (adding.current.has(key) || busyIds.has(key)) return
    adding.current.add(key)
    setAddingIds(new Set(adding.current))
    setError('')
    try {
      const r = await apiFetch(`${API_BASE}/download/add`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ item_id: id, media_type: type, source: itemSource }),
      })
      if (!r.ok) throw new Error()
      const response = await r.json()
      if (response.status === 'queued') onQueued(origin)
      else if (response.status === 'already_queued') onQueued()
      else throw new Error('Unexpected queue response')
    } catch {
      setError(t('search.errAdd'))
    } finally {
      adding.current.delete(key)
      setAddingIds(new Set(adding.current))
    }
  }

  const updateTrackList = (key: string, changes: Partial<TrackList>) => {
    setTrackLists((previous) => new Map(previous).set(key, {
      open: false, ...previous.get(key), ...changes,
    }))
  }

  const loadTracks = async (result: Result) => {
    if (result.type !== 'album' && result.type !== 'playlist') return
    const key = trackListKey(result)
    if (loadingTracks.current.has(key)) return
    loadingTracks.current.add(key)
    updateTrackList(key, { open: true, pending: true, failed: false })
    try {
      const r = await apiFetch(
        `${API_BASE}/search/tracks/${encodeURIComponent(result.id)}?media_type=${result.type}&source=${result.source}`,
        { signal: AbortSignal.timeout(30_000) },
      )
      if (!r.ok) throw new Error('Track list request failed')
      const data = await r.json()
      updateTrackList(key, { tracks: data.tracks || [], pending: false })
    } catch {
      updateTrackList(key, { pending: false, failed: true })
    } finally {
      loadingTracks.current.delete(key)
    }
  }

  const toggleView = (result: Result) => {
    const key = trackListKey(result)
    const list = trackLists.get(key)
    if (list?.open || list?.pending || list?.tracks) {
      updateTrackList(key, { open: !list.open })
    } else {
      void loadTracks(result)
    }
  }

  return (
    <div className="page-content animate-fade-in">
      <section className="glass-panel mb-5 p-5 sm:p-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <label htmlFor="qobuz-search" className="text-xl font-semibold tracking-tight text-text-primary">
            {mode === 'url' ? t('search.pasteAnyLabel') : t('search.searchPlatform', { platform: sourceName(source) })}
          </label>
          <div className="inline-flex gap-1 rounded-xl border border-border/80 bg-bg-base/75 p-1">
            {(['url', 'search'] as Mode[]).map((m) => {
              const Icon = m === 'url' ? Link2 : Search
              return (
                <button
                  key={m}
                  type="button"
                  aria-pressed={mode === m}
                  onClick={() => { setMode(m); setError('') }}
                  className={`inline-flex min-h-9 items-center gap-2 rounded-lg px-3 text-sm font-semibold transition-colors ${
                    mode === m ? 'bg-bg-card text-purple-light shadow-sm' : 'text-text-muted hover:text-text-primary'
                  }`}
                >
                  <Icon size={15} aria-hidden="true" />
                  {t(m === 'url' ? 'search.urlTab' : 'search.searchTab')}
                </button>
              )
            })}
          </div>
        </div>
        <form
          className="flex items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            if (!loading) void (mode === 'url' ? handleResolve() : runSearch(searchInput.trim(), filter))
          }}
        >
          <input
            id="qobuz-search"
            value={input}
            onChange={(event) => setInput(event.target.value)}
            placeholder={mode === 'url' ? t('search.linkPlaceholder') : t('search.searchPlaceholder')}
            className="field-control h-12 min-w-0 flex-1 text-[15px]"
          />
          <button type="submit" disabled={loading || !input.trim()} className="primary-button h-12 shrink-0">
            {loading
              ? <LoaderCircle size={16} aria-hidden="true" className="motion-safe:animate-spin" />
              : <ArrowRight size={16} aria-hidden="true" />}
            {t(mode === 'url' ? 'search.resolve' : 'search.searchBtn')}
          </button>
        </form>
        {mode === 'url' ? (
          <div className="mt-4 flex flex-wrap items-center gap-x-2 gap-y-1.5 text-xs text-text-muted">
            <span className="mr-1">{t('search.supported')}</span>
            {(['album', 'playlist', 'track'] as const).map((item) => (
              <span key={item} className="rounded-md bg-bg-base px-2.5 py-1 text-text-secondary">
                {t(`search.${item}Link`)}
              </span>
            ))}
          </div>
        ) : (
          <div className="mt-3 flex flex-wrap gap-1.5">
            {(['all', 'album', 'track', 'playlist'] as FilterType[]).map((f) => (
              <button
                key={f}
                type="button"
                aria-pressed={filter === f}
                onClick={() => {
                  setFilter(f)
                  void runSearch(searchInput.trim(), f)
                }}
                className={`min-h-8 rounded-full border px-3 text-sm transition-colors ${
                  filter === f ? 'border-purple/20 bg-purple-ghost text-purple-light' : 'border-transparent text-text-muted hover:bg-bg-base'
                }`}
              >
                {t(f === 'all' ? 'search.filterAll' : f === 'album'
                  ? 'search.filterAlbums' : f === 'track' ? 'search.filterTracks' : 'search.filterPlaylists')}
              </button>
            ))}
          </div>
        )}
      </section>

      {visibleError && (
        <p role="alert" className="mb-4 rounded-xl border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger">
          {visibleError}
        </p>
      )}

      {/* Results */}
      <div className="flex flex-col gap-3" aria-busy={mode === 'search' && (searching || loadingMore)}>
        {results.map((r, i) => {
          const list = trackLists.get(trackListKey(r))
          return (
            <SearchResultCard
              key={`${trackListKey(r)}-${i}`}
              {...r}
              adding={addingIds.has(downloadKey(r.source, r.type, r.id))}
              added={busyIds.has(downloadKey(r.source, r.type, r.id))}
              expanded={list?.open}
              tracksPending={list?.pending}
              tracksFailed={list?.failed}
              tracks={list?.tracks?.map((track) => ({
                ...track, adding: addingIds.has(downloadKey(r.source, 'track', track.id)), added: busyIds.has(downloadKey(r.source, 'track', track.id)),
              }))}
              onDownload={(origin) => addToQueue(r.id, r.type, origin, r.source)}
              onView={() => toggleView(r)}
              onRetryTracks={() => loadTracks(r)}
              onTrackDownload={(trackId, origin) => addToQueue(trackId, 'track', origin, r.source)}
            />
          )
        })}
      </div>

      {/* Load more */}
      {mode === 'search' && hasMore && (
        <div className="text-center mt-4">
          <button
            onClick={loadMore}
            disabled={loadingMore}
            className="secondary-button"
          >
            {loadingMore
              ? t('search.loadingMore')
              : pagination.remaining === null ? t('search.loadMoreUnknown')
              : t('search.loadMore', { n: pagination.remaining })}
          </button>
        </div>
      )}
    </div>
  )
}

export function formatDuration(value: unknown): string {
  if (typeof value !== 'number' && typeof value !== 'string') return ''
  if (typeof value === 'string' && !value.trim()) return ''
  const duration = Number(value)
  if (!Number.isFinite(duration) || duration < 0) return ''
  const seconds = Math.floor(duration)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  const remainder = String(seconds % 60).padStart(2, '0')
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}` : `${minutes}:${remainder}`
}

function formatResult(
  item: Record<string, any>,
  t: (key: string, vars?: Record<string, string | number>) => string,
  fallbackSource: MusicSource = 'qobuz',
): Result {
  // Resolve returns {type, data}; search returns the item directly
  const d = item.data || item
  const source: MusicSource = d.source || item.source || fallbackSource
  const meta: string[] = [sourceName(source)]
  if (d.album_title) meta.push(d.album_title)
  if (d.year) meta.push(String(d.year))
  if (d.tracks_count) meta.push(t('search.metaTracks', { n: d.tracks_count }))
  if (d.duration) {
    const duration = formatDuration(d.duration)
    if (duration) meta.push(duration)
  }
  if (d.label) meta.push(String(d.label))

  const qualityTags: string[] = []
  if (d.bit_depth) qualityTags.push(`${source === 'apple_music' ? 'ALAC' : 'FLAC'} ${d.bit_depth}-bit`)
  else if (source === 'apple_music' && (d.audio_traits || d.audioTraits || []).some((trait: string) => /lossless/i.test(trait))) qualityTags.push(t('apple.lossless'))
  const sampleRate = Number(d.sampling_rate)
  if (sampleRate > 0 && Number.isFinite(sampleRate)) {
    // Qobuz reports kHz. Normalize metadata that arrives in Hz as well.
    qualityTags.push(`${sampleRate >= 1000 ? sampleRate / 1000 : sampleRate} kHz`)
  }

  return {
    id: d.id || '',
    source,
    raw: item,
    type: d.type || item.type || 'album',
    title: d.title || d.name || 'Unknown',
    artist: d.artist || '',
    meta,
    qualityTags,
    cover: d.cover || undefined,
  }
}

export default function SearchTab(props: { busyIds: ReadonlySet<string>; onQueued: (origin?: DOMRect) => void }) {
  const { providers } = useAccounts()
  const { t } = useI18n()
  const [source, setSource] = useState<MusicSource>(providers.qobuz.authenticated ? 'qobuz' : 'apple_music')
  useEffect(() => {
    if (!providers[source].authenticated) setSource(providers.qobuz.authenticated ? 'qobuz' : 'apple_music')
  }, [providers.qobuz.authenticated, providers.apple_music.authenticated, source])
  return <>
    <div className="page-content !pb-0">
      <div role="group" aria-label={t('platform.choose')} className="flex flex-wrap items-center gap-2">
        <span className="mr-1 text-xs font-medium text-text-muted">{t('platform.source')}</span>
        {(['qobuz', 'apple_music'] as MusicSource[]).filter((value) => providers[value].authenticated).map((value) => (
          <button key={value} type="button" aria-pressed={source === value} onClick={() => setSource(value)}
            className={`secondary-button min-h-9 text-sm ${source === value ? '!border-purple/40 !bg-purple-ghost !text-purple-light' : ''}`}>
            {sourceName(value)}
          </button>
        ))}
      </div>
    </div>
    {(['qobuz', 'apple_music'] as MusicSource[]).map((value) => (
      <div key={value} className={source === value ? '' : 'hidden'}>
        <SourceSearchTab {...props} source={value} />
      </div>
    ))}
  </>
}
