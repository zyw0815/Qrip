"""System-proxy support: direct-first, proxy fallback.

Windows system-proxy VPNs (Clash etc. in "system proxy" mode) only cover
apps that read the OS proxy settings — aiohttp doesn't by default. This
module probes, once per process: can we reach Qobuz directly? If not, is
there a working system proxy? The winning proxy URL is handed to
streamrip's session factories (PROXY_URL in the vendored client module).

Probe runs on the first QobuzClient.login() (patched below), before any
session is created, so the result is always ready.
"""

import asyncio
from contextvars import ContextVar
import logging
import os
import socket
import ssl
import sys
import urllib.request
from urllib.parse import urlsplit

import aiohttp
import aiohttp.connector
import aiohttp.resolver

import streamrip.client.client as _sr_client
from streamrip.client.qobuz import QobuzClient
from streamrip.utils.ssl_utils import get_aiohttp_connector_kwargs

logger = logging.getLogger(__name__)

# aiohttp switches to aiodns/c-ares whenever aiodns is installed (it is —
# see requirements-build.txt). c-ares reads the adapter DNS config itself
# and sends UDP:53 on its own, bypassing the OS resolver; behind a TUN
# virtual adapter (Clash etc.) that path fails with ARES_ECONNREFUSED
# ("Could not contact DNS servers") while nslookup on the same machine
# resolves fine. Force the threaded resolver so lookups go through
# getaddrinfo — the same path every other app on the box uses (issue #76).
# Patch aiohttp.connector's name, NOT aiohttp.resolver's: connector.py did
# `from .resolver import DefaultResolver` at import time, so it holds its
# own reference and rebinding the resolver module has no effect.
aiohttp.connector.DefaultResolver = aiohttp.resolver.ThreadedResolver

# Probe the host the client actually talks to. play.qobuz.com (the login
# page) and www.qobuz.com (the API) can take different routes under proxy
# rule-splitting, so probing the former proved nothing about the latter —
# the reported failures were all on www.qobuz.com (issue #76).
_PROBE_URL = os.environ.get("QRIP_PROBE_URL", "https://www.qobuz.com/api.json/0.2")
_PROBE_TIMEOUT = 6  # seconds
_detected = False
_proxy: str | None = None
# A search and a login can probe concurrently. Never carry over a failure
# from another task or a previous attempt that selected a cached route.
_login_probes = ContextVar('qobuz_login_probes', default=None)


def _system_proxies() -> list[str]:
    """Proxy URLs from the OS settings (Windows registry / macOS / env)."""
    def urls(raw):
        if not isinstance(raw, dict):
            raise ValueError('invalid_proxy_settings')
        return list(dict.fromkeys(raw[scheme] for scheme in ('https', 'http')
            if isinstance(raw.get(scheme), str) and raw[scheme]))

    failed = False
    try:
        raw = urllib.request.getproxies()
        proxies = urls(raw)
        if urllib.request.proxy_bypass_environment(urlsplit(_PROBE_URL).hostname or '', raw):
            _probe_note('proxy_probe', 'proxy_bypassed')
            logger.info('Qobuz proxy discovery: reason=proxy_bypassed')
            return []
    except Exception:
        proxies, failed = [], True
    # On macOS even an environment dictionary containing only NO_PROXY masks
    # the native settings. Preserve explicit HTTP(S) overrides, but ask the
    # standard library's native reader when no usable proxy was found (#133).
    native = getattr(urllib.request, 'getproxies_macosx_sysconf', None)
    if not proxies and sys.platform == 'darwin' and callable(native):
        try:
            proxies = urls(native())
        except Exception:
            failed = True
    if not proxies:
        reason = 'proxy_discovery_failed' if failed else 'proxy_not_configured'
        _probe_note('proxy_probe', reason)
        logger.warning('Qobuz proxy discovery: reason=%s', reason)
    return proxies


def _probe_note(key, reason, status=None):
    notes = _login_probes.get()
    if notes is not None:
        notes[key] = reason
        notes.pop(key + '_http', None)
        if type(status) is int and 100 <= status <= 599:
            notes[key + '_http'] = status


def _probe_failed(proxy, reason, status=None):
    _probe_note('proxy_probe' if proxy else 'direct_probe', reason, status)
    # Never log raw exceptions or proxy URLs: either can contain credentials.
    logger.warning('Qobuz connectivity probe failed: route=%s reason=%s%s',
        'proxy' if proxy else 'direct', reason,
        f' status={status}' if status is not None else '')
    return False


