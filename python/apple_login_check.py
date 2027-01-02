"""Optional Apple sign-in transport comparison (#158, #159).

Only run on an explicit desktop request. These are direct TLS handshakes,
not a replay of the native login. No account or HTTP payload is sent.
"""
import asyncio
import json
import socket
import ssl
import time

from fastapi import HTTPException

from apple_login_ca import CA_SHA256, WINDOWS_CA_SHA256, GUEST_SCRIPT, candidate, update_script

_HOSTS = ('idmsa', 'gsa')
_RESULTS = {'ok', 'dns', 'timeout', 'certificate', 'tls', 'connection', 'unavailable'}
_last = None
_flight = None
_update = None

# X509_V_ERR_* numbers, not localized messages, certificate subjects or URLs.
_REASONS = {2: 'issuer', 20: 'issuer', 21: 'issuer', 18: 'self_signed', 19: 'untrusted_root',
            9: 'not_yet_valid', 10: 'expired', 23: 'revoked', 62: 'hostname', 64: 'hostname'}


def _factory(kind):
    if kind == 'lima':
        from apple_runtime import RUNTIME_CA_SHA256
        return RUNTIME_CA_SHA256
    if kind == 'wsl2':
        from windows_runtime_assets import CA_SHA256 as windows_ca
        return windows_ca


def _desktop_context():
    pem = candidate()
    if pem is None:
        raise ValueError('unverified_ca')
    return ssl.create_default_context(cadata=pem.decode('ascii'))


def _replacement(runtime, kind):
    if kind == 'wsl2':
        resources = getattr(runtime, 'resources', None)
        return candidate(resources) if resources is not None else None
    return candidate()


async def _host(host):
    try:
        context = await asyncio.to_thread(_desktop_context)
    except (OSError, ValueError):
        return 'unavailable'
    try:
        async with asyncio.timeout(6):
            _, writer = await asyncio.open_connection(host, 443, ssl=context, server_hostname=host)
            writer.close()
            return 'ok'
    except ssl.SSLCertVerificationError as exc:
        code = getattr(exc, 'verify_code', None)
        return ('certificate', code) if type(code) is int else 'certificate'
    except ssl.SSLError:
        return 'tls'
    except socket.gaierror:
        return 'dns'
    except TimeoutError:
        return 'timeout'
    except OSError:
        return 'connection'


async def _guest(runtime, script=GUEST_SCRIPT):
    # Never call prepare/start for diagnostics. The Windows keepalive belongs
    # to this process; wsl --exec without it could boot a stopped distribution.
    if runtime._state.get('state') != 'ready':
        return 'unavailable', {}
    base = '/var/lib/qrip-wrapper'
    args = ('/usr/bin/python3', '-I', '-')
    params = dict(input=script, timeout=12)
    if hasattr(runtime, 'wsl'):
        keepalive = runtime.wsl._keepalive
        if not runtime._owned_running or keepalive is None or keepalive.poll() is not None:
            return 'unavailable', {}
        kind = 'wsl2'
        raw = await runtime._file(runtime.wsl.run, *args, base + '/rootfs/etc/ssl/certs/ca-certificates.crt', **params)
    else:
        config = runtime._lima()
        if not config or not (runtime._managed_record(config) or {}).get('bootstrap_complete'):
            return 'unavailable', {}
        kind = 'lima'
        raw = await runtime._command('shell', config[2], *args, base + '/etc/ssl/certs/ca-certificates.crt', **params)
    data = json.loads(raw) if isinstance(raw, str) and len(raw) <= 2048 else {}
    return kind, data if isinstance(data, dict) else {}


def _safe(value):
    return value if isinstance(value, str) and value in _RESULTS else 'unavailable'


def _pair(values, codes):
    statuses, errors = {}, {}
    for key in _HOSTS:
        value = values.get(key)
        code = codes.get(key) if isinstance(codes, dict) else None
        if isinstance(value, tuple):
            value, code = value
        statuses[key] = _safe(value)
        if statuses[key] == 'certificate':
            errors[key] = _REASONS.get(code, 'other') if type(code) is int else 'other'
    return statuses, errors


