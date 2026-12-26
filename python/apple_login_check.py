"""Optional Apple sign-in transport comparison (#158, #159).

Only run on an explicit desktop request. These are direct TLS handshakes,
not a replay of the native login. No account or HTTP payload is sent.
"""
import asyncio
import json
import socket
import ssl
import time

import certifi

_HOSTS = ('idmsa', 'gsa')
_RESULTS = {'ok', 'dns', 'timeout', 'certificate', 'tls', 'connection', 'unavailable'}
_last = None
_flight = None

# The guest's default root store can differ from the one staged for the
# worker. Use that staged CA file, never a relaxed verification policy.
GUEST_SCRIPT = b'''import json, socket, ssl, sys, time

def probe(ctx, host):
    try:
        with socket.create_connection((host, 443), timeout=3) as sock:
            with ctx.wrap_socket(sock, server_hostname=host):
                return "ok"
    except ssl.SSLCertVerificationError:
        return "certificate"
    except ssl.SSLError:
        return "tls"
    except socket.gaierror:
        return "dns"
    except (socket.timeout, TimeoutError):
        return "timeout"
    except OSError:
        return "connection"

ctx = ssl.create_default_context(cafile=sys.argv[1])
result = {k: probe(ctx, k + ".apple.com") for k in ("idmsa", "gsa")}
result["clock"] = int(time.time())
print(json.dumps(result))
'''


async def _host(host):
    try:
        context = await asyncio.to_thread(ssl.create_default_context, cafile=certifi.where())
    except (OSError, ValueError):
        return 'unavailable'
    try:
        async with asyncio.timeout(6):
            _, writer = await asyncio.open_connection(host, 443, ssl=context, server_hostname=host)
            writer.close()
            return 'ok'
    except ssl.SSLCertVerificationError:
        return 'certificate'
    except ssl.SSLError:
        return 'tls'
    except socket.gaierror:
        return 'dns'
    except TimeoutError:
        return 'timeout'
    except OSError:
        return 'connection'


async def _guest(runtime):
    # Never call prepare/start for diagnostics. The Windows keepalive belongs
    # to this process; wsl --exec without it could boot a stopped distribution.
    if runtime._state.get('state') != 'ready':
        return 'unavailable', {}
    base = '/var/lib/qrip-wrapper'
    args = ('/usr/bin/python3', '-I', '-')
    params = dict(input=GUEST_SCRIPT, timeout=10)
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


async def _compare(runtime):
    global _last
    *desktop, guest = await asyncio.gather(*(_host(key + '.apple.com') for key in _HOSTS),
                                           _guest(runtime), return_exceptions=True)
    kind, data = guest if isinstance(guest, tuple) else ('unavailable', {})
    now = time.time()
    report = {'schema_version': 1, 'timestamp_ms': int(now * 1000), 'guest_kind': kind,
              'desktop': {key: _safe(status) for key, status in zip(_HOSTS, desktop)},
              'guest': {key: _safe(data.get(key)) for key in _HOSTS}}
    if type(data.get('clock')) is int:
        report['clock_differs'] = abs(data['clock'] - int(now)) > 300
    _last = report
    return report


def latest():
    return _last


async def run(runtime):
    global _flight
    if _flight is None or _flight.done():
        _flight = asyncio.create_task(_compare(runtime))
    return await asyncio.shield(_flight)
