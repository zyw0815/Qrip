import { useEffect, useRef, useState } from 'react'
import { API_BASE, apiFetch } from '../api'
import type { MusicSource } from '../providers'

export type QualityStatus = 'complete' | 'partial' | 'unknown' | 'pending' | 'unavailable'
export interface SourceQuality {
  id: string
  source: MusicSource
  type: 'track' | 'album' | 'playlist'
  bit_depth?: number | null
  sampling_rate?: number | null
  quality_status: QualityStatus
  checked_tracks?: number
  total_tracks?: number
  tracks?: Array<{ id: string; bit_depth?: number | null; sampling_rate?: number | null; quality_status?: QualityStatus }>
}
export interface QualityTarget {
  id: string
  source: MusicSource
  type: SourceQuality['type']
  bit_depth?: unknown
  sampling_rate?: unknown
  quality_status?: QualityStatus
}
export const qualityKey = (item: Pick<QualityTarget, 'source' | 'type' | 'id'>) => `${item.source}:${item.type}:${item.id}`
const statuses = new Set<QualityStatus>(['complete', 'partial', 'unknown', 'pending', 'unavailable'])

export function normalizeSourceQuality(raw: Partial<SourceQuality>, target: QualityTarget): SourceQuality {
  const bitDepth = Number(raw.bit_depth)
  const samplingRate = Number(raw.sampling_rate)
  return {
    ...raw, id: target.id, source: target.source, type: target.type,
    bit_depth: Number.isFinite(bitDepth) && bitDepth > 0 ? bitDepth : null,
    sampling_rate: Number.isFinite(samplingRate) && samplingRate > 0 ? (samplingRate >= 1000 ? samplingRate / 1000 : samplingRate) : null,
    quality_status: statuses.has(raw.quality_status as QualityStatus) ? raw.quality_status as QualityStatus : 'unknown',
  }
}

export function sourceQualityTags(quality: Pick<SourceQuality, 'bit_depth' | 'sampling_rate'> | undefined, source: MusicSource): string[] {
  if (!quality) return []
  const tags: string[] = []
  if (quality.bit_depth && quality.bit_depth > 0) tags.push(`${source === 'apple_music' ? 'ALAC' : 'FLAC'} ${quality.bit_depth}-bit`)
  if (quality.sampling_rate && quality.sampling_rate > 0) tags.push(`${quality.sampling_rate} kHz`)
  return tags
}

// A shared batch never sends more than two manifest lookups at once. Aborting
// a hidden/replaced search prevents late responses from updating that view (#101).
export async function loadQualityBatch(targets: QualityTarget[], signal: AbortSignal,
  fetchQuality: (target: QualityTarget, signal: AbortSignal) => Promise<Partial<SourceQuality>>,
  onResult: (target: QualityTarget, quality: SourceQuality) => void) {
  let cursor = 0
  const worker = async () => {
    while (!signal.aborted && cursor < targets.length) {
      const target = targets[cursor++]
      try {
        const value = await fetchQuality(target, signal)
        if (!signal.aborted) onResult(target, normalizeSourceQuality(value, target))
      } catch {
        if (!signal.aborted) onResult(target, normalizeSourceQuality({ quality_status: 'unknown' }, target))
      }
    }
  }
  await Promise.all([worker(), worker()])
}

export function useSourceQuality(targets: QualityTarget[], active: boolean, scope: string) {
  const cache = useRef(new Map<string, SourceQuality>())
  const cacheScope = useRef(scope)
  const [qualities, setQualities] = useState(new Map<string, SourceQuality>())
  const [retryGeneration, setRetryGeneration] = useState(0)
  const targetKey = targets.map(qualityKey).join('|')
  const latestTargets = useRef(targets)
  latestTargets.current = targets

  useEffect(() => {
    if (cacheScope.current !== scope) {
      cacheScope.current = scope
      cache.current.clear()
      setQualities(new Map())
    }
    if (!active) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const current = latestTargets.current
    for (const target of current) {
      const key = qualityKey(target)
      if (cache.current.has(key)) continue
      const known = Number(target.bit_depth) > 0 && Number(target.sampling_rate) > 0
      cache.current.set(key, normalizeSourceQuality({
        bit_depth: Number(target.bit_depth), sampling_rate: Number(target.sampling_rate),
        quality_status: known ? (target.quality_status || 'complete') : 'pending',
      }, target))
    }
    setQualities(new Map(cache.current))
    const save = (target: QualityTarget, value: SourceQuality) => {
      cache.current.set(qualityKey(target), value)
      for (const track of value.tracks || []) {
        if (typeof track.id !== 'string') continue
        const trackTarget = { id: track.id, source: target.source, type: 'track' as const }
        const known = Number(track.bit_depth) > 0 && Number(track.sampling_rate) > 0
        const key = qualityKey(trackTarget)
        const next = normalizeSourceQuality({
          ...track, quality_status: track.quality_status || (known ? 'complete' : 'unknown'),
        }, trackTarget)
        // A slower collection snapshot must not erase an individual lookup
        // which already finished while that collection was still pending.
        if (cache.current.get(key)?.quality_status !== 'complete' || next.quality_status === 'complete') {
          cache.current.set(key, next)
        }
      }
      setQualities(new Map(cache.current))
    }
    const poll = async () => {
      const pending = current.filter((target) => {
        const status = cache.current.get(qualityKey(target))?.quality_status
        return status === 'pending' || status === 'partial'
      })
      await loadQualityBatch(pending, controller.signal, async (target, signal) => {
        const cached = cache.current.get(qualityKey(target))
        if (cached && !['pending', 'partial'].includes(cached.quality_status)) return cached
        const response = await apiFetch(`${API_BASE}/search/quality`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.any([signal, AbortSignal.timeout(30_000)]),
          body: JSON.stringify({ item_id: target.id, media_type: target.type, source: target.source }),
        })
        if (!response.ok) throw new Error('Source quality lookup failed')
        const value = await response.json()
        if (value.id !== target.id || value.source !== target.source || value.type !== target.type) throw new Error('Mismatched source quality')
        return value
      }, save)
      if (controller.signal.aborted) return
      const waiting = current.map((target) => cache.current.get(qualityKey(target))?.quality_status)
      if (waiting.includes('pending') || waiting.includes('partial')) {
        timer = setTimeout(poll, waiting.includes('pending') ? 2000 : 4000)
      }
    }
    void poll()
    return () => { controller.abort(); if (timer) clearTimeout(timer) }
  }, [active, scope, targetKey, retryGeneration])

  const retry = (target: QualityTarget) => {
    cache.current.set(qualityKey(target), normalizeSourceQuality({ quality_status: 'pending' }, target))
    setRetryGeneration((value) => value + 1)
  }
  return { qualities, retry }
}
