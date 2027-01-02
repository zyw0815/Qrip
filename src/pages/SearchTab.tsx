import { compareReleaseDates, type ArtistTarget, type DateOrder } from '../artistCatalog'
import SettingsSelect from '../components/SettingsSelect'
import { apiFetch } from '../api'
import ArtistBrowser from '../components/ArtistBrowser'
import SearchArtist from '../components/SearchArtist'
import ClipboardDownload from '../components/ClipboardDownload'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowRight, Link2, LoaderCircle, Search } from 'lucide-react'
import SearchResultCard from '../components/SearchResultCard'
import { API_BASE } from '../App'
import { useI18n } from '../i18n'
import { errorMessage } from '../api'
import { catalogScope, downloadKey, sourceName, useAccounts, type MusicSource } from '../providers'
import { authorizeCollectionQuality, authorizedCollectionKeys, normalizeSourceQuality, planQualityTargets, qualityIsInProgress, qualityKey, useSourceQuality, type CollectionQualitySelection, type QualityCardTarget, type QualityStatus } from '../hooks/useSourceQuality'

type Mode = 'url' | 'search'
type FilterType = 'all' | 'album' | 'track' | 'playlist'

interface Result {
  id: string
  source: MusicSource
  type: 'album' | 'track' | 'playlist'
  title: string
  artist: string
  year?: string
  artists?: unknown
  meta: string[]
  qualityTags: string[]
  cover?: string
  raw?: Record<string, unknown>
}

interface TrackSummary {
  id: string
  title: string
  artist: string
  artists?: unknown
  bit_depth?: number | null
  sampling_rate?: number | null
  quality_status?: QualityStatus
  audio_traits?: string[]
}

interface TrackList {
  open: boolean
  pending?: boolean
  failed?: boolean
  tracks?: TrackSummary[]
}

const trackListKey = ({ source, type, id }: Result) => `${source}:${type}:${id}`

export function linkSourceMismatch(value: string, selected: MusicSource): MusicSource | null {
  try {
    const url = new URL(value.trim())
    if (!['http:', 'https:'].includes(url.protocol)) return null
    const host = url.hostname.toLowerCase()
    const actual = ['music.apple.com', 'beta.music.apple.com'].includes(host) ? 'apple_music'
      : ['qobuz.com', 'www.qobuz.com', 'play.qobuz.com', 'open.qobuz.com'].includes(host) ? 'qobuz' : null
    return actual && actual !== selected ? actual : null
  } catch { return null }
}

export function linkResolveError(data: unknown, source: MusicSource,
  t: (key: string, vars?: Record<string, string | number>) => string): string {
  return errorMessage(data, (key) => key === 'api.error.invalid_url'
    ? t('search.invalidLinkPlatform', { platform: sourceName(source) }) : t(key), 'search.errResolve')
}

export function searchPagination(total: number, count: number, hasMore?: boolean, totalIsEstimate = false) {
  return {
    hasMore: typeof hasMore === 'boolean' ? hasMore : count < total,
    remaining: totalIsEstimate ? null : Math.max(0, total - count),
  }
}

type SearchKind = Exclude<FilterType, 'all'>
interface SearchCursor { offset: number; total: number; totalIsEstimate: boolean; hasMore: boolean }
type SearchCursors = Record<SearchKind, SearchCursor>
interface SearchCompletion { query: string; filter: FilterType; source: MusicSource }
const SEARCH_KINDS: SearchKind[] = ['album', 'track', 'playlist']

