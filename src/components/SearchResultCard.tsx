import { useContext, useEffect, useId, useRef, useState } from 'react'
import { Check, ChevronDown, Clock3, Disc3, Download, ListMusic, LoaderCircle, Music2, RefreshCw, Search } from 'lucide-react'
import QualityBadge from './QualityBadge'
import { useI18n } from '../i18n'
import { AppleQualityWaitContext, qualityIsInProgress, sourceQualityTags, type SourceQuality } from '../hooks/useSourceQuality'
import type { MusicSource } from '../providers'
import { artistTargets, type ArtistTarget } from '../artistCatalog'

interface DownloadState {
  added?: boolean
  adding?: boolean
}

interface ResultProps extends DownloadState {
  id?: string
  artists?: unknown
  onOpenArtist?: (target: ArtistTarget, button: HTMLButtonElement) => void
  selected?: boolean
  selectionDisabled?: boolean
  typeLabel?: string
  onSelectionChange?: (selected: boolean) => void
  cover?: string
  title: string
  type: 'album' | 'track' | 'playlist'
  artist: string
  meta: string[]
  qualityTags: string[]
  source?: MusicSource
  quality?: SourceQuality
  onRetryQuality?: () => void
  onVisibility?: (visible: boolean) => void
  onTrackRetryQuality?: (trackId: string) => void
  manualCollectionQuality?: boolean
  collectionQualityRequested?: boolean
  onQueryCollectionQuality?: () => void
  expanded?: boolean
  tracksPending?: boolean
  tracksFailed?: boolean
  tracks?: ({ id: string; title: string; artist: string; artists?: unknown; source?: MusicSource; quality?: SourceQuality; qualityTags?: string[] } & DownloadState)[]
  onDownload: (origin: DOMRect) => void
  onView: () => void
  onRetryTracks: () => void
  onTrackDownload: (trackId: string, origin: DOMRect) => void
}

const mediaIcons = { album: Disc3, track: Music2, playlist: ListMusic }

export function SourceQualityLine({ quality, source, fallbackTags = [], onRetry, compact = false, tabIndex, mediaType }: {
  quality?: SourceQuality; source: MusicSource; fallbackTags?: string[]; onRetry?: () => void; compact?: boolean; tabIndex?: number;
  mediaType?: SourceQuality['type']
}) {
  const { t } = useI18n()
  const tags = sourceQualityTags(quality, source)
  const appleWait = useContext(AppleQualityWaitContext)
  const waiting = source === 'apple_music' && qualityIsInProgress(quality) && appleWait
  const status = quality?.quality_status
  const collection = ['album', 'playlist'].includes(mediaType || quality?.type || 'track')
  const shownTags = tags.length ? tags : fallbackTags
  const count = quality?.total_tracks ? { n: quality.checked_tracks || 0, total: quality.total_tracks } : undefined
  const label = waiting ? t(waiting === 'paused' ? 'quality.downloadPaused' : 'quality.waitForDownload')
    : status === 'complete' ? collection ? t('quality.sourceMaximum') : ''
    : status === 'partial' ? collection ? count ? t('quality.partialCount', count) : t('quality.partial') : t('quality.trackPartial')
    : status === 'pending' ? collection ? count ? t('quality.pendingCount', count) : t('quality.pending') : t('quality.trackPending')
    : status === 'unknown' ? t('quality.unknown') : status === 'unavailable' ? t(source === 'apple_music' ? 'quality.appleLosslessUnavailable' : 'quality.unavailable') : ''
  if (!shownTags.length && !label) return null
  return <div className={compact ? 'mt-1' : 'mt-2'}>
    {!!shownTags.length && <div className="flex flex-wrap gap-1.5">
      {shownTags.map((tag) => <QualityBadge key={tag} label={tag} />)}
    </div>}
    {!!label && <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-muted" title={t('quality.sourceHint')}>
      <span>{label}</span>
      {onRetry && !waiting && (status === 'partial' || status === 'unknown' || status === 'unavailable') && <button type="button" onClick={onRetry} tabIndex={tabIndex}
        className="rounded text-xs font-medium text-purple-light underline focus-visible:outline focus-visible:outline-purple">{t('quality.retry')}</button>}
    </div>}
  </div>
}

