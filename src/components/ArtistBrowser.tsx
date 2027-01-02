import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Download, LoaderCircle, UserRound, X } from 'lucide-react'
import { API_BASE, apiFetch, errorMessage } from '../api'
import { useI18n } from '../i18n'
import { downloadKey, sourceName, useAccounts, type MusicSource } from '../providers'
import { parseArtist, parseArtistCatalog, recordDiscoveries, parseBatchResult, selectedReleases, visibleReleases,
  type ArtistRelease, type CatalogArtist, type ReleaseFilter, type ReleaseOrder } from '../artistCatalog'
import { authorizeCollectionQuality, authorizedCollectionKeys, planQualityTargets, qualityIsInProgress, qualityKey, useSourceQuality,
  type CollectionQualitySelection, type QualityStatus } from '../hooks/useSourceQuality'
import SearchResultCard from './SearchResultCard'
import SettingsSelect from './SettingsSelect'

function BatchConfirm({ artist, count, onClose, onConfirm }: {
  artist: string; count: number; onClose: () => void; onConfirm: () => void
}) {
  const { t } = useI18n()
  const dialog = useRef<HTMLElement>(null)
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    const panel = dialog.current!
    panel.querySelector<HTMLButtonElement>('[data-confirm]')?.focus()
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onClose() }
      if (event.key !== 'Tab') return
      const buttons = [...panel.querySelectorAll<HTMLButtonElement>('button')]
      if (event.shiftKey && document.activeElement === buttons[0]) { event.preventDefault(); buttons[buttons.length - 1].focus() }
      else if (!event.shiftKey && document.activeElement === buttons[buttons.length - 1]) { event.preventDefault(); buttons[0].focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); previous?.focus() }
  }, [onClose])
  return <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-5 backdrop-blur-sm" onClick={onClose}>
    <section ref={dialog} role="dialog" aria-modal="true" aria-labelledby="artist-batch-title" aria-describedby="artist-batch-description"
      className="glass-panel w-full max-w-[460px] p-5 sm:p-6" onClick={(event) => event.stopPropagation()}>
      <div className="flex items-center justify-between gap-3">
        <h2 id="artist-batch-title" className="text-lg font-semibold text-text-primary">{t('artist.confirmTitle')}</h2>
        <button type="button" className="secondary-button !min-h-8 !p-2" aria-label={t('artist.cancel')} onClick={onClose}><X size={16} /></button>
      </div>
      <p id="artist-batch-description" className="mt-4 text-sm leading-relaxed text-text-secondary">{t('artist.confirmBody', { artist, n: count })}</p>
      <p className="mt-3 text-xs leading-relaxed text-text-muted">{t('artist.duplicateHint')}</p>
      <div className="mt-6 flex justify-end gap-2">
        <button type="button" className="secondary-button" onClick={onClose}>{t('artist.cancel')}</button>
        <button type="button" className="primary-button" data-confirm onClick={onConfirm}><Download size={15} />{t('artist.confirm')}</button>
      </div>
    </section>
  </div>
}

interface TrackList {
  open: boolean; pending?: boolean; failed?: boolean
  tracks?: { id: string; title: string; artist: string; bit_depth?: number; sampling_rate?: number; quality_status?: QualityStatus }[]
}

interface ArtistBrowserProps {
  query: string; searchId: number; source: MusicSource; active: boolean; busyIds: ReadonlySet<string>; onQueued: (origin?: DOMRect) => void
  direct?: CatalogArtist
  onBack?: () => void
}

export default function ArtistBrowser(props: ArtistBrowserProps) {
  const { providers } = useAccounts()
  const account = providers[props.source]
  const scope = `${props.source}:${account.authenticated}:${account.storefront || ''}`
  // An account/storefront change must discard its prior catalog and selection.
  return <ArtistBrowserInner key={scope} {...props} scope={scope} />
}