export function initialSearchCursors(): SearchCursors {
  return Object.fromEntries(SEARCH_KINDS.map((kind) => [kind, { offset: 0, total: 0, totalIsEstimate: false, hasMore: true }])) as SearchCursors
}
export function searchPagePlan(filter: FilterType, cursors: SearchCursors, append: boolean) {
  return (filter === 'all' ? SEARCH_KINDS : [filter]).filter((kind) => !append || cursors[kind].hasMore)
    .map((kind) => ({ kind, offset: append ? cursors[kind].offset : 0 }))
}
export function nextSearchCursor(offset: number, data: { results: unknown[]; total?: number; has_more?: boolean; total_is_estimate?: boolean; next_offset?: number }): SearchCursor {
  // Upstream offsets count hidden labels too, even for an entirely filtered page.
  const minimum = offset + data.results.length
  const next = typeof data.next_offset === 'number' && Number.isSafeInteger(data.next_offset) && data.next_offset >= minimum
    ? data.next_offset : minimum
  const total = typeof data.total === 'number' && Number.isFinite(data.total) ? Math.max(0, data.total) : next
  return { offset: next, total, totalIsEstimate: data.total_is_estimate === true,
    hasMore: next > offset && (typeof data.has_more === 'boolean' ? data.has_more : next < total) }
}
export function aggregateSearchPagination(filter: FilterType, cursors: SearchCursors) {
  const pages = (filter === 'all' ? SEARCH_KINDS : [filter]).map((kind) => {
    const cursor = cursors[kind]
    return searchPagination(cursor.total, cursor.offset, cursor.hasMore, cursor.totalIsEstimate)
  })
  return { hasMore: pages.some((page) => page.hasMore), remaining: pages.some((page) => page.remaining === null)
    ? null : pages.reduce((sum, page) => sum + (page.remaining || 0), 0) }
}
export function mergeSearchResults<T extends { id: string; source: MusicSource; type: string }>(previous: T[], next: T[]): T[] {
  return [...new Map([...previous, ...next].map((item) => [`${item.source}:${item.type}:${item.id}`, item])).values()]
}
export function showNoSearchResults(input: {
  mode: Mode; query: string; filter: FilterType; source: MusicSource; completed: SearchCompletion | null;
  resultCount: number; loading: boolean; error: boolean
}) {
  return input.mode === 'search' && !!input.query.trim() && !input.loading && !input.error && input.resultCount === 0 &&
    input.completed?.query === input.query.trim() && input.completed.filter === input.filter && input.completed.source === input.source
}

export function requestIsCurrent(request: AbortController, current: AbortController | undefined): boolean {
  return !request.signal.aborted && request === current
}