export function CollectionQualityControl({ quality, requested, onQuery }: {
  quality?: SourceQuality; requested: boolean; onQuery: () => void
}) {
  const { t } = useI18n()
  const cached = quality?.quality_status === 'complete'
  const busy = requested && (!quality || qualityIsInProgress(quality))
  const appleWait = useContext(AppleQualityWaitContext)
  const waiting = busy && appleWait && (!quality || quality.source === 'apple_music')
  const retry = requested && (quality?.quality_status === 'unknown' || quality?.quality_status === 'unavailable' || quality?.quality_status === 'partial')
  const Icon = cached ? Check : waiting ? Clock3 : busy ? LoaderCircle : retry ? RefreshCw : Search
  const label = cached ? 'quality.cached' : waiting ? 'quality.waitingShort' : busy ? 'quality.checkingShort' : retry ? 'quality.retryShort' : 'quality.checkHighest'
  return <button type="button" disabled={cached || busy} aria-busy={(busy && !waiting) || undefined} onClick={onQuery}
    title={cached ? t('quality.cachedHint') : undefined}
    className="secondary-button !min-h-8 !rounded-lg !border-purple/30 !bg-purple-ghost/70 !px-2.5 !text-xs !text-purple-light disabled:opacity-70">
    <Icon size={13} aria-hidden="true" className={busy && !waiting ? 'motion-safe:animate-spin' : undefined} />
    {t(label)}
    {busy && !!quality?.total_tracks && <span className="tabular-nums">{quality.checked_tracks || 0}/{quality.total_tracks}</span>}
  </button>
}

function DownloadButton({ added, adding, onDownload, tabIndex }: DownloadState & {
  onDownload: (origin: DOMRect) => void
  tabIndex?: number
}) {
  const { t } = useI18n()
  const Icon = adding ? LoaderCircle : added ? Check : Download
  return (
    <button
      type="button"
      onClick={(event) => onDownload(event.currentTarget.getBoundingClientRect())}
      disabled={added || adding}
      aria-busy={adding || undefined}
      tabIndex={tabIndex}
      className={`min-w-[108px] shrink-0 ${added ? 'secondary-button' : 'primary-button'}`}
    >
      <Icon size={15} aria-hidden="true" className={adding ? 'motion-safe:animate-spin' : undefined} />
      {t(adding ? 'card.adding' : added ? 'card.added' : 'card.download')}
    </button>
  )
}

function ArtistNames({ row, source, onOpen, tabIndex }: {
  row: Parameters<typeof artistTargets>[0]; source?: MusicSource; onOpen?: ResultProps['onOpenArtist']; tabIndex?: number
}) {
  const { t } = useI18n()
  const links = source && onOpen ? artistTargets(row, source) : []
  if (!links.length) return <>{row.artist}</>
  return <>{links.map((link, index) => <span key={link.artist?.id || link.id}>
    {index > 0 && ', '}
    <button type="button" aria-label={t('artist.open', { name: link.name })} title={link.name} tabIndex={tabIndex}
      className="max-w-full truncate align-bottom text-left hover:text-purple-light hover:underline focus-visible:underline focus-visible:text-purple-light"
      onClick={event => onOpen?.(link, event.currentTarget)}>{link.name}</button>
  </span>)}</>
}

