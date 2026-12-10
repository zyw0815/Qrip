// Fixed native operation labels only: no URLs, bodies or account material (#134).
export function sanitizeWorkerDiagnostics(input: unknown): Record<string, any> | undefined {
  const object = (value: unknown): Record<string, any> => value && typeof value === 'object' && !Array.isArray(value) ? value : {}
  const operations = ['session', 'credentials', 'playback', 'context', 'login', 'challenge', 'restore', 'close']
  const states = ['queued', 'running', 'busy', 'completed', 'failed', 'cancelled', 'wait_timeout']
  const row = (input: unknown): Record<string, any> | null => {
    const value = object(input)
    if (!operations.includes(value.operation)) return null
    const result: Record<string, any> = { operation: value.operation }
    if (states.includes(value.state)) result.state = value.state
    if (operations.includes(value.blocking_operation)) result.blocking_operation = value.blocking_operation
    for (const [key, low, high] of [['elapsed_ms', 0, 86400000], ['wait_ms', 0, 86400000],
      ['busy_retries', 0, 10000], ['http_status', 100, 599]] as const) {
      const number = value[key]
      if (Number.isInteger(number) && number >= low && number <= high) result[key] = number
    }
    return result
  }
  const value = object(input)
  if (value.schema_version !== 1) return undefined
  const rows = (input: unknown) => Array.isArray(input) ? input.slice(-32).map(row).filter(Boolean) : []
  return { schema_version: 1, active: row(value.active), pending: rows(value.pending), recent: rows(value.recent) }
}
