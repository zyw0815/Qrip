"""Apple session endpoints for the common desktop API (#101).

Secrets stay in the request/session or Wrapper's private runtime. Only a
confirmed display name is saved by Qrip, never in diagnostics or errors.
"""
import asyncio
from contextlib import asynccontextmanager
import os
import time
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from apple_music import AppleMusicError, public_error
import apple_session_diagnostics as session_diagnostics
import apple_session_lifecycle as session_lifecycle
from apple_service_health import session_fields
from macos_runtime_support import RESTORE_TRANSIENT, RESTORE_TERMINAL

router = APIRouter()
_session_lock = asyncio.Lock()
_manual_pending = False
_pending_account = None  # (challenge id, display name); never persist a pending login.
_restore_attempted = False
_restore_task = None
_restore_disabled = False
_restore_state = {"state": "not_started"}
_restore_retry_handle = None
_restore_retry_step = 0
_RESTORE_COOLDOWNS = (30, 60, 120, 300)
_RESTORE_TIMEOUT = 180
_RESTORE_ATTEMPT_TIMEOUT = 45
_RESTORE_PREPARE_TIMEOUT = 3600
_RESTORE_DELAYS = (2, 5, 10)
_RESTORE_TRANSIENT = {"runtime_unavailable", "wrapper_unavailable", "runtime_health_failed",
    "runtime_start_failed", "connection_failed", "session_restore_timeout", "downloads_active"} | RESTORE_TRANSIENT
_RESTORE_AUTH = {"session_expired", "verification_required", "authentication_failed", "not_authenticated", "no_saved_session", "subscription_required"}
_RESTORE_CODES = _RESTORE_TRANSIENT | _RESTORE_AUTH | {"apple_package_required", "runtime_bundle_required",
    "runtime_launcher_required", "bundled_runtime_invalid", "invalid_runtime_bundle", "system_not_supported",
    "dependencies_missing", "downloads_active", "account_changing"} | RESTORE_TERMINAL


def _set_restore(state, code=None):
    global _restore_state
    _restore_state = {"state": state, **({"code": code} if code else {})}
    session_lifecycle.record('restore_state_changed', restore_state=state, code=code)


def apple_restore_status(*, authenticated=False, session_recovery_required=False):
    """Available on the first auth poll; no runtime/network work here (#104)."""
    saved = not _restore_disabled and _has_saved_login()
    if session_recovery_required:
        return {'state': 'failed', 'code': 'session_restore_required', 'saved_session': saved}
    if authenticated:
        state = {"state": "complete"}
    elif not saved or not os.environ.get("QRIP_API_TOKEN"):
        state = {"state": "not_needed"}
    else:
        state = dict(_restore_state)
    if saved and not authenticated and _restore_retry_handle is not None:
        state["retry_pending"] = True
    return {**state, "saved_session": saved}


def get_provider():
    from apple_provider import get_apple_provider
    return get_apple_provider()


def wrapper_url():
    from apple_runtime import get_runtime
    return get_runtime().url


def ensure_idle(*, restoring=False):
    from apple_runtime import _runtime as runtime
    if getattr(getattr(runtime, '_rebuilder', None), 'active', False):
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        if task is None or task is not runtime._prepare_task:
            raise HTTPException(409, {'code': 'runtime_rebuild_busy', 'message': 'Wait for environment replacement to finish.'})
    import download
    waiting = [row for row in download._download_queue
               if row.get("source") == "apple_music" and row.get("status") == "queued"]
    # Manual pauses can coexist with a service hold. Restoring the original
    # account cannot start these jobs; login and logout are still forbidden.
    held = restoring and waiting and all(row.get("paused") for row in waiting) and (
        any(row.get("service_hold") for row in waiting) or get_provider().status().get("session_recovery_required"))
    if any(row.get("source") == "apple_music" for row in download._downloading.values()) or (waiting and not held):
        raise HTTPException(409, {"code": "downloads_active", "message": "Finish or cancel Apple Music downloads first."})