async def _can_reach(proxy: str | None) -> bool:
    # Use the exact CA policy used by login and the streamrip spoofer. An
    # unavailable OpenSSL default path must not disqualify a working route
    # when the packaged certifi bundle is present (#133).
    try:
        connector_kwargs = get_aiohttp_connector_kwargs(verify_ssl=True)
    except (OSError, ValueError):
        return _probe_failed(proxy, 'tls_configuration')
    connector = None
    try:
        timeout = aiohttp.ClientTimeout(total=_PROBE_TIMEOUT)
        kwargs = {"proxy": proxy} if proxy else {}
        connector = aiohttp.TCPConnector(**connector_kwargs)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector, trust_env=False, **kwargs) as session:
            async with session.get(_PROBE_URL, allow_redirects=False) as resp:
                return True if resp.status < 500 else _probe_failed(proxy, 'http_status', resp.status)
    except aiohttp.ClientConnectorCertificateError:
        return _probe_failed(proxy, 'tls_certificate')
    except (aiohttp.ClientSSLError, ssl.SSLError):
        return _probe_failed(proxy, 'tls_handshake')
    except aiohttp.ClientHttpProxyError as error:
        return _probe_failed(proxy, 'proxy_http', error.status)
    except aiohttp.ClientProxyConnectionError:
        return _probe_failed(proxy, 'proxy_connection')
    except (asyncio.TimeoutError, TimeoutError):
        return _probe_failed(proxy, 'timeout')
    except aiohttp.ClientConnectorError as error:
        return _probe_failed(proxy, 'dns' if isinstance(error.os_error, socket.gaierror) else 'connection')
    except aiohttp.ClientConnectionError:
        return _probe_failed(proxy, 'connection')
    except aiohttp.ClientError:
        return _probe_failed(proxy, 'request')
    except Exception:
        return _probe_failed(proxy, 'other')
    finally:
        if connector is not None and not connector.closed:
            await connector.close()


async def ensure_proxy_detected() -> str | None:
    """Probe for a working route; returns the proxy URL to use (None = direct).

    Only a *successful* probe is cached. A failure deliberately leaves
    _detected unset so the next request probes again — the user may enable
    the system proxy while the app is already running, and the old
    once-per-process cache pinned that first failure for the whole process
    lifetime, making the app work or not purely by launch timing (#76).
    """
    global _detected, _proxy
    if _detected:
        return _proxy

    if await _can_reach(None):
        _detected = True
        return None

    for url in _system_proxies():
        if await _can_reach(url):
            _detected = True
            _proxy = url
            # Keep both session factories in sync: get_session reads
            # client.PROXY_URL; qobuz.py's spoofer imported a snapshot.
            _sr_client.PROXY_URL = url
            import streamrip.client.qobuz as _qobuz

            _qobuz.PROXY_URL = url
            logger.info("Qobuz not reachable directly — using system proxy")
            return url

    logger.warning(
        "Qobuz has no verified route — see route-specific diagnostics; "
        "will probe again on the next request"
    )
    return None


# Patch: probe before the first login so the session factories already
# know whether to use a proxy.
_orig_login = QobuzClient.login


async def _patched_login(self):
    self.login_probes = {}
    marker = _login_probes.set(self.login_probes)
    try:
        return await _login_with_route(self)
    finally:
        _login_probes.reset(marker)


def forget_route(client):
    """Drop the failed route only if another request hasn't already changed it."""
    global _detected, _proxy
    if not _detected or getattr(client, 'login_route', None) != ('system_proxy' if _proxy else 'direct'):
        return
    import streamrip.client.qobuz as _qobuz
    _detected = False
    _proxy = _sr_client.PROXY_URL = _qobuz.PROXY_URL = None


async def _login_with_route(self):
    global _detected, _proxy
    await ensure_proxy_detected()
    self.login_route = 'system_proxy' if _proxy else 'direct' if _detected else 'unverified'
    self.login_proxy_fallback = False
    try:
        return await _orig_login(self)
    except (aiohttp.ClientResponseError, aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch):
        # A service response or a failed certificate is not a dropped connection.
        raise
    except (aiohttp.ClientError, TimeoutError):
        # A reachability probe can pass while the real authenticated
        # request is reset. Retry through an OS proxy once in that case;
        # never retry rejected credentials or other application errors (#84).
        session = getattr(self, "session", None)
        if session is not None and not session.closed:
            await session.close()
        if _proxy is not None:
            forget_route(self)
            raise
        for url in _system_proxies():
            if not await _can_reach(url):
                continue
            _proxy = url
            _detected = True
            _sr_client.PROXY_URL = url
            import streamrip.client.qobuz as _qobuz
            _qobuz.PROXY_URL = url
            logger.info("Direct Qobuz login failed — retrying with the system proxy")
            self.login_route = 'system_proxy'
            self.login_proxy_fallback = True
            try:
                return await _orig_login(self)
            except (aiohttp.ClientConnectionError, TimeoutError):
                forget_route(self)
                raise
        _detected = False
        raise


QobuzClient.login = _patched_login
