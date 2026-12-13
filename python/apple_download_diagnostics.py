"""Bounded structural download diagnostics, never raw exception text (#120)."""
import errno
from contextvars import ContextVar
from functools import wraps

STAGES = {'catalog', 'selection', 'transfer', 'muxing', 'tagging', 'lyrics', 'artwork',
    'verification', 'conversion', 'publication', 'output', 'unknown'}
ALIASES = {'resolving': 'catalog', 'downloading': 'transfer', 'verifying': 'verification',
    'original': 'verification', 'converting': 'conversion'}
REASONS = {'permission', 'storage', 'io', 'timeout', 'network', 'http', 'playback_rejected', 'unknown',
    'path_too_long', 'source_missing', 'destination_missing'}
EXCEPTIONS = {'AppleMusicError', 'GamdlApiError', 'GamdlApiResponseError', 'GamdlAuthenticationError',
    'GamdlTransportError', 'GamdlRateLimitError', 'StreamNotAvailableError', 'StreamManifestError', 'StreamError',
    'DrmError', 'DrmLicenseError', 'DrmConfigurationError', 'DrmMetadataError',
    'TagResolutionError', 'DownloadFinalizationError', 'HTTPStatusError', 'HTTPError',
    'ConnectError', 'ReadError', 'WriteError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout',
    'PoolTimeout', 'RemoteProtocolError', 'ProxyError', 'TimeoutError', 'WorkerBusyTimeout', 'ConnectionError',
    'PermissionError', 'FileNotFoundError', 'FileExistsError', 'OSError', 'RuntimeError',
    'ValueError', 'TypeError', 'KeyError', 'ImportError', 'ModuleNotFoundError',
    'CalledProcessError', 'TimeoutExpired', 'UnknownError'}
SYSTEM_ERRORS = {'EACCES', 'EPERM', 'EROFS', 'ENOSPC', 'EDQUOT', 'EIO', 'ENOENT', 'EEXIST', 'EBUSY', 'ENAMETOOLONG', 'ENOTDIR', 'EXDEV'}
REQUEST_OPERATIONS = {
    'wrapper': {'wrapper_playback', 'wrapper_context', 'wrapper_credentials', 'wrapper_info', 'wrapper_session', 'wrapper_restore'},
    'apple_music': {'get_account_info', 'get_song', 'get_album', 'get_playlist', 'get_artist', 'get_by_isrc',
        'get_search_results', 'get_extended_api_data', 'iter_album_tracks', 'iter_playlist_tracks',
        'get_lyrics', 'get_syllable_lyrics', 'get_assets', 'get_webplayback', 'get_license_exchange'},
    'itunes': {'resolve_storefront', 'get_lookup_result', 'get_search_results', 'get_itunes_page'},
}
BRIDGE_CODES = {'playback_failed', 'playback_unavailable', 'invalid_playback_response', 'authentication_required',
    'session_expired', 'worker_busy', 'worker_unavailable', 'worker_io_error', 'worker_protocol_error',
    'worker_timeout', 'worker_recycle', 'worker_spawn_failed', 'invalid_context', 'internal_error',
    'invalid_params', 'invalid_adam_id', 'invalid_key_uri', 'unsupported_library', 'unsupported_protocol', 'not_found'}


def _request_fields(value):
    value = value if isinstance(value, dict) else {}
    service = value.get('service')
    if not isinstance(service, str) or service not in REQUEST_OPERATIONS:
        return {}
    result = {'service': service}
    operation = value.get('operation')
    if isinstance(operation, str) and operation in REQUEST_OPERATIONS[service]:
        result['operation'] = operation
    code = value.get('bridge_code')
    if service == 'wrapper' and isinstance(code, str) and code in BRIDGE_CODES:
        result['bridge_code'] = code
        for key in ('bridge_retryable', 'bridge_restart_required'):
            if type(value.get(key)) is bool:
                result[key] = value[key]
    return result


