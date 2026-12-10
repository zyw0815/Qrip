"""Opt-in, loopback-only API for the backend experiment in issue #100.

Run with QRIP_APPLE_API_TOKEN set, then:
  uvicorn apple_music_api:app --app-dir python --host 127.0.0.1 --port 8010
The packaged Qobuz server does not import this module.
"""

import asyncio
from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from apple_music import AppleMusicBackend, AppleMusicError, public_error, song_id_from_url


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TokenInput(Input):
    token: SecretStr = Field(min_length=1, max_length=16384)
    developer_token: SecretStr | None = None


class LoginInput(Input):
    username: str = Field(min_length=1, max_length=320)
    password: SecretStr = Field(min_length=1, max_length=4096)


class ChallengeInput(Input):
    challenge_id: str = Field(min_length=1, max_length=64)
    code: SecretStr


class UrlInput(Input):
    url: str = Field(min_length=1, max_length=4096)


class DownloadInput(UrlInput):
    codec: Literal["alac", "alac-lossless", "alac-hires"] = "alac"


def create_app(*, backend=None, api_token=None, wrapper_url=None):
    backend = backend or AppleMusicBackend(Path(os.environ.get(
        "QRIP_APPLE_OUTPUT", "~/Music/Qrip/Apple Music"
    )))
    api_token = api_token if api_token is not None else os.environ.get("QRIP_APPLE_API_TOKEN", "")
    wrapper_url = (wrapper_url or os.environ.get("QRIP_WRAPPER_URL", "http://127.0.0.1:8080")).rstrip("/")
    tasks = {}
    running = None
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            if running is not None and not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
            await backend.close()

    async def authorize(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if not api_token:
            raise HTTPException(503, "Set QRIP_APPLE_API_TOKEN before using this experimental API.")
        # The existing Qobuz API permits arbitrary CORS origins. This prototype
        # handles Apple session material, so require an independent token and
        # reject cross-origin requests, including DNS-rebinding hosts (#100).
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "Cross-origin requests are not allowed.")
        if not credentials or not hmac.compare_digest(credentials.credentials, api_token):
            raise HTTPException(401, "A valid local API token is required.")

    app = FastAPI(title="Qrip Apple Music backend experiment", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    protected = [Depends(authorize)]

    def require_idle():
        if running is not None and not running.done():
            raise HTTPException(409, "Wait for or cancel the active download first.")

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _error):
        # Pydantic's default error output can echo a rejected password/token.
        return JSONResponse(status_code=422, content={"detail": "Invalid request parameters."})

    @app.middleware("http")
    async def failed(request, call_next):
        try:
            return await call_next(request)
        except Exception as error:
            # A generic FastAPI exception handler still re-raises to Uvicorn,
            # which logs the raw exception. Consume it here to keep signed
            # URLs and session material out of the development log (#100).
            safe = public_error(error)
            status = {"not_authenticated": 409, "file_exists": 409,
                      "invalid_url": 400, "unsupported_url": 400,
                      "dependencies_missing": 503, "authentication_failed": 401,
                      "subscription_required": 403}.get(safe["code"], 502)
            return JSONResponse(status_code=status, content={"detail": safe})

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "qrip-apple-music-experiment"}

    @app.get("/apple/status", dependencies=protected)
    async def status():
        return backend.status()

    @app.get("/apple/diagnostics", dependencies=protected)
    async def diagnostics():
        return {"last_license": getattr(backend, "last_license_status", None)}

    @app.post("/apple/session/token", dependencies=protected)
    async def token_login(body: TokenInput):
        require_idle()
        return await backend.connect_token(body.token.get_secret_value(),
            body.developer_token.get_secret_value() if body.developer_token else None)

    @app.post("/apple/session/close", dependencies=protected)
    async def close():
        require_idle()
        await backend.close()
        return backend.status()

    async def wrapper_request(method, path, payload=None):
        from gamdl.api.wrapper import WrapperApi
        from apple_worker import install_client

        require_idle()
        # Verify the configured service *before* sending credentials: port
        # 8080 may already belong to an unrelated local application (#100).
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            info = await client.get(f"{wrapper_url}/info", timeout=5)
            info.raise_for_status()
            WrapperApi.validate_info(info.json())
            install_client(client, wrapper_url)
            response = await client.request(method, f"{wrapper_url}{path}", json=payload, timeout=620)
            if response.status_code not in (200, 202):
                raise AppleMusicError("wrapper_request_failed", "Wrapper rejected the session request.")
            raw = response.json()
            safe = {key: raw[key] for key in (
                "state", "storefront", "status", "kind", "challenge_id", "operation_count"
            ) if key in raw}
            return JSONResponse(status_code=response.status_code, content=safe)

    @app.get("/apple/wrapper/session", dependencies=protected)
    async def wrapper_session():
        return await wrapper_request("GET", "/session")

    @app.post("/apple/wrapper/login", dependencies=protected)
    async def wrapper_login(body: LoginInput):
        return await wrapper_request("POST", "/session/login", {
            "username": body.username, "password": body.password.get_secret_value(),
        })

    @app.post("/apple/wrapper/challenge", dependencies=protected)
    async def wrapper_challenge(body: ChallengeInput):
        code = body.code.get_secret_value()
        if code and (len(code) != 6 or not code.isascii() or not code.isdecimal()):
            raise HTTPException(422, "Enter six digits, or an empty code to cancel.")
        return await wrapper_request("POST", "/session/challenge", {
            "challenge_id": body.challenge_id, "code": code,
        })

    @app.post("/apple/wrapper/restore", dependencies=protected)
    async def wrapper_restore():
        return await wrapper_request("POST", "/session/restore")

    @app.post("/apple/wrapper/connect", dependencies=protected)
    async def wrapper_connect():
        require_idle()
        return await backend.connect_wrapper(wrapper_url)

    @app.post("/apple/resolve", dependencies=protected)
    async def resolve(body: UrlInput):
        require_idle()
        return await backend.resolve(body.url)

    @app.post("/apple/inspect", dependencies=protected)
    async def inspect(body: DownloadInput):
        require_idle()
        return await backend.inspect_stream(body.url, body.codec)

    async def download_task(task_id, body):
        record = tasks[task_id]
        record["status"] = "downloading"

        def phase(value):
            if value != "completed":
                record["phase"] = value

        try:
            record["result"] = await backend.download(body.url, body.codec,
                on_progress=lambda item: record.update(item), on_phase=phase)
            record.update(status="completed", phase="completed", percentage=100.0)
        except asyncio.CancelledError:
            record.update(status="cancelled", phase="cancelled")
        except Exception as error:
            safe = public_error(error)
            license_status = getattr(backend, "last_license_status", None)
            if license_status is not None:
                safe["license_response"] = dict(license_status)
            record.update(status="failed", error=safe)

    @app.post("/apple/downloads", status_code=202, dependencies=protected)
    async def download(body: DownloadInput):
        nonlocal running
        require_idle()
        song_id = song_id_from_url(body.url)
        if not backend.status()["authenticated"]:
            raise HTTPException(409, "Connect an Apple Music account first.")
        # One native session/transfer at a time; retain a bounded result history.
        if len(tasks) >= 50:
            tasks.pop(next(iter(tasks)))
        task_id = uuid4().hex
        tasks[task_id] = {"task_id": task_id, "song_id": song_id, "codec": body.codec,
                          "status": "queued", "phase": "queued", "percentage": 0.0}
        running = asyncio.create_task(download_task(task_id, body))
        return dict(tasks[task_id])

    @app.get("/apple/downloads/{task_id}", dependencies=protected)
    async def download_status(task_id: str):
        if task_id not in tasks:
            raise HTTPException(404, "Download not found.")
        return dict(tasks[task_id])

    @app.post("/apple/downloads/{task_id}/cancel", dependencies=protected)
    async def cancel(task_id: str):
        if task_id not in tasks:
            raise HTTPException(404, "Download not found.")
        if tasks[task_id]["status"] in {"queued", "downloading"}:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            tasks[task_id].update(status="cancelled", phase="cancelled")
        return dict(tasks[task_id])

    return app


app = create_app()