def safe_http_error(error):
    safe = public_error(error)
    diagnostic = session_diagnostics.sanitize(getattr(error, 'session_diagnostic', None))
    if diagnostic:
        safe['session_diagnostic'] = diagnostic
        if safe['code'] == 'operation_failed' and diagnostic['code'] == 'session_connect_failed':
            safe['code'] = 'session_connect_failed'
            safe['message'] = 'The existing Apple Music session could not be connected.'
    status = {"not_authenticated": 401, "authentication_failed": 401, "session_expired": 401,
              "session_rate_limited": 429, "session_busy": 409, "no_saved_session": 404,
              "subscription_required": 403, "invalid_url": 400,
              "unsupported_url": 400, "dependencies_missing": 503}.get(safe["code"], 502)
    return HTTPException(status, safe)


async def wrapper_request(method, path, payload=None, *, diagnostic=None):
    from gamdl.api.wrapper import WrapperApi
    from apple_worker import install_client, WorkerBusyTimeout
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        try:
            url = wrapper_url()
            if diagnostic is not None:
                # A successful GET must not look like the response to a later
                # timed-out POST, or to a failed identity check.
                diagnostic.pop('http_status', None)
                diagnostic['stage'] = 'runtime_identity'
                diagnostic['request_step'] = {'/session': 'session_status', '/session/login': 'login',
                    '/session/challenge': 'challenge', '/session/restore': 'restore'}.get(path)
            # Validate protocol identity before sending any password (#100).
            info = await client.get(url + "/info", timeout=8)
            info.raise_for_status()
            WrapperApi.validate_info(info.json())
            install_client(client, url)
            if diagnostic is not None:
                diagnostic['stage'] = 'request'
            response = await client.request(method, url + path,
                **({"json": payload} if payload is not None else {}), timeout=180)
            if diagnostic is not None:
                diagnostic['http_status'] = response.status_code
            if method == 'GET' and path == '/session/challenge' and response.status_code == 404:
                missing = response.json()
                detail = missing.get('error') if isinstance(missing, dict) else None
                if isinstance(detail, dict) and detail.get('code') == 'no_pending_challenge':
                    return 200, {'pending': False}
            if response.status_code not in (200, 202):
                try:
                    failure = response.json()
                except ValueError:
                    failure = {}
                detail = failure.get('error') if isinstance(failure, dict) else None
                native = detail.get('code') if isinstance(detail, dict) else None
                native = native if isinstance(native, str) else None
                # Cancelling a challenge that has expired is already complete.
                if (path == '/session/challenge' and payload is not None and payload.get('code') == ''
                        and native in ('invalid_challenge', 'no_pending_challenge', 'challenge_expired')):
                    return 200, {'state': 'logged_out'}
                code = session_diagnostics.response_failure(response.status_code, failure,
                    diagnostic if diagnostic is not None else {})
                if path == '/session/restore':
                    if native in ('session_expired', 'authentication_required') and response.status_code in (401, 403):
                        if diagnostic is not None:
                            diagnostic['retryable'] = False
                        code = 'session_expired' if native == 'session_expired' else 'not_authenticated'
                    elif native in _RESTORE_AUTH:
                        code = native
                    elif response.status_code in (401, 403):
                        code = 'authentication_failed'
                    elif (not diagnostic or diagnostic.get('automatic')) and response.status_code >= 500 and (
                            code in ('session_busy', 'session_service_failed')):
                        code = 'runtime_unavailable'
                if diagnostic is None and path != '/session/restore' and code != 'invalid_challenge':
                    code = 'authentication_failed' if path in ('/session/login', '/session/challenge') else 'wrapper_request_failed'
                raise AppleMusicError(code, 'The sign-in operation failed. See the safe diagnostic details.')
            raw = response.json()
            if diagnostic is not None and not isinstance(raw, dict):
                raise ValueError('Invalid sign-in response')
            if response.status_code == 202 and path in ('/session/login', '/session/challenge'):
                challenge = raw.get('challenge_id')
                if not isinstance(challenge, str) or not 1 <= len(challenge) <= 128 or not challenge.strip():
                    raise AppleMusicError('session_invalid_response', 'Missing verification request.')
            if (response.status_code == 200 and method == 'POST'
                    and (path == '/session/login' or (path == '/session/challenge' and payload and payload.get('code')))
                    and 'state' in raw and raw['state'] != 'authenticated'):
                raise AppleMusicError('session_invalid_response', 'Sign-in did not return an authenticated session.')
            safe = {key: raw[key] for key in (
                "state", "storefront", "status", "kind", "challenge_id", "operation_count", "operations"
            ) if key in raw}
            return response.status_code, safe
        except AppleMusicError:
            raise
        except Exception as error:
            if diagnostic is not None:
                if isinstance(error, WorkerBusyTimeout):
                    code = 'session_busy'
                elif isinstance(error, httpx.TimeoutException):
                    code = 'session_timeout'
                elif isinstance(error, httpx.TransportError):
                    code = 'session_transport_failed'
                elif isinstance(error, httpx.HTTPStatusError):
                    diagnostic['http_status'] = error.response.status_code
                    code = 'session_service_failed'
                else:
                    code = 'session_invalid_response'
                # Retain a bounded structural chain, never request/response text.
                raise AppleMusicError(code, 'The sign-in service could not complete this step.') from error
            raise AppleMusicError("runtime_unavailable", "The Apple Music runtime is not ready.") from None


