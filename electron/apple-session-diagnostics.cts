// Whitelist session diagnostics again at the display/export boundary (#122).
const object = (input: unknown): Record<string, unknown> => input && typeof input === 'object' && !Array.isArray(input) ? input as Record<string, unknown> : {}
const integer = (value: unknown, low: number, high: number) => typeof value === 'number' && Number.isInteger(value) && value >= low && value <= high ? value : undefined
const choices: Record<string, string[]> = {"operation": ["login", "challenge", "restore", "download"], "stage": ["download", "runtime_prepare", "connect", "input", "native_auth", "request", "runtime_identity", "session_validation", "verification"], "outcome": ["failed", "challenge", "recovered"], "code": ["session_restore_required", "session_restore_failed", "authentication_failed", "invalid_challenge", "invalid_code", "runtime_unavailable", "session_busy", "session_connect_failed", "session_invalid_response", "session_login_failed", "session_rate_limited", "session_service_failed", "session_timeout", "session_transport_failed", "session_validation_failed", "subscription_required", "verification_required", "session_already_authenticated", "not_authenticated"], "native_code": ["already_authenticated", "authentication_failed", "authentication_required", "challenge_expired", "internal_error", "invalid_auth_code", "invalid_auth_continuation", "invalid_challenge", "invalid_json", "invalid_params", "invalid_request", "login_client_closed", "login_worker_closed", "no_pending_challenge", "session_directory_unavailable", "session_expired", "session_in_use", "session_validation_api_body_invalid", "session_validation_api_body_missing", "session_validation_api_json_invalid", "session_validation_api_request_failed", "session_validation_api_response_missing", "session_validation_api_token_missing", "session_validation_failed", "session_validation_guid_missing", "session_validation_music_body_invalid", "session_validation_music_body_missing", "session_validation_music_json_invalid", "session_validation_music_request_failed", "session_validation_music_response_missing", "session_validation_music_token_missing", "session_validation_storefront_missing", "unexpected_worker_event", "unsupported_library", "unsupported_protocol", "unsupported_worker_profile", "worker_busy", "worker_io_error", "worker_protocol_error", "worker_recycle", "worker_request_too_large", "worker_spawn_failed", "worker_timeout", "worker_unavailable"], "native_log": ["available", "external", "no_event", "restart_required", "unavailable"], "validation_stage": ["api_token", "device_guid", "music_token", "storefront"], "validation_reason": ["body_invalid", "body_missing", "json_invalid", "missing", "request_failed", "response_missing", "token_missing"]}
const runtimeRestoreCodes = ['runtime_vm_inspection_failed', 'runtime_vm_start_failed', 'runtime_guest_boot_incomplete',
  'runtime_guest_not_ready', 'runtime_service_start_failed', 'runtime_prepare_timeout', 'runtime_boot_assets_invalid',
  'runtime_ownership_failed', 'runtime_shared_assets_failed', 'runtime_share_recovery_failed', 'runtime_guest_install_failed',
  'runtime_architecture_unverified', 'runtime_owner_conflict', 'runtime_existing_home_too_long', 'runtime_alias_mismatch', 'runtime_home_invalid', 'runtime_rebuild_cleanup_pending']
