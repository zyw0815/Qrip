import { useState } from 'react'
import { Copy } from 'lucide-react'
import { useI18n } from '../i18n'

const stages = ['catalog', 'selection', 'transfer', 'muxing', 'tagging', 'lyrics', 'artwork', 'verification', 'conversion', 'publication', 'output', 'unknown']
const reasons = ['permission', 'storage', 'io', 'timeout', 'network', 'http', 'playback_rejected', 'unknown', 'path_too_long', 'source_missing', 'destination_missing']
const exceptionTypes = new Set(['AppleMusicError', 'GamdlApiError', 'GamdlApiResponseError', 'GamdlAuthenticationError',
  'GamdlTransportError', 'GamdlRateLimitError', 'StreamNotAvailableError', 'StreamManifestError', 'StreamError', 'DrmError', 'DrmLicenseError',
  'DrmConfigurationError', 'DrmMetadataError', 'TagResolutionError', 'DownloadFinalizationError', 'HTTPStatusError', 'HTTPError',
  'ConnectError', 'ReadError', 'WriteError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout', 'PoolTimeout', 'RemoteProtocolError',
  'ProxyError', 'TimeoutError', 'WorkerBusyTimeout', 'ConnectionError', 'PermissionError', 'FileNotFoundError', 'FileExistsError', 'OSError', 'RuntimeError',
  'ValueError', 'TypeError', 'KeyError', 'ImportError', 'ModuleNotFoundError', 'CalledProcessError', 'TimeoutExpired', 'UnknownError'])
const errorCodes = new Set(['aac_unavailable', 'invalid_aac', 'source_quality_unknown', 'lossless_unavailable', 'invalid_id', 'invalid_url',
  'unsupported_url', 'unsupported_media', 'invalid_quality', 'invalid_template', 'unsafe_path', 'ffmpeg_missing', 'not_authenticated',
  'authentication_failed', 'session_restore_required', 'subscription_required', 'dependencies_missing', 'lossless_required', 'drm_configuration_failed',
  'drm_metadata_missing', 'connection_failed', 'license_failed', 'quality_mismatch', 'quality_limit_exceeded', 'duration_mismatch', 'invalid_alac',
  'audio_verification_failed', 'transfer_incomplete', 'metadata_unavailable', 'operation_failed', 'recovery_context_changed',
  'recovery_failed', 'collection_incomplete', 'runtime_busy', 'output_path_too_long', 'output_source_missing', 'output_destination_missing'])
const systemErrors = new Set(['EACCES', 'EPERM', 'EROFS', 'ENOSPC', 'EDQUOT', 'EIO', 'ENOENT', 'EEXIST', 'EBUSY', 'ENAMETOOLONG', 'ENOTDIR', 'EXDEV'])
const requestOperations: Record<string, string[]> = {
  wrapper: ['wrapper_playback', 'wrapper_context', 'wrapper_credentials', 'wrapper_info', 'wrapper_session', 'wrapper_restore'],
  apple_music: ['get_account_info', 'get_song', 'get_album', 'get_playlist', 'get_artist', 'get_by_isrc',
    'get_search_results', 'get_extended_api_data', 'iter_album_tracks', 'iter_playlist_tracks',
    'get_lyrics', 'get_syllable_lyrics', 'get_assets', 'get_webplayback', 'get_license_exchange'],
  itunes: ['resolve_storefront', 'get_lookup_result', 'get_search_results', 'get_itunes_page'],
}
const bridgeCodes = new Set(['playback_failed', 'playback_unavailable', 'invalid_playback_response', 'authentication_required',
  'session_expired', 'worker_busy', 'worker_unavailable', 'worker_io_error', 'worker_protocol_error',
  'worker_timeout', 'worker_recycle', 'worker_spawn_failed', 'invalid_context', 'internal_error',
  'invalid_params', 'invalid_adam_id', 'invalid_key_uri', 'unsupported_library', 'unsupported_protocol', 'not_found'])
type Spec = { codec: string; sample_rate: number; bit_depth: number }
type DiagnosticError = { winerror?: number; type: string; http_status?: number; system_error?: string; exit_code?: number;
  service?: string; operation?: string; bridge_code?: string; bridge_retryable?: boolean; bridge_restart_required?: boolean }