async def _connect(diagnostic=None):
    global _restore_disabled, _restore_retry_step
    provider = get_provider()
    await provider.connect_wrapper(wrapper_url(), **({'diagnostic': diagnostic} if diagnostic is not None else {}))
    from apple_runtime import get_runtime
    rebuilder = getattr(get_runtime(), '_rebuilder', None)
    if rebuilder:
        rebuilder.complete_login()
    from auth import renew_catalog, set_apple_setting
    renew_catalog("apple_music")
    set_apple_setting("apple_connected", True)
    _restore_disabled = False
    _cancel_restore_retry()
    _restore_retry_step = 0
    _set_restore("complete")
    await session_lifecycle.observe('session_connected')
    return provider.status()


def _restore_failure_code(error, diagnostic=None):
    if isinstance(error, (asyncio.TimeoutError, httpx.TimeoutException)):
        return "session_restore_timeout"
    if isinstance(error, httpx.TransportError):
        return "connection_failed"
    code = error.detail.get("code") if isinstance(error, HTTPException) and isinstance(error.detail, dict) else public_error(error)["code"]
    if not isinstance(code, str):
        return 'session_restore_failed'
    code = {"session_timeout": "session_restore_timeout", "session_transport_failed": "connection_failed"}.get(code, code)
    if code == "session_service_failed" and diagnostic and (diagnostic.get("http_status") == 429 or diagnostic.get("http_status", 0) >= 500):
        code = "runtime_unavailable"
    if code in _RESTORE_TRANSIENT - RESTORE_TRANSIENT and diagnostic and diagnostic.get("retryable") is False:
        return "session_restore_failed"
    return code if isinstance(code, str) and code in _RESTORE_CODES else "session_restore_failed"


async def _restore_step(operation, timeout):
    # wait_for can swallow a cancellation when its child completes in the same
    # loop turn (Python 3.11). Logout/manual recovery must still interrupt (#145).
    task = asyncio.ensure_future(operation)
    try:
        if timeout <= 0:
            raise asyncio.TimeoutError()
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            raise asyncio.TimeoutError()
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        elif not task.cancelled():
            task.exception()  # Also consume a child error if its waiter was cancelled.


async def _environment_removed():
    global _restore_disabled, _pending_account
    _pending_account = None
    from auth import set_apple_setting
    _restore_disabled = True
    _cancel_restore_retry()
    set_apple_setting('apple_connected', False)
    _set_restore('not_needed')
    await asyncio.wait_for(get_provider().close(), 10)


async def _restore_once(diagnostic=None, *, session_budget=None):
    global _restore_disabled
    async with _session_lock:
        ensure_idle(restoring=True)
        if get_provider().status().get("authenticated"):
            _set_restore("complete")
            return
        from apple_runtime import AppleRuntime, get_runtime
        runtime = get_runtime()
        if diagnostic is not None:
            diagnostic['stage'] = 'runtime_prepare'
        try:
            preparation = runtime.prepare(automatic=True) if isinstance(runtime, AppleRuntime) else runtime.prepare()
            state = await _restore_step(preparation, _RESTORE_PREPARE_TIMEOUT)
        except asyncio.TimeoutError:
            raise AppleMusicError('runtime_prepare_timeout', 'Local environment preparation timed out.') from None
        if state.get("state") != "ready":
            if diagnostic is not None and type(state.get('retryable')) is bool:
                diagnostic['retryable'] = state['retryable']
            code = state.get('code')
            raise AppleMusicError(code if isinstance(code, str) and code in _RESTORE_CODES else 'runtime_unavailable',
                "The local Apple Music runtime is not ready.")
        if getattr(getattr(runtime, '_rebuilder', None), 'login_required', False):
            if not _restore_disabled:
                await _environment_removed()
            return
        # VM/guest startup has its own bounded stages, not the 45-second native
        # session deadline. Do not kill limactl simply because boot is slow (#145).
        started = time.monotonic()
        timeout = min(_RESTORE_ATTEMPT_TIMEOUT, session_budget['remaining']) if session_budget else _RESTORE_ATTEMPT_TIMEOUT
        try:
            await _restore_step(_restore_session_once(runtime, diagnostic), timeout)
        finally:
            if session_budget is not None:
                session_budget['remaining'] -= time.monotonic() - started


