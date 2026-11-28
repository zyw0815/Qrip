import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Link2, LoaderCircle, Search } from 'lucide-react'
import SearchResultCard from '../components/SearchResultCard'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'

type Mode = 'url' | 'search'
type FilterType = 'all' | 'album' | 'track' | 'playlist'

interface Result {
  id: string
  type: 'album' | 'track' | 'playlist'
  title: string
  artist: string
  meta: string[]
  qualityTags: string[]
  cover?: string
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

const trackListKey = ({ type, id }: Result) => `${type}:${id}`

export default function SearchTab({ busyIds, onQueued }: {
  busyIds: ReadonlySet<string>
  onQueued: (origin?: DOMRect) => void
}) {
  const { t } = useI18n()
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
  const [error, setError] = useState('')
  const [searchError, setSearchError] = useState('')
  const searchRequest = useRef<AbortController>()
  const submittedQuery = useRef('')

  const input = mode === 'url' ? urlInput : searchInput
  const results = mode === 'url' ? urlResults : searchResults
  const setInput = mode === 'url' ? setUrlInput : setSearchInput
  const loading = mode === 'url' ? resolving : searching
  const visibleError = error || (mode === 'search' ? searchError : '')
  const hasMore = mode === 'search' && searchResults.length > 0 && searchResults.length < total

  useEffect(() => () => searchRequest.current?.abort(), [])

  const handleResolve = async () => {
    if (!urlInput.trim()) return
    setResolving(true)
    setError('')
    try {
      const r = await fetch(`${API_BASE}/search/resolve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: urlInput.trim() }),
      })
      if (!r.ok) {
        const d = await r.json()
        setError(d.detail || t('search.errResolve'))
        return
      }
      const data = await r.json()
      setUrlResults([formatResult(data, t)])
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
    }
    setSearching(!!query && !appending)
    setLoadingMore(appending)
    if (!query) return

    const controller = new AbortController()
    searchRequest.current = controller
    try {
      const mediaType = selectedFilter === 'all' ? 'album' : selectedFilter
      const r = await fetch(`${API_BASE}/search/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, media_type: mediaType, offset }),
        signal: controller.signal,
      })
      const data = await r.json()
      if (controller.signal.aborted) return
      if (!r.ok) {
        setSearchError(data.detail || t('search.errSearch'))
        return
      }
      const next = (data.results || []).map((item: Record<string, unknown>) => formatResult(item, t))
      setSearchResults((previous) => appending ? [...previous, ...next] : next)
      setTotal(data.total || 0)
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

  const addToQueue = async (id: string, type: Result['type'], origin: DOMRect) => {
    if (adding.current.has(id) || busyIds.has(id)) return
    adding.current.add(id)
    setAddingIds(new Set(adding.current))
    setError('')
    try {
      const r = await fetch(`${API_BASE}/download/add`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ item_id: id, media_type: type }),
      })
      if (!r.ok) throw new Error()
      const response = await r.json()
      if (response.status === 'queued') onQueued(origin)
      else if (response.status === 'already_queued') onQueued()
      else throw new Error('Unexpected queue response')
    } catch {
      setError(t('search.errAdd'))
    } finally {
      adding.current.delete(id)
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
      const r = await fetch(
        `${API_BASE}/search/tracks/${encodeURIComponent(result.id)}?media_type=${result.type}`,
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
            {mode === 'url' ? t('search.pasteLabel') : t('search.searchLabel')}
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
            placeholder={mode === 'url' ? 'open.qobuz.com/album/…' : t('search.searchPlaceholder')}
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
              adding={addingIds.has(r.id)}
              added={busyIds.has(r.id)}
              expanded={list?.open}
              tracksPending={list?.pending}
              tracksFailed={list?.failed}
              tracks={list?.tracks?.map((track) => ({
                ...track, adding: addingIds.has(track.id), added: busyIds.has(track.id),
              }))}
              onDownload={(origin) => addToQueue(r.id, r.type, origin)}
              onView={() => toggleView(r)}
              onRetryTracks={() => loadTracks(r)}
              onTrackDownload={(trackId, origin) => addToQueue(trackId, 'track', origin)}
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
              : t('search.loadMore', { n: total - results.length })}
          </button>
        </div>
      )}
    </div>
  )
}

function formatResult(
  item: Record<string, any>,
  t: (key: string, vars?: Record<string, string | number>) => string,
): Result {
  // Resolve returns {type, data}; search returns the item directly
  const d = item.data || item
  const meta: string[] = []
  if (d.album_title) meta.push(d.album_title)
  if (d.year) meta.push(String(d.year))
  if (d.tracks_count) meta.push(t('search.metaTracks', { n: d.tracks_count }))
  if (d.duration) {
    const mins = Math.floor(Number(d.duration) / 60)
    const secs = Number(d.duration) % 60
    meta.push(`${mins}:${String(secs).padStart(2, '0')}`)
  }
  if (d.label) meta.push(String(d.label))

  const qualityTags: string[] = []
  if (d.bit_depth) qualityTags.push(`FLAC ${d.bit_depth}-bit`)
  const sampleRate = Number(d.sampling_rate)
  if (sampleRate > 0 && Number.isFinite(sampleRate)) {
    // Qobuz reports kHz. Normalize metadata that arrives in Hz as well.
    qualityTags.push(`${sampleRate >= 1000 ? sampleRate / 1000 : sampleRate} kHz`)
  }

  return {
    id: d.id || '',
    type: d.type || item.type || 'album',
    title: d.title || d.name || 'Unknown',
    artist: d.artist || '',
    meta,
    qualityTags,
    cover: d.cover || undefined,
  }
}
