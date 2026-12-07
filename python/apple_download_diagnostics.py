"""Bounded structural download diagnostics, never raw exception text (#120)."""
import errno

STAGES = {'catalog', 'selection', 'transfer', 'muxing', 'tagging', 'lyrics', 'artwork',
    'verification', 'conversion', 'publication', 'output', 'unknown'}
ALIASES = {'resolving': 'catalog', 'downloading': 'transfer', 'verifying': 'verification',
    'original': 'verification', 'converting': 'conversion'}
REASONS = {'permission', 'storage', 'io', 'timeout', 'network', 'http', 'playback_rejected', 'unknown'}
EXCEPTIONS = {'AppleMusicError', 'GamdlApiError', 'GamdlApiResponseError', 'GamdlAuthenticationError',
    'GamdlTransportError', 'GamdlRateLimitError', 'StreamNotAvailableError', 'StreamManifestError', 'StreamError',
    'DrmError', 'DrmLicenseError', 'DrmConfigurationError', 'DrmMetadataError',
    'TagResolutionError', 'DownloadFinalizationError', 'HTTPStatusError', 'HTTPError',
    'ConnectError', 'ReadError', 'WriteError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout',
    'PoolTimeout', 'RemoteProtocolError', 'ProxyError', 'TimeoutError', 'ConnectionError',
    'PermissionError', 'FileNotFoundError', 'FileExistsError', 'OSError', 'RuntimeError',
    'ValueError', 'TypeError', 'KeyError', 'ImportError', 'ModuleNotFoundError',
    'CalledProcessError', 'TimeoutExpired', 'UnknownError'}
SYSTEM_ERRORS = {'EACCES', 'EPERM', 'EROFS', 'ENOSPC', 'EDQUOT', 'EIO', 'ENOENT', 'EEXIST', 'EBUSY'}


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
    license_status = value.get('license')
    if isinstance(license_status, dict):
        safe = {key: number for key, low, high in (('http_status', 100, 599), ('apple_status', -2147483648, 2147483647))
            if (number := _integer(license_status.get(key), low, high)) is not None}
        if safe:
            result['license'] = safe
    return result


def download_diagnostic(error, *, stage='unknown', attempt=1, quality=None, flac=None,
        source=None, actual=None, limit=None, license_status=None):
    rows, seen, current, reason = [], set(), error, 'unknown'
    for _ in range(4):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        kind = type(current).__name__
        row = {'type': kind if kind in EXCEPTIONS else 'UnknownError'}
        if _integer(getattr(current, 'exit_code', None), -2147483648, 4294967295) is not None:
            row['exit_code'] = current.exit_code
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
        rows.append(row)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return sanitize_diagnostic({'stage': stage, 'attempt': attempt, 'reason': reason, 'exceptions': rows,
        'quality': quality, 'flac': flac, 'source': source, 'actual': actual, 'limit': limit, 'license': license_status})
