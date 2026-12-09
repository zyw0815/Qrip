"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.sanitizeSessionDiagnostic = sanitizeSessionDiagnostic;
// Whitelist session diagnostics again at the display/export boundary (#122).
const object = (input) => input && typeof input === 'object' && !Array.isArray(input) ? input : {};
const integer = (value, low, high) => typeof value === 'number' && Number.isInteger(value) && value >= low && value <= high ? value : undefined;
const choices = { "operation": ["login", "challenge", "restore"], "stage": ["connect", "input", "native_auth", "request", "runtime_identity", "session_validation", "verification"], "outcome": ["failed", "challenge"], "code": ["authentication_failed", "invalid_challenge", "invalid_code", "runtime_unavailable", "session_busy", "session_connect_failed", "session_already_authenticated", "not_authenticated", "session_invalid_response", "session_login_failed", "session_rate_limited", "session_service_failed", "session_timeout", "session_transport_failed", "session_validation_failed", "subscription_required", "verification_required"], "native_code": ["already_authenticated", "authentication_failed", "authentication_required", "challenge_expired", "internal_error", "invalid_auth_code", "invalid_auth_continuation", "invalid_challenge", "invalid_json", "invalid_params", "invalid_request", "login_client_closed", "login_worker_closed", "no_pending_challenge", "session_directory_unavailable", "session_expired", "session_in_use", "session_validation_api_body_invalid", "session_validation_api_body_missing", "session_validation_api_json_invalid", "session_validation_api_request_failed", "session_validation_api_response_missing", "session_validation_api_token_missing", "session_validation_failed", "session_validation_guid_missing", "session_validation_music_body_invalid", "session_validation_music_body_missing", "session_validation_music_json_invalid", "session_validation_music_request_failed", "session_validation_music_response_missing", "session_validation_music_token_missing", "session_validation_storefront_missing", "unexpected_worker_event", "unsupported_library", "unsupported_protocol", "unsupported_worker_profile", "worker_busy", "worker_io_error", "worker_protocol_error", "worker_recycle", "worker_request_too_large", "worker_spawn_failed", "worker_timeout", "worker_unavailable"], "native_log": ["available", "external", "no_event", "restart_required", "unavailable"], "validation_stage": ["api_token", "device_guid", "music_token", "storefront"], "validation_reason": ["body_invalid", "body_missing", "json_invalid", "missing", "request_failed", "response_missing", "token_missing"] };
choices.connect_step = ['wrapper_identity', 'wrapper_session', 'wrapper_restore', 'credentials', 'account_validation'];
choices.connect_service = ['wrapper', 'apple_music'];
function sanitizeSessionDiagnostic(input) {
    const value = object(input), result = { schema_version: 1 };
    for (const [key, allowed] of Object.entries(choices))
        if (typeof value[key] === 'string' && allowed.includes(value[key]))
            result[key] = value[key];
    if (!result.operation || !result.code)
        return undefined;
    const status = integer(value.http_status, 100, 599);
    if (status !== undefined)
        result.http_status = status;
    const connectStatus = integer(value.connect_http_status, 100, 599);
    if (connectStatus !== undefined)
        result.connect_http_status = connectStatus;
    for (const key of ['retryable', 'restart_required'])
        if (typeof value[key] === 'boolean')
            result[key] = value[key];
    const source = object(value.native), native = {};
    if (typeof source.stage === 'string' && ["before_flow", "callback_rejected", "flow_unavailable", "native_response", "response_missing", "running_flow"].includes(source.stage))
        native.stage = source.stage;
    if (typeof source.callback_failure === 'string' && ["code_cancelled", "credential_limit", "inactive_login", "none", "unhandled_dialog"].includes(source.callback_failure))
        native.callback_failure = source.callback_failure;
    for (const key of ['response_type', 'apple_error_code', 'credential_callbacks', 'dialog_callbacks', 'unmatched_dialogs']) {
        const count = key.endsWith('callbacks') || key === 'unmatched_dialogs';
        const value = integer(source[key], count ? 0 : -2147483648, count ? 16 : 2147483647);
        if (value !== undefined)
            native[key] = value;
    }
    for (const key of ['hsa2_requested', 'known_dialog_selected'])
        if (typeof source[key] === 'boolean')
            native[key] = source[key];
    if (Object.keys(native).length)
        result.native = native;
    const types = ['AppleMusicError', 'GamdlApiError', 'GamdlApiResponseError', 'GamdlAuthenticationError', 'GamdlTransportError', 'HTTPStatusError', 'ConnectError', 'ReadError', 'WriteError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout', 'PoolTimeout', 'ProxyError', 'TimeoutError', 'ConnectionError', 'PermissionError', 'OSError', 'RuntimeError', 'ValueError', 'TypeError', 'UnknownError'];
    if (Array.isArray(value.exceptions))
        result.exceptions = value.exceptions.slice(0, 4).map(input => {
            const error = object(input);
            return { type: typeof error.type === 'string' && types.includes(error.type) ? error.type : 'UnknownError', http_status: integer(error.http_status, 100, 599) };
        });
    return result;
}