def observe_download_requests(http):
    """Keep fixed request labels before Gamdl discards error responses (#120)."""
    if getattr(http, '_qrip_download_observed', False) or not callable(getattr(http, 'request', None)):
        return
    import httpx

    # The scope belongs to this HTTP client and async request, not the last
    # response globally: concurrent catalog calls and retries must not mix up
    # their errors. Only the final failed response's fixed code is retained.
    active = ContextVar('qrip_download_request', default=None)

    def response_fields(response, record):
        if record.get('service') != 'wrapper' or response.status_code < 400:
            return
        try:
            if len(response.content) > 16384:
                return
            body = response.json()
        except (ValueError, RecursionError, httpx.StreamError):
            return
        error = body.get('error') if isinstance(body, dict) else None
        if isinstance(error, dict):
            record.update(_request_fields({**record, 'bridge_code': error.get('code'),
                'bridge_retryable': error.get('retryable'), 'bridge_restart_required': error.get('restart_required')}))

    original_client_request = http.client.request

    @wraps(original_client_request)
    async def client_request(*args, **kwargs):
        record = active.get()
        if record is not None:
            for key in ('bridge_code', 'bridge_retryable', 'bridge_restart_required'):
                record.pop(key, None)
        # AsyncClient.request() already buffers the body. Inspect it here,
        # rather than consuming streams in a response hook and changing which
        # transport errors Gamdl sees or retries.
        response = await original_client_request(*args, **kwargs)
        if record is not None:
            response_fields(response, record)
        return response

    original_request = http.request

    @wraps(original_request)
    async def request(method, url, *, operation, **kwargs):
        record = _request_fields({'service': http.service, 'operation': operation})
        token = active.set(record)
        try:
            return await original_request(method, url, operation=operation, **kwargs)
        except Exception as error:
            existing = _request_fields(getattr(error, '_qrip_request_diagnostic', None))
            if existing.get('service') == record.get('service') and existing.get('operation') == record.get('operation'):
                record.update(existing)
            error._qrip_request_diagnostic = _request_fields(record)
            raise
        finally:
            active.reset(token)

    original_json = http.request_json

    @wraps(original_json)
    async def request_json(method, url, *, operation, **kwargs):
        try:
            return await original_json(method, url, operation=operation, **kwargs)
        except Exception as error:
            # Invalid JSON is raised after request() returns. For HTTP errors,
            # keep request()'s richer final-response metadata instead.
            if not hasattr(error, '_qrip_request_diagnostic'):
                error._qrip_request_diagnostic = _request_fields({'service': http.service, 'operation': operation})
            raise

    http.client.request = client_request
    http.request, http.request_json = request, request_json
    http._qrip_download_observed = True


def _integer(value, low, high):
    return value if type(value) is int and low <= value <= high else None


def _spec(value):
    if not isinstance(value, dict) or value.get('codec') not in ('alac', 'aac', 'flac'):
        return None
    rate, depth = _integer(value.get('sample_rate'), 1, 1536000), _integer(value.get('bit_depth'), 1, 64)
    if rate is None or depth is None:
        return None
    return {'codec': value['codec'], 'sample_rate': rate, 'bit_depth': depth}