export default function SearchResultCard(p: ResultProps) {
  const { t } = useI18n()
  const trackListId = useId()
  const article = useRef<HTMLElement>(null)
  const visibilityCallback = useRef(p.onVisibility)
  visibilityCallback.current = p.onVisibility
  useEffect(() => {
    const node = article.current
    if (!node || !visibilityCallback.current) return
    if (typeof IntersectionObserver === 'undefined') { visibilityCallback.current(true); return () => visibilityCallback.current?.(false) }
    const observer = new IntersectionObserver((entries) => visibilityCallback.current?.(entries.some((entry) => entry.isIntersecting)), { rootMargin: '250px' })
    observer.observe(node)
    return () => { observer.disconnect(); visibilityCallback.current?.(false) }
  }, [])
  const [failedCover, setFailedCover] = useState<string>()
  const expandable = p.type === 'album' || p.type === 'playlist'
  const MediaIcon = mediaIcons[p.type] ?? Music2

  return (
    <article ref={article} aria-label={p.title} className="glass-panel animate-fade-in">
      <div className="flex flex-wrap items-center gap-3.5 p-4 sm:gap-4">
        {p.onSelectionChange && <input type="checkbox" checked={!!p.selected} disabled={p.selectionDisabled}
          aria-label={t('artist.selectRelease', { title: p.title })}
          onChange={(event) => p.onSelectionChange?.(event.target.checked)}
          className="h-4 w-4 shrink-0 cursor-pointer accent-purple" />}
        <div className="grid h-[72px] w-[72px] shrink-0 place-items-center overflow-hidden rounded-xl border border-border/65 bg-purple-ghost text-purple-light">
          {p.cover && p.cover !== failedCover ? (
            <img src={p.cover} alt="" loading="lazy" onError={() => setFailedCover(p.cover)}
              className="h-full w-full object-cover" />
          ) : (
            <MediaIcon aria-hidden="true" size={28} />
          )}
        </div>

        <div className="min-w-[180px] flex-1">
          <div className="flex items-center gap-2">
            <h2 className="truncate text-[17px] font-semibold tracking-tight text-text-primary" title={p.title}>
              {p.title}
            </h2>
            <span className="shrink-0 rounded-full bg-purple-ghost px-2 py-0.5 text-xs font-medium text-purple-light">
              {p.typeLabel || t(`card.${p.type}`)}
            </span>
          </div>
          {(p.artist || (Array.isArray(p.artists) && p.artists.length > 0)) && <p className="mt-0.5 text-sm text-text-secondary">
            <ArtistNames row={p} source={p.source} onOpen={p.onOpenArtist} />
          </p>}
          {!!p.meta.length && (
            <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-text-muted">
              {p.meta.map((m, i) => <span key={i}>{m}</span>)}
            </div>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <SourceQualityLine quality={p.quality} source={p.source || 'qobuz'} fallbackTags={p.qualityTags} onRetry={p.onRetryQuality} mediaType={p.type} compact />
            {p.manualCollectionQuality && p.onQueryCollectionQuality && <CollectionQualityControl quality={p.quality}
              requested={!!p.collectionQualityRequested} onQuery={p.onQueryCollectionQuality} />}
          </div>
        </div>

        <div className="ml-auto flex flex-wrap justify-end gap-2">
          {expandable && (
            <button
              type="button"
              onClick={p.onView}
              aria-expanded={!!p.expanded}
              aria-controls={trackListId}
              className="secondary-button whitespace-nowrap"
            >
              {t(p.expanded ? 'card.hide' : 'card.view')}
              <ChevronDown size={15} aria-hidden="true"
                className={`motion-safe:transition-transform ${p.expanded ? 'rotate-180' : ''}`} />
            </button>
          )}
          <DownloadButton added={p.added} adding={p.adding} onDownload={p.onDownload} />
        </div>
      </div>

      {expandable && (
        <div id={trackListId} className="track-disclosure" data-open={!!p.expanded} aria-hidden={!p.expanded}>
          <div className="min-h-0 overflow-hidden">
            {p.tracksPending ? (
              <p role="status" className="flex items-center gap-2 border-t border-border/65 px-4 py-4 text-sm text-text-secondary">
                <LoaderCircle size={16} aria-hidden="true" className="text-purple-light motion-safe:animate-spin" />
                {t('card.tracksLoading')}
              </p>
            ) : p.tracksFailed ? (
              <div className="flex items-center justify-between gap-3 border-t border-border/65 px-4 py-3 text-sm">
                <p role="alert" className="text-danger">{t('search.errTracks')}</p>
                <button type="button" onClick={p.onRetryTracks} tabIndex={p.expanded ? undefined : -1}
                  className="secondary-button shrink-0">{t('card.tracksRetry')}</button>
              </div>
            ) : p.tracks?.length ? (
              <ol className="divide-y divide-border/55 border-t border-border/65 px-4">
                {p.tracks.map((track, index) => (
                  <li key={`${track.id}-${index}`} className="flex items-center gap-3 py-2.5">
                    <span className="w-6 shrink-0 text-right text-xs tabular-nums text-text-muted">{index + 1}</span>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium text-text-primary" title={track.title}>{track.title}</p>
                      <p className="text-xs text-text-muted">
                        <ArtistNames row={{ ...track, type: 'track' }} source={p.source} onOpen={p.onOpenArtist}
                          tabIndex={p.expanded ? undefined : -1} />
                      </p>
                      <SourceQualityLine quality={track.quality} source={p.source || 'qobuz'} fallbackTags={track.qualityTags} mediaType="track" compact
                        tabIndex={p.expanded ? undefined : -1} onRetry={p.onTrackRetryQuality ? () => p.onTrackRetryQuality?.(track.id) : undefined} />
                    </div>
                    <DownloadButton {...track} tabIndex={p.expanded ? undefined : -1}
                      onDownload={(origin) => p.onTrackDownload(track.id, origin)} />
                  </li>
                ))}
              </ol>
            ) : p.tracks && (
              <p className="border-t border-border/65 px-4 py-4 text-sm text-text-muted">{t('card.tracksEmpty')}</p>
            )}
          </div>
        </div>
      )}
    </article>
  )
}