choices.code.push('session_expired', 'no_saved_session', 'backend_unavailable')
choices.stage.push('backend')
choices.native_code.push('no_saved_session')
choices.session_state = ['authenticated', 'logged_out', 'expired', 'authenticating', 'restoring', 'busy', 'challenge', 'challenge_required', 'requires_2fa', 'unknown']
choices.session_blocker = ['verification', 'service_busy', 'operations_active', 'invalid_counts', 'local_work', 'state_changed']
choices.request_step = ['session_status', 'login', 'challenge', 'restore']
choices.connect_step = ['wrapper_identity', 'wrapper_session', 'wrapper_restore', 'credentials', 'account_validation']
choices.connect_service = ['wrapper', 'apple_music']
export function sanitizeSessionDiagnostic(input: unknown): Record<string, any> | undefined {
  const value = object(input), result: Record<string, any> = { schema_version: 1 }
  for (const [key, allowed] of Object.entries(choices)) if (typeof value[key] === 'string' && allowed.includes(value[key] as string)) result[key] = value[key]
  if (!result.operation || !result.code) return undefined
  for (const key of ['operation_count', 'operations']) {
    const count = integer(value[key], 0, 1000000)
    if (count !== undefined) result[key] = count
  }
  const duration = integer(value.duration_ms, 0, 86400000)
  if (duration !== undefined) result.duration_ms = duration
  const attempt = integer(value.attempt, 1, 4)
  if (attempt !== undefined) result.attempt = attempt
  if (typeof value.automatic === 'boolean') result.automatic = value.automatic
  const restoreCodes = [...runtimeRestoreCodes, 'session_expired', 'verification_required', 'runtime_unavailable', 'wrapper_unavailable', 'runtime_health_failed', 'runtime_start_failed', 'connection_failed',
    'session_restore_timeout', 'authentication_failed', 'not_authenticated', 'no_saved_session', 'subscription_required',
    'apple_package_required', 'runtime_bundle_required', 'runtime_launcher_required', 'bundled_runtime_invalid', 'invalid_runtime_bundle',
    'system_not_supported', 'dependencies_missing', 'downloads_active', 'account_changing', 'session_restore_failed']
  if (typeof value.restore_code === 'string' && restoreCodes.includes(value.restore_code)) result.restore_code = value.restore_code
  const localStatus = integer(value.local_http_status, 100, 599)
  if (localStatus !== undefined) result.local_http_status = localStatus
  const status = integer(value.http_status, 100, 599)
  if (status !== undefined) result.http_status = status
  const connectStatus = integer(value.connect_http_status, 100, 599)
  if (connectStatus !== undefined) result.connect_http_status = connectStatus
  for (const key of ['retryable', 'restart_required']) if (typeof value[key] === 'boolean') result[key] = value[key]
  const source = object(value.native), native: Record<string, any> = {}
  if (typeof source.stage === 'string' && ["before_flow", "callback_rejected", "flow_unavailable", "native_response", "response_missing", "running_flow"].includes(source.stage)) native.stage = source.stage
  if (typeof source.callback_failure === 'string' && ["code_cancelled", "credential_limit", "inactive_login", "none", "unhandled_dialog"].includes(source.callback_failure)) native.callback_failure = source.callback_failure
  for (const key of ['response_type', 'apple_error_code', 'credential_callbacks', 'dialog_callbacks', 'unmatched_dialogs']) {
    const count = key.endsWith('callbacks') || key === 'unmatched_dialogs'
    const value = integer(source[key], count ? 0 : -2147483648, count ? 16 : 2147483647)
    if (value !== undefined) native[key] = value
  }
  for (const key of ['hsa2_requested', 'known_dialog_selected']) if (typeof source[key] === 'boolean') native[key] = source[key]
  if (Object.keys(native).length) result.native = native
  const types = ['AppleMusicError','GamdlApiError','GamdlApiResponseError','GamdlAuthenticationError','GamdlTransportError','HTTPStatusError','ConnectError','ReadError','WriteError','ConnectTimeout','ReadTimeout','WriteTimeout','PoolTimeout','ProxyError','TimeoutError','ConnectionError','PermissionError','OSError','RuntimeError','ValueError','TypeError','UnknownError']
  if (Array.isArray(value.exceptions)) result.exceptions = value.exceptions.slice(0, 4).map(input => {
    const error = object(input)
    return { type: typeof error.type === 'string' && types.includes(error.type) ? error.type : 'UnknownError', http_status: integer(error.http_status, 100, 599) }
  })
  return result
}