type Diagnostic = { output?: Record<string, string | number | boolean>; stage: string; attempt: number; reason: string; exceptions: DiagnosticError[]
  source?: Spec; actual?: Spec; limit?: Spec; quality?: number; flac?: boolean; license?: { http_status?: number; apple_status?: number } }
export type FailedAppleTrack = { id?: string; title?: string; code?: string; diagnostic?: unknown }
export type AppleDownloadFailure = { source?: string; failure_context?: unknown; error_code?: string; failure_diagnostic?: unknown; failed_tracks?: FailedAppleTrack[] }
const object = (value: unknown): Record<string, unknown> => value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
const integer = (value: unknown, min: number, max: number): number | undefined => typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max ? value : undefined
const member = (value: unknown, values: string[]) => typeof value === 'string' && values.includes(value) ? value : 'unknown'
const safeCode = (value: unknown) => typeof value === 'string' && errorCodes.has(value) ? value : 'operation_failed'

function sanitizeOutput(input: unknown) {
  const value = object(input), out: Record<string, string | number | boolean> = {}
  for (const [key, allowed] of Object.entries({
    operation: ['root_check', 'path_plan', 'source_check', 'destination_check', 'mkdir', 'backup', 'replace'],
    problem: ['path_too_long', 'source_missing', 'destination_missing', 'io'],
    rollback: ['not_needed', 'completed', 'failed'],
  })) if (typeof value[key] === 'string' && allowed.includes(value[key])) out[key] = value[key]
  for (const key of ['path_units', 'parent_units', 'root_units', 'component_units', 'limit_units', 'root_limit_units', 'rollback_errors']) {
    const number = integer(value[key], 0, 1000000)
    if (number !== undefined) out[key] = number
  }
  for (const key of ['source_exists', 'parent_exists', 'backups_retained', 'cleanup_failed']) if (typeof value[key] === 'boolean') out[key] = value[key]
  return Object.keys(out).length ? out : undefined
}

// Recheck the fixed schema before display/copy; never serialize queue records,
// original exceptions, local output paths, URLs or account metadata (#120).
export function sanitizeDownloadDiagnostic(input: unknown): Diagnostic {
  const value = object(input)
  const result: Diagnostic = { stage: member(value.stage, stages), attempt: integer(value.attempt, 1, 3) || 1,
    reason: member(value.reason, reasons), exceptions: [] }
  for (const row of Array.isArray(value.exceptions) ? value.exceptions.slice(0, 4) : []) {
    const error = object(row)
    const entry: DiagnosticError = { type: typeof error.type === 'string' && exceptionTypes.has(error.type) ? error.type : 'UnknownError',
      http_status: integer(error.http_status, 100, 599),
      system_error: typeof error.system_error === 'string' && systemErrors.has(error.system_error) ? error.system_error : undefined,
      exit_code: integer(error.exit_code, -2147483648, 4294967295), winerror: integer(error.winerror, 0, 65535) }
    if (typeof error.service === 'string' && Object.prototype.hasOwnProperty.call(requestOperations, error.service)) {
      entry.service = error.service
      if (typeof error.operation === 'string' && requestOperations[error.service].includes(error.operation)) entry.operation = error.operation
      if (error.service === 'wrapper' && typeof error.bridge_code === 'string' && bridgeCodes.has(error.bridge_code)) {
        entry.bridge_code = error.bridge_code
        if (typeof error.bridge_retryable === 'boolean') entry.bridge_retryable = error.bridge_retryable
        if (typeof error.bridge_restart_required === 'boolean') entry.bridge_restart_required = error.bridge_restart_required
      }
    }
    result.exceptions.push(entry)
  }
  for (const key of ['source', 'actual', 'limit'] as const) {
    const spec = object(value[key]), rate = integer(spec.sample_rate, 1, 1536000), depth = integer(spec.bit_depth, 1, 64)
    if (['alac', 'aac', 'flac'].includes(String(spec.codec)) && rate && depth)
      result[key] = { codec: String(spec.codec), sample_rate: rate, bit_depth: depth }
  }
  result.output = sanitizeOutput(value.output)
  result.quality = integer(value.quality, 0, 3)
  if (typeof value.flac === 'boolean') result.flac = value.flac
  const license = object(value.license)
  const http_status = integer(license.http_status, 100, 599), apple_status = integer(license.apple_status, -2147483648, 2147483647)
  if (http_status !== undefined || apple_status !== undefined) result.license = { http_status, apple_status }
  return result
}