function ArtistBrowserInner({ query, searchId, source, active, busyIds, onQueued, scope, direct, onBack }:
  ArtistBrowserProps & { scope: string }) {
  const { t } = useI18n()
  const [artists, setArtists] = useState<CatalogArtist[]>([])
  const [artist, setArtist] = useState<CatalogArtist | null>(direct ?? null)
  const [releases, setReleases] = useState<ArtistRelease[]>([])
  const [complete, setComplete] = useState(false)
  const [searching, setSearching] = useState(false)
  const [loading, setLoading] = useState(!!direct)
  const [searched, setSearched] = useState(false)
  const [hasMore, setHasMore] = useState(false)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState<ReleaseFilter>('all')
  const [historyAvailable, setHistoryAvailable] = useState(true)
  const orders: ReleaseOrder[] = ['newest', 'oldest', 'seenNewest', 'seenOldest']
  const [order, setOrder] = useState<ReleaseOrder>('newest')
  const [selected, setSelected] = useState(new Set<string>())
  const [batchIds, setBatchIds] = useState<string[] | null>(null)
  const [adding, setAdding] = useState(false)
  const [notice, setNotice] = useState<{ queued: number; skipped: number; failed: number } | null>(null)
  const [trackLists, setTrackLists] = useState(new Map<string, TrackList>())
  const [visible, setVisible] = useState(new Set<string>())
  const [qualitySelection, setQualitySelection] = useState<CollectionQualitySelection>({ scope, keys: new Set() })
  const origin = useRef<DOMRect>()
  const selectAll = useRef<HTMLInputElement>(null)
  const searchRequest = useRef<AbortController>()
  const catalogRequest = useRef<AbortController>()
  const batchRequest = useRef<AbortController>()
  const trackRequests = useRef(new Map<string, AbortController>())
  const offset = useRef(0)
  const batchBusy = useRef(false)
  const shown = visibleReleases(releases, filter, order)
  const chosen = selectedReleases(shown, selected)
  const allSelected = shown.length > 0 && chosen.length === shown.length
  const partlySelected = chosen.length > 0 && !allSelected
  useEffect(() => { if (selectAll.current) selectAll.current.indeterminate = partlySelected }, [partlySelected, artist?.id, complete])
  const authorized = authorizedCollectionKeys(qualitySelection, scope)
  const targets = planQualityTargets(shown.map((row) => ({ target: { ...row, type: 'album' as const }, visible: visible.has(row.id),
    expanded: !!trackLists.get(row.id)?.open, tracks: trackLists.get(row.id)?.tracks?.map((track) => ({ ...track, type: 'track' as const, source })) })), authorized)
  const { qualities, retry } = useSourceQuality(targets, active, scope)

  useEffect(() => () => {
    searchRequest.current?.abort(); catalogRequest.current?.abort(); batchRequest.current?.abort()
    trackRequests.current.forEach((request) => request.abort())
  }, [])

  const searchArtists = async (append = false) => {
    searchRequest.current?.abort()
    const controller = new AbortController(); searchRequest.current = controller
    const current = () => !controller.signal.aborted && searchRequest.current === controller
    if (!append) { setArtists([]); offset.current = 0; setHasMore(false) }
    setError(''); setSearching(true); setSearched(false)
    try {
      const response = await apiFetch(`${API_BASE}/search/query`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]), body: JSON.stringify({ query, source, media_type: 'artist', offset: offset.current }) })
      const data = await response.json()
      if (!current()) return
      if (!response.ok) { setError(errorMessage(data, t, 'search.errSearch')); return }
      if (!Array.isArray(data.results)) throw new Error(t('search.errSearch'))
      const rows = data.results.map((row: unknown) => parseArtist(row, source))
      offset.current += rows.length
      setArtists((previous) => [...new Map([...(append ? previous : []), ...rows].map((row) => [row.id, row])).values()])
      setHasMore(rows.length > 0 && (typeof data.has_more === 'boolean' ? data.has_more : offset.current < data.total))
      setSearched(true)
    } catch { if (current()) setError(t('search.errConn')) }
    finally { if (current()) setSearching(false) }
  }

  useEffect(() => {
    if (direct) { void loadReleases(direct); return }
    catalogRequest.current?.abort(); setArtist(null); setReleases([]); setComplete(false); setSelected(new Set()); setNotice(null); setBatchIds(null)
    if (query.trim()) void searchArtists()
    else { searchRequest.current?.abort(); setArtists([]); setHasMore(false); setSearching(false); setSearched(false); setError('') }
    // Only a submitted query/search action triggers a new lookup, not typing,
    // language changes or tab visibility. In-flight primary requests survive.
  }, [query, searchId, direct])

  const loadReleases = async (entry: CatalogArtist) => {
    catalogRequest.current?.abort(); trackRequests.current.forEach((request) => request.abort()); trackRequests.current.clear()
    const controller = new AbortController(); catalogRequest.current = controller
    const current = () => !controller.signal.aborted && catalogRequest.current === controller
    setArtist(entry); setReleases([]); setComplete(false); setLoading(true); setError(''); setSelected(new Set()); setNotice(null); setBatchIds(null)
    setTrackLists(new Map()); setVisible(new Set()); setFilter('all'); setOrder('newest')
    try {
      const response = await apiFetch(`${API_BASE}/search/artist/${encodeURIComponent(entry.id)}?source=${source}`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(100000)]) })
      const data = await response.json()
      if (!current()) return
      if (!response.ok) throw new Error(errorMessage(data, t, 'artist.loadFailed'))
      const catalog = parseArtistCatalog(data, source, entry.id)
      const discoveries = recordDiscoveries(catalog.artist, catalog.results, data.storefront)
      setHistoryAvailable(discoveries !== null)
      setArtist(catalog.artist); setReleases(discoveries ?? catalog.results); setComplete(true)
    } catch { if (current()) setError(t('artist.loadFailed')) }
    finally { if (current()) setLoading(false) }
  }

  const enqueueBatch = async (ids: string[]) => {
    if (batchBusy.current || !ids.length || !complete) return
    batchBusy.current = true; setAdding(true); setError(''); setNotice(null)
    const controller = new AbortController(); batchRequest.current = controller
    try {
      const response = await apiFetch(`${API_BASE}/download/batch`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        signal: controller.signal, body: JSON.stringify({ source, item_ids: ids }) })
      const data = await response.json()
      if (controller.signal.aborted) return
      if (!response.ok) throw new Error()
      const result = parseBatchResult(data, ids)
      setNotice({ queued: result.queued, skipped: result.skipped, failed: result.failed.length })
      setSelected((previous) => {
        const next = new Set(previous)
        for (const id of ids) next.delete(id)
        for (const id of result.failed) next.add(id)
        return next
      })
    } catch { if (!controller.signal.aborted) setError(t('artist.batchFailed')) }
    finally {
      batchBusy.current = false
      if (!controller.signal.aborted) { setAdding(false); onQueued(origin.current) }
    }
  }

  const addOne = async (id: string, type: 'album' | 'track', rect: DOMRect) => {
    if (type === 'album') { origin.current = rect; await enqueueBatch([id]); return }
    if (batchBusy.current || busyIds.has(downloadKey(source, type, id))) return
    batchBusy.current = true; setAdding(true); setError('')
    try {
      const response = await apiFetch(`${API_BASE}/download/add`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ item_id: id, media_type: type, source }) })
      if (!response.ok) throw new Error()
      onQueued(rect)
    } catch { setError(t('search.errAdd')) }
    finally { batchBusy.current = false; setAdding(false) }
  }

  const loadTracks = async (id: string) => {
    if (trackRequests.current.has(id)) return
    const controller = new AbortController(); trackRequests.current.set(id, controller)
    setTrackLists((previous) => new Map(previous).set(id, { open: true, pending: true }))
    try {
      const response = await apiFetch(`${API_BASE}/search/tracks/${encodeURIComponent(id)}?source=${source}&media_type=album`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]) })
      if (!response.ok) throw new Error()
      const data = await response.json()
      if (!controller.signal.aborted) setTrackLists((previous) => new Map(previous).set(id, { open: previous.get(id)?.open ?? true, tracks: data.tracks || [] }))
    } catch { if (!controller.signal.aborted) setTrackLists((previous) => new Map(previous).set(id, { open: previous.get(id)?.open ?? true, failed: true })) }
    finally { if (trackRequests.current.get(id) === controller) trackRequests.current.delete(id) }
  }

  const show = (id: string, value: boolean) => setVisible((previous) => {
    if (previous.has(id) === value) return previous
    const next = new Set(previous); if (value) next.add(id); else next.delete(id); return next
  })
  const feedback = error && <p role="alert" className="mb-4 rounded-xl border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger">{error}</p>
  if (!artist) return <>
    {feedback}
    {searching && <p role="status" className="mb-4 flex items-center gap-2 text-sm text-text-muted"><LoaderCircle size={16} className="motion-safe:animate-spin" />{t('artist.searching')}</p>}
    <div className="flex flex-col gap-3">{artists.map((entry) => <article key={entry.id} className="glass-panel animate-fade-in" aria-label={entry.title}>
      <div className="flex flex-wrap items-center gap-3.5 p-4 sm:gap-4">
        <div className="grid h-[72px] w-[72px] shrink-0 place-items-center overflow-hidden rounded-xl border border-border/65 bg-purple-ghost text-purple-light">
          {entry.cover ? <img src={entry.cover} alt="" loading="lazy" className="h-full w-full object-cover" /> : <UserRound size={28} aria-hidden="true" />}
        </div>
        <div className="min-w-[180px] flex-1"><div className="flex items-center gap-2"><h2 className="text-[17px] font-semibold tracking-tight text-text-primary">{entry.title}</h2>
          <span className="rounded-full bg-purple-ghost px-2 py-0.5 text-xs font-medium text-purple-light">{t('artist.filter')}</span></div>
          <p className="mt-1 text-xs text-text-muted">{sourceName(source)}</p></div>
        <button type="button" className="secondary-button ml-auto" onClick={() => void loadReleases(entry)}>{t('artist.works')}<ArrowRight size={15} /></button>
      </div>
    </article>)}</div>
    {searched && !artists.length && <p role="status" className="glass-panel px-5 py-7 text-center text-sm text-text-muted">{t('search.noResults')}</p>}
    {(hasMore || error) && !!query.trim() && <div className="mt-4 text-center"><button type="button" className="secondary-button" disabled={searching}
      onClick={() => void searchArtists(artists.length > 0)}>{t(error ? 'apple.retry' : 'search.loadMoreUnknown')}</button></div>}
  </>

  return <>
    <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
      <div className="flex flex-wrap items-center gap-3"><button type="button" className="secondary-button !min-h-8 !px-2.5 !text-xs" disabled={adding}
        autoFocus={!!direct && active} onClick={() => {
          catalogRequest.current?.abort()
          if (onBack) { onBack(); return }
          setArtist(null); setReleases([]); setSelected(new Set()); setNotice(null); setError(''); setComplete(false)
        }}><ArrowLeft size={14} />{t(direct ? 'artist.backResults' : 'artist.back')}</button>
        <h2 className="text-lg font-semibold text-text-primary">{artist.title}</h2>
        {complete && <span className="text-xs text-text-muted">{t('artist.count', { n: shown.length })}</span>}</div>
      <button type="button" className="primary-button" disabled={!complete || !chosen.length || adding} onClick={(event) => { origin.current = event.currentTarget.getBoundingClientRect(); setBatchIds(chosen.map((row) => row.id)) }}>
        {adding ? <LoaderCircle size={15} className="motion-safe:animate-spin" /> : <Download size={15} />}{t('artist.downloadSelected', { n: chosen.length })}</button>
    </div>
    {feedback}
    {loading && <p role="status" className="glass-panel flex items-center gap-2 px-5 py-7 text-sm text-text-muted"><LoaderCircle size={16} className="motion-safe:animate-spin" />{t('artist.loading')}</p>}
    {!complete && !loading && <button type="button" className="secondary-button" onClick={() => void loadReleases(artist)}>{t('apple.retry')}</button>}
    {complete && <>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div role="group" aria-label={t('artist.works')} className="flex gap-1.5">{(['all', 'album', 'single'] as const).map((value) => <button key={value} type="button" disabled={adding} aria-pressed={filter === value}
          onClick={() => { if (value !== filter) setSelected(new Set()); setFilter(value) }}
          className={`min-h-8 rounded-full border px-3 text-sm transition-colors ${filter === value ? 'selection-active' : 'border-transparent text-text-muted hover:bg-bg-base'}`}>{t(`artist.${value}`)}</button>)}</div>
        <div className="w-48 max-w-full"><SettingsSelect label={t('artist.order')} value={t(`artist.${order}`)} options={orders.map(key => t(`artist.${key}`))}
          disabled={adding} onSelect={(value) => setOrder(orders.find(key => t(`artist.${key}`) === value) ?? 'newest')} /></div>
      </div>
      {(order === 'seenNewest' || order === 'seenOldest') &&
        <p role="status" className="mb-3 text-xs text-text-muted">{t(historyAvailable ? 'artist.seenHint' : 'artist.seenUnavailable')}</p>}
      <div className="mb-3 flex flex-wrap items-center gap-3 text-sm"><label className="flex min-h-8 cursor-pointer items-center gap-2 text-text-secondary">
        <input ref={selectAll} type="checkbox" checked={allSelected} disabled={!shown.length || adding} aria-label={t('artist.selectAll')} title={t('artist.selectionHint')}
          onChange={(event) => setSelected(event.target.checked ? new Set(shown.map((row) => row.id)) : new Set())} className="h-4 w-4 cursor-pointer accent-purple" />{t('artist.selectAll')}</label>
        <span className="text-xs text-text-muted" aria-live="polite">{t('artist.selectedCount', { n: chosen.length, total: shown.length })}</span>
        {!!chosen.length && <button type="button" disabled={adding} className="rounded text-xs text-purple-light hover:underline" onClick={() => setSelected(new Set())}>{t('artist.clearSelection')}</button>}
      </div>
      {notice && <p role="status" className="mb-3 rounded-xl bg-purple-ghost px-4 py-2 text-sm text-purple-light">{t('artist.batchResult', { ...notice })}</p>}
      <div className="flex flex-col gap-3">{!shown.length && <p className="glass-panel px-5 py-7 text-center text-sm text-text-muted">{t('artist.noReleases')}</p>}
        {shown.map((row) => { const list = trackLists.get(row.id); const quality = qualities.get(qualityKey(row)); return <SearchResultCard key={row.id} {...row}
          typeLabel={row.release_type === 'single' ? t('artist.single') : undefined}
          meta={[row.year || t('artist.unknownDate'), t('search.metaTracks', { n: row.tracks_count || 0 })]} qualityTags={[]} quality={quality}
          selected={selected.has(row.id)} selectionDisabled={adding} onSelectionChange={(checked) => setSelected((previous) => { const next = new Set(previous); if (checked) next.add(row.id); else next.delete(row.id); return next })}
          onVisibility={(value) => show(row.id, value)} added={busyIds.has(downloadKey(source, 'album', row.id))} adding={adding}
          manualCollectionQuality={source === 'apple_music'} collectionQualityRequested={authorized.has(qualityKey(row))}
          onQueryCollectionQuality={() => { if (quality?.quality_status === 'complete' || qualityIsInProgress(quality)) return
            if (authorized.has(qualityKey(row))) retry(row); else setQualitySelection((previous) => authorizeCollectionQuality(previous, scope, row)) }}
          onRetryQuality={source === 'qobuz' ? () => retry(row) : undefined} onDownload={(rect) => void addOne(row.id, 'album', rect)} expanded={list?.open} tracksPending={list?.pending} tracksFailed={list?.failed}
          tracks={list?.tracks?.map((track) => ({ ...track, added: busyIds.has(downloadKey(source, 'track', track.id)), adding,
            quality: qualities.get(qualityKey({ id: track.id, type: 'track', source })) }))}
          onView={() => { if (list) setTrackLists((previous) => new Map(previous).set(row.id, { ...list, open: !list.open })); else void loadTracks(row.id) }}
          onRetryTracks={() => void loadTracks(row.id)} onTrackRetryQuality={source === 'qobuz' ? (id) => retry({ id, source, type: 'track' }) : undefined}
          onTrackDownload={(id, rect) => void addOne(id, 'track', rect)} /> })}</div>
    </>}
    {batchIds && <BatchConfirm artist={artist.title} count={batchIds.length} onClose={() => setBatchIds(null)} onConfirm={() => { const ids = batchIds; setBatchIds(null); void enqueueBatch(ids) }} />}
  </>
}
