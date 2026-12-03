"""Apple session endpoints for the common desktop API (#101).

Credentials stay in the request/session memory; persistence belongs exclusively
inside Wrapper's private runtime. Public error codes never contain response text.
"""
import asyncio
import os
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from apple_music import AppleMusicError, public_error

router = APIRouter()
_session_lock = asyncio.Lock()
_restore_attempted = False
_restore_state = {"state": "not_started"}
_RESTORE_TIMEOUT = 180


def _set_restore(state, code=None):
    global _restore_state
    _restore_state = {"state": state, **({"code": code} if code else {})}


def apple_restore_status(*, authenticated=False):
    """Available on the first auth poll; no runtime/network work here (#104)."""
    from auth import apple_settings
    saved = bool(apple_settings().get("apple_connected") or os.environ.get("QRIP_APPLE_AUTO_RESTORE") == "1")
    if authenticated:
        state = {"state": "complete"}
    elif not saved or not os.environ.get("QRIP_API_TOKEN"):
        state = {"state": "not_needed"}
    else:
        state = dict(_restore_state)
    return {**state, "saved_session": saved}


def get_provider():
    from apple_provider import get_apple_provider
    return get_apple_provider()


def wrapper_url():
    from apple_runtime import get_runtime
    return get_runtime().url


def ensure_idle():
    import download
    if any(row.get("source") == "apple_music" for row in download._downloading.values()) or any(
        row.get("source") == "apple_music" and row.get("status") == "queued"
        for row in download._download_queue
    ):
        raise HTTPException(409, {"code": "downloads_active", "message": "Finish or cancel Apple Music downloads first."})


def safe_http_error(error):
    safe = public_error(error)
    status = {"not_authenticated": 401, "authentication_failed": 401,
              "subscription_required": 403, "invalid_url": 400,
              "unsupported_url": 400, "dependencies_missing": 503}.get(safe["code"], 502)
    return HTTPException(status, safe)


async def wrapper_request(method, path, payload=None):
    from gamdl.api.wrapper import WrapperApi
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        try:
            url = wrapper_url()
            # Validate protocol identity before sending any password (#100).
            info = await client.get(url + "/info", timeout=8)
            info.raise_for_status()
            WrapperApi.validate_info(info.json())
            response = await client.request(method, url + path,
                **({"json": payload} if payload is not None else {}), timeout=180)
            if method == 'GET' and path == '/session/challenge' and response.status_code == 404:
                missing = response.json()
                detail = missing.get('error') if isinstance(missing, dict) else None
                if isinstance(detail, dict) and detail.get('code') == 'no_pending_challenge':
                    return 200, {'pending': False}
            if response.status_code not in (200, 202):
                if path == '/session/challenge':
                    failure = response.json()
                    detail = failure.get('error') if isinstance(failure, dict) else None
                    if isinstance(detail, dict) and detail.get('code') in ('invalid_challenge', 'no_pending_challenge', 'challenge_expired'):
                        if payload is not None and payload.get('code') == '':
                            return 200, {'state': 'logged_out'}
                        raise AppleMusicError('invalid_challenge', 'The verification request expired. Sign in again.')
                code = "authentication_failed" if path in ("/session/login", "/session/challenge") else "wrapper_request_failed"
                raise AppleMusicError(code, "Wrapper could not complete this session request.")
            raw = response.json()
            safe = {key: raw[key] for key in (
                "state", "storefront", "status", "kind", "challenge_id", "operation_count"
            ) if key in raw}
            return response.status_code, safe
        except AppleMusicError:
            raise
        except Exception:
            raise AppleMusicError("runtime_unavailable", "The Apple Music runtime is not ready.") from None


async def _connect():
    provider = get_provider()
    await provider.connect_wrapper(wrapper_url())
    from auth import set_apple_setting
    set_apple_setting("apple_connected", True)
    _set_restore("complete")
    return provider.status()