export function diagnosticReason(diagnostic: Diagnostic) {
  const cause = diagnostic.exceptions.find(e => e.service || e.http_status)
  if (cause?.service === 'wrapper') {
    if ((cause.http_status === 401 || cause.http_status === 403) &&
        (cause.bridge_code === 'session_expired' || cause.bridge_code === 'authentication_required')) return 'session'
    if (cause.bridge_code === 'worker_busy') return 'busy'
    if (cause.bridge_code === 'worker_unavailable') return 'unavailable'
    if (cause.bridge_code === 'worker_timeout') return 'timeout'
    if (cause.http_status) return 'localHttp'
  }
  if (cause?.http_status && (cause.service === 'apple_music' || cause.service === 'itunes')) return 'upstreamHttp'
  return diagnostic.reason
}

export function sanitizeFailureContext(input: unknown) {
  const row = object(input)
  const time = (value: unknown, min = 0) => integer(value, min, 8640000000000000)
  const started_ms = time(row.started_ms, 1), failed_ms = time(row.failed_ms, 1), elapsed_ms = time(row.elapsed_ms)
  const initial_limit = integer(row.initial_limit, 1, 5), final_limit = integer(row.final_limit, 1, 5)
  const peak = integer(row.peak, 0, 5)
  if ((row.source !== 'qobuz' && row.source !== 'apple_music') ||
      (row.media_type !== 'album' && row.media_type !== 'playlist' && row.media_type !== 'track') ||
      !started_ms || !failed_ms || elapsed_ms === undefined || !initial_limit || !final_limit || peak === undefined) return
  const errors = (Array.isArray(row.errors) ? row.errors.slice(-8) : []).flatMap(value => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return []
    const event = object(value)
    const { stage, reason, attempt, exceptions } = sanitizeDownloadDiagnostic({
      stage: event.stage, reason: event.reason, attempt: event.attempt, exceptions: [event],
    })
    const service_status = member(event.service_status, ['busy', 'timeout', 'unavailable', 'session_required', 'http_error'])
    return [{ stage, reason, attempt, ...exceptions[0], service_status, offset_ms: time(event.offset_ms),
      active: integer(event.active, 0, 5), limit: integer(event.limit, 1, 5) }]
  })
  return { source: row.source, media_type: row.media_type, started_ms, failed_ms, elapsed_ms, initial_limit, final_limit, peak, errors }
}

export type FailureContext = NonNullable<ReturnType<typeof sanitizeFailureContext>>

export function ContextDetails({ value }: { value: unknown }) {
  const { t } = useI18n()
  const context = sanitizeFailureContext(value)
  if (!context) return null
  return <div className="space-y-1 text-xs leading-relaxed text-text-secondary">
    <p>{t('dl.history.timing', { time: new Date(context.failed_ms).toLocaleString(),
      seconds: (context.elapsed_ms / 1000).toFixed(1) })}</p>
    <p>{t('dl.history.limits', { start: context.initial_limit, end: context.final_limit, peak: context.peak })}</p>
    {context.errors.length > 0 && <details>
      <summary className="cursor-pointer text-purple-light">{t('dl.history.recent', { count: context.errors.length })}</summary>
      <ol className="mt-1 space-y-1.5">{context.errors.map((error, i) => {
        const reason = diagnosticReason({ stage: error.stage, reason: error.reason, attempt: error.attempt, exceptions: [error] })
        return <li key={i} className="break-words">
          {error.offset_ms !== undefined && '+' + (error.offset_ms / 1000).toFixed(1) + ' s · '}
          {t('dl.diagnostic.stage.' + error.stage)} · {t('dl.diagnostic.reason.' + reason)}
          {error.http_status && ' HTTP ' + error.http_status}
          {error.operation && ' · ' + error.operation}
          {error.bridge_code && ' · ' + error.bridge_code}
          {error.active !== undefined && error.limit && ' · ' + t('dl.history.active', { active: error.active, limit: error.limit })}
        </li>
      })}</ol>
    </details>}
  </div>
}


