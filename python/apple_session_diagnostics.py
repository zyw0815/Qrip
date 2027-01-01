"""Fixed-schema manual sign-in feedback; never credentials or raw logs (#122)."""
import json
import time

from apple_download_diagnostics import download_diagnostic
from macos_runtime_support import RESTORE_TRANSIENT, RESTORE_TERMINAL

STAGES = {'download', 'runtime_prepare', 'runtime_identity', 'request', 'native_auth', 'session_validation', 'verification', 'connect', 'input'}
CODES = {'session_expired', 'no_saved_session', 'session_login_failed', 'session_validation_failed', 'session_service_failed', 'session_busy', 'session_rate_limited',
    'session_timeout', 'session_transport_failed', 'session_invalid_response', 'session_connect_failed',
    'authentication_failed', 'subscription_required', 'invalid_code', 'invalid_challenge', 'runtime_unavailable',
    'verification_required', 'session_restore_failed', 'session_restore_required', 'session_already_authenticated', 'not_authenticated'}
RESTORE_CODES = {"session_expired", "verification_required", "runtime_unavailable", "wrapper_unavailable", "runtime_health_failed", "runtime_start_failed",
    "connection_failed", "session_restore_timeout", "authentication_failed", "not_authenticated", "no_saved_session",
    "subscription_required", "apple_package_required", "runtime_bundle_required", "runtime_launcher_required",
    "bundled_runtime_invalid", "invalid_runtime_bundle", "system_not_supported", "dependencies_missing",
    "downloads_active", "account_changing", "session_restore_failed"} | RESTORE_TRANSIENT | RESTORE_TERMINAL
SESSION_STATES = {'authenticated', 'logged_out', 'expired', 'authenticating', 'restoring', 'busy',
                  'challenge', 'challenge_required', 'requires_2fa', 'unknown'}
SESSION_BLOCKERS = {'verification', 'service_busy', 'operations_active', 'invalid_counts', 'local_work', 'state_changed'}
REQUEST_STEPS = {'session_status', 'login', 'challenge', 'restore'}
NATIVE_CODES = {'no_saved_session', 'authentication_failed', 'authentication_required', 'session_expired', 'session_validation_failed',
    'session_directory_unavailable', 'already_authenticated', 'session_in_use', 'worker_busy', 'worker_unavailable',
    'worker_io_error', 'worker_protocol_error', 'worker_timeout', 'worker_recycle', 'worker_request_too_large',
    'invalid_params', 'invalid_json', 'invalid_request', 'invalid_auth_code', 'invalid_auth_continuation',
    'invalid_challenge', 'no_pending_challenge', 'challenge_expired', 'unsupported_library', 'unsupported_protocol',
    'worker_spawn_failed', 'unsupported_worker_profile', 'login_client_closed', 'login_worker_closed',
    'unexpected_worker_event', 'internal_error'}
# These codes come only from the reviewed worker patch, never Apple response text.
VALIDATION_STAGES = {'storefront', 'api_token', 'device_guid', 'music_token'}
VALIDATION_REASONS = {'missing', 'request_failed', 'response_missing', 'body_missing', 'body_invalid', 'json_invalid', 'token_missing'}
VALIDATION_CODES = {
    'session_validation_storefront_missing': ('storefront', 'missing'),
    'session_validation_guid_missing': ('device_guid', 'missing'),
    **{'session_validation_' + endpoint + '_' + reason: (stage, reason)
       for endpoint, stage in [('api', 'api_token'), ('music', 'music_token')]
       for reason in VALIDATION_REASONS - {'missing'}},
}
NATIVE_CODES |= VALIDATION_CODES.keys()
NATIVE_STAGES = {'before_flow', 'flow_unavailable', 'running_flow', 'response_missing', 'native_response', 'callback_rejected'}
CALLBACKS = {'none', 'inactive_login', 'credential_limit', 'code_cancelled', 'unhandled_dialog'}
LOG_STATES = {'available', 'no_event', 'restart_required', 'unavailable', 'external'}
CONNECT_STEPS = {'wrapper_identity', 'wrapper_session', 'wrapper_restore', 'credentials', 'account_validation'}
CONNECT_SERVICES = {'wrapper', 'apple_music'}
_last = None


def integer(value, low, high):
    return value if type(value) is int and low <= value <= high else None


