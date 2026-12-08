const codes = ['catalog_tags_fallback', 'manifest_quality_mismatch', 'lyrics_unavailable', 'artwork_unavailable', 'album_metadata_unavailable'] as const
export type AudioWarning = { title: string; code: typeof codes[number] }

// Successful files may carry a metadata notice, never arbitrary exception text.
export function downloadWarnings(value: unknown): AudioWarning[] {
  if (!Array.isArray(value)) return []
  const result: AudioWarning[] = []
  for (const file of value.slice(0, 256)) {
    if (!file || typeof file !== 'object' || !Array.isArray(file.warnings) ||
      (file.verified !== true && file.verification_status !== 'verified')) continue
    const title = typeof file.title === 'string' ? file.title.slice(0, 500) : ''
    const seen = new Set<string>()
    for (const warning of file.warnings.slice(0, 8)) {
      const code = warning?.code
      if (codes.includes(code) && !seen.has(code)) {
        seen.add(code)
        result.push({ title, code })
      }
    }
  }
  return result
}