_RECHECK_DELAYS = (.4, 1.0)


def _note_session(diagnostic, status, session):
    fields = session_fields(status, session)
    if diagnostic is not None:
        for key in ('session_state', 'session_blocker', 'operation_count', 'operations'):
            diagnostic.pop(key, None)
        diagnostic.update(fields)
    return fields


async def _recheck_connected(runtime, diagnostic, initial):
    """A stable stale counter need not block read-only reattachment (#165)."""
    from apple_worker import has_work
    busy_code = 'runtime_unavailable' if diagnostic and diagnostic.get('automatic') else 'session_busy'

    def busy(reason):
        if diagnostic is not None:
            diagnostic['session_blocker'] = reason
        raise AppleMusicError(busy_code, 'The existing session is still busy.')

    baseline = initial.get('operation_count', initial.get('operations'))
    draining = False
    for delay in _RECHECK_DELAYS:
        if has_work(runtime.url) or _pending_account is not None or _logout_pending():
            busy('local_work')
        await asyncio.sleep(delay)
        status, current = await _restore_step(wrapper_request('GET', '/session', diagnostic=diagnostic), 4)
        fields = _note_session(diagnostic, status, current)
        session_lifecycle.record('session_rechecked', operation='restore', http_status=status, **fields)
        if status != 200 or fields['session_state'] != 'authenticated':
            busy('state_changed')
        if has_work(runtime.url) or _pending_account is not None or _logout_pending():
            busy('local_work')
        if fields.get('session_blocker') == 'invalid_counts':
            busy('invalid_counts')
        # A missing counter is not a transition to zero. Never issue a new
        # operation on the basis of contradictory or changing observations.
        if not any(key in fields for key in ('operations', 'operation_count')):
            busy('state_changed')
        if _session_idle(current):
            return
        count = fields.get('operation_count', fields.get('operations'))
        if count > baseline or fields.keys() != initial.keys():
            busy('state_changed')
        draining |= count < baseline
        baseline = count
    if draining:
        busy('local_work')
    # Only an explicit authenticated response on every read can get here.
    # _connect still validates the session and subscription normally.



async def _restore_session_once(runtime, diagnostic):
    """Check before every attempt, including after a lost restore response (#159)."""
    automatic = bool(diagnostic and diagnostic.get('automatic'))
    for method, path in [('GET', '/session'), ('POST', '/session/restore')]:
        if method == 'POST' and diagnostic is not None:
            await session_diagnostics.prepare_native_log(runtime, diagnostic)
        status, session = await wrapper_request(method, path, diagnostic=diagnostic)
        fields = _note_session(diagnostic, status, session)
        state = fields['session_state']
        if state in ('challenge', 'challenge_required', 'requires_2fa'):
            if diagnostic is not None:
                diagnostic.update(stage='verification', retryable=False)
            raise AppleMusicError('verification_required' if automatic else 'session_busy',
                'Finish the existing verification first.')
        if (method == 'GET' and status == 200 and state == 'authenticated'
                and fields.get('session_blocker') == 'operations_active'):
            await _recheck_connected(runtime, diagnostic, fields)
        elif status == 202 or state in ('authenticating', 'restoring', 'busy') or not _session_idle(session):
            raise AppleMusicError('runtime_unavailable' if automatic else 'session_busy',
                'The existing session operation has not finished.')
        if status != 200 or state not in ('authenticated', 'logged_out', 'expired'):
            raise AppleMusicError('session_invalid_response', 'Unexpected session state.')
        if state == 'authenticated':
            if diagnostic is not None:
                diagnostic.update(stage='connect', _attach_only=True)
            return await _connect(diagnostic)
        if method == 'POST':
            if state == 'expired':
                raise AppleMusicError('session_expired', 'The saved sign-in has expired.')
            raise AppleMusicError('no_saved_session' if automatic else 'not_authenticated',
                'No saved Apple Music session is available.')