def sanitize_diagnostic(value):
    value = value if isinstance(value, dict) else {}
    stage = ALIASES.get(value.get('stage'), value.get('stage')) if isinstance(value.get('stage'), str) else None
    result = {'stage': stage if stage in STAGES else 'unknown',
        'attempt': _integer(value.get('attempt'), 1, 3) or 1,
        'reason': value.get('reason') if isinstance(value.get('reason'), str) and value['reason'] in REASONS else 'unknown'}
    rows = value.get('exceptions')
    result['exceptions'] = []
    for row in (rows[:4] if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            continue
        kind = row.get('type')
        entry = {'type': kind if isinstance(kind, str) and kind in EXCEPTIONS else 'UnknownError'}
        status = _integer(row.get('http_status'), 100, 599)
        if status is not None:
            entry['http_status'] = status
        system = row.get('system_error')
        if isinstance(system, str) and system in SYSTEM_ERRORS:
            entry['system_error'] = system
        exit_code = _integer(row.get('exit_code'), -2147483648, 4294967295)
        if exit_code is not None:
            entry['exit_code'] = exit_code
        winerror = _integer(row.get('winerror'), 0, 65535)
        if winerror is not None:
            entry['winerror'] = winerror
        entry.update(_request_fields(row))
        result['exceptions'].append(entry)
    for key in ('source', 'actual', 'limit'):
        spec = _spec(value.get(key))
        if spec:
            result[key] = spec
    quality = _integer(value.get('quality'), 0, 3)
    if quality is not None:
        result['quality'] = quality
    if type(value.get('flac')) is bool:
        result['flac'] = value['flac']
    from apple_output import sanitize_output
    if output := sanitize_output(value.get('output')):
        result['output'] = output
    license_status = value.get('license')
    if isinstance(license_status, dict):
        safe = {key: number for key, low, high in (('http_status', 100, 599), ('apple_status', -2147483648, 2147483647))
            if (number := _integer(license_status.get(key), low, high)) is not None}
        if safe:
            result['license'] = safe
    return result


def download_diagnostic(error, *, stage='unknown', attempt=1, quality=None, flac=None,
        source=None, actual=None, limit=None, license_status=None):
    from apple_output import sanitize_output
    rows, seen, current, reason, output = [], set(), error, 'unknown', {}
    for _ in range(4):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        if not output:
            output = sanitize_output(getattr(current, '_qrip_output_diagnostic', None))
        kind = type(current).__name__
        row = {'type': kind if kind in EXCEPTIONS else 'UnknownError'}
        row.update(_request_fields(getattr(current, '_qrip_request_diagnostic', None)
            or {'service': getattr(current, 'service', None)}))
        if _integer(getattr(current, 'exit_code', None), -2147483648, 4294967295) is not None:
            row['exit_code'] = current.exit_code
        winerror = _integer(getattr(current, 'winerror', None), 0, 65535)
        if winerror is not None:
            row['winerror'] = winerror
        status = getattr(current, 'status_code', None)
        if status is None:
            status = getattr(getattr(current, 'response', None), 'status_code', None)
        if _integer(status, 100, 599) is not None:
            row['http_status'] = status
            reason = 'http' if reason == 'unknown' else reason
        number = getattr(current, 'errno', None)
        system = errno.errorcode.get(number) if type(number) is int else None
        if system in SYSTEM_ERRORS:
            row['system_error'] = system
            reason = 'permission' if system in {'EACCES', 'EPERM', 'EROFS'} else 'storage' if system in {'ENOSPC', 'EDQUOT'} else 'io'
            if system == 'ENAMETOOLONG':
                reason = 'path_too_long'
        elif isinstance(current, PermissionError):
            reason = 'permission'
        elif kind.endswith('Timeout') or kind in {'TimeoutError', 'TimeoutExpired'}:
            reason = 'timeout'
        elif kind in {'GamdlTransportError', 'ConnectionError', 'ConnectError', 'ReadError', 'WriteError', 'ProxyError'}:
            reason = 'network'
        if kind == 'GamdlApiResponseError' and str(current) == 'Apple Music web playback was rejected':
            reason = 'playback_rejected'
        if kind in {'CalledProcessError', 'TimeoutExpired'}:
            row['exit_code'] = getattr(current, 'returncode', None)
        if winerror == 206:
            reason = 'path_too_long'
        rows.append(row)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    if output.get('problem') in {'path_too_long', 'source_missing', 'destination_missing'}:
        reason = output['problem']
    return sanitize_diagnostic({'stage': stage, 'attempt': attempt, 'reason': reason, 'exceptions': rows,
        'quality': quality, 'flac': flac, 'source': source, 'actual': actual, 'limit': limit,
        'license': license_status, 'output': output})
