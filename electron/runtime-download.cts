// Shared by the renderer and desktop diagnostics. Only structured facts from
// the chosen catalog entry are portable; never pass through paths or URLs.
export type ComponentKind = 'debian' | 'ubuntu' | 'wsl'
const versionFormats = {
  debian: /^\d{8}-\d{1,6}$/,
  ubuntu: /^24\.04\.\d{1,6}$/,
  wsl: /^3\.\d{1,6}\.\d{1,6}\.0$/,
}
export function componentVersion(kind: ComponentKind, version: unknown): version is string {
  return typeof version === 'string' && versionFormats[kind].test(version)
}

export function environmentAction(value: unknown) {
  return typeof value === 'string' && ['existing', 'resumed', 'recovered', 'continued', 'created', 'conflict'].includes(value)
    ? value : undefined
}

const stages = ['catalog', 'downloading', 'retrying', 'verifying', 'importing']
const sources = ['primary', 'alternate', 'cache', 'manual']
const reasons = ['http', 'dns', 'timeout', 'tls', 'connection', 'incomplete', 'response', 'io', 'checksum', 'space', 'permission', 'busy']
type Download = {
  component: ComponentKind; version?: string; stage?: string; source?: string; reason?: string; http_status?: number
  received?: number; total?: number; attempt?: number; max_attempts?: number
}

function count(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max
}

export function sanitizeRuntimeDownload(input: unknown, platform: string): Download | undefined {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return
  const { component, version, stage, source, reason, http_status, received, total, attempt, max_attempts } = input as Record<string, unknown>
  if (component !== 'wsl' && component !== 'ubuntu' && component !== 'debian') return
  if (platform !== (component === 'debian' ? 'darwin' : 'win32')) return
  const result: Download = { component }
  if (version !== undefined) {
    if (!componentVersion(component, version)) return
    result.version = version
  }
  if (typeof stage === 'string' && stages.includes(stage)) result.stage = stage
  if (typeof reason === 'string' && reasons.includes(reason)) result.reason = reason
  if (!result.stage && !result.reason) return
  if (typeof source === 'string' && sources.includes(source)) result.source = source
  if (result.reason === 'http' && count(http_status, 100, 599)) result.http_status = http_status
  if (count(total, 1, 1024 ** 3)) result.total = total
  if (count(received, 0, result.total ?? 1024 ** 3)) result.received = received
  if (count(max_attempts, 1, 100) && count(attempt, 1, max_attempts)) {
    result.attempt = attempt; result.max_attempts = max_attempts
  }
  return result
}