def _cancel_restore_retry():
    global _restore_retry_handle
    if _restore_retry_handle is not None:
        _restore_retry_handle.cancel()
        _restore_retry_handle = None


def _schedule_restore_retry(code):
    global _restore_retry_handle, _restore_retry_step
    _cancel_restore_retry()
    if code not in _RESTORE_TRANSIENT or _restore_disabled:
        return
    delay = _RESTORE_COOLDOWNS[min(_restore_retry_step, len(_RESTORE_COOLDOWNS) - 1)]
    session_lifecycle.record('restore_retry_scheduled', code=code, retry_delay_s=delay)
    _restore_retry_step += 1
    # The first burst is bounded; later attempts are isolated by a growing
    # cooldown. A brief startup outage must not lock out this entire run (#114).
    _restore_retry_handle = asyncio.get_running_loop().call_later(delay, _retry_saved_session)


def _retry_saved_session():
    global _restore_task, _restore_retry_handle
    _restore_retry_handle = None
    if _restore_disabled or not os.environ.get("QRIP_API_TOKEN"):
        return
    if not apple_restore_status()["saved_session"] or get_provider().status().get("authenticated"):
        return
    if _session_lock.locked() or (_restore_task is not None and not _restore_task.done()):
        _schedule_restore_retry(_restore_state.get("code", "runtime_unavailable"))
        return
    _set_restore("restoring")
    _restore_task = asyncio.create_task(_restore_with_retries(background=True))


async def _restore_with_retries(*, background=False):
    diagnostic = None
    session_budget = {'remaining': _RESTORE_TIMEOUT}
    async def run():
        nonlocal diagnostic
        for attempt in range(1 if background else len(_RESTORE_DELAYS) + 1):
            _set_restore("restoring")
            diagnostic = {"operation": "restore", "automatic": True, "attempt": attempt + 1,
                "stage": "runtime_prepare", "_since": time.time(), "_started": time.monotonic()}
            session_lifecycle.record('session_request_started', operation='restore', automatic=True)
            try:
                if session_budget['remaining'] <= 0:
                    raise asyncio.TimeoutError()
                await _restore_once(diagnostic, session_budget=session_budget)
                previous = session_diagnostics.latest()
                if previous and previous.get("automatic"):
                    session_diagnostics.remember({**previous, "outcome": "recovered"})
                return None
            except Exception as error:
                code = _restore_failure_code(error, diagnostic)
                diagnostic["restore_code"] = code
                if diagnostic.get("native_log") == "available":
                    from apple_runtime import get_runtime
                    await session_diagnostics.collect_native_log(get_runtime(), diagnostic)
                session_diagnostics.capture(error, diagnostic)
            if (code not in _RESTORE_TRANSIENT or diagnostic.get('retryable') is False or background or attempt == len(_RESTORE_DELAYS)
                    or code == 'runtime_prepare_timeout' or session_budget['remaining'] <= 0):
                return code
            _set_restore("restoring", code)
            started = time.monotonic()
            await asyncio.sleep(min(_RESTORE_DELAYS[attempt], max(0, session_budget['remaining'])))
            session_budget['remaining'] -= time.monotonic() - started
    try:
        code = await run()
    except asyncio.TimeoutError as error:
        code = "session_restore_timeout"
        if diagnostic is not None:
            diagnostic["restore_code"] = code
            session_diagnostics.capture(error, diagnostic)
    except asyncio.CancelledError:
        _cancel_restore_retry()
        _set_restore("not_needed" if _restore_disabled else "failed",
            None if _restore_disabled else "session_restore_cancelled")
        raise
    if code:
        _set_restore("failed", code)
        if not diagnostic or diagnostic.get('retryable') is not False:
            _schedule_restore_retry(code)