def native_diagnostic(value):
    value = value if isinstance(value, dict) else {}
    result = {}
    for key, choices in [('stage', NATIVE_STAGES), ('callback_failure', CALLBACKS)]:
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    for key in ('credential_callbacks', 'dialog_callbacks', 'unmatched_dialogs', 'response_type', 'apple_error_code'):
        number = integer(value.get(key), 0, 16) if key.endswith('callbacks') or key == 'unmatched_dialogs' else integer(value.get(key), -2**31, 2**31 - 1)
        if number is not None:
            result[key] = number
    for key in ('hsa2_requested', 'known_dialog_selected'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    return result


def sanitize(value):
    if not isinstance(value, dict):
        return None
    result = {'schema_version': 1}
    for key, choices in [('operation', {'login', 'challenge', 'restore', 'download'}), ('stage', STAGES),
            ('outcome', {'failed', 'challenge', 'recovered'}), ('code', CODES), ('restore_code', RESTORE_CODES), ('native_code', NATIVE_CODES), ('native_log', LOG_STATES),
            ('validation_stage', VALIDATION_STAGES), ('validation_reason', VALIDATION_REASONS),
            ('session_state', SESSION_STATES), ('session_blocker', SESSION_BLOCKERS),
            ('request_step', REQUEST_STEPS), ('connect_step', CONNECT_STEPS), ('connect_service', CONNECT_SERVICES)]:
        if isinstance(value.get(key), str) and value[key] in choices:
            result[key] = value[key]
    for key in ('operation_count', 'operations'):
        count = integer(value.get(key), 0, 1_000_000)
        if count is not None:
            result[key] = count
    duration = integer(value.get('duration_ms'), 0, 86400000)
    if duration is not None:
        result['duration_ms'] = duration
    attempt = integer(value.get('attempt'), 1, 4)
    if attempt is not None:
        result['attempt'] = attempt
    if type(value.get('automatic')) is bool:
        result['automatic'] = value['automatic']
    status = integer(value.get('http_status'), 100, 599)
    if status is not None:
        result['http_status'] = status
    connect_status = integer(value.get('connect_http_status'), 100, 599)
    if connect_status is not None:
        result['connect_http_status'] = connect_status
    for key in ('retryable', 'restart_required'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    native = native_diagnostic(value.get('native'))
    if native:
        result['native'] = native
    if value.get('exceptions'):
        from apple_download_diagnostics import sanitize_diagnostic
        result['exceptions'] = sanitize_diagnostic({'exceptions': value['exceptions']})['exceptions']
    return result if 'operation' in result and 'code' in result else None


def remember(value):
    global _last
    _last = sanitize(value)
    return _last


def clear():
    global _last
    _last = None


def latest():
    return sanitize(_last)


def begin(operation):
    clear()
    from apple_session_lifecycle import record
    record('session_request_started', operation=operation)
    return {'operation': operation, 'stage': 'runtime_identity', '_since': time.time(), '_started': time.monotonic()}


def capture(error, value):
    code = getattr(error, 'code', None)
    fallback = 'session_restore_failed' if value.get('automatic') else 'session_connect_failed' if value['stage'] == 'connect' else 'session_login_failed'
    value.update(outcome='failed', code=code if isinstance(code, str) and code in CODES else fallback)
    value['exceptions'] = download_diagnostic(error)['exceptions']
    if '_started' in value:
        value['duration_ms'] = max(0, round((time.monotonic() - value['_started']) * 1000))
    result = remember(value)
    from apple_session_lifecycle import record
    record('session_request_failed', operation=result['operation'], code=result['code'],
        session_state=result.get('session_state'), session_blocker=result.get('session_blocker'),
        operation_count=result.get('operation_count'), operations=result.get('operations'),
        native_code=result.get('native_code'), http_status=result.get('http_status'), automatic=result.get('automatic'),
        stage=result.get('stage'), connect_step=result.get('connect_step'), native=result.get('native'),
        request_step=result.get('request_step'), duration_ms=result.get('duration_ms'), attempt=result.get('attempt'),
        validation_stage=result.get('validation_stage'), validation_reason=result.get('validation_reason'),
        connect_service=result.get('connect_service'), connect_http_status=result.get('connect_http_status'))
    error.session_diagnostic = result
    return result


def response_failure(status, raw, value):
    error = raw.get('error') if isinstance(raw, dict) else None
    error = error if isinstance(error, dict) else {}
    code = error.get('code')
    code = code if isinstance(code, str) else None
    if isinstance(code, str) and code in NATIVE_CODES:
        value['native_code'] = code
    for key in ('retryable', 'restart_required'):
        if type(error.get(key)) is bool:
            value[key] = error[key]
    value.update(http_status=status, native=native_diagnostic(error.get('auth')))
    if code == 'session_validation_failed' or code in VALIDATION_CODES:
        value['stage'] = 'session_validation'
        if code in VALIDATION_CODES:
            value['validation_stage'], value['validation_reason'] = VALIDATION_CODES[code]
        return 'session_validation_failed'
    if code == 'authentication_failed':
        value['stage'] = 'native_auth'
        return 'session_login_failed'
    if code in {'invalid_auth_code'}:
        return 'invalid_code'
    if code in {'invalid_auth_continuation', 'invalid_challenge', 'no_pending_challenge', 'challenge_expired'}:
        return 'invalid_challenge'
    if code == 'already_authenticated':
        return 'session_already_authenticated'
    if code in {'worker_busy', 'session_in_use'}:
        return 'session_busy'
    if status == 429:
        return 'session_rate_limited'
    return 'session_service_failed' if status >= 500 else 'session_login_failed'


# Fixed, owned service only. Update logging without restarting a live account.
# Existing services take the new stderr setting on their next normal launch.
ENABLE_JOURNAL = b'''set -eu
unit=/etc/systemd/system/qrip-wrapper.service
grep -Fxq 'ExecStart=/opt/qrip-wrapper/wrapperd' "$unit"
mode=$(systemctl show -p StandardError --value qrip-wrapper.service)
if [ "$mode" != journal ]; then
 install -d -m 755 /etc/systemd/system/qrip-wrapper.service.d
 temporary=$(mktemp /etc/systemd/system/qrip-wrapper.service.d/.qrip-auth.XXXXXX)
 printf '[Service]\\nStandardError=journal\\nEnvironment=RUST_LOG=warn\\n' > "$temporary"
 chmod 644 "$temporary"
 mv -f "$temporary" /etc/systemd/system/qrip-wrapper.service.d/qrip-auth-diagnostics.conf
 systemctl daemon-reload
 printf restart_required
else
 printf available
fi
'''


async def prepare_native_log(runtime, value):
    try:
        if hasattr(runtime, 'wsl'):
            if not runtime.wsl.record_path.is_file():
                value['native_log'] = 'external'
                return
            state = await runtime._file(runtime.wsl.run, '/bin/sh', '-s', input=ENABLE_JOURNAL, timeout=4)
            if state == 'restart_required':
                runtime._auth_log_restart_required = True
            value['native_log'] = 'restart_required' if getattr(runtime, '_auth_log_restart_required', False) else 'available'
        else:
            value['native_log'] = 'available' if runtime._lima() else 'external'
    except Exception:
        value['native_log'] = 'unavailable'


def parse_native_log(text):
    # The daemon already emits fixed JSON events. Recheck every exported field;
    # never return any original log line or Apple dialog text.
    if not isinstance(text, str) or len(text) > 131072:
        return {}
    for line in reversed(text.splitlines()[-40:]):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('event') == 'session.auth_diagnostic':
            for key in ('response_type', 'apple_error_code'):
                value = row.get(key)
                if isinstance(value, str) and value.startswith('Some(') and value.endswith(')'):
                    try: row[key] = int(value[5:-1])
                    except ValueError: pass
            return native_diagnostic(row)
    return {}


async def collect_native_log(runtime, value):
    if value.get('native') or value.get('native_code') != 'authentication_failed' or value.get('native_log') != 'available':
        return
    try:
        since = '@' + format(max(0, value['_since']), '.6f')
        args = ('--since', since, '-n', '40', '--no-pager', '-o', 'cat')
        if hasattr(runtime, 'wsl'):
            text = await runtime._file(runtime.wsl.run, '/usr/bin/journalctl', '-u', 'qrip-wrapper.service', *args, timeout=4)
        else:
            _, _, instance, service = runtime._lima()
            text = await runtime._command('shell', instance, 'journalctl', '--user', '-u', service, *args, timeout=4)
        value['native'] = parse_native_log(text)
        value['native_log'] = 'available' if value['native'] else 'no_event'
    except Exception:
        value['native_log'] = 'unavailable'


def connect_client(service, value):
    """Observe factory-time requests before Gamdl has a client to attach (#123)."""
    import httpx
    from gamdl.api.constants import APPLE_MUSIC_ACCOUNT_URL
    account = httpx.URL(APPLE_MUSIC_ACCOUNT_URL)
    steps = {('GET', '/info'): 'wrapper_identity', ('GET', '/session'): 'wrapper_session',
        ('POST', '/session/restore'): 'wrapper_restore', ('GET', '/session/credentials'): 'credentials'}

    async def request(request):
        # The client factory can try an implicit restore if the session changed
        # after our GET. An attach must never turn into a second sign-in.
        if service == 'wrapper' and value.get('_attach_only') and request.method != 'GET':
            from apple_music import AppleMusicError
            raise AppleMusicError('session_busy', 'The existing session changed during reconnect.')
        step = steps.get((request.method, request.url.path)) if service == 'wrapper' else (
            'account_validation' if request.url.host == account.host and request.url.path == account.path else None)
        if step:
            value.update(connect_step=step, connect_service=service)
            value.pop('connect_http_status', None)

    async def response(response):
        if value.get('connect_service') == service:
            value['connect_http_status'] = response.status_code

    # Match Gamdl's original transport settings and keep its retry policy.
    # Only fixed path labels and numeric status survive; bodies, credentials,
    # headers and query values are never inspected or retained.
    client = httpx.AsyncClient(timeout=620.0 if service == 'wrapper' else 30.0,
        event_hooks={'request': [request], 'response': [response]})

    def stop():
        client.event_hooks['request'].remove(request)
        client.event_hooks['response'].remove(response)

    return client, stop
