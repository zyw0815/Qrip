import type { MusicSource } from './providers'

export interface CatalogArtist {
  id: string
  source: MusicSource
  type: 'artist'
  title: string
  cover?: string
  albums_count?: number
}

export interface ArtistRelease {
  id: string
  source: MusicSource
  type: 'album'
  title: string
  artist: string
  year?: string
  firstSeen?: number
  tracks_count?: number
  cover?: string
  release_type: 'album' | 'single' | 'other'
  bit_depth?: number
  sampling_rate?: number
  audio_traits?: string[]
}

export type ReleaseFilter = 'all' | 'album' | 'single'
export type DateOrder = 'newest' | 'oldest'
export type ReleaseOrder = DateOrder | 'seenNewest' | 'seenOldest'

function releaseDate(value?: string): string | null {
  // Apple sometimes supplies only a year. Keep that value visible and sort it
  // at the start of its year, without inventing a displayed calendar date.
  const match = /^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$/.exec((value || '').split('T', 1)[0])
  if (!match || Number(match[1]) < 1) return null
  const normalized = `${match[1]}-${match[2] || '01'}-${match[3] || '01'}`
  const date = new Date(`${normalized}T00:00:00Z`)
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === normalized ? normalized : null
}

export function compareReleaseDates(a: { year?: string }, b: { year?: string }, order: DateOrder) {
  const left = releaseDate(a.year), right = releaseDate(b.year)
  if (!left || !right) return left ? -1 : right ? 1 : 0
  return order === 'newest' ? right.localeCompare(left) : left.localeCompare(right)
}

// Only call after the complete, validated artist response. Store IDs and
// timestamps, not account details, titles, images or signed catalog URLs.
export function recordDiscoveries(artist: CatalogArtist, releases: ArtistRelease[], storefront: unknown, now = Date.now()) {
  const key = 'junhao-discoveries-v1'
  const region = artist.source === 'apple_music' && typeof storefront === 'string' && /^[a-z]{2}$/i.test(storefront)
    ? storefront.toLowerCase() : '-'
  const scope = [artist.source, region, artist.id].join(':')
  try {
    let history: Record<string, Record<string, number>> = {}
    try {
      const saved = JSON.parse(localStorage.getItem(key) || '{}')
      if (saved && typeof saved === 'object' && !Array.isArray(saved)) history = saved
    } catch { /* A corrupt cache is not a failed catalog request. */ }
    const previous = history[scope] || {}
    const entries: Record<string, number> = Object.create(null)
    const results = releases.map(row => {
      const timestamp = previous[row.id]
      const firstSeen = Number.isSafeInteger(timestamp) && timestamp > 0 && timestamp <= now ? timestamp : now
      entries[row.id] = firstSeen
      return { ...row, firstSeen }
    })
    // Keep the last 64 complete catalogs within a bounded storage budget.
    delete history[scope]
    const recent = Object.entries(history).slice(-63)
    let serialized = JSON.stringify({ ...Object.fromEntries(recent), [scope]: entries })
    while (serialized.length > 1500000 && recent.length) {
      recent.shift()
      serialized = JSON.stringify({ ...Object.fromEntries(recent), [scope]: entries })
    }
    if (serialized.length > 1500000) return null
    localStorage.setItem(key, serialized)
    return results
  } catch { return null }
}

export function visibleReleases(releases: ArtistRelease[], filter: ReleaseFilter, order: ReleaseOrder): ArtistRelease[] {
  return releases.filter((release) => filter === 'all' || release.release_type === filter).sort((a, b) => {
    if (order === 'seenNewest' || order === 'seenOldest') {
      if (!!a.firstSeen !== !!b.firstSeen) return a.firstSeen ? -1 : 1
      if (a.firstSeen && b.firstSeen && a.firstSeen !== b.firstSeen)
        return order === 'seenNewest' ? b.firstSeen - a.firstSeen : a.firstSeen - b.firstSeen
    }
    const dateOrder = order === 'oldest' || order === 'seenOldest' ? 'oldest' : 'newest'
    return compareReleaseDates(a, b, dateOrder) || a.title.localeCompare(b.title) || a.id.localeCompare(b.id)
  })
}

export function parseArtist(value: unknown, source: MusicSource): CatalogArtist {
  const row = value as CatalogArtist
  if (!row || row.source !== source || row.type !== 'artist' || typeof row.id !== 'string' || !/^\d{1,32}$/.test(row.id) || typeof row.title !== 'string') {
    throw new Error('Invalid artist identity')
  }
  return row
}

export function parseArtistCatalog(value: unknown, source: MusicSource, artistId: string): { artist: CatalogArtist; results: ArtistRelease[] } {
  const payload = value as { complete?: unknown; artist?: unknown; results?: unknown; total?: unknown }
  if (!payload || payload.complete !== true || !Array.isArray(payload.results) || payload.results.length > 10000 || payload.total !== payload.results.length) {
    throw new Error('Incomplete artist catalog')
  }
  const artist = parseArtist(payload.artist, source)
  if (artist.id !== artistId) throw new Error('Mismatched artist catalog')
  const results = new Map<string, ArtistRelease>()
  for (const value of payload.results) {
    const row = value as ArtistRelease
    if (!row || row.source !== source || row.type !== 'album' || typeof row.id !== 'string' || !/^[a-zA-Z0-9]{1,512}$/.test(row.id) ||
        typeof row.title !== 'string' || typeof row.artist !== 'string' || !['album', 'single', 'other'].includes(row.release_type)) throw new Error('Invalid release')
    results.set(row.id, row)
  }
  return { artist, results: [...results.values()] }
}

export function selectedReleases(releases: ArtistRelease[], selected: ReadonlySet<string>): ArtistRelease[] {
  return releases.filter((release) => selected.has(release.id))
}

export function parseBatchResult(value: unknown, ids: string[]): { queued: number; skipped: number; failed: string[] } {
  const rows = (value as { results?: Array<{ id: string; status: string }> })?.results
  if (!Array.isArray(rows) || rows.length !== ids.length || rows.some((row, index) => row?.id !== ids[index] || !['queued', 'already_queued', 'failed'].includes(row.status))) {
    throw new Error('Invalid batch response')
  }
  return { queued: rows.filter((row) => row.status === 'queued').length,
    skipped: rows.filter((row) => row.status === 'already_queued').length,
    failed: rows.filter((row) => row.status === 'failed').map((row) => row.id) }
}