async def restore_saved_session():
    global _restore_attempted
    if _restore_attempted or not os.environ.get("QRIP_API_TOKEN"):
        # A source-only/Qobuz dev server has no desktop capability. Do not
        # create an authenticated AM session reachable through shared routes.
        return
    _restore_attempted = True
    from auth import apple_settings
    if not apple_settings().get("apple_connected") and os.environ.get("QRIP_APPLE_AUTO_RESTORE") != "1":
        _set_restore("not_needed")
        return
    _set_restore("restoring")
    async def restore():
        async with _session_lock:
            ensure_idle()
            from apple_runtime import get_runtime
            runtime = await get_runtime().prepare()
            if runtime.get("state") != "ready":
                _set_restore("failed", runtime.get("code", "runtime_unavailable"))
                return
            await wrapper_request("POST", "/session/restore")
            await _connect()
    try:
        await asyncio.wait_for(restore(), _RESTORE_TIMEOUT)
    except asyncio.TimeoutError:
        _set_restore("failed", "session_restore_timeout")
    except asyncio.CancelledError:
        _set_restore("failed", "session_restore_cancelled")
        raise
    except Exception:
        # Offline/locked runtime must leave Qobuz usable and allow a UI retry.
        _set_restore("failed", "session_restore_failed")


@router.get("/status")
async def apple_status():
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


@router.get("/challenge")
async def pending_apple_challenge():
    """Recover the in-memory native challenge after a desktop reload.

    No account, password, code or session credentials are returned or stored.
    This read must remain available while a native login is waiting for 2FA.
    """
    from fastapi.responses import JSONResponse
    try:
        status, result = await wrapper_request('GET', '/session/challenge')
        return JSONResponse(status_code=status, content=result)
    except Exception as error:
        raise safe_http_error(error) from None


@router.post("/login")
async def login_apple(body: LoginInput):
    from fastapi.responses import JSONResponse
    ensure_idle()
    async with _session_lock:
        ensure_idle()
        try:
            username = body.username.strip()
            if username.startswith("+"):
                username = "".join(username.split())
            code, result = await wrapper_request("POST", "/session/login", {
                "username": username, "password": body.password.get_secret_value(),
            })
            if code == 200:
                result.update(await _connect())
            return JSONResponse(status_code=code, content=result)
        except Exception as error:
            if isinstance(error, HTTPException):
                raise
            raise safe_http_error(error) from None


@router.post("/challenge")
async def challenge_apple(body: ChallengeInput):
    from fastapi.responses import JSONResponse
    ensure_idle()
    code = body.code.get_secret_value()
    if code and (len(code) != 6 or not code.isascii() or not code.isdecimal()):
        raise HTTPException(422, {"code": "invalid_code", "message": "Enter six digits."})
    async with _session_lock:
        ensure_idle()
        try:
            status, result = await wrapper_request("POST", "/session/challenge", {
                "challenge_id": body.challenge_id, "code": code,
            })
            if code and status == 200:
                result.update(await _connect())
            return JSONResponse(status_code=status, content=result)
        except Exception as error:
            raise safe_http_error(error) from None


@router.post("/restore")
async def restore_apple():
    ensure_idle()
    async with _session_lock:
        ensure_idle()
        try:
            from apple_runtime import get_runtime
            runtime = await get_runtime().prepare()
            if runtime.get("state") != "ready":
                raise AppleMusicError("runtime_unavailable", "The Apple Music runtime is not ready.")
            await wrapper_request("POST", "/session/restore")
            return await _connect()
        except Exception as error:
            _set_restore("failed", "session_restore_failed")
            raise safe_http_error(error) from None


@router.post("/logout")
async def logout_apple():
    ensure_idle()
    async with _session_lock:
        ensure_idle()
        from auth import set_apple_setting
        # Prevent automatic restoration even if an offline runtime cannot close.
        set_apple_setting("apple_connected", False)
        _set_restore("not_needed")
        await get_provider().close()
        try:
            await wrapper_request("POST", "/session/close")
        except Exception:
            pass
        return {"status": "logged_out"}