export function sanitizeSessionLifecycle(input: unknown): Record<string, any> | undefined {
  const value = object(input)
  if (value.schema_version !== 1 || !Array.isArray(value.events)) return undefined
  const events = ['backend_started', 'session_request_started', 'session_request_failed', 'session_connected',
    'session_closed', 'logout_requested', 'logout_confirmed', 'logout_unconfirmed', 'download_started', 'authentication_lost', 'service_observed',
    'backend_stopping', 'restore_state_changed', 'restore_skipped', 'restore_retry_scheduled', 'account_status', 'worker_request',
    'service_health_checked', 'queue_held', 'queue_released', 'session_rechecked']
  const serviceChoices: Record<string, string[]> = {
    observation: ['available', 'unavailable', 'external'], runtime_kind: ['lima', 'wsl2', 'external'],
    active_state: ['active', 'inactive', 'failed', 'activating', 'deactivating', 'reloading', 'maintenance'],
    result: ['success', 'exit-code', 'signal', 'core-dump', 'watchdog', 'timeout', 'start-limit-hit', 'resources', 'protocol'],
  }
  const restoreCodes = [...runtimeRestoreCodes, 'session_expired', 'verification_required', 'runtime_unavailable', 'wrapper_unavailable', 'runtime_health_failed', 'runtime_start_failed',
    'connection_failed', 'session_restore_timeout', 'authentication_failed', 'not_authenticated', 'no_saved_session',
    'subscription_required', 'apple_package_required', 'runtime_bundle_required', 'runtime_launcher_required',
    'bundled_runtime_invalid', 'invalid_runtime_bundle', 'system_not_supported', 'dependencies_missing',
    'downloads_active', 'account_changing', 'session_restore_failed', 'session_restore_cancelled']
  return { schema_version: 1, events: value.events.slice(-64).flatMap(input => {
    const source = object(input), row: Record<string, any> = {}
    if (typeof source.event !== 'string' || !events.includes(source.event)) return []
    row.event = source.event
    for (const key of ['sequence', 'timestamp_ms', 'elapsed_ms']) {
      const number = integer(source[key], key === 'sequence' ? 1 : 0, Number.MAX_SAFE_INTEGER)
      if (number === undefined) return []
      row[key] = number
    }
    for (const [key, allowed] of Object.entries({ operation: choices.operation, stage: choices.stage,
      session_state: choices.session_state, session_blocker: choices.session_blocker,
      health_result: ['session_only', 'busy', 'logged_out', 'expired', 'invalid', 'unavailable', 'timeout'],
      request_step: choices.request_step, validation_stage: choices.validation_stage, validation_reason: choices.validation_reason,
      connect_step: choices.connect_step, connect_service: choices.connect_service,
      worker_operation: ['session', 'credentials', 'playback', 'context', 'login', 'challenge', 'restore', 'close'],
      worker_blocking_operation: ['session', 'credentials', 'playback', 'context', 'login', 'challenge', 'restore', 'close'],
      worker_state: ['queued', 'running', 'busy', 'completed', 'failed', 'cancelled', 'wait_timeout'],
      code: [...choices.code, ...restoreCodes], native_code: choices.native_code,
      restore_state: ['not_started', 'not_needed', 'restoring', 'complete', 'failed'],
      reason: ['api_capability_missing', 'disabled', 'already_running', 'already_attempted', 'no_saved_session'] })) {
      if (typeof source[key] === 'string' && allowed.includes(source[key] as string)) row[key] = source[key]
    }
    for (const [key, low, high] of [['http_status', 100, 599], ['connect_http_status', 100, 599], ['backend_pid', 1, 2147483647], ['retry_delay_s', 0, 3600],
      ['operation_count', 0, 1000000], ['operations', 0, 1000000], ['held_count', 0, 1000000], ['failure_streak', 1, 100],
      ['duration_ms', 0, 86400000], ['attempt', 1, 4], ['worker_elapsed_ms', 0, 86400000], ['worker_wait_ms', 0, 86400000], ['worker_busy_retries', 0, 10000]] as const) {
      const number = integer(source[key], low, high)
      if (number !== undefined) row[key] = number
    }
    if (source.event === 'session_request_failed') {
      const native = sanitizeSessionDiagnostic({ operation: 'login', code: 'session_login_failed', native: source.native })?.native
      if (native) row.native = native
    }
    for (const key of ['automatic', 'authenticated', 'saved_session', 'recovery_required']) if (typeof source[key] === 'boolean') row[key] = source[key]
    const raw = object(source.service), service: Record<string, any> = {}
    for (const [key, allowed] of Object.entries(serviceChoices)) if (typeof raw[key] === 'string' && allowed.includes(raw[key] as string)) service[key] = raw[key]
    for (const key of ['main_pid', 'restarts', 'exit_status', 'started_monotonic_us']) {
      const number = integer(raw[key], 0, key === 'started_monotonic_us' ? Number.MAX_SAFE_INTEGER : 2147483647)
      if (number !== undefined) service[key] = number
    }
    if (Array.isArray(raw.children)) {
      service.children = []
      for (const input of raw.children.slice(0, 8)) {
        const child = object(input), pid = integer(child.pid, 1, 2147483647), started = integer(child.started_ticks, 0, Number.MAX_SAFE_INTEGER)
        if (pid !== undefined && started !== undefined && !service.children.some((other: any) => other.pid === pid && other.started_ticks === started)) service.children.push({ pid, started_ticks: started })
      }
    }
    if (Object.keys(service).length) row.service = service
    return [row]
  }) }
}

