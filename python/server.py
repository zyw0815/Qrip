from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import aiohttp
import copy
import logging
import uvicorn
import asyncio
import time
from contextlib import asynccontextmanager
import hmac
import os
import sys
from fastapi.exceptions import RequestValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

# The Electron main process pipes our stdout/stderr into backend.log, so a
# plain stream handler is all the backend needs. Without one, streamrip's
# and proxy.py's loggers have no handler at all and Python falls back to
# logging.lastResort (WARNING), silently dropping every INFO line — most
# importantly "using system proxy %s", the only record of whether the proxy
# fallback actually engaged. Diagnosing issue #76 was blind without it.
# uvicorn's own dictConfig leaves the root logger alone, so this survives.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)

# HTTP client access logs include signed media URLs; never persist them (#101).
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

import backend_timing
from auth import router as auth_router
from search import router as search_router
from download import router as download_router
from config_api import router as config_router

from apple_integration import router as apple_router
from apple_runtime import router as runtime_router


@asynccontextmanager
async def lifespan(_app):
    from apple_integration import restore_saved_session, get_provider, _stop_auto_restore
    from apple_runtime import get_runtime
    from apple_session_lifecycle import get_recorder
    get_recorder()
    if sys.platform == 'win32':
        try:
            await get_runtime().startup()
        except Exception as error:
            # A corrupt Apple runtime must leave the Qobuz backend usable.
            logging.getLogger(__name__).error('Windows runtime startup failed (%s)', type(error).__name__)
    from auth import restore_saved_qobuz
    qobuz_task = asyncio.create_task(restore_saved_qobuz())
    task = asyncio.create_task(restore_saved_session())
    timer = asyncio.create_task(backend_timing.watch_loop())
    try:
        yield
    finally:
        from apple_session_lifecycle import record
        timer.cancel()
        await asyncio.gather(timer, return_exceptions=True)
        record('backend_stopping')
        await _stop_auto_restore()
        task.cancel()
        qobuz_task.cancel()
        await asyncio.gather(task, qobuz_task, return_exceptions=True)
        import download
        if download._worker_task is not None:
            download._worker_task.cancel()
            await asyncio.gather(download._worker_task, return_exceptions=True)
        await get_provider().close()
        try:
            await get_runtime().shutdown()
        except Exception as error:
            if sys.platform != 'win32':
                raise
            logging.getLogger(__name__).error('Windows runtime shutdown failed (%s)', type(error).__name__)


app = FastAPI(title="Qrip Backend", lifespan=lifespan)

# The renderer receives this random per-launch capability only through the
# narrow preload IPC. Neither arbitrary websites nor DNS rebinding can use
# password/session endpoints on a user's loopback service (#101).
_API_TOKEN = os.environ.get("QRIP_API_TOKEN", "")
_ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173", "null"}
if os.environ.get("QRIP_RENDERER_ORIGIN"):
    _ORIGINS.add(os.environ["QRIP_RENDERER_ORIGIN"])


# Issued only to the desktop process. A short lease prevents a new task
# slipping in between the final queue check and shutdown (#173).
_UPDATE_TOKEN = os.environ.get("QRIP_UPDATE_TOKEN", "")
_update_deadline = 0.0
_mutations = 0


def _update_busy():
    import download
    import apple_integration as apple
    from apple_runtime import get_runtime
    runtime = get_runtime()
    tasks = [getattr(runtime, name, None) for name in ("_prepare_task", "_session_restore_task")]
    tasks.append(apple._restore_task)
    return bool(_mutations or download._pending_items() or download._active_item is not None
                or download._control_lock.locked() or download._retry_lock.locked()
                or runtime._lock.locked() or getattr(runtime, "_system_active", False)
                or apple._session_lock.locked() or apple._manual_pending or apple._pending_account
                or any(task is not None and not task.done() for task in tasks))


@app.post("/internal/update")
async def update_guard(request: Request):
    global _update_deadline
    supplied = request.headers.get("x-qrip-update", "")
    if not _UPDATE_TOKEN or not hmac.compare_digest(supplied.encode(), _UPDATE_TOKEN.encode()):
        return JSONResponse(status_code=403, content={"detail": "Desktop only"})
    if _update_busy() or time.monotonic() < _update_deadline:
        return {"idle": False}
    if request.headers.get("x-qrip-reserve") == "1":
        _update_deadline = time.monotonic() + 15
    return {"idle": True}


