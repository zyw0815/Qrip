import { useId, useState } from 'react'
import { Check, ChevronDown, Disc3, Download, ListMusic, LoaderCircle, Music2 } from 'lucide-react'
import QualityBadge from './QualityBadge'
import { useI18n } from '../i18n'

interface DownloadState {
  added?: boolean
  adding?: boolean
}

interface ResultProps extends DownloadState {
  cover?: string
  title: string
  type: 'album' | 'track' | 'playlist'
  artist: string
  meta: string[]
  qualityTags: string[]
  expanded?: boolean
  tracksPending?: boolean
  tracksFailed?: boolean
  tracks?: ({ id: string; title: string; artist: string } & DownloadState)[]
  onDownload: (origin: DOMRect) => void
  onView: () => void
  onRetryTracks: () => void
  onTrackDownload: (trackId: string, origin: DOMRect) => void
}

const mediaIcons = { album: Disc3, track: Music2, playlist: ListMusic }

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

export default function SearchResultCard(p: ResultProps) {
  const { t } = useI18n()
  const trackListId = useId()
  const [failedCover, setFailedCover] = useState<string>()
  const expandable = p.type === 'album' || p.type === 'playlist'
  const MediaIcon = mediaIcons[p.type] ?? Music2

  return (
    <article aria-label={p.title} className="glass-panel animate-fade-in">
      <div className="flex flex-wrap items-center gap-3.5 p-4 sm:gap-4">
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
              {t(`card.${p.type}`)}
            </span>
          </div>
          {p.artist && <p className="mt-0.5 truncate text-sm text-text-secondary">{p.artist}</p>}
          {!!p.meta.length && (
            <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-text-muted">
              {p.meta.map((m, i) => <span key={i}>{m}</span>)}
            </div>
          )}
          {!!p.qualityTags.length && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {p.qualityTags.map((quality) => <QualityBadge key={quality} label={quality} />)}
            </div>
          )}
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
                      <p className="truncate text-xs text-text-muted">{track.artist}</p>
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
