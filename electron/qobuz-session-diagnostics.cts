// This module is shared by the renderer and the main process. Neither side
// may forward a raw authentication response, URL or exception to a report.
export const qobuzReasons = [
  'credentials_rejected', 'access_denied', 'entitlement_unavailable', 'check_rejected', 'rate_limited',
  'service_unavailable', 'client_unavailable', 'invalid_response', 'authentication_failed',
  'timeout', 'dns', 'tls', 'connection', 'proxy', 'storage_failed', 'saved_invalid', 'no_saved_session',
  'user_id_required', 'invalid_input', 'busy', 'cancelled', 'connected',
  'popup_closed', 'popup_failed', 'popup_timeout', 'popup_incomplete', 'backend_unavailable',
  'backend_response', 'backend_timeout', 'browser_only',
] as const
export const qobuzStages = ['input', 'saved_session', 'network', 'client_init', 'user_login', 'entitlement',
  'client_check', 'storage', 'complete', 'popup', 'backend'] as const
export const qobuzProbeReasons = [
    'tls_configuration', 'tls_certificate', 'tls_handshake', 'proxy_http', 'proxy_connection',
    'timeout', 'dns', 'connection', 'request', 'other',
    'http_status', 'proxy_bypassed', 'proxy_discovery_failed', 'proxy_not_configured',
] as const
type ProbeReason = typeof qobuzProbeReasons[number]
const operations = ['popup', 'token', 'restore', 'request'] as const
const routes = ['direct', 'system_proxy', 'unverified'] as const
export type QobuzReason = typeof qobuzReasons[number]
export type QobuzOperation = typeof operations[number]
type Stage = typeof qobuzStages[number]
export interface QobuzDiagnostic {
  schema_version: 1
  operation: QobuzOperation
  outcome: 'failed' | 'success'
  stage: Stage
  code: `qobuz_${QobuzReason}`
  route?: typeof routes[number]
  retryable?: boolean
  automatic?: boolean
  proxy_fallback?: boolean
  upstream_http_status?: number
  local_http_status?: number
  direct_probe?: ProbeReason
  proxy_probe?: ProbeReason
  direct_probe_http?: number
  proxy_probe_http?: number
  browser_error?: number
  duration_ms?: number
  timestamp_ms?: number
  attempt?: number
  retry_delay_s?: number
}
const codes = qobuzReasons.map(reason => `qobuz_${reason}` as const)
const object = (input: unknown): Record<string, unknown> => input && typeof input === 'object' && !Array.isArray(input) ? input as Record<string, unknown> : {}
const allowed = <T extends string>(values: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && values.includes(value as T)

export function sanitizeQobuzDiagnostic(input: unknown): QobuzDiagnostic | undefined {
  const raw = object(input)
  const { code, operation, stage, outcome } = raw
  if (!allowed(codes, code) || !allowed(operations, operation) || !allowed(qobuzStages, stage)
    || (outcome !== 'success' && outcome !== 'failed') || (outcome === 'success') !== (code === 'qobuz_connected')) return
  const safe: QobuzDiagnostic = { schema_version: 1, operation, stage, outcome, code }
  if (allowed(routes, raw.route)) safe.route = raw.route
  for (const key of ['direct_probe', 'proxy_probe'] as const) {
    const reason = raw[key]
    if (!allowed(qobuzProbeReasons, reason)) continue
    safe[key] = reason
    const http = key === 'direct_probe' ? 'direct_probe_http' : 'proxy_probe_http'
    const status = raw[http]
    if (typeof status === 'number' && Number.isInteger(status) && status >= 100 && status <= 599) safe[http] = status
  }
  for (const key of ['automatic', 'retryable', 'proxy_fallback'] as const) {
    if (typeof raw[key] === 'boolean') safe[key] = raw[key]
  }
  for (const [key, low, high] of [
    ['upstream_http_status', 100, 599], ['local_http_status', 100, 599], ['browser_error', -999, -1],
    ['duration_ms', 0, 3600000], ['timestamp_ms', 0, Number.MAX_SAFE_INTEGER], ['attempt', 1, 4], ['retry_delay_s', 0, 300],
  ] as const) {
    const n = raw[key]
    if (typeof n === 'number' && Number.isSafeInteger(n) && n >= low && n <= high) safe[key] = n
  }
  return safe
}

export function qobuzReport(raw: unknown, visibleFailure: unknown) {
  const data = object(raw)
  const shown = sanitizeQobuzDiagnostic(visibleFailure)
  const current = shown?.outcome === 'failed' ? shown : sanitizeQobuzDiagnostic(data.qobuz_session)
  const events = Array.isArray(data.events)
    ? data.events.slice(-16).map(sanitizeQobuzDiagnostic).filter(Boolean) : []
  if (!current && !events.length) return
  return { source: 'qobuz', qobuz_session: current, qobuz_session_lifecycle: { schema_version: 1, events } }
}
