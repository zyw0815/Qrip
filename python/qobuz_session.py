"""One Qobuz account per backend. Verification is isolated from the live config (#159)."""
import asyncio
import copy
import json
import os
from pathlib import Path
import socket
import ssl
import tempfile
import time

import aiohttp
from fastapi import HTTPException
from streamrip.exceptions import (AuthenticationError, IneligibleError, InvalidAppIdError,
                                  InvalidAppSecretError, MissingCredentialsError)

LOGIN_TIMEOUT = 45
RESTORE_DELAYS = (5, 20)
HISTORY_LIMIT = 16
# The code describes the failed step, never the user's entitlement or a vendor's intent.
HTTP_STATUS = {
    'credentials_rejected': 401, 'access_denied': 403, 'entitlement_unavailable': 403,
    'check_rejected': 403, 'rate_limited': 429, 'service_unavailable': 503,
    'client_unavailable': 502, 'invalid_response': 502, 'authentication_failed': 502,
    'timeout': 504, 'dns': 502, 'tls': 502, 'connection': 502, 'proxy': 502,
    'storage_failed': 500, 'saved_invalid': 422, 'no_saved_session': 409,
    'user_id_required': 422, 'invalid_input': 422, 'busy': 409, 'cancelled': 409,
}
TRANSIENT = {'connection', 'dns', 'timeout', 'proxy', 'service_unavailable'}
CODES = {'qobuz_' + name for name in HTTP_STATUS} | {'qobuz_connected'}
STAGES = {'input', 'saved_session', 'network', 'client_init', 'user_login', 'entitlement',
          'client_check', 'storage', 'complete'}
OPERATIONS = {'popup', 'token', 'restore', 'request'}
ROUTES = {'direct', 'system_proxy', 'unverified'}


PROBE_REASONS = {
    'tls_configuration', 'tls_certificate', 'tls_handshake', 'proxy_http', 'proxy_connection',
    'timeout', 'dns', 'connection', 'request', 'other',
    'http_status', 'proxy_bypassed', 'proxy_discovery_failed', 'proxy_not_configured',
}


def _allowed(value, choices):
    return isinstance(value, str) and value in choices


def _status(value):
    return value if type(value) is int and 100 <= value <= 599 else None


def _probes(value):
    result = {}
    if isinstance(value, dict):
        for key in ('direct_probe', 'proxy_probe'):
            if _allowed(value.get(key), PROBE_REASONS):
                result[key] = value[key]
                if status := _status(value.get(key + '_http')):
                    result[key + '_http'] = status
    return result


def sanitize(value):
    if not isinstance(value, dict):
        return None
    result = {'schema_version': 1}
    for key, allowed in [('stage', STAGES), ('operation', OPERATIONS), ('code', CODES),
                         ('outcome', {'success', 'failed'})]:
        if not _allowed(value.get(key), allowed):
            return None
        result[key] = value[key]
    result.update(_probes(value))
    if _allowed(value.get('route'), ROUTES):
        result['route'] = value['route']
    for key in ('automatic', 'retryable', 'proxy_fallback'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    for key, low, high in [('upstream_http_status', 100, 599), ('local_http_status', 100, 599),
                           ('attempt', 1, 4), ('duration_ms', 0, 3600000), ('timestamp_ms', 0, 2**53 - 1),
                           ('retry_delay_s', 0, 300)]:
        n = value.get(key)
        if type(n) is int and low <= n <= high:
            result[key] = n
    return result


def classify_failure(client, exc):
    stage = getattr(client, 'login_stage', None)
    stage = stage if _allowed(stage, STAGES) else 'network'
    status = _status(getattr(exc, 'status', None)) or _status(getattr(client, 'login_http_status', None))
    if isinstance(exc, InvalidAppSecretError):
        stage = 'client_check'
        statuses = [n for n in getattr(client, 'login_check_statuses', ()) if _status(n)]
        # A single denied request is not a failed sign-in. Only classify here
        # after the entire existing client check has failed.
        status = next((n for n in (403, 401, 429, 503, 502, 504, 500, 400) if n in statuses), statuses[0] if statuses else status)
    if isinstance(exc, (aiohttp.ClientConnectorCertificateError, aiohttp.ClientSSLError,
                        aiohttp.ServerFingerprintMismatch, ssl.SSLError)):
        reason = 'tls'
    elif isinstance(exc, (aiohttp.ClientProxyConnectionError, aiohttp.ClientHttpProxyError)):
        reason = 'proxy'
    elif isinstance(exc, TimeoutError):
        reason = 'timeout'
    elif isinstance(exc, socket.gaierror) or isinstance(getattr(exc, 'os_error', None), socket.gaierror):
        reason = 'dns'
    elif isinstance(exc, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, ConnectionError)):
        reason = 'connection'
    elif status == 429:
        reason = 'rate_limited'
    elif status and status >= 500:
        reason = 'service_unavailable'
    elif status in (401, 403) and stage == 'client_check':
        reason = 'check_rejected'
    elif status == 403:
        reason = 'access_denied'
    elif isinstance(exc, AuthenticationError) or (status == 401 and stage == 'user_login'):
        reason = 'credentials_rejected'
    elif isinstance(exc, IneligibleError):
        stage, reason = 'entitlement', 'entitlement_unavailable'
    elif isinstance(exc, MissingCredentialsError):
        stage, reason = 'input', 'user_id_required'
    elif isinstance(exc, (InvalidAppIdError, InvalidAppSecretError)) or stage == 'client_init':
        reason = 'client_unavailable'
    elif isinstance(exc, (aiohttp.ContentTypeError, KeyError, ValueError, TypeError, AssertionError)):
        reason = 'invalid_response'
    else:
        reason = 'authentication_failed'
    return stage, reason, status