export function sanitizeLoginCheck(input: unknown) {
  const raw = object(input)
  const stamp = integer(raw.timestamp_ms, 0, Number.MAX_SAFE_INTEGER)
  if (raw.schema_version !== 1 || stamp === undefined) return
  const result = (value: unknown) => typeof value === 'string' && ['ok', 'certificate', 'tls', 'dns', 'timeout', 'connection'].includes(value) ? value : 'unavailable'
  const pair = (value: unknown) => {
    const hosts = object(value)
    return { idmsa: result(hosts.idmsa), gsa: result(hosts.gsa) }
  }
  const desktop = pair(raw.desktop), guest = pair(raw.guest)
  const errors = object(raw.certificate_errors)
  const reasons = (input: unknown, endpoints?: ReturnType<typeof pair>) => {
    const codes = object(input)
    const safe: Partial<Record<'idmsa' | 'gsa', string>> = {}
    for (const key of ['idmsa', 'gsa'] as const) {
      const code = codes[key]
      if ((!endpoints || endpoints[key] === 'certificate') && typeof code === 'string' &&
          ['issuer', 'untrusted_root', 'self_signed', 'expired', 'not_yet_valid', 'revoked', 'hostname', 'other'].includes(code)) safe[key] = code
    }
    return safe
  }
  const caStatus = (value: unknown) => typeof value === 'string' &&
    ['factory', 'current', 'unknown', 'missing', 'unavailable'].includes(value) ? value : undefined
  const update = raw.ca_update
  return { schema_version: 1, timestamp_ms: stamp,
    guest_kind: raw.guest_kind === 'lima' || raw.guest_kind === 'wsl2' ? raw.guest_kind : 'unavailable',
    desktop, guest,
    certificate_errors: { desktop: reasons(errors.desktop, desktop), guest: reasons(errors.guest, guest) },
    ca_status: caStatus(raw.ca_status), previous_ca_status: caStatus(raw.previous_ca_status),
    previous_guest_errors: raw.previous_guest_errors ? reasons(raw.previous_guest_errors) : undefined,
    ca_update: typeof update === 'string' && ['available', 'updated', 'blocked', 'failed', 'unverified', 'not_trusted', 'unreachable'].includes(update) ? update : undefined,
    clock_differs: typeof raw.clock_differs === 'boolean' ? raw.clock_differs : undefined }
}