export function buildDownloadFailureReport(item: AppleDownloadFailure, version?: string) {
  const report = { schema_version: 1, source: item.source === 'qobuz' ? 'qobuz' : 'apple_music',
    failure_context: sanitizeFailureContext(item.failure_context),
    app_version: typeof version === 'string' && /^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?$/.test(version) && version.length < 80 ? version : undefined,
    code: safeCode(item.error_code), diagnostic: sanitizeDownloadDiagnostic(item.failure_diagnostic),
    tracks: (Array.isArray(item.failed_tracks) ? item.failed_tracks.slice(0, 100) : []).map(value => { const track = object(value); return ({
      id: typeof track.id === 'string' && /^\d{1,30}$/.test(track.id) ? track.id : undefined,
      code: safeCode(track.code), diagnostic: sanitizeDownloadDiagnostic(track.diagnostic),
    }) }),
    omitted_tracks: Math.max(0, (item.failed_tracks?.length || 0) - 100) }
  return JSON.stringify(report, null, 2)
}

export function downloadFailureSummary(item: AppleDownloadFailure, t: (key: string, vars?: Record<string, string | number>) => string): string {
  const code = safeCode(item.error_code)
  if (code === 'collection_incomplete' && Array.isArray(item.failed_tracks) && item.failed_tracks.length) {
    // Never attribute every track to the first failure in a mixed album.
    const summary = (track: FailedAppleTrack) => track?.code === 'operation_failed' && track.diagnostic
      ? downloadFailureSummary({ error_code: track.code, failure_diagnostic: track.diagnostic }, t) : null
    const first = summary(item.failed_tracks[0])
    if (first && item.failed_tracks.every(track => summary(track) === first)) {
      return first + ' · ' + t('apple.error.collection_incomplete')
    }
  }
  if (code === 'operation_failed' && item.failure_diagnostic) {
    const diagnostic = sanitizeDownloadDiagnostic(item.failure_diagnostic)
    const status = diagnostic.exceptions.find(e => e.service || e.http_status)?.http_status
    const reason = t('dl.diagnostic.reason.' + diagnosticReason(diagnostic))
    return t('dl.diagnostic.summary', { stage: t('dl.diagnostic.stage.' + diagnostic.stage), reason }) +
      (status ? ' HTTP ' + status : '')
  }
  const key = `apple.error.${code}`
  return t(key) === key ? t('apple.error.operation_failed') : t(key)
}