class QobuzSession:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.events = []
        self.failure = None
        self.saved = self.recovery_required = self.started = False
        self.state = 'not_needed'
        self.auto_task = self.manual_task = None
        self.epoch = 0
        try:
            if self.path and not self.path.is_symlink() and self.path.stat().st_size <= 65536:
                rows = json.loads(self.path.read_text(encoding='utf-8'))
                if isinstance(rows, list):
                    self.events = [safe for row in rows[-HISTORY_LIMIT:] if (safe := sanitize(row))]
        except (OSError, ValueError, RecursionError):
            pass

    def _record(self, **fields):
        event = sanitize({'timestamp_ms': int(time.time() * 1000), **fields})
        if not event:
            return None
        self.events = (self.events + [event])[-HISTORY_LIMIT:]
        temporary = None
        try:
            if self.path and not self.path.is_symlink():
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                        prefix='.qobuz-session-', delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(self.events, output)
                os.replace(temporary, self.path)
        except OSError:
            pass  # Diagnostics must never block authentication.
        finally:
            if temporary:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        return event

    def snapshot(self):
        return {'schema_version': 1, 'qobuz_session': sanitize(self.failure),
                'events': [safe for row in self.events if (safe := sanitize(row))]}

    def status(self):
        result = {'saved_session': self.saved, 'restore_state': self.state}
        if self.recovery_required:
            result['session_recovery_required'] = True
        if self.failure:
            result['login_diagnostic'] = sanitize(self.failure)
        return result

    def _failed(self, operation, stage, reason, *, upstream=None, automatic=False, attempt=1, **fields):
        local = HTTP_STATUS[reason]
        retry = reason in TRANSIENT
        delay = RESTORE_DELAYS[attempt - 1] if automatic and retry and attempt <= len(RESTORE_DELAYS) else None
        item = self._record(operation=operation, stage=stage, code='qobuz_' + reason, outcome='failed',
            upstream_http_status=upstream, local_http_status=None if automatic or operation == 'request' else local,
            retryable=retry, automatic=automatic, attempt=attempt, retry_delay_s=delay, **fields)
        self.failure = item
        if operation == 'restore':
            self.state = 'retry_wait' if delay is not None else 'failed'
        return HTTPException(local, {'code': item['code'], 'qobuz_session': item})

    def load(self, valid, *, invalid=False):
        self.saved = valid
        if invalid:
            self._failed('restore', 'saved_session', 'saved_invalid', automatic=True)
        elif valid:
            self.state = 'not_started'

    async def stop(self):
        self.epoch += 1
        task = self.auto_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.state in ('restoring', 'retry_wait', 'not_started'):
            self.state = 'failed' if self.saved else 'not_needed'

    async def restore(self):
        import auth
        if not self.saved or self.started or auth._logged_in:
            return
        if auth._DEV_MODE or not os.environ.get('QRIP_API_TOKEN'):
            self.state = 'not_needed'
            return
        self.started = True
        if not auth.get_config().session.qobuz.use_auth_token:
            self._failed('restore', 'saved_session', 'saved_invalid', automatic=True)
            return  # Never replay a legacy password.
        self.auto_task = asyncio.current_task()
        try:
            for attempt in range(1, len(RESTORE_DELAYS) + 2):
                try:
                    await self._attempt('restore', automatic=True, attempt=attempt)
                    return
                except HTTPException as error:
                    delay = error.detail.get('qobuz_session', {}).get('retry_delay_s')
                    if delay is None:
                        return
                    await asyncio.sleep(delay)
        finally:
            self.auto_task = None

    async def manual(self, operation, user_id='', token=''):
        if self.manual_task:
            raise HTTPException(409, {'code': 'qobuz_busy'})
        self.started = True
        import auth
        self.manual_task = asyncio.current_task()
        ticket = self.epoch + 1
        try:
            await self.stop()
            # Cancelling a running restore yields to logout. Do not reload
            # the old session or commit a new one across that boundary.
            if ticket != self.epoch or self is not auth._qobuz_session or auth._config is None:
                raise HTTPException(409, {'code': 'qobuz_cancelled'})
            return await self._attempt(operation, user_id, token)
        finally:
            self.manual_task = None

    async def _attempt(self, operation, user_id='', token='', *, automatic=False, attempt=1):
        import auth
        from streamrip.client.qobuz import QobuzClient
        revision, start = self.epoch, time.monotonic()
        candidate = copy.deepcopy(auth.get_config())
        credentials = candidate.session.qobuz
        if operation == 'restore':
            if not self.saved or not credentials.use_auth_token:
                raise self._failed(operation, 'saved_session', 'no_saved_session', automatic=automatic)
            self.state = 'restoring'
        else:
            credentials.email_or_userid = user_id.strip()
            credentials.password_or_token = token.strip()
            credentials.use_auth_token = True
        client = QobuzClient(candidate)
        def current():
            if revision != self.epoch or self is not auth._qobuz_session or auth._config is None:
                raise HTTPException(409, {'code': 'qobuz_cancelled'})
        def info():
            return dict(automatic=automatic, attempt=attempt, duration_ms=int((time.monotonic() - start) * 1000),
                route=getattr(client, 'login_route', None), proxy_fallback=getattr(client, 'login_proxy_fallback', None),
                **_probes(getattr(client, 'login_probes', None)))
        try:
            if not credentials.email_or_userid:
                raise self._failed(operation, 'input', 'user_id_required')
            if not credentials.password_or_token or not all(s.isprintable() for s in
                    (credentials.email_or_userid, credentials.password_or_token)):
                raise self._failed(operation, 'input', 'invalid_input')
            try:
                async with asyncio.timeout(LOGIN_TIMEOUT):
                    await client.login()
            except Exception as error:
                current()
                stage, reason, status = classify_failure(client, error)
                raise self._failed(operation, stage, reason, upstream=status, **info()) from None
        finally:
            await auth.close_client(client)
        # No awaits between the ownership check, atomic write and publication.
        current()
        try:
            auth._commit_qobuz(candidate, getattr(client, 'account_email', ''), save=operation != 'restore')
        except OSError:
            raise self._failed(operation, 'storage', 'storage_failed', **info()) from None
        self.epoch += 1
        self.failure = None
        self.saved, self.recovery_required, self.state = True, False, 'complete'
        self._record(operation=operation, stage='complete', outcome='success', code='qobuz_connected', **info())
        return {'status': 'ok'}

    async def login_for_request(self, client):
        """Only a definitive account rejection invalidates an already active account."""
        import auth
        if self.recovery_required and not auth._logged_in:
            raise HTTPException(401, {'code': 'qobuz_credentials_rejected'})
        revision = self.epoch
        start = time.monotonic()
        try:
            async with asyncio.timeout(LOGIN_TIMEOUT):
                await client.login()
        except Exception as error:
            if revision == self.epoch and self is auth._qobuz_session and auth._logged_in:
                stage, reason, status = classify_failure(client, error)
                if reason == 'credentials_rejected' and stage == 'user_login':
                    auth._logged_in = False
                    self.state, self.recovery_required = 'failed', True
                self._failed('request', stage, reason, upstream=status, route=getattr(client, 'login_route', None),
                    duration_ms=int((time.monotonic() - start) * 1000),
                    proxy_fallback=getattr(client, 'login_proxy_fallback', None),
                    **_probes(getattr(client, 'login_probes', None)))
            raise
