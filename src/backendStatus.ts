import { API_BASE, apiFetch } from './api'

type Endpoint = 'auth' | 'download'
type Stage = 'connection' | 'headers' | 'body' | 'validation' | 'complete'
type Reason = 'timeout' | 'connection' | 'transport' | 'http' | 'invalid_json' | 'invalid_payload' | 'recovered'
const TIMEOUT_MS = 8000

interface History {
  failures: number
  firstFailure?: number
  lastSuccess?: number
  lastReport?: number
  lastReason?: Reason
  lastStage?: Stage
  lastStatus?: number
}
const history: Record<Endpoint, History> = { auth: { failures: 0 }, download: { failures: 0 } }

// Keep the first failure, changes, the alert threshold, periodic samples and
// recovery. Healthy one-second download polls must never write to disk.
function report(endpoint: Endpoint, stage: Stage, reason: Reason, start: number, stageStart: number, status?: number) {
  const now = performance.now()
  const current = history[endpoint]
  const peer = history[endpoint === 'auth' ? 'download' : 'auth']
  if (reason === 'recovered') {
    current.lastSuccess = now
    if (!current.failures) return
  } else {
    current.failures++
    current.firstFailure ??= now
    if (current.failures !== 3 && current.lastReason === reason && current.lastStage === stage &&
        current.lastStatus === status && current.lastReport !== undefined && now - current.lastReport < 60_000) return
  }
  const event = {
    endpoint, stage, reason, timestamp_ms: Date.now(), http_status: status,
    elapsed_ms: Math.round(now - start), stage_elapsed_ms: Math.round(now - stageStart), timeout_ms: TIMEOUT_MS,
    consecutive_failures: current.failures, failure_duration_ms: Math.round(now - (current.firstFailure ?? now)),
    peer_success_age_ms: peer.lastSuccess === undefined ? undefined : Math.round(now - peer.lastSuccess),
  }
  if (reason === 'recovered') history[endpoint] = { lastSuccess: now, failures: 0 }
  else Object.assign(current, { lastReport: now, lastStage: stage, lastReason: reason, lastStatus: status })
  try {
    void window.electronAPI?.recordBackendPoll?.(event).catch(() => {})
  } catch { /* Diagnostics must not affect the poll result. */ }
}

export async function pollStatus<T>(endpoint: Endpoint, owner: AbortSignal, parse: (value: unknown) => T, request = apiFetch): Promise<T> {
  owner.throwIfAborted()
  const start = performance.now()
  const signal = AbortSignal.any([owner, AbortSignal.timeout(TIMEOUT_MS)])
  let stage: Stage = 'connection', stageStart = start, status: number | undefined
  const enter = (next: Stage) => { stage = next; stageStart = performance.now() }
  const read = async () => {
    const response = await request(API_BASE + '/' + endpoint + '/status', { signal }, () => enter('headers'))
    signal.throwIfAborted()
    status = response.status
    if (!response.ok) {
      stage = 'headers'
      throw new Error('Local status unavailable')
    }
    enter('body')
    const value = await response.json()
    signal.throwIfAborted()
    enter('validation')
    return parse(value)
  }

  // fetch honours AbortSignal, but waiting for Electron's loopback connection
  // does not. The deadline also covers that wait and reading a stalled body.
  let abort: () => void
  const cancelled = new Promise<never>((_, reject) => {
    abort = () => reject(signal.reason)
    signal.addEventListener('abort', abort, { once: true })
  })
  try {
    const result = await Promise.race([read(), cancelled])
    signal.throwIfAborted()
    report(endpoint, 'complete', 'recovered', start, start, status)
    return result
  } catch (error) {
    if (!owner.aborted) {
      report(endpoint, stage, classify(stage, signal, status, error), start, stageStart, status)
    }
    throw error
  } finally {
    signal.removeEventListener('abort', abort!)
  }
}

function classify(stage: Stage, signal: AbortSignal, status: number | undefined, error: unknown): Reason {
  if (signal.aborted) return 'timeout'
  if (stage === 'connection') return 'connection'
  if (stage === 'headers' && status !== undefined) return 'http'
  if (stage === 'body' && (error as Error)?.name === 'SyntaxError') return 'invalid_json'
  if (stage === 'validation') return 'invalid_payload'
  return 'transport'
}