@app.middleware("http")
async def local_access(request, call_next):
    global _mutations
    if request.url.path != "/health":
        origin = request.headers.get("origin")
        if origin and origin not in _ORIGINS:
            return JSONResponse(status_code=403, content={"detail": "Untrusted application origin."})
        if request.method != "OPTIONS":
            supplied = request.headers.get("authorization", "")
            if _API_TOKEN and not hmac.compare_digest(supplied.encode("utf-8"), ("Bearer " + _API_TOKEN).encode("utf-8")):
                return JSONResponse(status_code=401, content={"detail": "Local application authorization required."})
            if not _API_TOKEN and request.url.path.startswith("/apple") and request.method != "GET":
                return JSONResponse(status_code=503, content={"detail": {"code": "local_auth_required", "message": "Start Qrip to authorize account operations."}})
    mutation = request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path != "/internal/update"
    if mutation:
        if time.monotonic() < _update_deadline:
            return JSONResponse(status_code=409, content={"detail": {"code": "update_restarting"}})
        _mutations += 1
    poll = backend_timing.STATUS_ROUTES.get(request.url.path) if request.method == 'GET' else None
    if poll:
        started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception as exc:
        # Consume failures here: ServerErrorMiddleware otherwise re-raises
        # after rendering JSON and Uvicorn logs raw authenticated URLs.
        response = await request_failed(request, exc)
    finally:
        if mutation:
            _mutations -= 1
    if poll:
        backend_timing.record(poll, round((time.monotonic() - started) * 1000), response.status_code)
    return response


@app.exception_handler(RequestValidationError)
async def invalid_input(_request, _error):
    # Pydantic's default errors can echo a rejected password or token (#101).
    return JSONResponse(status_code=422, content={"detail": {"code": "invalid_input", "message": "Invalid request parameters."}})


app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
app.include_router(apple_router, prefix="/apple")
app.include_router(runtime_router, prefix="/apple/runtime")
app.include_router(auth_router, prefix="/auth")
app.include_router(search_router, prefix="/search")
app.include_router(download_router, prefix="/download")
app.include_router(config_router, prefix="/config")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "qrip"}


@app.exception_handler(Exception)
async def request_failed(request: Request, exc: Exception):
    # Plain-text 500 responses made the UI's r.json() fail and report a
    # dead backend even when only Qobuz was unreachable (issue #84).
    # Upstream exception repr/tracebacks may embed authenticated URLs (#101).
    logging.getLogger(__name__).error("Request failed: %s (%s)", request.url.path, type(exc).__name__)
    upstream = isinstance(exc, (aiohttp.ClientError, TimeoutError))
    return JSONResponse(
        status_code=502 if upstream else 500,
        content={"detail": {
            "code": "connection_failed" if upstream else "request_failed",
            "message": "The music service could not be reached." if upstream else "The request failed.",
        }},
    )


class _SkipPollingFilter(logging.Filter):
    """Drop access-log lines for the endpoints the UI polls continuously.

    The login page hits /auth/status every 2s and the downloads tab hits
    /download/status every second. In a reported 2640-line log they were
    1724 lines (65%), and since the log is wiped whole once it passes 1MB
    (electron/main.ts), that noise is what evicts the actual stack traces.
    """

    _NOISY = ("/auth/status", "/download/status", "/health", "/apple/runtime/status")

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not any(path in message for path in self._NOISY)


if __name__ == "__main__":
    # Attach the filter through uvicorn's own config: it applies dictConfig
    # at startup, which would replace a filter added to the logger here.
    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["filters"] = {"skip_polling": {"()": _SkipPollingFilter}}
    log_config["handlers"]["access"]["filters"] = ["skip_polling"]
    uvicorn.run(
        app, host="127.0.0.1", port=int(os.environ.get("QRIP_PORT", "8000")), log_level="info", log_config=log_config
    )
