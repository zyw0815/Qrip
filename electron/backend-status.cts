// Renderer IPC, stored history and the Python payload all cross trust
// boundaries. Only export fixed enums and bounded integers (#153).
type Row = Record<string, unknown>
const integer = (value: unknown, min: number, max: number) =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max
const MAX_MS = 86_400_000
const endpoints = ['auth', 'download']
const stages = ['connection', 'headers', 'body', 'validation', 'complete']
const reasons = ['timeout', 'connection', 'transport', 'http', 'invalid_json', 'invalid_payload', 'recovered']
const timings = ['event_loop_lag', 'auth_status', 'download_status']

function sanitize(input: unknown, poll: boolean): Row | undefined {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return
  const value = input as Record<string, any>
  if (!integer(value.timestamp_ms, 1, 9_999_999_999_999) || !integer(value.elapsed_ms, 0, MAX_MS)) return
  const row: Row = { timestamp_ms: value.timestamp_ms, elapsed_ms: value.elapsed_ms }
  if (integer(value.http_status, 100, 599)) row.http_status = value.http_status
  if (poll) {
    if (!endpoints.includes(value.endpoint) || !stages.includes(value.stage) || !reasons.includes(value.reason)) return
    row.endpoint = value.endpoint
    row.stage = value.stage
    row.reason = value.reason
    for (const field of ['stage_elapsed_ms', 'timeout_ms', 'failure_duration_ms', 'peer_success_age_ms']) {
      if (integer(value[field], 0, MAX_MS)) row[field] = value[field]
    }
    if (integer(value.consecutive_failures, 1, 1_000_000)) row.consecutive_failures = value.consecutive_failures
  } else {
    if (!timings.includes(value.event)) return
    row.event = value.event
  }
  return row
}

export function sanitizePoll(input: unknown) {
  return sanitize(input, true)
}

export function backendStatus(polls: unknown, timing?: unknown) {
  const rows = (input: unknown, poll: boolean) => Array.isArray(input)
    ? input.slice(-32).map(value => sanitize(value, poll)).filter((row): row is Row => !!row) : []
  const result = { schema_version: 1, polls: rows(polls, true), timing: rows(timing, false) }
  return result.polls.length || result.timing.length ? result : undefined
}