function SourceSearchTab({ busyIds, onQueued, source, active }: {
  source: MusicSource
  active: boolean
  busyIds: ReadonlySet<string>
  onQueued: (origin?: DOMRect) => void
}) {
  const { t, lang } = useI18n()
  const inputId = `music-search-${source}`
  const { providers } = useAccounts()
  const [mode, setMode] = useState<Mode>('search')
  // Separate state per mode — switching modes preserves both sides
  const [urlInput, setUrlInput] = useState('')
  const [urlResults, setUrlResults] = useState<Result[]>([])
  const [searchInput, setSearchInput] = useState('')
  const [searchResults, setSearchResults] = useState<Result[]>([])
  const [filter, setFilter] = useState<FilterType>('album')
  const [artistMode, setArtistMode] = useState(true)
  const [releaseOrder, setReleaseOrder] = useState<DateOrder>('newest')
  const [artistQuery, setArtistQuery] = useState('')
  const [jump, setJump] = useState<ArtistTarget | null>(null)
  const returnTo = useRef<{ button: HTMLButtonElement; top: number }>()
  const openArtist = (target: ArtistTarget, button: HTMLButtonElement) => {
    returnTo.current = { button, top: button.closest('main')?.scrollTop ?? 0 }
    setJump(target)
  }
  // Both providers share one scroll container; never move it from a hidden tab.
  useLayoutEffect(() => {
    const saved = returnTo.current
    if (!saved || !active) return
    const main = saved.button.closest('main')
    if (main) main.scrollTop = jump ? 0 : saved.top
    if (!jump) {
      saved.button.focus({ preventScroll: true })
      returnTo.current = undefined
    }
  }, [jump, active])
  const [artistSearchId, setArtistSearchId] = useState(0)
  const [resolving, setResolving] = useState(false)
  const [searching, setSearching] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [pagination, setPagination] = useState<{ hasMore: boolean; remaining: number | null }>({ hasMore: false, remaining: 0 })
  const [completedSearch, setCompletedSearch] = useState<SearchCompletion | null>(null)
  const searchCursors = useRef(initialSearchCursors())
  const [error, setError] = useState('')
  const [mismatchedSource, setMismatchedSource] = useState<MusicSource | null>(null)
  const [searchError, setSearchError] = useState('')
  const searchRequest = useRef<AbortController>()
  const resolveRequest = useRef<AbortController>()
  const submittedQuery = useRef('')
  const submittedFilter = useRef<FilterType>('album')

  const input = mode === 'url' ? urlInput : searchInput
  const results = mode === 'url' ? urlResults : filter === 'album'
    ? [...searchResults].sort((a, b) => compareReleaseDates(a, b, releaseOrder)) : searchResults
  const setInput = mode === 'url' ? setUrlInput : setSearchInput
  const loading = mode === 'url' ? resolving : searching
  const visibleError = mismatchedSource ? t('search.switchPlatform', { platform: sourceName(mismatchedSource) }) : error || (mode === 'search' ? searchError : '')
  const hasMore = mode === 'search' && pagination.hasMore &&
    searchInput.trim() === submittedQuery.current && filter === submittedFilter.current
  const noResults = !hasMore && showNoSearchResults({ mode, query: searchInput, filter, source, completed: completedSearch,
    resultCount: searchResults.length, loading: searching || loadingMore, error: !!visibleError })

  useEffect(() => () => { searchRequest.current?.abort(); resolveRequest.current?.abort() }, [])
  // Tabs/providers stay mounted: a primary catalog request must finish in
  // the background. Only optional quality polling pauses while hidden (#101).
  useEffect(() => {
    // Stored search state survives tabs/platform changes; only derived labels localize.
    setUrlResults((items) => items.map((item) => item.raw ? formatResult(item.raw, t, source) : item))
    setSearchResults((items) => items.map((item) => item.raw ? formatResult(item.raw, t, source) : item))
  }, [lang])

  const handleResolve = async () => {
    if (!urlInput.trim()) return
    resolveRequest.current?.abort()
    const controller = new AbortController()
    resolveRequest.current = controller
    const current = () => requestIsCurrent(controller, resolveRequest.current)
    // A failed replacement link must never leave the previous music item
    // actionable underneath its error, or let an older response restore it.
    setUrlResults([])
    setError('')
    const mismatch = linkSourceMismatch(urlInput, source)
    setMismatchedSource(mismatch)
    if (mismatch) { setResolving(false); return }
    setResolving(true)
    try {
      const response = await apiFetch(`${API_BASE}/search/resolve`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
        body: JSON.stringify({ url: urlInput.trim() }),
      })
      const data = await response.json()
      if (!current()) return
      if (!response.ok) { setError(linkResolveError(data, source, t)); return }
      const result = formatResult(data, t, source)
      if (result.source !== source) { setMismatchedSource(result.source); return }
      setUrlResults([result])
    } catch {
      if (current()) setError(t('search.errConn'))
    } finally {
      if (current()) setResolving(false)
    }
  }

  const runSearch = async (query: string, selectedFilter: FilterType, append = false) => {
    searchRequest.current?.abort()
    const controller = new AbortController()
    searchRequest.current = controller
    const current = () => requestIsCurrent(controller, searchRequest.current)
    const appending = append && submittedQuery.current === query && submittedFilter.current === selectedFilter
    setMismatchedSource(null)
    setError('')
    setSearchError('')
    setCompletedSearch(null)
    if (!appending) {
      submittedQuery.current = query
      submittedFilter.current = selectedFilter
      searchCursors.current = initialSearchCursors()
      setSearchResults([])
      setPagination({ hasMore: false, remaining: 0 })
    }
    setSearching(!!query && !appending)
    setLoadingMore(!!query && appending)
    if (!query) return

    const plan = searchPagePlan(selectedFilter, searchCursors.current, appending)
    try {
      const pages = await Promise.all(plan.map(async (page) => {
        try {
          const response = await apiFetch(`${API_BASE}/search/query`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
            body: JSON.stringify({ query, media_type: page.kind, offset: page.offset, source }),
          })
          const data = await response.json()
          if (!response.ok) return { ...page, error: errorMessage(data, t, 'search.errSearch') }
          if (!Array.isArray(data.results)) throw new Error('Invalid search page')
          const results = data.results.map((item: Record<string, unknown>) => formatResult({ ...item,
            type: item.type || page.kind, source: item.source || source }, t, source))
          if (results.some((item: Result) => item.source !== source)) throw new Error('Mismatched search source')
          return { ...page, data, results: results as Result[] }
        } catch { return { ...page, error: t('search.errConn') } }
      }))
      if (!current()) return
      const next: Result[] = []
      let failed = ''
      for (const page of pages) {
        if ('error' in page) {
          failed ||= page.error || t('search.errSearch')
          // Failed categories keep their own cursor so a retry cannot skip
          // tracks merely because the other two categories already advanced.
          searchCursors.current[page.kind] = { ...searchCursors.current[page.kind], hasMore: true, totalIsEstimate: true }
          continue
        }
        searchCursors.current[page.kind] = nextSearchCursor(page.offset, page.data)
        next.push(...page.results)
      }
      setSearchResults((previous) => current() ? mergeSearchResults(appending ? previous : [], next) : previous)
      setPagination(aggregateSearchPagination(selectedFilter, searchCursors.current))
      setSearchError(failed)
      setCompletedSearch({ query, filter: selectedFilter, source })
    } finally {
      if (current()) { setSearching(false); setLoadingMore(false) }
    }
  }

  const loadMore = () => {
    if (loadingMore || !hasMore) return
    void runSearch(submittedQuery.current, submittedFilter.current, true)
  }

  const adding = useRef(new Set<string>())
  const [addingIds, setAddingIds] = useState<Set<string>>(new Set())
  const loadingTracks = useRef(new Map<string, AbortController>())
  useEffect(() => {
    const requests = loadingTracks.current
    return () => {
      requests.forEach(request => request.abort())
      requests.clear()
    }
  }, [])
  const [trackLists, setTrackLists] = useState<Map<string, TrackList>>(new Map())
  const [visibleResults, setVisibleResults] = useState(new Set<string>())
  const qualityScope = catalogScope(source, providers[source])
  const [collectionSelection, setCollectionSelection] = useState<CollectionQualitySelection>({ scope: qualityScope, keys: new Set() })
  const authorizedCollections = authorizedCollectionKeys(collectionSelection, qualityScope)
  useEffect(() => {
    setCollectionSelection((previous) => previous.scope === qualityScope ? previous : { scope: qualityScope, keys: new Set() })
  }, [qualityScope])
  const qualityCards: QualityCardTarget[] = results.map((result) => {
    const raw = (result.raw?.data || result.raw || {}) as Record<string, unknown>
    const list = trackLists.get(trackListKey(result))
    return {
      target: { id: result.id, source: result.source, type: result.type,
        bit_depth: raw.bit_depth, sampling_rate: raw.sampling_rate, quality_status: raw.quality_status as QualityStatus | undefined },
      visible: visibleResults.has(trackListKey(result)), expanded: !!list?.open,
      tracks: list?.tracks?.map((track) => ({ ...track, source: result.source, type: 'track' as const })),
    }
  })
  const uniqueQualityTargets = planQualityTargets(qualityCards, authorizedCollections)
  const resultQualityActive = active && !(mode === 'search' && artistMode) && !jump
  const { qualities, retry: retryQuality } = useSourceQuality(uniqueQualityTargets, resultQualityActive, qualityScope)
  const queryCollectionQuality = (result: Result) => {
    const quality = qualities.get(qualityKey(result))
    if (quality?.quality_status === 'complete' || qualityIsInProgress(quality)) return
    if (authorizedCollections.has(qualityKey(result))) retryQuality(result)
    else setCollectionSelection((previous) => authorizeCollectionQuality(previous, qualityScope, result))
  }

  const showResult = (result: Result, visible: boolean) => {
    const key = trackListKey(result)
    setVisibleResults((previous) => {
      if (previous.has(key) === visible) return previous
      const next = new Set(previous)
      if (visible) next.add(key); else next.delete(key)
      return next
    })
  }

  const addToQueue = async (id: string, type: Result['type'], origin: DOMRect, itemSource = source) => {
    if (itemSource !== source) { setMismatchedSource(itemSource); setError(''); return }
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
    const controller = new AbortController()
    loadingTracks.current.set(key, controller)
    const current = () => requestIsCurrent(controller, loadingTracks.current.get(key))
    updateTrackList(key, { open: true, pending: true, failed: false })
    try {
      const r = await apiFetch(
        `${API_BASE}/search/tracks/${encodeURIComponent(result.id)}?media_type=${result.type}&source=${result.source}`,
        { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]) },
      )
      if (!r.ok) throw new Error('Track list request failed')
      const data = await r.json()
      if (current()) updateTrackList(key, { tracks: data.tracks || [], pending: false })
    } catch {
      if (current()) updateTrackList(key, { pending: false, failed: true })
    } finally {
      if (current()) loadingTracks.current.delete(key)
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
      {jump && providers[source].authenticated && <SearchArtist target={jump} source={source} active={active}
        busyIds={busyIds} onQueued={onQueued} onBack={() => setJump(null)} />}
      <div hidden={!!jump}>
      <section className="glass-panel mb-5 p-5 sm:p-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <label htmlFor={inputId} className="text-xl font-semibold tracking-tight text-text-primary">
            {mode === 'url' ? t(source === 'apple_music' ? 'search.pasteAppleLabel' : 'search.pasteLabel') : t('search.searchPlatform', { platform: sourceName(source) })}
          </label>
          <div className="inline-flex gap-1 rounded-xl border border-border/80 bg-bg-base/75 p-1">
            {(['search', 'url'] as Mode[]).map((m) => {
              const Icon = m === 'url' ? Link2 : Search
              return (
                <button
                  key={m}
                  type="button"
                  aria-pressed={mode === m}
                  onClick={() => {
                    if (m !== mode) {
                      searchRequest.current?.abort(); resolveRequest.current?.abort()
                      setSearching(false); setResolving(false); setLoadingMore(false); setCompletedSearch(null); setSearchError('')
                    }
                    setMode(m); setError(''); setMismatchedSource(null)
                  }}
                  className={`inline-flex min-h-9 items-center gap-2 rounded-lg border px-3 text-sm font-semibold transition-colors ${
                    mode === m ? 'selection-active' : 'border-transparent text-text-muted hover:text-text-primary'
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
            if (mode === 'search' && artistMode) { setArtistQuery(searchInput.trim()); setArtistSearchId((value) => value + 1) }
            else if (!loading) void (mode === 'url' ? handleResolve() : runSearch(searchInput.trim(), filter))
          }}
        >
          <input
            id={inputId}
            value={input}
            onChange={(event) => {
              setInput(event.target.value)
              if (mode === 'search') {
                searchRequest.current?.abort(); setSearching(false); setLoadingMore(false); setCompletedSearch(null); setSearchError(''); setError('')
              } else { resolveRequest.current?.abort(); setResolving(false) }
            }}
            placeholder={mode === 'url' ? t('search.linkPlaceholderPlatform', { platform: sourceName(source) }) : t(artistMode ? 'artist.placeholder' : 'search.searchPlaceholder')}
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
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            <button type="button" aria-pressed={artistMode} onClick={() => { setArtistMode(true); setArtistQuery(searchInput.trim()); setArtistSearchId((value) => value + 1) }}
              className={`min-h-8 rounded-full border px-3 text-sm transition-colors ${artistMode ? 'selection-active' : 'border-transparent text-text-muted hover:bg-bg-base'}`}>
              {t('artist.filter')}
            </button>
            {(['album', 'playlist'] as const).map((f) => (
              <button
                key={f}
                type="button"
                aria-pressed={!artistMode && filter === f}
                onClick={() => {
                  setArtistMode(false)
                  setFilter(f)
                  void runSearch(searchInput.trim(), f)
                }}
                className={`min-h-8 rounded-full border px-3 text-sm transition-colors ${
                  !artistMode && filter === f ? 'selection-active' : 'border-transparent text-text-muted hover:bg-bg-base'
                }`}
              >
                {t(f === 'album' ? 'search.filterAlbums' : 'search.filterPlaylists')}
              </button>
            ))}
            {!artistMode && filter === 'album' && (
              <div className="ml-auto max-w-full">
                <SettingsSelect inline label={t('artist.sort')} value={t(`artist.${releaseOrder}`)}
                  options={[t('artist.newest'), t('artist.oldest')]}
                  onSelect={value => setReleaseOrder(value === t('artist.oldest') ? 'oldest' : 'newest')} />
              </div>
            )}
          </div>
        )}
      </section>
      {artistMode && <div hidden={mode !== 'search'}><ArtistBrowser query={artistQuery} searchId={artistSearchId} source={source}
        active={active && mode === 'search' && !jump} busyIds={busyIds} onQueued={onQueued} /></div>}
      <div hidden={mode === 'search' && artistMode}>

      {visibleError && (
        <p role="alert" className="mb-4 rounded-xl border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger">
          {visibleError}
        </p>
      )}

      {noResults && <div role="status" className="glass-panel px-5 py-7 text-center">
        <h2 className="text-base font-semibold text-text-primary">{t('search.noResults')}</h2>
        <p className="mt-2 text-sm text-text-muted">{t('search.noResultsHint')}</p>
      </div>}

      {/* Results */}
      <div className="flex flex-col gap-3" aria-busy={mode === 'search' && (searching || loadingMore)}>
        {results.map((r, i) => {
          const list = trackLists.get(trackListKey(r))
          return (
            <SearchResultCard
              key={`${trackListKey(r)}-${i}`}
              {...r}
              onOpenArtist={openArtist}
              quality={qualities.get(qualityKey(r))}
              manualCollectionQuality={r.source === 'apple_music' && r.type !== 'track'}
              collectionQualityRequested={authorizedCollections.has(qualityKey(r))}
              onQueryCollectionQuality={() => queryCollectionQuality(r)}
              onRetryQuality={r.source === 'apple_music' && r.type !== 'track' ? undefined : () => retryQuality({ id: r.id, type: r.type, source: r.source })}
              onTrackRetryQuality={r.source === 'qobuz' ? (id) => retryQuality({ id, type: 'track', source: r.source }) : undefined}
              onVisibility={(visible) => showResult(r, visible)}
              adding={addingIds.has(downloadKey(r.source, r.type, r.id))}
              added={busyIds.has(downloadKey(r.source, r.type, r.id))}
              expanded={list?.open}
              tracksPending={list?.pending}
              tracksFailed={list?.failed}
              tracks={list?.tracks?.map((track) => ({
                ...track, adding: addingIds.has(downloadKey(r.source, 'track', track.id)), added: busyIds.has(downloadKey(r.source, 'track', track.id)),
                qualityTags: catalogQualityTags(track, r.source, t),
                quality: qualities.get(qualityKey({ id: track.id, source: r.source, type: 'track' })) ||
                  (track.bit_depth && track.sampling_rate ? normalizeSourceQuality({
                    bit_depth: track.bit_depth, sampling_rate: track.sampling_rate, quality_status: track.quality_status || 'complete',
                  }, { id: track.id, source: r.source, type: 'track' }) : undefined),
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
      </div>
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

export function catalogQualityTags(
  d: Record<string, any>, source: MusicSource, t: (key: string) => string,
): string[] {
  const qualityTags: string[] = []
  const traits = d.audio_traits || d.audioTraits
  if (d.bit_depth) qualityTags.push(`${source === 'apple_music' ? 'ALAC' : 'FLAC'} ${d.bit_depth}-bit`)
  else if (source === 'apple_music' && Array.isArray(traits)) {
    if (traits.some((trait) => typeof trait === 'string' && /lossless/i.test(trait))) qualityTags.push(t('apple.lossless'))
    else if (traits.includes('lossy-stereo')) qualityTags.push('AAC')
  }
  const sampleRate = Number(d.sampling_rate)
  if (sampleRate > 0 && Number.isFinite(sampleRate)) {
    // Qobuz reports kHz. Normalize metadata that arrives in Hz as well.
    qualityTags.push(`${sampleRate >= 1000 ? sampleRate / 1000 : sampleRate} kHz`)
  }
  return qualityTags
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

  return {
    id: d.id || '',
    source,
    raw: item,
    year: d.year ? String(d.year) : undefined,
    type: d.type || item.type || 'album',
    title: d.title || d.name || 'Unknown',
    artist: d.artist || '',
    artists: d.artists,
    meta,
    qualityTags: catalogQualityTags(d, source, t),
    cover: d.cover || undefined,
  }
}

export default function SearchTab(props: { busyIds: ReadonlySet<string>; onQueued: (origin?: DOMRect) => void; active?: boolean }) {
  const { providers } = useAccounts()
  const { t } = useI18n()
  const [source, setSource] = useState<MusicSource>(providers.qobuz.authenticated ? 'qobuz' : 'apple_music')
  useEffect(() => {
    if (!providers[source].authenticated && (providers.qobuz.authenticated || providers.apple_music.authenticated)) {
      setSource(providers.qobuz.authenticated ? 'qobuz' : 'apple_music')
    }
  }, [providers.qobuz.authenticated, providers.apple_music.authenticated, source])
  return <>
    {(providers.qobuz.authenticated || providers.apple_music.authenticated) && <div className="page-content !pb-0">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div role="group" aria-label={t('platform.choose')} className="flex flex-wrap items-center gap-2">
          <span className="mr-1 text-xs font-medium text-text-muted">{t('platform.source')}</span>
          {(['qobuz', 'apple_music'] as MusicSource[]).filter((value) => providers[value].authenticated).map((value) => (
            <button key={value} type="button" aria-pressed={source === value} onClick={() => setSource(value)}
              className={`secondary-button min-h-9 text-sm ${source === value ? 'selection-active' : ''}`}>
              {sourceName(value)}
            </button>
          ))}
        </div>
        <ClipboardDownload key={catalogScope('qobuz', providers.qobuz) + catalogScope('apple_music', providers.apple_music)} busyIds={props.busyIds} onQueued={props.onQueued} onSource={setSource} />
      </div>
    </div>}
    {(['qobuz', 'apple_music'] as MusicSource[]).map((value) => (
      // Keep inactive tabs mounted, but discard the entire old account's
      // search, expansion, artist, pagination and quality state on replacement.
      <div key={catalogScope(value, providers[value])} className={source === value && providers[value].authenticated ? '' : 'hidden'}>
        <SourceSearchTab {...props} source={value} active={props.active !== false && source === value && providers[value].authenticated} />
      </div>
    ))}
  </>
}