async def restore_saved_session():
    global _restore_attempted, _restore_task
    if not os.environ.get("QRIP_API_TOKEN") or _restore_disabled:
        session_lifecycle.record('restore_skipped',
            reason='disabled' if _restore_disabled else 'api_capability_missing')
        return
    if _restore_task is not None and not _restore_task.done():
        session_lifecycle.record('restore_skipped', reason='already_running')
        await asyncio.shield(_restore_task)
        return
    if _restore_attempted:
        session_lifecycle.record('restore_skipped', reason='already_attempted')
        return
    _restore_attempted = True
    # A crash after disk removal can leave no saved sign-in. Finish that
    # installation, without submitting credentials or starting another reset.
    from apple_runtime import get_runtime
    runtime = get_runtime()
    rebuilder = getattr(runtime, '_rebuilder', None)
    if rebuilder and rebuilder.pending_install():
        _restore_task = asyncio.create_task(rebuilder.finish_install())
        await asyncio.shield(_restore_task)
        return
    if not _has_saved_login():
        session_lifecycle.record('restore_skipped', reason='no_saved_session')
        _set_restore("not_needed")
        return
    _set_restore("restoring")
    _restore_task = asyncio.create_task(_restore_with_retries())
    try:
        await asyncio.shield(_restore_task)
    except asyncio.CancelledError:
        # Shutdown owns the first waiter; other cancelled poll/wait callers
        # must not cancel the shared operation while the application is alive.
        _restore_task.cancel()
        await asyncio.gather(_restore_task, return_exceptions=True)
        raise


async def _stop_auto_restore(*, logged_out=False):
    global _restore_attempted, _restore_disabled
    _restore_attempted = True
    _cancel_restore_retry()
    if logged_out:
        _restore_disabled = True
    if _restore_task is not None and not _restore_task.done():
        _restore_task.cancel()
        await asyncio.gather(_restore_task, return_exceptions=True)


