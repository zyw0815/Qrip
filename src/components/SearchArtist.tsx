import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, LoaderCircle } from 'lucide-react'
import { API_BASE, apiFetch } from '../api'
import { parseCredits, type ArtistTarget, type CatalogArtist } from '../artistCatalog'
import { useI18n } from '../i18n'
import type { MusicSource } from '../providers'
import ArtistBrowser from './ArtistBrowser'

export default function SearchArtist({ target, source, active, busyIds, onQueued, onBack }: {
  target: ArtistTarget; source: MusicSource; active: boolean; busyIds: ReadonlySet<string>
  onQueued: (origin?: DOMRect) => void; onBack: () => void
}) {
  const { t } = useI18n()
  const [artist, setArtist] = useState(target.artist)
  const [choices, setChoices] = useState<CatalogArtist[]>()
  const [searchByName, setSearchByName] = useState(false)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (target.artist) return
    const controller = new AbortController()
    const resolve = async () => {
      setFailed(false)
      try {
        const response = await apiFetch(`${API_BASE}/search/item-artists/${encodeURIComponent(target.id)}?media_type=${target.type}&source=${source}`,
          { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(25000)]) })
        if (!response.ok) throw new Error('Artist lookup failed')
        const data = await response.json()
        if (controller.signal.aborted) return
        const credits = parseCredits(data.artists, source)
        if (credits.length === 1) setArtist(credits[0])
        else setChoices(credits)
      } catch { if (!controller.signal.aborted) setFailed(true) }
    }
    void resolve()
    return () => controller.abort()
  }, [target, source, attempt])

  if (artist) return <ArtistBrowser direct={artist} onBack={onBack} query="" searchId={0}
    source={source} active={active} busyIds={busyIds} onQueued={onQueued} />

  return <>
    <button type="button" autoFocus={active} onClick={onBack} className="secondary-button mb-3 !min-h-8 !px-2.5 !text-xs">
      <ArrowLeft size={14} />{t('artist.backResults')}
    </button>
    {searchByName ? <ArtistBrowser query={target.name} searchId={0}
      source={source} active={active} busyIds={busyIds} onQueued={onQueued} /> :
    <div className="glass-panel flex flex-col items-start gap-3 p-5 text-sm">
      {failed ? <>
        <p role="alert">{t('artist.lookupFailed')}</p>
        <button type="button" className="secondary-button" onClick={() => setAttempt(n => n + 1)}>{t('apple.retry')}</button>
      </> : !choices ? <p role="status" className="flex items-center gap-2">
        <LoaderCircle className="motion-safe:animate-spin" size={16} />{t('artist.resolving')}
      </p> : !choices.length ? <>
        <p role="status">{t('artist.notListed')}</p>
        <button type="button" className="secondary-button" onClick={() => setSearchByName(true)}>
          {t('artist.searchByName', { name: target.name })}
        </button>
      </> : <>
        <h2 className="font-semibold">{t('artist.choose')}</h2>
        {choices.map(choice => <button type="button" key={choice.id} className="secondary-button"
          onClick={() => setArtist(choice)}>{choice.title}<ArrowRight size={14} /></button>)}
      </>}
    </div>}
  </>
}