function DiagnosticFields({ value }: { value?: unknown }) {
  const { t } = useI18n(), diagnostic = sanitizeDownloadDiagnostic(value)
  return <div className="mt-2 space-y-1 text-xs text-text-secondary">
    <p>{t('dl.diagnostic.stage')}: {t(`dl.diagnostic.stage.${diagnostic.stage}`)} · {t('dl.diagnostic.attempt', { n: diagnostic.attempt })}</p>
    <p>{t(`dl.diagnostic.reason.${diagnosticReason(diagnostic)}`)}</p>
    {diagnostic.exceptions.map((error, index) => <div key={index} className="break-words">
      <p className="font-mono">{error.type}{error.http_status !== undefined && ` · HTTP ${error.http_status}`}{error.system_error && ` · ${error.system_error}`}
        {error.exit_code !== undefined && ` · exit ${error.exit_code}`}{error.winerror !== undefined && ` · Win32 ${error.winerror}`}</p>
      {error.service && <p>{t('dl.diagnostic.service')}: {t(`dl.diagnostic.service.${error.service}`)}</p>}
      {error.operation && <p>{t('dl.diagnostic.operation')}: <code>{error.operation}</code></p>}
      {error.bridge_code && <p>{t('dl.diagnostic.bridgeCode')}: <code>{error.bridge_code}</code></p>}
      {error.bridge_retryable !== undefined && <p>{t('dl.diagnostic.bridgeRetryable')}: {t(error.bridge_retryable ? 'dl.diagnostic.yes' : 'dl.diagnostic.no')}</p>}
      {error.bridge_restart_required !== undefined && <p>{t('dl.diagnostic.bridgeRestart')}: {t(error.bridge_restart_required ? 'dl.diagnostic.yes' : 'dl.diagnostic.no')}</p>}
    </div>)}
    {diagnostic.output && <div className="space-y-1">
      {diagnostic.output.operation && <p>{t('dl.diagnostic.output.operation')}: {t(`dl.diagnostic.output.op.${diagnostic.output.operation}`)}</p>}
      {typeof diagnostic.output.path_units === 'number' && <p>{t('dl.diagnostic.output.pathUnits')}: {diagnostic.output.path_units}
        {typeof diagnostic.output.limit_units === 'number' && ` / ${diagnostic.output.limit_units}`}</p>}
      {typeof diagnostic.output.root_units === 'number' && <p>{t('dl.diagnostic.output.rootUnits')}: {diagnostic.output.root_units}
        {typeof diagnostic.output.root_limit_units === 'number' && ` / ${diagnostic.output.root_limit_units}`}</p>}
      {diagnostic.output.rollback && <p>{t('dl.diagnostic.output.rollback')}: {t(`dl.diagnostic.output.rollback.${diagnostic.output.rollback}`)}</p>}
      {diagnostic.output.backups_retained === true && <p>{t('dl.diagnostic.output.backupsRetained')}</p>}
      {diagnostic.output.cleanup_failed === true && <p>{t('dl.diagnostic.output.cleanupFailed')}</p>}
    </div>}
    {(['source', 'actual', 'limit'] as const).map(key => {
      const spec = diagnostic[key]
      return spec && <p key={key}>{t(`dl.diagnostic.spec.${key}`)}: {spec.codec.toUpperCase()} / {spec.bit_depth}-bit / {spec.sample_rate / 1000} kHz</p>
    })}
    {diagnostic.quality !== undefined && <p>{t('dl.diagnostic.quality')}: {diagnostic.quality === 3 ? 'AAC 256 kbps' : ['16-bit / 44.1 kHz', '24-bit / 96 kHz', '24-bit / 192 kHz'][diagnostic.quality]}</p>}
    {diagnostic.flac !== undefined && <p>{t('dl.diagnostic.flac')}: {t(diagnostic.flac ? 'dl.diagnostic.on' : 'dl.diagnostic.off')}</p>}
    {diagnostic.license && <p className="font-mono">{t('dl.diagnostic.license')}: {JSON.stringify(diagnostic.license)}</p>}
  </div>
}

export async function copyDownloadFailureReport(item: AppleDownloadFailure) {
  const version = await window.electronAPI?.appVersion?.().catch(() => undefined)
  await navigator.clipboard.writeText(buildDownloadFailureReport(item, version))
}

export default function DownloadFailureDetails({ item }: { item: AppleDownloadFailure }) {
  const { t } = useI18n(), [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const tracks = item.failed_tracks?.length ? item.failed_tracks : [{ code: item.error_code, diagnostic: item.failure_diagnostic }]
  return <div className="mt-2 space-y-3">
    <ContextDetails value={item.failure_context} />
    <ul className="space-y-3">
      {tracks.map((track, index) => <li key={`${track.id}-${index}`} className="break-words">
        {track.title && <p className="font-medium text-text-primary">{track.title}</p>}
        <p>{downloadFailureSummary({ error_code: track.code, failure_diagnostic: track.diagnostic }, t)}</p>
        <p className="mt-1 text-xs font-mono">{safeCode(track.code)}{track.id && ` · ID ${track.id}`}</p>
        <DiagnosticFields value={track.diagnostic} />
      </li>)}
    </ul>
    <p className="text-xs text-text-muted">{t('dl.diagnostic.privacy')}</p>
    <button type="button" className="secondary-button min-h-9 text-xs" onClick={async () => {
      try { await copyDownloadFailureReport(item); setCopyState('copied') }
      catch { setCopyState('failed') }
    }}><Copy size={13} aria-hidden="true" />{t('dl.diagnostic.copy')}</button>
    {copyState !== 'idle' && <p role={copyState === 'failed' ? 'alert' : 'status'} className="text-xs text-text-secondary">
      {t(copyState === 'copied' ? 'dl.diagnostic.copied' : 'dl.diagnostic.copyFailed')}
    </p>}
  </div>
}