@router.get("/status")
async def apple_status():
    if _logout_pending():
        return {"authenticated": False, "logout_pending": True}
    from auth import apple_fresh_login
    if apple_fresh_login():
        return {"authenticated": False, "fresh_login": True}
    try:
        return get_provider().status()
    except ImportError:
        return {"authenticated": False, "lossless_only": True, "code": "dependencies_missing"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginInput(Input):
    username: str = Field(min_length=1, max_length=320)
    password: SecretStr = Field(min_length=1, max_length=4096)


class ChallengeInput(Input):
    challenge_id: str = Field(min_length=1, max_length=128)
    code: SecretStr


@router.post('/login-connection-check')
async def check_login_connection():
    from apple_login_check import run
    from apple_runtime import get_runtime
    return await run(get_runtime())


@router.post('/login-certificate-update')
async def update_login_certificates():
    from apple_login_check import update
    from apple_runtime import get_runtime
    return await update(get_runtime())


@router.get('/session-diagnostics')
async def apple_session_diagnostics():
    import backend_timing
    import apple_login_check
    from apple_worker import snapshot
    try:
        worker = snapshot(wrapper_url())
    except Exception:
        worker = None  # A broken runtime configuration must not hide login diagnostics.
    return {'apple_session': session_diagnostics.latest(), 'apple_login_check': apple_login_check.latest(),
        'apple_session_lifecycle': session_lifecycle.get_recorder().snapshot(),
        'apple_worker': worker, 'backend_timing': backend_timing.snapshot()}


async def _manual_session_failure(error, diagnostic, runtime):
    await session_diagnostics.collect_native_log(runtime, diagnostic)
    session_diagnostics.capture(error, diagnostic)
    return safe_http_error(error)


@router.get("/challenge")
async def pending_apple_challenge():
    """Recover the in-memory native challenge after a desktop reload.

    No account, password, code or session credentials are returned here.
    This read must remain available while a native login is waiting for 2FA.
    """
    from fastapi.responses import JSONResponse
    if _logout_pending():
        return JSONResponse(content={"pending": False})
    from auth import apple_fresh_login
    if apple_fresh_login():
        # Only a challenge issued by the new login belongs on this form.
        return JSONResponse(content={"challenge_id": _pending_account[0]} if _pending_account else {"pending": False})
    try:
        status, result = await wrapper_request('GET', '/session/challenge')
        return JSONResponse(status_code=status, content=result)
    except Exception as error:
        raise safe_http_error(error) from None


def _logout_pending():
    from auth import apple_logout_pending
    return apple_logout_pending()


def _has_saved_login():
    from auth import apple_fresh_login, apple_settings
    return (not _logout_pending() and not apple_fresh_login() and
            (apple_settings().get("apple_connected") or os.environ.get("QRIP_APPLE_AUTO_RESTORE") == "1"))


def _require_closed_logout():
    if _logout_pending():
        raise HTTPException(409, {"code": "logout_pending"})


@asynccontextmanager
async def _manual_session(*, logout=False, restoring=False):
    # A lock by itself queues a second password/OTP POST after the first failed.
    # Claim the action before yielding, including while cancelling auto restore.
    global _manual_pending
    if _manual_pending:
        raise HTTPException(409, {"code": "session_busy"})
    _manual_pending = True
    try:
        if logout:
            await _stop_auto_restore(logged_out=True)
        else:
            await _stop_auto_restore()
        async with _session_lock:
            ensure_idle(restoring=restoring)
            if not logout:
                _require_closed_logout()
                from auth import apple_fresh_login
                if restoring and apple_fresh_login():
                    raise HTTPException(409, {"code": "no_saved_session"})
            yield
    finally:
        _manual_pending = False


def _session_idle(session):
    # Both names occur across supported worker versions. Conflicting or
    # malformed values are not proof that it is safe to start another request.
    return all(type(session[key]) is int and session[key] == 0
               for key in ("operation_count", "operations") if key in session)


async def _check_new_login(diagnostic):
    # Do not submit credentials on top of a previous native session (#155).
    status, session = await wrapper_request("GET", "/session", diagnostic=diagnostic)
    state = _note_session(diagnostic, status, session)["session_state"]
    if state == "authenticated":
        raise HTTPException(409, {"code": "session_already_authenticated"})
    if status != 200 or state not in ("logged_out", "expired") or not _session_idle(session):
        raise HTTPException(409, {"code": "session_busy"})


async def _connect_login(diagnostic, account):
    from auth import set_apple_setting
    diagnostic['stage'] = 'connect'
    connected = await _connect(diagnostic)
    if connected.get("authenticated"):
        set_apple_setting("apple_account", account)
    return connected


@router.post("/login")
async def login_apple(body: LoginInput):
    global _pending_account
    from fastapi.responses import JSONResponse
    if not body.username.strip():
        raise HTTPException(422, {"code": "invalid_input"})
    ensure_idle()
    async with _manual_session():
        from apple_runtime import get_runtime
        runtime = get_runtime()
        diagnostic = session_diagnostics.begin('login')
        await session_diagnostics.prepare_native_log(runtime, diagnostic)
        try:
            await _check_new_login(diagnostic)
            # Do not attribute a successful preflight to a failed sign-in.
            for key in ("http_status", "session_state", "session_blocker", "operation_count", "operations"):
                diagnostic.pop(key, None)
            _pending_account = None
            from auth import set_apple_setting, apple_account_label
            if apple_account_label():
                set_apple_setting("apple_account", "")
            username = body.username.strip()
            if username.startswith("+"):
                username = "".join(username.split())
            code, result = await wrapper_request("POST", "/session/login", {
                "username": username, "password": body.password.get_secret_value(),
            }, diagnostic=diagnostic)
            if code == 200:
                result.update(await _connect_login(diagnostic, username))
                session_diagnostics.clear()
            elif result.get('challenge_id'):
                _pending_account = (result['challenge_id'], username)
                session_diagnostics.remember({**diagnostic, 'stage': 'verification', 'outcome': 'challenge', 'code': 'verification_required'})
            return JSONResponse(status_code=code, content=result)
        except Exception as error:
            if isinstance(error, HTTPException):
                if isinstance(error.detail, dict):
                    failure = AppleMusicError(error.detail.get('code'), 'Sign-in could not start.')
                    error.detail['session_diagnostic'] = session_diagnostics.capture(failure, diagnostic)
                raise
            raise await _manual_session_failure(error, diagnostic, runtime) from None


@router.post("/challenge")
async def challenge_apple(body: ChallengeInput):
    global _pending_account
    from fastapi.responses import JSONResponse
    ensure_idle()
    code = body.code.get_secret_value()
    if code and (len(code) != 6 or not code.isascii() or not code.isdecimal()):
        diagnostic = session_diagnostics.remember({'operation': 'challenge', 'stage': 'input',
            'outcome': 'failed', 'code': 'invalid_code'})
        raise HTTPException(422, {"code": "invalid_code", "message": "Enter six digits.", 'session_diagnostic': diagnostic})
    async with _manual_session():
        from auth import apple_fresh_login
        if apple_fresh_login() and (not _pending_account or _pending_account[0] != body.challenge_id):
            raise HTTPException(409, {"code": "invalid_challenge"})
        from apple_runtime import get_runtime
        runtime = get_runtime()
        diagnostic = session_diagnostics.begin('challenge')
        await session_diagnostics.prepare_native_log(runtime, diagnostic)
        try:
            status, result = await wrapper_request("POST", "/session/challenge", {
                "challenge_id": body.challenge_id, "code": code,
            }, diagnostic=diagnostic)
            account = _pending_account[1] if _pending_account and _pending_account[0] == body.challenge_id else ""
            if code and status == 200:
                _pending_account = None
                result.update(await _connect_login(diagnostic, account))
                session_diagnostics.clear()
            elif not code:
                _pending_account = None
                session_diagnostics.clear()
            elif result.get('challenge_id'):
                _pending_account = (result['challenge_id'], account)
                session_diagnostics.remember({**diagnostic, 'stage': 'verification', 'outcome': 'challenge', 'code': 'verification_required'})
            return JSONResponse(status_code=status, content=result)
        except Exception as error:
            if not code or getattr(error, "code", None) == "invalid_challenge":
                _pending_account = None
            raise await _manual_session_failure(error, diagnostic, runtime) from None


@router.post("/restore")
async def restore_apple():
    ensure_idle(restoring=True)
    async with _manual_session(restoring=True):
        from apple_runtime import get_runtime
        runtime = get_runtime()
        diagnostic = session_diagnostics.begin('restore')
        try:
            diagnostic['stage'] = 'runtime_prepare'
            try:
                state = await _restore_step(runtime.prepare(), _RESTORE_PREPARE_TIMEOUT)
            except asyncio.TimeoutError:
                raise AppleMusicError('runtime_prepare_timeout', 'Local environment preparation timed out.') from None
            if state.get("state") != "ready":
                if type(state.get('retryable')) is bool:
                    diagnostic['retryable'] = state['retryable']
                code = state.get('code')
                code = code if isinstance(code, str) and code in _RESTORE_CODES else 'runtime_unavailable'
                raise AppleMusicError(code, "The Apple Music runtime is not ready.")
            result = await _restore_session_once(runtime, diagnostic)
            session_diagnostics.clear()
            return result
        except Exception as error:
            diagnostic['restore_code'] = _restore_failure_code(error, diagnostic)
            _set_restore("failed", diagnostic['restore_code'])
            raise await _manual_session_failure(error, diagnostic, runtime) from None


async def _native_logged_out():
    status, session = await wrapper_request("GET", "/session")
    return (status == 200 and session.get("state") == "logged_out"
            and _session_idle(session))


async def _close_and_verify(retry):
    # A lost response may have closed the session already. Never repeat the
    # close automatically, or infer success from the in-memory provider.
    if retry and await _native_logged_out():
        return True
    await wrapper_request("POST", "/session/close")
    return await _native_logged_out()


@router.post("/logout")
async def logout_apple():
    global _pending_account
    ensure_idle()
    async with _manual_session(logout=True):
        session_diagnostics.clear()
        from auth import set_apple_setting
        session_lifecycle.record('logout_requested')
        _pending_account = None
        retry = _logout_pending()
        # Persist before detaching: a crash must not reconnect the old user.
        set_apple_setting("apple_logout_pending", True)
        _set_restore("not_needed")
        try:
            await get_provider().close()
            if not await _restore_step(_close_and_verify(retry), 20):
                raise AppleMusicError("logout_pending", "Native session still present.")
            set_apple_setting("apple_connected", False)
        except Exception:
            session_lifecycle.record("logout_unconfirmed")
            raise HTTPException(409, {"code": "logout_pending"}) from None
        session_lifecycle.record("logout_confirmed")
        return {"status": "logged_out"}
