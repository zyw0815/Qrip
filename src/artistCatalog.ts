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
  tracks_count?: number
  cover?: string
  release_type: 'album' | 'single' | 'other'
  bit_depth?: number
  sampling_rate?: number
  audio_traits?: string[]
}

export type ReleaseFilter = 'all' | 'album' | 'single'
export type ReleaseOrder = 'newest' | 'oldest'

function releaseDate(value?: string): string | null {
  // Apple sometimes supplies only a year. Keep that value visible and sort it
  // at the start of its year, without inventing a displayed calendar date.
  const match = /^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$/.exec(value || '')
  if (!match || Number(match[1]) < 1) return null
  const normalized = `${match[1]}-${match[2] || '01'}-${match[3] || '01'}`
  const date = new Date(`${normalized}T00:00:00Z`)
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === normalized ? normalized : null
}

export function visibleReleases(releases: ArtistRelease[], filter: ReleaseFilter, order: ReleaseOrder): ArtistRelease[] {
  return releases.filter((release) => filter === 'all' || release.release_type === filter).sort((a, b) => {
    const aDate = releaseDate(a.year), bDate = releaseDate(b.year)
    if (!aDate || !bDate) {
      if (Boolean(aDate) !== Boolean(bDate)) return aDate ? -1 : 1
    } else if (aDate !== bDate) return order === 'newest' ? bDate.localeCompare(aDate) : aDate.localeCompare(bDate)
    return a.title.localeCompare(b.title) || a.id.localeCompare(b.id)
  })
}

export function parseArtist(value: unknown, source: MusicSource): CatalogArtist {
  const row = value as CatalogArtist
  if (!row || row.source !== source || row.type !== 'artist' || typeof row.id !== 'string' || !/^\d{1,32}$/.test(row.id) || typeof row.title !== 'string') {
    throw new Error('Invalid artist identity')
  }
  return row
}

export interface ArtistTarget {
  id: string
  type: 'album' | 'track'
  name: string
  artist?: CatalogArtist
}

export function parseCredits(value: unknown, source: MusicSource): CatalogArtist[] {
  const unique = new Map<string, CatalogArtist>()
  if (Array.isArray(value)) for (const row of value) {
    try {
      const artist = parseArtist(row, source)
      if (/[1-9]/.test(artist.id) && artist.title.trim()) unique.set(artist.id, artist)
    } catch { /* A malformed credit must not break the whole results page. */ }
  }
  return [...unique.values()]
}

export function artistTargets(row: {
  id?: string; type: string; artist: string; artists?: unknown; source?: MusicSource
}, source: MusicSource): ArtistTarget[] {
  const { type, id } = row
  if ((type !== 'album' && type !== 'track') || typeof id !== 'string' || (row.source && row.source !== source)) return []
  const validId = type === 'album' && source === 'qobuz' ? /^[A-Za-z0-9]{1,512}$/ : /^[0-9]{1,32}$/
  if (!validId.test(id)) return []
  const artists = parseCredits(row.artists, source)
  if (artists.length) return artists.map(artist => ({ id, type, name: artist.title, artist }))
  // Keep the entire credit intact. "A & B" may be one band or two artists.
  const name = typeof row.artist === 'string' ? row.artist.trim() : ''
  return name && name !== 'Unknown' ? [{ id, type, name }] : []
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