def _eligible(report):
    if report.get('clock_differs') is not False or set(report['desktop'].values()) != {'ok'}:
        return False
    if report['ca_status'] == 'missing':
        return set(report['guest'].values()) == {'unavailable'}
    errors = report['certificate_errors']['guest']
    return (report['ca_status'] == 'factory' and bool(errors) and set(errors.values()) <= {'issuer', 'untrusted_root'}
            and set(report['guest'].values()) <= {'ok', 'certificate'})


async def _compare(runtime):
    global _last
    *desktop, guest = await asyncio.gather(*(_host(key + '.apple.com') for key in _HOSTS),
                                           _guest(runtime), return_exceptions=True)
    kind, data = guest if isinstance(guest, tuple) else ('unavailable', {})
    now = time.time()
    host, host_errors = _pair(dict(zip(_HOSTS, desktop)), {})
    vm, vm_errors = _pair(data, data.get('errors'))
    digest = data.get('ca')
    state = 'unavailable'
    if kind != 'unavailable' and isinstance(digest, str):
        current = WINDOWS_CA_SHA256 if kind == 'wsl2' else CA_SHA256
        state = {current: 'current', _factory(kind): 'factory', 'missing': 'missing'}.get(digest, 'unknown')
    report = {'schema_version': 1, 'timestamp_ms': int(now * 1000), 'guest_kind': kind,
              'desktop': host, 'guest': vm, 'ca_status': state,
              'certificate_errors': {'desktop': host_errors, 'guest': vm_errors}}
    if type(data.get('clock')) is int:
        report['clock_differs'] = abs(data['clock'] - int(now)) > 300
    if _eligible(report):
        report['ca_update'] = 'available' if await asyncio.to_thread(_replacement, runtime, kind) else 'unverified'
    _last = report
    return report


def latest():
    return _last


def _active(task):
    return task is not None and not task.done()


def _busy():
    raise HTTPException(409, {'code': 'session_busy'})


async def run(runtime):
    global _flight
    if _active(_update):
        _busy()
    if not _active(_flight):
        _flight = asyncio.create_task(_compare(runtime))
    return await asyncio.shield(_flight)


async def _refresh(runtime):
    global _last
    import apple_integration as sessions

    def idle():
        if (sessions._manual_pending or sessions._pending_account is not None or sessions._logout_pending()
                or _active(sessions._restore_task) or _active(getattr(runtime, '_prepare_task', None))):
            _busy()
        sessions.ensure_idle()

    # Same order as runtime management. Don't queue an update behind a sign-in
    # or cancel an in-flight restore just to refresh the CA file.
    if sessions._session_lock.locked() or runtime._lock.locked():
        _busy()
    async with sessions._session_lock, runtime._lock:
        idle()
        before = await _compare(runtime)
        outcome = 'blocked'
        report = before
        if before.get('ca_update') == 'available':
            pem = await asyncio.to_thread(_replacement, runtime, before['guest_kind'])
            idle()
            outcome = 'unverified'
            if pem is not None:
                expected = 'missing' if before['ca_status'] == 'missing' else _factory(before['guest_kind'])
                try:
                    script = update_script(pem, expected, windows=before['guest_kind'] == 'wsl2')
                    kind, result = await _guest(runtime, script)
                except Exception:
                    kind, result = 'unavailable', {}
                # A timeout can occur after the atomic rename. Never infer
                # success from a command exit code or from a stale probe.
                report = await _compare(runtime)
                confirmed = (kind == before['guest_kind'] == report['guest_kind']
                             and result.get('updated') is True and report['ca_status'] == 'current')
                outcome = 'updated' if confirmed else 'failed'
                if result.get('updated') is False and kind == before['guest_kind']:
                    if result.get('rejected') == 'certificate':
                        outcome = 'not_trusted'
                    elif result.get('rejected') == 'transport':
                        outcome = 'unreachable'
        _last = {**report, 'ca_update': outcome, 'previous_ca_status': before['ca_status'],
                 'previous_guest_errors': before['certificate_errors']['guest']}
        return _last


async def update(runtime):
    global _update
    if _active(_flight) or _active(_update):
        _busy()
    _update = asyncio.create_task(_refresh(runtime))
    return await asyncio.shield(_update)
