import { environmentAction, sanitizeRuntimeDownload } from './runtime-download.cjs'

// Export startup facts only; never host paths, guest stdout or installer secrets (#131).
const stages = new Set(['vm_list', 'vm_start', 'guest_boot', 'assets', 'share_check', 'share_restart', 'guest_install', 'guest_ready', 'service_start', 'service_diagnostics', 'health', 'management', 'rebuild_stop'])
const object = (value: unknown): Record<string, any> => value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, any> : {}
export function sanitizeMacosDiagnostics(input: unknown): Record<string, any> | undefined {
  const value = object(input), result: Record<string, any> = {}
  const download = sanitizeRuntimeDownload(value.download, 'darwin')
  if (download) result.download = download
  const action = environmentAction(value.environment_action)
  if (action) result.environment_action = action
  if (typeof value.stage === 'string' && stages.has(value.stage)) result.stage = value.stage
  if (['matched', 'missing', 'mismatch'].includes(value.share)) result.share = value.share
  if (['restarting', 'restarted', 'blocked'].includes(value.recovery)) result.recovery = value.recovery
  const command = (input: unknown) => {
    const value = object(input), out: Record<string, any> = {}
    if (typeof value.stage === 'string' && stages.has(value.stage)) out.stage = value.stage
    if (['completed', 'failed', 'timeout', 'unavailable'].includes(value.state)) out.state = value.state
    if (!out.stage || !out.state) return undefined
    if (typeof value.exit_code === 'number' && Number.isInteger(value.exit_code) && value.exit_code >= -2147483648 && value.exit_code <= 4294967295) out.exit_code = value.exit_code
    if (['permission', 'disk_full', 'missing_file', 'busy', 'other', 'connection_refused', 'connection_reset',
      'connection_closed', 'connection_timeout', 'guest_unavailable', 'user_service_unavailable', 'service_missing'].includes(value.reason)) out.reason = value.reason
    return out
  }
  if (result.command = command(value.command)) { /* fixed command fields only */ } else delete result.command
  if (Array.isArray(value.failures)) result.failures = value.failures.slice(0, 4).map(command).filter(Boolean)
  if (Number.isInteger(value.ready_attempts) && value.ready_attempts >= 1 && value.ready_attempts <= 12) result.ready_attempts = value.ready_attempts
  const service = object(value.service), safe: Record<string, any> = {}
  for (const [key, allowed] of Object.entries({ observation: ['available', 'unavailable', 'external'],
    active_state: ['active', 'inactive', 'failed', 'activating', 'deactivating', 'reloading', 'maintenance'],
    result: ['success', 'exit-code', 'signal', 'core-dump', 'watchdog', 'timeout', 'start-limit-hit', 'resources', 'protocol'] })) {
    if (typeof service[key] === 'string' && allowed.includes(service[key])) safe[key] = service[key]
  }
  for (const key of ['main_pid', 'restarts', 'exit_status']) {
    if (Number.isInteger(service[key]) && service[key] >= 0 && service[key] <= 2147483647) safe[key] = service[key]
  }
  if (Object.keys(safe).length) result.service = safe
  const rebuild = object(value.rebuild), replacement: Record<string, any> = {}
  if (['checking', 'restarting', 'rechecking', 'stopping', 'removing', 'creating', 'complete', 'failed', 'cancelled'].includes(rebuild.phase)) replacement.phase = rebuild.phase
  for (const key of ['removed', 'cleanup_pending', 'restarted', 'automatic', 'install_pending']) if (typeof rebuild[key] === 'boolean') replacement[key] = rebuild[key]
  if (Object.keys(replacement).length) result.rebuild = replacement
  return Object.keys(result).length ? result : undefined
}
