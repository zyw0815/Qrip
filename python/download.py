from dataclasses import replace
from collections.abc import Iterable
from collections import Counter
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StrictInt, StrictBool
from requests.exceptions import ChunkedEncodingError, RequestException
import sys
import os
import asyncio
import errno
import shutil
import stat
import time
import copy
import logging
import http.client
import hashlib
import json
import math
import tempfile
import threading
from typing import Literal, Optional
from uuid import uuid4

# streamrip is vendored inside the Qrip repo (../streamrip). Use it when
# present so source runs are self-contained; fall back to the dev machine
# path when running from a bare checkout.
# Packaged builds (PyInstaller): the vendored modules are embedded in the
# binary — insert NOTHING here, or the dev-machine fallback below could
# shadow them with an unrelated streamrip checkout (issue #70).
_HERE = os.path.dirname(os.path.abspath(__file__))
if not getattr(sys, "frozen", False):
    _QRIP_ROOT = os.path.normpath(os.path.join(_HERE, ".."))
    # sys.path entries are search roots: importing "streamrip" looks for
    # <root>/streamrip/__init__.py, so the Qrip repo root is the entry.
    if os.path.isdir(os.path.join(_QRIP_ROOT, "streamrip", "client")):
        STREAMRIP_PATH = _QRIP_ROOT
    else:
        STREAMRIP_PATH = os.path.expanduser("~/Study/MyProject/streamrip")
    sys.path.insert(0, STREAMRIP_PATH)

from streamrip.client.qobuz import QobuzClient
from streamrip.media.album import PendingAlbum
from streamrip.media.track import PendingSingle, Track
from streamrip.media.playlist import PendingPlaylist
from streamrip.media.artwork import remove_artwork_tempdirs
from streamrip.db import Database, Dummy
from auth import get_config, close_client, login_for_request
from verify import verify_audio
from quality_recovery import normalize_variant, same_variant, strictly_lower, assess_recovery, assess_short_response, probe_media, _read_task
from parallel_downloads import LiveLimit, bounded_map, track_limit
import download_history
from catalog_retry import read_catalog
from apple_service_health import ServiceGuard, check_health
import apple_session_lifecycle as session_lifecycle
import proxy  # noqa: F401 — patches QobuzClient.login with system-proxy detection

logger = logging.getLogger(__name__)

# Some audio responses contain 104 headers (repeated CDN forwarding
# headers), exceeding requests/http.client's default 100 before any audio
# is read. Retain a finite limit while accepting those responses (#82).
http.client._MAXHEADERS = max(http.client._MAXHEADERS, 256)

# --- Pause/cancel plumbing -----------------------------------------------
# streamrip's fast_async_download is a blocking sync loop (requests +
# 1MB event-loop yields), so the event loop cannot interrupt it. We patch
# the module-level function so the real transfer runs in a worker thread,
# and the chunk callback becomes our control point:
#   - pause: callback sleeps inside the transfer thread -> transfer halts,
#     speed drops to 0, the event loop stays responsive
#   - cancel: callback raises -> the `with open(path, "wb")` inside
#     fast_async_download closes the file handle cleanly, no corrupt file
# _CancelledError subclasses BaseException so album/playlist internals
# (`except Exception` + gather(return_exceptions=True)) can't swallow it.
import streamrip.client.downloadable as _dl

_orig_fast_async_download = _dl.fast_async_download
_production_fast_async_download = _orig_fast_async_download
_pause_events: dict[str, asyncio.Event] = {}
_cancel_events: dict[str, asyncio.Event] = {}
# The item currently being ripped — the only place a download can happen.
_active_item: dict | None = None
# item_id -> in-flight rip task, so cancel can abort it immediately.
_rip_tasks: dict[str, asyncio.Task] = {}
# Generation counter per item_id — bumped on each /add so that cleanup
# tasks from an old run never touch a re-queued task's files.
_item_gen: dict[str, int] = {}
_raw_directory_lock = threading.Lock()
_audio_byte_lock = threading.Lock()


class _CancelledError(BaseException):
    """Raised mid-transfer when the user cancels the download."""


class _IncompleteTransferError(RuntimeError):
    """An audio download ended before the file was complete."""


def _patched_fast_async_download(path, url, headers, callback):
    item = _active_item
    if item is None:
        return _orig_fast_async_download(path, url, headers, callback)

    item_id = item["item_id"]
    item["current_file"] = path
    # Track every file this task writes — cancelled albums leave one small
    # chunk per track, and the sweep removes them all.
    written_files = item.setdefault("written_files", [])
    if path not in written_files:
        written_files.append(path)
    # Record the task's folder so cancel can wipe it. The artwork transfer
    # runs before album resolution finishes — its __artwork temp folder is
    # cleaned separately and must never become the task folder.
    dirname = os.path.dirname(path)
    if "__artwork" not in dirname.split(os.sep):
        item.setdefault("task_folder", dirname)
    cancel_ev = _cancel_events.get(item_id, asyncio.Event())
    pause_ev = _pause_events.get(item_id, asyncio.Event())

    stopped = threading.Event()
    audio = str(path).lower().endswith((".flac", ".mp3", ".m4a"))

    def cb(size):
        # Runs in the transfer thread — blocking here blocks the transfer.
        while pause_ev.is_set() and not cancel_ev.is_set() and not stopped.is_set():
            time.sleep(0.1)
        if cancel_ev.is_set() or stopped.is_set():
            raise _CancelledError(item_id)
        if audio:
            # Only network chunks count as throughput. Several transfer threads
            # can update the same task, while tagging can grow files locally.
            with _audio_byte_lock:
                item["_audio_bytes"] = item.get("_audio_bytes", 0) + size
        callback(size)

    # fast_async_download is a coroutine — run it on a fresh loop inside
    # the worker thread so the event loop stays responsive.
    observed = (_orig_fast_async_download is _production_fast_async_download and str(path).lower().endswith(".flac") and item.get("source", "qobuz") == "qobuz")
    coro = _observed_original_transfer(path, url, headers, cb, item) if observed else _orig_fast_async_download(path, url, headers, cb)

    async def transfer():
        short_responses = item.setdefault("short_responses", {})
        short_responses.pop(path, None)
        try:
            writer = asyncio.create_task(asyncio.to_thread(asyncio.run, coro))
            try:
                await asyncio.shield(writer)
            except asyncio.CancelledError:
                stopped.set()
                await asyncio.gather(writer, return_exceptions=True)
                raise
        except Exception as exc:
            # Track.download catches transfer errors itself. Preserve the
            # cause so a failed retry doesn't become a tagger error (#82).
            download_history.note_exception(item, exc)
            item.setdefault("download_errors", {})[path] = str(exc)
            if isinstance(exc, ChunkedEncodingError):
                short_responses[path] = True
            raise
        else:
            item.get("download_errors", {}).pop(path, None)

    return transfer()


_dl.fast_async_download = _patched_fast_async_download


# Track-level patch: record which path each track wrote to, so the
# post-download verification can map files back to track ids (official
# duration, re-download of broken tracks). Patching the class method
# covers every reference — album, playlist and single flows all use it.
_orig_track_download = Track.download


async def _patched_track_download(self, *args, **kwargs):
    item = _active_item
    if item is not None:
        key = item.get("_track_keys", {}).get(id(self))
        if key:
            item.setdefault("_path_keys", {})[self.download_path] = key
            item.setdefault("_path_titles", {})[self.download_path] = self.meta.title
        item.setdefault("_path_variants", {})[self.download_path] = getattr(self.downloadable, "_qrip_variant", None)
    await _orig_track_download(self, *args, **kwargs)
    item = _active_item
    if item is None:
        return
    track_id = getattr(getattr(self.meta, "info", None), "id", None)
    if track_id is not None:
        item.setdefault("track_map", {})[self.download_path] = str(track_id)
        # Record before postprocess embeds tags/artwork and changes size.
        # A full response plus valid FLAC frames can distinguish inaccurate
        # catalogue duration from an incomplete transfer (issue #81).
        expected_size = getattr(self.downloadable, "_size", 0) or 0
        try:
            received_size = os.path.getsize(self.download_path)
        except OSError:
            received_size = 0
        observations = item.get("_raw_attempts", {}).get(self.download_path, ())
        latest = observations[-1] if observations else None
        if latest:
            expected_size = (latest.get("declared_bytes") or 0) if latest.get("content_encoding") == "identity" else 0
        complete = (latest.get("transfer_complete") is True) if latest else expected_size > 0 and received_size == expected_size
        item.setdefault("transfer_complete", {})[self.download_path] = complete
        transfer_errors = item.setdefault("transfer_errors", {})
        if expected_size > 0 and received_size != expected_size:
            transfer_errors[self.download_path] = (
                f"incomplete transfer: received {received_size} of {expected_size} bytes"
            )
        elif latest and latest.get("fault_class") is not None:
            transfer_errors[self.download_path] = "The audio transfer did not complete."
        elif received_size == 0:
            transfer_errors[self.download_path] = "empty download"
        else:
            transfer_errors.pop(self.download_path, None)
        if self.download_path in transfer_errors:
            cause = item.get("download_errors", {}).get(self.download_path)
            if cause:
                transfer_errors[self.download_path] += f"; download failed: {cause}"
            # The vendored downloader returns normally after both retries
            # fail. Abort before postprocess tries to tag an empty file.
            raise _IncompleteTransferError(transfer_errors[self.download_path])
        if item.get("phase") == "downloading" and self.download_path not in item.get("download_errors", {}):
            # This hook runs before cover embedding/tagging. Only the last
            # transfer can move a parallel collection to processing (#169).
            item["_transferred"] = item.get("_transferred", 0) + 1
            _transfer_progress(item)


Track.download = _patched_track_download


_orig_track_postprocess = Track.postprocess


async def _patched_track_postprocess(self, *args, **kwargs):
    item = _active_item
    await _orig_track_postprocess(self, *args, **kwargs)
    if item is None or item is not _active_item or item.get("media_type") not in ("album", "playlist"):
        return
    path = self.download_path
    track_id = getattr(getattr(self.meta, "info", None), "id", None)
    if track_id is not None and path not in item.get("download_errors", {}) and path not in item.get("transfer_errors", {}):
        # Album/playlist rip swallows individual failures. Observe only a
        # successful full track, retaining duplicate playlist occurrences.
        item.setdefault("completed_occurrences", []).append({"id": str(track_id), "path": path})


Track.postprocess = _patched_track_postprocess


def _check_cancelled(item_id: str):
    if _cancel_events.get(item_id, asyncio.Event()).is_set():
        raise _CancelledError(item_id)


async def _sweep_cancelled(item: dict, cancel_ev: asyncio.Event, gen: int):
    """Background sweep started by the cancel endpoint.

    The rip task is aborted at cancel time, but unwinding is slow: rate-
    limited API calls still resolve, and PendingAlbum.resolve() re-creates
    the folder until it notices the abort. Sweep until the rip task is done
    AND the folder has stayed gone for a few seconds.
    """
    item_id = item["item_id"]
    folder = item.get("task_folder")
    idle_rounds = 0
    for _ in range(1200):  # ~10min hard cap — normally bounded by rip end
        if not cancel_ev.is_set():
            return  # re-queued — hands off
        if gen != _item_gen.get(item_id, 0):
            return  # this run was superseded — hands off
        for partial in list(item.get("written_files", [])):
            if partial and os.path.exists(partial):
                try:
                    os.remove(partial)
                except OSError:
                    pass
        _cleanup_empty_dirs(item)
        rip_task = _rip_tasks.get(item_id)
        if rip_task is None or rip_task.done():
            idle_rounds += 1
            if idle_rounds >= 6:  # ~3s of quiet after rip finished
                break
        else:
            idle_rounds = 0
        await asyncio.sleep(0.5)
    # Final pass — remove anything that reappeared in the last instant.
    for partial in list(item.get("written_files", [])):
        if partial and os.path.exists(partial):
            try:
                os.remove(partial)
            except OSError:
                pass
    _cleanup_empty_dirs(item)
    remove_artwork_tempdirs()


def _cleanup_partial(item: dict):
    """Definitive cleanup once the rip task has fully stopped.

    Runs in a worker thread — bounded retries cover the orphaned transfer
    thread closing its file handle.
    """
    folder = item.get("task_folder")
    for _ in range(20):  # ~10s
        pending = False
        for partial in list(item.get("written_files", [])):
            if partial and os.path.exists(partial):
                try:
                    os.remove(partial)
                except OSError:
                    pending = True
        _cleanup_empty_dirs(item)
        if not pending:
            break
        time.sleep(0.5)
    remove_artwork_tempdirs()


def _safe_root() -> str:
    """The download root — never rmtree it (single tracks may write here)."""
    try:
        return get_config().session.downloads.folder
    except Exception:
        return ""


router = APIRouter()

_download_queue: list[dict] = []
_downloading: dict[str, dict] = {}
_completed: list[dict] = []
_failed: list[dict] = []
_queue_lock = asyncio.Lock()
_control_lock = asyncio.Lock()
_retry_lock = asyncio.Lock()
_download_worker_started = False
_worker_task: asyncio.Task | None = None
_db: Optional[Database] = None


def get_db() -> Database:
    """No-op database — everything is always downloadable, existing files overwrite."""
    global _db
    if _db is None:
        _db = Database(downloads=Dummy(), failed=Dummy())
    return _db


class DownloadRequest(BaseModel):
    item_id: str = Field(min_length=1, max_length=512)
    media_type: str  # track, album, playlist
    quality: Optional[StrictInt] = None
    source: Literal["qobuz", "apple_music"] = "qobuz"


@router.post("/add")
async def add_to_queue(req: DownloadRequest):
    return await _add_to_queue(req)


class AlbumBatchRequest(BaseModel):
    source: Literal["qobuz", "apple_music"]
    item_ids: list[str] = Field(min_length=1, max_length=10000)


@router.post("/batch")
async def add_album_batch(req: AlbumBatchRequest):
    # Validate the entire batch before queuing anything. Each album then uses
    # the ordinary queue's quality snapshot, identity and duplicate lock (#138).
    if any(not ident or len(ident) > 512 or not ident.isascii() or not ident.isalnum()
           or (req.source == "apple_music" and not ident.isdigit()) for ident in req.item_ids):
        raise HTTPException(422, {"code": "invalid_album_batch"})
    results = []
    for ident in req.item_ids:
        try:
            row = await _add_to_queue(DownloadRequest(item_id=ident, media_type="album", source=req.source))
            results.append({"id": ident, "status": row["status"]})
        except HTTPException as error:
            code = error.detail.get("code") if isinstance(error.detail, dict) else None
            results.append({"id": ident, "status": "failed", "code": code if code in {
                "not_authenticated", "account_changing"} else "queue_add_failed"})
        except Exception:
            results.append({"id": ident, "status": "failed", "code": "queue_add_failed"})
    return {"results": results}


def _pending_items():
    items = [q for q in _download_queue if q["status"] == "queued"]
    items += [item for item in _downloading.values() if item.get("status") in ("downloading", "paused")]
    return list({id(item): item for item in items}.values())


def update_parallel_limit(value):
    item = _active_item or {}
    live = item.get("_live_limit")
    if live is not None and item.get("status") not in ("completed", "failed", "cancelled"):
        live.resize(value)


def _check_resume(items):
    from apple_integration import _session_lock, get_provider
    if any(item.get("source") == "apple_music" for item in items):
        if _session_lock.locked() or (_active_item or {}).get("_checking_service"):
            raise HTTPException(409, {"code": "account_changing"})
        status = get_provider().status()
        if status.get("session_recovery_required") or (any(item.get("service_hold") for item in items) and not status.get("authenticated")):
            raise HTTPException(409, {"code": "session_restore_required"})


def _set_paused(item, paused):
    item.pop("service_hold", None)
    item["paused"] = paused
    event = _pause_events.setdefault(item["item_id"], asyncio.Event())
    event.set() if paused else event.clear()
    if live := item.get("_live_limit"):
        live.changed.set()
    item["speed"] = "0"


def _apple_queue_held():
    return any(q.get("service_hold") and q["status"] == "queued" for q in _download_queue)


def _hold_apple_queue(guard):
    # No await between observing the failure and freezing queue admissions.
    count = 0
    for row in _download_queue:
        if (row.get("source") == "apple_music" and row["status"] == "queued"
                and not row.get("paused") and not row.get("_cancel_pending")):
            _set_paused(row, True)
            row["service_hold"] = True
            count += 1
    session_lifecycle.record("queue_held", worker_operation=guard.operation,
                             failure_streak=guard.streak, held_count=count)


@router.post("/resume-apple-queue")
async def resume_apple_queue():
    async with _control_lock, _queue_lock:
        items = [q for q in _download_queue if q["status"] == "queued" and q.get("service_hold")]
        _check_resume(items)
        for item in items:
            _set_paused(item, False)
        if items:
            session_lifecycle.record("queue_released", held_count=len(items))
        return {"status": "resumed", "affected": len(items)}


@router.post("/control/{action}")
async def control_downloads(action: Literal["pause", "resume", "cancel", "retry"]):
    async with _control_lock:
        if action in ("pause", "resume"):
            async with _queue_lock:
                items = _pending_items()
                if action == "resume":
                    _check_resume(items)
                for item in items:
                    _set_paused(item, action == "pause")
            return {"status": "paused" if action == "pause" else "resumed", "affected": len(items)}
        if action == "cancel":
            async with _queue_lock:
                items = _pending_items()
                # Remove only failures already visible, before cancellation
                # yields and a later run can add a new failure for the same ID.
                failed_deleted = _remove_failures(_failed)
                failed_retained = len(_failed)
                # Cancel can yield while Qobuz handles close. Freeze just this
                # snapshot; a later enqueue is a different user action (#139).
                for item in items:
                    item["_cancel_pending"] = True
            results = []
            try:
                for item in items:
                    results.append(await _cancel_download(item["item_id"], expected=item))
            finally:
                for item in items:
                    item.pop("_cancel_pending", None)
            return {"status": "cancelled", "cancelled": sum(row["status"] == "cancelled" for row in results),
                    "finishing": sum(row["status"] == "finishing" for row in results),
                    "failed_deleted": failed_deleted, "failed_retained": failed_retained}
        results = []
        for item in list(_failed):
            try:
                result = await _retry_failed(item)
                results.append({"id": item.get("failure_id", item["item_id"]), "status": result["status"]})
            except Exception:
                results.append({"id": item.get("failure_id", item["item_id"]), "status": "failed"})
        return {"status": "retried", "results": results}


async def _add_to_queue(req, *, recovery_overrides=None, recovery_context=None, proposal_id=None, provider_context=None, apple_flac=None, retained_qobuz=None, single_retry=False, resume=None):
    if req.source == "apple_music":
        from auth import apple_settings
        from apple_integration import get_provider
        if not get_provider().status()["authenticated"]:
            raise HTTPException(401, {"code": "not_authenticated", "message": "Connect Apple Music first."})
        if req.media_type not in ("track", "album", "playlist"):
            raise HTTPException(422, "Unsupported media type")
        q = apple_settings()["apple_quality"] if req.quality is None else req.quality
        if type(q) is not int or not 0 <= q <= 3:
            raise HTTPException(422, "Invalid Apple Music quality ceiling")
        queue_id = f"apple_music:{req.media_type}:{req.item_id}"
    else:
        q = get_config().session.qobuz.quality if req.quality is None else req.quality
        queue_id = req.item_id
    async with _queue_lock:
        if req.source == "apple_music":
            from apple_integration import _session_lock
            if _session_lock.locked():
                raise HTTPException(409, {"code": "account_changing", "message": "Wait for the account operation to finish."})
        if queue_id in _downloading or any(
            pending["item_id"] == queue_id and pending["status"] == "queued"
            for pending in _download_queue
        ):
            return {"status": "already_queued"}
        # Only a new run may clear pause/cancel state and supersede cleanup.
        _pause_events.setdefault(queue_id, asyncio.Event()).clear()
        _cancel_events.setdefault(queue_id, asyncio.Event()).clear()
        _item_gen[queue_id] = _item_gen.get(queue_id, 0) + 1
        item = {
            "item_id": queue_id, "source_id": req.item_id, "source": req.source,
            "media_type": req.media_type,
            "quality": q, "status": "queued",
            "name": f"{req.media_type.title()} #{req.item_id[:8]}",
            "album": "", "downloaded": 0, "total": 0, "speed": "0",
        }
        item["_generation"] = _item_gen[queue_id]
        if req.source == "apple_music":
            item["_apple_flac"] = apple_settings().get("apple_flac", False)
        if apple_flac is not None and req.source == "apple_music":
            item["_apple_flac"] = apple_flac
        if provider_context:
            item["_recovery_context"] = copy.deepcopy(provider_context)
        if resume:
            item["_resume"] = copy.deepcopy(resume)
            item["_recovery_expected_context"] = resume["context"]
            if req.source == "qobuz":
                item["_retained_qobuz"] = item["_resume"]["files"]
        if retained_qobuz is not None:
            item['_retained_qobuz'] = copy.deepcopy(retained_qobuz)
        if recovery_overrides:
            item["_recovery_overrides"] = copy.deepcopy(recovery_overrides)
            item["_recovery_expected_context"] = recovery_context
            item["_recovery_proposal_id"] = proposal_id
        if req.source == "apple_music" and ((_active_item or {}).get("_checking_service") or
                (not single_retry and _apple_queue_held())):
            _set_paused(item, True)
            item["service_hold"] = True
        _download_queue.append(item)
    start_worker()
    return {"status": "queued", "position": len(_download_queue)}


@router.get("/failure-history")
def failure_history():
    try:
        return {"schema_version": 1, "records": download_history.read()}
    except OSError:
        raise HTTPException(500, {"code": "history_read_failed"}) from None


@router.delete("/failure-history")
def clear_failure_history():
    try:
        download_history.clear()
        return {"status": "ok"}
    except OSError:
        raise HTTPException(500, {"code": "history_clear_failed"}) from None


@router.get("/status")
async def download_status():
    return {
        "downloading": [_public_item(item) for item in _downloading.values()],
        "queue": [_public_item(q) for q in _download_queue if q["status"] == "queued"],
        "completed": [_public_item(item) for item in _completed],
        "failed": [_public_item(item) for item in _failed],
    }


@router.post("/{item_id}/pause")
async def pause_download(item_id: str):
    item = next((row for row in _pending_items() if row["item_id"] == item_id), None)
    if item is not None:
        _set_paused(item, True)
    return {"status": "paused"}


@router.post("/{item_id}/resume")
async def resume_download(item_id: str):
    item = next((row for row in _pending_items() if row["item_id"] == item_id), None)
    if item is not None:
        _check_resume([item])
        _set_paused(item, False)
    return {"status": "paused" if item and item["paused"] else "resumed"}


@router.post("/{item_id}/cancel")
async def cancel_download(item_id: str):
    return await _cancel_download(item_id)


async def _cancel_download(item_id, *, expected=None):
    # Queue items: just remove. Downloading items: delete the file being
    # written right away (the transfer thread's with-block closes the handle
    # when its callback raises, so deleting here is safe), then signal cancel.
    async with _queue_lock:
        current = _downloading.get(item_id)
        queued = next((q for q in _download_queue if q["item_id"] == item_id and q["status"] == "queued"), None)
        if expected is not None and current is not expected and queued is not expected:
            return {"status": "not_found"}
        if current is not None and current.get("status") in ("completed", "failed"):
            return {"status": "finishing" if current["status"] == "completed" else "not_found"}
        if current is not None and current.get("publication_complete"):
            # Atomic publication won the race. A late cancel must not report
            # success while leaving the fully verified output behind (#101).
            return {"status": "finishing"}
        item = _downloading.pop(item_id, None)
        for i, q in enumerate(_download_queue):
            if q is item or (q["item_id"] == item_id and q["status"] == "queued"):
                _download_queue.pop(i)
                break
        cancelled = item or queued
        if cancelled is not None:
            cancelled["status"] = "cancelled"
        cancel_ev = _cancel_events.setdefault(item_id, asyncio.Event())
        cancel_ev.set()
        gen = _item_gen.get(item_id, 0)
    # Abort the in-flight rip task so the worker reaches its cleanup fast,
    # instead of waiting for the album/playlist internals to unwind (they
    # resolve every remaining track serially and can take minutes).
    rip_task = _rip_tasks.get(item_id)
    if rip_task is not None and not rip_task.done():
        rip_task.cancel()
    if item is not None and item.get("source") != "apple_music":
        # Give the transfer thread a moment to close its file handle, then
        # sweep in the background so the cancel endpoint stays responsive.
        await asyncio.sleep(0.5)
        asyncio.get_running_loop().create_task(
            _sweep_cancelled(item, cancel_ev, gen)
        )
    return {"status": "cancelled"}


@router.post("/{item_id}/retry")
async def retry_download(item_id: str):
    failure = next((f for f in _failed if item_id in (f["item_id"], f.get("failure_id"))), None)
    return await _retry_failed(failure, single=True) if failure is not None else {"status": "not_found"}


async def _retry_failed(f, *, single=False):
    async with _retry_lock:
        if not any(item is f for item in _failed):
            return {"status": "not_found"}
        request = DownloadRequest(item_id=f.get("source_id", f["item_id"]), media_type=f.get("media_type", "track"),
            quality=f.get("quality"), source=f.get("source", "qobuz"))
        options = {}
        if f.get("_recovery_context"):
            options["provider_context"] = f["_recovery_context"]
        if single and request.source == "apple_music" and _apple_queue_held():
            options["single_retry"] = True
        if "_apple_flac" in f:
            options["apple_flac"] = f["_apple_flac"]
        if request.media_type in ("album", "playlist") and (f.get("_recovery_source_context") or f.get("_resume")):
            resume = await _read_task(_collection_retry, f)
            if not any(item is f for item in _failed):
                return {"status": "not_found"}
            if resume:
                if (f.get("_generation") != _item_gen.get(f["item_id"])
                        or resume["context"] != _recovery_context_signature(request.source)):
                    raise _recovery_error("recovery_context_changed")
                options["resume"] = resume
        result = await _add_to_queue(request, **options) if options else await add_to_queue(request)
        if result["status"] == "queued" and f in _failed:
            _failed.remove(f)
        return result


# Recovery state is per process/failure and intentionally never persisted (#102).
_recovery_offers = {}
_recovery_lock = asyncio.Lock()
_RECOVERY_TTL = 300
_qobuz_context_config = None
_qobuz_context_epoch = 0


def _public_item(item):
    private = {"download_errors", "transfer_errors", "short_responses", "transfer_complete",
        "verification_results", "completed_files", "completed_realpaths", "failed_files", "completed_occurrences"}
    return {key: value for key, value in item.items() if not key.startswith("_") and key not in private}


def _recovery_error(code):
    return HTTPException(409, {"code": code, "message": "The quality recovery request could not be completed."})


def _recovery_settings():
    from auth import apple_settings
    cfg = get_config().session
    return {"root": _canonical(os.path.expanduser(cfg.downloads.folder)), "folder": cfg.filepaths.folder_format,
        "track": cfg.filepaths.track_format, "quality": cfg.qobuz.quality,
        "artwork": [cfg.artwork.embed, cfg.artwork.embed_size, cfg.artwork.save_artwork, cfg.artwork.saved_max_width],
        "playlist": [cfg.metadata.set_playlist_to_album, cfg.metadata.renumber_playlist_tracks], **apple_settings()}


def _recovery_context_signature(source):
    global _qobuz_context_config, _qobuz_context_epoch
    if source == "apple_music":
        from apple_integration import get_provider
        provider = get_provider()
        identity = [id(getattr(provider, "api", None)), getattr(provider, "_quality_epoch", None),
                    provider.status() if callable(getattr(provider, "status", None)) else {}]
    else:
        config = get_config()
        # Logout replaces the singleton. Retain the reference rather than a
        # bare id so allocator reuse cannot revive a previous proposal (#102).
        if config is not _qobuz_context_config:
            _qobuz_context_config = config
            _qobuz_context_epoch += 1
        cfg = config.session.qobuz
        identity = [_qobuz_context_epoch, cfg.email_or_userid, cfg.password_or_token, cfg.use_auth_token]
    return hashlib.sha256(json.dumps([source, identity, _recovery_settings()], sort_keys=True, default=str).encode()).hexdigest()


def _recovery_authenticated(source):
    if source == "apple_music":
        from apple_integration import get_provider, _session_lock
        return get_provider().status()["authenticated"] and not _session_lock.locked()
    import auth
    auth.get_config()
    return bool(auth._logged_in or auth._DEV_MODE)


def _apple_recovery_options():
    from auth import apple_settings
    cfg = get_config().session
    return {"download_folder": cfg.downloads.folder, "folder_format": cfg.filepaths.folder_format,
        "track_format": cfg.filepaths.track_format, "embed_cover": cfg.artwork.embed,
        "embed_size": cfg.artwork.embed_size, "save_artwork": cfg.artwork.save_artwork,
        "saved_max_width": cfg.artwork.saved_max_width, "set_playlist_to_album": cfg.metadata.set_playlist_to_album,
        "renumber_playlist_tracks": cfg.metadata.renumber_playlist_tracks, **apple_settings()}


class _RecoveryTransportError(RuntimeError):
    pass


def _qobuz_response_variant(raw):
    bits, rate = raw.get("bit_depth"), raw.get("sampling_rate")
    if type(bits) is not int or type(rate) not in (float, int) or not math.isfinite(rate) or rate <= 0:
        return None
    rate = rate * 1000 if rate < 1000 else rate
    if int(rate) != rate:
        return None
    return normalize_variant({"codec": "flac", "bit_depth": bits, "sample_rate": int(rate)})


def _observe_qobuz_variants(client):
    from contextvars import ContextVar
    response_spec = ContextVar("qrip_qobuz_specs", default=None)
    request_file = client._request_file_url
    downloadable = client.get_downloadable
    async def observed_request(*args, **kwargs):
        status, raw = await request_file(*args, **kwargs)
        slot = response_spec.get()
        if slot is not None:
            slot["variant"] = _qobuz_response_variant(raw) if status == 200 else None
        return status, raw
    async def observed_downloadable(track_id, quality):
        slot = {}
        token = response_spec.set(slot)
        try:
            result = await downloadable(track_id, quality)
        finally:
            response_spec.reset(token)
        result._qrip_variant = slot.get("variant") if result.extension == "flac" else None
        result._qrip_quality = quality
        return result
    client._request_file_url = observed_request
    client.get_downloadable = observed_downloadable


async def _observed_original_transfer(path, url, headers, callback, item):
    """Same stream/chunk/callback control, but safe GET facts before tagging."""
    import requests
    attempt = {"attempt_id": uuid4().hex, "variant": item.get("_path_variants", {}).get(path),
        "stage": "original", "postprocess_untouched": True, "http_status": None,
        "transfer_complete": False, "received_bytes": 0, "declared_bytes": None,
        "content_encoding": None, "fault_class": None, "_snapshot": None}
    item.setdefault("_raw_attempts", {}).setdefault(path, []).append(attempt)
    failure = None
    generation = item.get("_generation", _item_gen.get(item["item_id"]))
    def current():
        return (not _cancel_events.get(item["item_id"], asyncio.Event()).is_set()
            and _item_gen.get(item["item_id"], generation) == generation and _active_item is item)
    try:
        with requests.get(url, headers=headers, allow_redirects=True, stream=True, timeout=(15, 45)) as response:
            attempt["http_status"] = response.status_code
            attempt["mime"] = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            attempt["content_encoding"] = response.headers.get("Content-Encoding", "identity").strip().lower()
            length = response.headers.get("Content-Length", "")
            attempt["declared_bytes"] = int(length) if length.isdecimal() else None
            if response.status_code != 200 or attempt["mime"] in ("text/html", "application/json", "text/plain"):
                attempt["fault_class"] = "http"
                raise _RecoveryTransportError("The audio server returned an unexpected response.")
            # A cancelled transfer may only finish requests.get after requeue.
            # Do not let the old generation truncate the new task's output.
            if not current():
                raise _CancelledError(item["item_id"])
            with open(path, "wb") as output:
                for index, chunk in enumerate(response.iter_content(chunk_size=2**17)):
                    if not current():
                        raise _CancelledError(item["item_id"])
                    output.write(chunk)
                    attempt["received_bytes"] += len(chunk)
                    callback(len(chunk))
                    if index % 8 == 0:
                        await asyncio.sleep(0)
            attempt["transfer_complete"] = (attempt["declared_bytes"] is not None and attempt["declared_bytes"] > 0
                and attempt["received_bytes"] == attempt["declared_bytes"] and attempt["content_encoding"] == "identity")
            if attempt["content_encoding"] == "identity" and attempt["declared_bytes"] is not None and attempt["received_bytes"] != attempt["declared_bytes"]:
                attempt["fault_class"] = "truncation_unknown"
                raise _IncompleteTransferError("The original audio response was incomplete.")
    except requests.exceptions.ChunkedEncodingError as error:
        # An explicit reset/timeout is a known operational fault, not an offer.
        text = str(error).lower()
        attempt["fault_class"] = "network" if any(word in text for word in ("reset", "timed out", "timeout")) else "truncation_unknown"
        # urllib3 can receive one byte, then throw before requests yields its
        # first 128 KiB chunk. Keep framing facts, not exception text/URLs (#147).
        from urllib3.exceptions import IncompleteRead
        nested = error
        for _ in range(4):
            if isinstance(nested, (IncompleteRead, http.client.IncompleteRead)):
                partial = nested.partial
                attempt['early_eof'] = True
                attempt['partial_bytes'] = len(partial) if isinstance(partial, bytes) else partial
                break
            nested = next((arg for arg in getattr(nested, 'args', ()) if isinstance(arg, BaseException)), None)
            if nested is None:
                break
        failure = error
        raise _IncompleteTransferError("The original audio response was interrupted.") from None
    except requests.RequestException as error:
        attempt["fault_class"] = "network"
        failure = error
        raise _RecoveryTransportError("The audio transfer could not complete.") from None
    except OSError as error:
        attempt["fault_class"] = "io"
        failure = error
        raise
    except BaseException as error:
        failure = error
        if not isinstance(error, Exception):
            attempt["fault_class"] = "cancelled"
        raise
    finally:
        # This code runs in the transfer thread, after the writer has closed.
        if not current():
            attempt["fault_class"] = "cancelled"
        if current() and attempt["fault_class"] != "cancelled" and item.get("download_root") and os.path.isfile(path) and attempt["received_bytes"]:
            try:
                with _raw_directory_lock:
                    directory = item.get("_raw_directory")
                    if directory is None:
                        directory = tempfile.mkdtemp(prefix=".qrip-raw-", dir=item["download_root"])
                        item["_raw_directory"] = directory
                snapshot = os.path.join(directory, attempt["attempt_id"] + ".flac")
                shutil.copyfile(path, snapshot)
                if not current():
                    os.unlink(snapshot)
                    try:
                        os.rmdir(directory)
                    except OSError:
                        pass
                else:
                    attempt["_snapshot"] = snapshot
            except OSError:
                attempt["fault_class"] = "io"
        if failure is not None:
            attempt["transfer_complete"] = False


class _OccurrencePending:
    def __init__(self, pending, key, item):
        self.pending, self.key, self.item = pending, key, item
    def __getattr__(self, name):
        return getattr(self.pending, name)
    def with_config(self, config):
        return _OccurrencePending(replace(self.pending, config=config), self.key, self.item)
    async def resolve(self):
        if self.key in self.item.get('_retained_qobuz', {}):
            if str(self.id) != self.item['_retained_qobuz'][self.key]['id']:
                raise _recovery_error('recovery_context_changed')
            return None
        if ('_retained_qobuz' in self.item and '_resume' not in self.item
                and self.key not in self.item.get('_recovery_overrides', {})):
            return None  # A confirmed occurrence retry must not fetch other failures.
        pending = self.pending
        override = self.item.get("_recovery_overrides", {}).get(self.key)
        if override:
            config = copy.deepcopy(pending.config)
            config.session.qobuz.quality = override["_profile"]
            pending = replace(pending, config=config)
        try:
            track = await pending.resolve()
        except _UnavailableTrack as error:
            if str(self.id) != error.track_id:
                raise
            position = int(self.key.rsplit(":", 1)[1])
            self.item.setdefault("skipped_tracks", []).append({"position": position, "title": error.title})
            if self.item.get("track_count"):
                self.item["track_count"] -= 1
                _transfer_progress(self.item)
            return None
        if track is not None:
            self.item.setdefault("_track_keys", {})[id(track)] = self.key
            if override and not same_variant(getattr(track.downloadable, "_qrip_variant", None), override["to"]):
                raise _RecoveryTransportError("The proposed original variant is no longer available.")
        return track


def _bind_qobuz_occurrences(item, media):
    prefix = item.get("source_id", item["item_id"])
    if item["media_type"] == "track":
        item.setdefault("_track_keys", {})[id(media)] = f"{prefix}:1"
    else:
        # PlaylistMetadata drops unavailable rows. Never let that shift the
        # occurrence keys used by retries, especially for repeated IDs (#169).
        positions = item.get("_playable_positions")
        if positions is None:
            positions = range(1, len(media.tracks) + 1)
        elif (len(positions) != len(media.tracks) or any(
                str(track.id) != str(item["catalog_occurrence_ids"][position - 1])
                for position, track in zip(positions, media.tracks))):
            raise _IncompleteCollectionError("The resolved tracks do not match the catalog.")
        media.tracks = [_OccurrencePending(track, f"{prefix}:{position}", item)
                        for position, track in zip(positions, media.tracks)]


def _raw_failure_signature(reason):
    reason = (reason or "").lower()
    if "crc-8" in reason:
        return "media_corruption", "frame_crc8"
    if "crc-16" in reason:
        return "media_corruption", "frame_crc16"
    if any(word in reason for word in ("truncat", "incomplete", "sample count", "too small", "no audio")):
        return "truncation_unknown", "source_truncated"
    return "original_ambiguity", "raw_audio_invalid"


async def _qobuz_evidence(item, path):
    from verify import verify_flac
    evidence = []
    for attempt in item.get("_raw_attempts", {}).get(path, ())[-3:]:
        if not attempt.get("_snapshot"):
            if attempt.get('early_eof'):
                evidence.append({key: value for key, value in attempt.items() if not key.startswith('_')})
            continue
        entry = {key: value for key, value in attempt.items() if not key.startswith("_")}
        try:
            reason = await _read_task(verify_flac, attempt["_snapshot"])
            probe = await probe_media(attempt["_snapshot"], variant=attempt.get("variant"), integrity_result=reason)
        except asyncio.CancelledError:
            raise
        except Exception:
            entry["fault_class"] = "tool"
            evidence.append(entry)
            continue
        entry.update(probe)
        actual = probe.get("actual_variant")
        entry["source_certain"] = bool(actual and same_variant(actual, entry.get("variant")))
        entry["plaintext_certain"] = entry["source_certain"]  # Native Qobuz FLAC has no local decryption stage.
        if entry.get("fault_class") is None:
            entry["fault_class"], entry["failure_signature"] = _raw_failure_signature(reason) if reason else ("postprocess", "raw_valid")
        else:
            entry["failure_signature"] = "source_truncated" if entry["fault_class"] == "truncation_unknown" else entry["fault_class"]
        if entry["fault_class"] == "media_corruption" and entry.get("non_truncation_proven") is not True:
            entry["fault_class"], entry["failure_signature"] = "truncation_unknown", "source_truncated"
        entry["integrity"] = "corrupt" if reason and entry["fault_class"] == "media_corruption" else "truncated" if reason else "passed"
        if entry["strict_decode"] == "passed" and reason:
            entry["fault_class"] = "validator_disagreement"
        elif entry["strict_decode"] in ("tool_error", "io_error", "unsupported", "unknown"):
            entry["fault_class"] = "tool"
        with open(attempt["_snapshot"], "rb") as original:
            original_flac_magic = original.read(4) == b"fLaC"
        if not original_flac_magic or entry.get("mime") not in ("audio/flac", "audio/x-flac", "application/octet-stream"):
            entry["fault_class"] = "http"
        evidence.append(entry)
    return evidence


async def _next_qobuz_variant(client, track_id, quality, original):
    cap = {2: (16, 44100), 3: (24, 96000), 4: (24, 192000)}.get(quality)
    if cap is None:
        return None
    for profile in range(quality - 1, 1, -1):
        try:
            downloadable = await client.get_downloadable(str(track_id), profile)
        except Exception:
            return None  # Unknown availability is not permission to skip a tier.
        actual = normalize_variant(getattr(downloadable, "_qrip_variant", None))
        # A server/profile anomaly is not permission to exceed the user's
        # original ceiling or to guess past this candidate (#102).
        if actual is None or actual["bit_depth"] > cap[0] or actual["sample_rate"] > cap[1]:
            return None
        if same_variant(actual, original):
            continue
        if strictly_lower(actual, original):
            return {"to": actual, "_profile": profile}
        return None
    return None


async def _qobuz_recovery_candidates(item):
    from auth import qobuz_client
    tracks = []
    async with qobuz_client() as client:
        _observe_qobuz_variants(client)
        # The collection's ordering is relevant to occurrence overrides.
        if item["media_type"] != "track":
            from search_quality import complete_collection
            _, records = await complete_collection(client, item["source_id"], item["media_type"])
            if [str(row.get("id")) for row in records] != [str(value) for value in item.get("catalog_occurrence_ids", ())]:
                raise _recovery_error("recovery_context_changed")
        for key, context in item.get("_recovery_context", {}).items():
            if not context.get("decision", {}).get("eligible"):
                continue
            candidate = await _next_qobuz_variant(client, context["id"], item["quality"], context["from"])
            if candidate:
                context["candidate"] = candidate
                tracks.append({"key": key, "id": context["id"], "title": context["title"], "from": context["from"], "to": candidate["to"]})
    return tracks


async def _finish_qobuz_recovery(item, failures, media, client, cfg, expected):
    remaining = []
    contexts = item.setdefault("_recovery_context", {})
    for key in item.get('_recovery_overrides', {}):
        if key in contexts:
            contexts[key]['decision'] = {'eligible': False, 'reason_code': 'recovery_unavailable', 'mode': None}
    for path, track_id, reason in failures:
        key = item.get("_path_keys", {}).get(path)
        if not key or not track_id:
            remaining.append((path, track_id, reason)); continue
        evidence = await _qobuz_evidence(item, path)
        decision = assess_recovery(evidence, automatic_used=key in item.get("_recovery_overrides", {}))
        if not decision['eligible']:
            decision = assess_short_response(evidence, automatic_used=key in item.get('_recovery_overrides', {}))
        original = normalize_variant(evidence[-1].get("variant")) if evidence else None
        if not decision["eligible"] or original is None:
            remaining.append((path, track_id, reason)); continue
        context = {"id": str(track_id), "title": item.get("_path_titles", {}).get(path, os.path.basename(path)),
            "from": original, "profile": item["quality"], "decision": decision, "evidence": evidence}
        contexts[key] = context
        candidate = await _next_qobuz_variant(client, track_id, item["quality"], original)
        if candidate is None:
            context["decision"] = {"eligible": False, "reason_code": "recovery_unavailable"}
            remaining.append((path, track_id, reason)); continue
        context["candidate"] = candidate
        if decision["mode"] != "automatic":
            remaining.append((path, track_id, reason)); continue
        override = {"from": original, "to": candidate["to"], "_profile": candidate["_profile"],
            "reason_code": decision["reason_code"], "mode": "automatic"}
        item.setdefault("_recovery_overrides", {})[key] = override
        context["decision"]["eligible"] = False  # A failed lower attempt never cascades.
        try:
            item["phase"] = "recovering"
            retry = copy.deepcopy(cfg); retry.session.qobuz.quality = candidate["_profile"]
            await _redownload_track(path, track_id, media, client, retry, use_cd=True, occurrence_key=key)
            failed = await asyncio.to_thread(_verify_item, item, expected, paths={path})
            validated = await probe_media(path, variant=candidate["to"])
            if failed or validated["strict_decode"] != "passed" or not same_variant(validated.get("actual_variant"), candidate["to"]):
                raise RuntimeError("The next original lossless variant did not pass validation.")
            item.setdefault("quality_recoveries", []).append({"title": context["title"], "path": path,
                "from": original, "to": candidate["to"], "reason_code": decision["reason_code"], "mode": "automatic"})
        except asyncio.CancelledError:
            raise
        except _CancelledError:
            raise
        except Exception:
            remaining.append((path, track_id, "The next original lossless variant failed validation."))
    eligible = [context for context in contexts.values() if context.get("decision", {}).get("eligible")]
    item["recovery"] = {"eligible": bool(eligible), "reason_code": eligible[0]["decision"]["reason_code"] if eligible else "recovery_unavailable"}
    return remaining


class RecoveryConfirmRequest(BaseModel):
    proposal_id: str = Field(min_length=1, max_length=128)
    confirmed: StrictBool = False


def _failed_record(failure_id):
    return next((item for item in _failed if item.get("failure_id") == failure_id), None)


async def _recovery_candidates(item):
    if item.get("source") == "apple_music":
        from apple_integration import get_provider
        return await get_provider().recovery_candidates(item, _apple_recovery_options())
    return await _qobuz_recovery_candidates(item)


@router.get("/failed/{failure_id}/recovery")
async def recovery_proposal(failure_id: str):
    item = _failed_record(failure_id)
    if item is None or not _recovery_authenticated(item.get("source", "qobuz")):
        raise _recovery_error("recovery_unavailable")
    source = item.get("source", "qobuz")
    context = _recovery_context_signature(source)
    if item.get("_recovery_source_context") != context or item.get("_generation") != _item_gen.get(item["item_id"]):
        raise _recovery_error("recovery_context_changed")
    tracks = await _recovery_candidates(item)
    if _failed_record(failure_id) is not item or _recovery_context_signature(source) != context or not _recovery_authenticated(source):
        raise _recovery_error("recovery_context_changed")
    if not tracks:
        return {"eligible": False, "reason_code": "recovery_unavailable", "tracks": [], "retry_scope": "task"}
    offer = {"proposal_id": uuid4().hex, "expires": time.monotonic() + _RECOVERY_TTL, "context": context,
        "tracks": copy.deepcopy(tracks), "consumed": False, "item": item,
        "selection": {key: value.get("candidate", {}).get("_profile") for key, value in item.get("_recovery_context", {}).items()} if source == "qobuz" else None}
    _recovery_offers[failure_id] = offer
    while len(_recovery_offers) > 128:
        _recovery_offers.pop(next(iter(_recovery_offers)))
    return {"proposal_id": offer["proposal_id"], "eligible": True, "reason_code": item.get("recovery", {}).get("reason_code", "recovery_unavailable"),
            "tracks": tracks, "retry_scope": "failed_tracks" if source == 'qobuz' else "task"}


@router.post("/failed/{failure_id}/recover")
async def confirm_recovery(failure_id: str, body: RecoveryConfirmRequest):
    if body.confirmed is not True:
        raise _recovery_error("recovery_not_confirmed")
    async with _recovery_lock:
        offer = _recovery_offers.get(failure_id)
        if not offer or offer["proposal_id"] != body.proposal_id or offer["expires"] < time.monotonic():
            raise _recovery_error("recovery_offer_expired")
        item = offer["item"]; source = item.get("source", "qobuz")
        if not _recovery_authenticated(source) or _recovery_context_signature(source) != offer["context"]:
            raise _recovery_error("recovery_context_changed")
        if offer["consumed"]:
            return {"status": "already_queued"}
        if _failed_record(failure_id) is not item or item.get("_generation") != _item_gen.get(item["item_id"]):
            raise _recovery_error("recovery_context_changed")
        if source == "apple_music":
            from apple_integration import get_provider
            valid = await get_provider().validate_recovery(item, _apple_recovery_options(), offer["tracks"])
        else:
            valid = await _recovery_candidates(item) == offer["tracks"]
            valid = valid and offer["selection"] == {key: value.get("candidate", {}).get("_profile") for key, value in item.get("_recovery_context", {}).items()}
        if not valid or _recovery_context_signature(source) != offer["context"] or not _recovery_authenticated(source):
            raise _recovery_error("recovery_context_changed")
        overrides = {}
        for track in offer["tracks"]:
            overrides[track["key"]] = {"from": track["from"], "to": track["to"], "reason_code": item["recovery"]["reason_code"], "mode": "confirmed"}
            if source == "qobuz":
                overrides[track["key"]]["_profile"] = item["_recovery_context"][track["key"]]["candidate"]["_profile"]
        try:
            retained = await _read_task(_retained_qobuz_files, item, overrides) if source == 'qobuz' else None
        except OSError:
            raise _recovery_error('recovery_context_changed') from None
        if (_failed_record(failure_id) is not item or item.get('_generation') != _item_gen.get(item['item_id'])
                or _recovery_context_signature(source) != offer['context'] or not _recovery_authenticated(source)):
            raise _recovery_error('recovery_context_changed')
        result = await _add_to_queue(DownloadRequest(item_id=item.get("source_id", item["item_id"]),
            media_type=item["media_type"], quality=item["quality"], source=source),
            recovery_overrides=overrides, recovery_context=offer["context"], proposal_id=body.proposal_id,
            provider_context=item.get("_recovery_context"),
            apple_flac=item.get("_apple_flac"), retained_qobuz=retained)
        if result["status"] == "already_queued":
            existing = _downloading.get(item["item_id"]) or next((row for row in _download_queue if row["item_id"] == item["item_id"] and row["status"] == "queued"), {})
            if existing.get("_recovery_proposal_id") != body.proposal_id:
                raise _recovery_error("recovery_context_changed")
        offer["consumed"] = True
        if item in _failed:
            _failed.remove(item)
        return result


def _file_signature(path: str) -> tuple | None:
    info = os.lstat(path)
    if stat.S_ISREG(info.st_mode):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return None


def _canonical(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(path))))


def _under(path, root):
    try:
        return os.path.commonpath((_canonical(path), _canonical(root))) == _canonical(root)
    except (OSError, ValueError, TypeError):
        return False


def _remember_download_root(item, folder):
    item.setdefault("download_root", _canonical(os.path.expanduser(folder)))


def _completed_snapshot(item):
    signatures, realpaths, hashes = {}, {}, {}
    for path in set(item.get("written_files", ())) | _retained_paths(item):
        try:
            signature = _file_signature(path)
            if signature is not None:
                signatures[str(path)] = signature
                realpaths[str(path)] = _canonical(path)
                digest = _completed_content_hash(path, signature)
                if digest is not None:
                    hashes[str(path)] = digest
        except (OSError, TypeError):
            pass
    item["completed_files"] = signatures
    item["completed_realpaths"] = realpaths
    item["_completed_hashes"] = hashes


def _collection_retry(item):
    """Only reuse verified, postprocessed occurrences from this same failed run."""
    if item.get("source") == "apple_music":
        saved = item.get("_apple_resume") or item.get("_resume")
        if saved:
            return {"context": item.get("_recovery_source_context"), **saved}
        return None
    if not item.get("catalog_occurrence_ids") or not item.get("_path_keys"):
        return item.get("_resume")
    finished = {(row["path"], str(row["id"])) for row in item.get("completed_occurrences", ())}
    excluded = {key for path, key in item.get("_path_keys", {}).items()
                if (path, str(item.get("track_map", {}).get(path))) not in finished
                or not os.path.lexists(path)}
    try:
        files = _retained_qobuz_files(item, excluded)
    except OSError:
        raise _recovery_error("recovery_context_changed") from None
    if files:
        return {"context": item["_recovery_source_context"], "files": files,
                "ids": item["catalog_occurrence_ids"], "positions": item["_playable_positions"]}
    return None


def _retained_qobuz_files(item, overrides):
    """Bind verified sibling files to their original occurrences (#147, #169)."""
    retained = {}
    for path, key in item.get('_path_keys', {}).items():
        if key in overrides:
            continue
        checked = item.get('verification_results', {}).get(path, {})
        if checked.get('verified') is not True:
            continue
        signature = _file_signature(path)
        if (signature is None or signature != checked.get('signature')
                or not _under(path, item['download_root'])):
            raise _recovery_error('recovery_context_changed')
        digest = _completed_content_hash(path, signature)
        if digest is None:
            raise _recovery_error('recovery_context_changed')
        retained[key] = {'id': str(item['track_map'][path]), 'path': path,
            'signature': signature, 'digest': digest, 'verification': copy.deepcopy(checked),
            'variant': item.get('_path_variants', {}).get(path),
            'title': item.get('_path_titles', {}).get(path, ''),
            'transfer_complete': item.get('transfer_complete', {}).get(path, False)}
    return retained


def _restore_retained_qobuz(item):
    _check_retained_qobuz(item)
    for key, record in item.get('_retained_qobuz', {}).items():
        path = record['path']
        item.setdefault('track_map', {})[path] = record['id']
        item.setdefault('_path_keys', {})[path] = key
        item.setdefault('_path_titles', {})[path] = record['title']
        item.setdefault('_path_variants', {})[path] = record['variant']
        item.setdefault('verification_results', {})[path] = copy.deepcopy(record['verification'])
        item.setdefault('transfer_complete', {})[path] = record['transfer_complete']
        item.setdefault('completed_occurrences', []).append({'id': record['id'], 'path': path})
    # Until the complete retry succeeds, these files are not this run's writes:
    # cancelling it must never sweep successful tracks from the previous run.


def _retained_paths(item):
    return {record['path'] for record in item.get('_retained_qobuz', {}).values()}


def _check_retained_qobuz(item):
    for record in item.get('_retained_qobuz', {}).values():
        path = record['path']
        try:
            if (_under(path, item['download_root']) and _file_signature(path) == record['signature']
                    and _completed_content_hash(path, record['signature']) == record['digest']):
                continue
        except OSError:
            pass
        raise _recovery_error('recovery_context_changed')


def _completed_content_hash(path, signature):
    """Confirm metadata-only changes without trusting ctime alone (#115)."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        opened = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if not stat.S_ISREG(info.st_mode) or opened != signature:
            return None
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest() if _file_signature(path) == signature else None


def _active_paths():
    active = _active_item or {}
    paths = set(active.get("written_files", ())) | set(active.get("track_map", ()))
    if active.get("current_file"):
        paths.add(active["current_file"])
    return {_canonical(path) for path in paths if path}


def _active_conflicts(path):
    if _canonical(path) in _active_paths():
        return True
    active = _active_item or {}
    root = active.get("download_root")
    # A resolving re-download may not know its individual paths yet. Protect
    # its shared album/playlist folder, but not an unrelated whole root.
    folders = set(active.get("task_folders", ()))
    if active.get("task_folder"):
        folders.add(active["task_folder"])
    return any(folder and (not root or _canonical(folder) != _canonical(root)) and _under(path, folder)
        for folder in folders)


def _protected_roots(item):
    roots = {row.get("download_root") for row in [item, *_completed, *_downloading.values()]}
    current = _safe_root()
    if current:
        roots.add(current)
    return {_canonical(root) for root in roots if root}


def _cleanup_empty_dirs(item):
    """Prune only empty task ancestors, bounded by the task's original root."""
    root = item.get("download_root")
    results = []
    if not root:
        return results  # Old records without a boundary may unlink by signature only.
    root = _canonical(root)
    protected = _protected_roots(item)
    active = _active_paths()
    folders = set(item.get("task_folders", ())) | set(item.get("created_dirs", ()))
    if item.get("task_folder"):
        folders.add(item["task_folder"])
    folders.update(os.path.dirname(path) for path in item.get("written_files", ()) if path)
    folders.update(os.path.dirname(path) for path in item.get("completed_files", ()) if path)
    candidates = set()
    for folder in folders:
        if not _under(folder, root):
            continue
        directory = os.path.abspath(folder)
        while _canonical(directory) != root and _under(directory, root):
            candidates.add(directory)
            parent = os.path.dirname(directory)
            if parent == directory:
                break
            directory = parent
    for directory in sorted(candidates, key=lambda path: len(path.split(os.sep)), reverse=True):
        canonical = _canonical(directory)
        if canonical in protected or os.path.islink(directory) or not os.path.isdir(directory):
            continue
        active_folders = set((_active_item or {}).get("task_folders", ()))
        if (_active_item or {}).get("task_folder"):
            active_folders.add(_active_item["task_folder"])
        if any(_under(path, directory) for path in active) or any(_under(folder, directory) for folder in active_folders):
            continue
        try:
            # Finder creates this bookkeeping file after a folder is shown.
            # Only its real binary signature is metadata; do not delete an
            # arbitrary user file merely because it has the same name.
            names = os.listdir(directory)
            if names == [".DS_Store"]:
                metadata = os.path.join(directory, ".DS_Store")
                info = os.lstat(metadata)
                if stat.S_ISREG(info.st_mode) and info.st_size <= 1024 * 1024:
                    with open(metadata, "rb") as source:
                        finder_metadata = source.read(8) == b"\x00\x00\x00\x01Bud1"
                    if finder_metadata:
                        os.unlink(metadata)
            os.rmdir(directory)
            results.append({"path": directory, "status": "deleted"})
        except FileNotFoundError:
            pass
        except OSError as error:
            # Non-empty/shared folders intentionally retain other people's
            # contents. Permission/lock failures must stay retryable (#115).
            if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                results.append({"path": directory, "status": "failed", "reason": "delete_failed"})
    return results


def _delete_completed_files(item):
    root = item.get("download_root")
    files = []
    signatures = item.get("completed_files", {})
    for path in sorted(set(signatures) | set(item.get("written_files", ()))):
        result = {"path": path, "status": "retained"}
        try:
            signature = signatures.get(path)
            recorded = item.get("completed_realpaths", {}).get(path)
            if not path or (root and not _under(path, root)) or (recorded is not None and _canonical(path) != recorded):
                result["reason"] = "unsafe_path"
            elif _active_conflicts(path):
                result["reason"] = "active_download"
            else:
                current = _file_signature(path)
                digest = item.get("_completed_hashes", {}).get(path)
                unchanged = current == signature and current is not None
                # On Windows ctime is creation time, not a change counter.
                # Matching metadata must not bypass the saved digest (#117).
                if current and signature and current[:4] == signature[:4] and digest:
                    unchanged = _completed_content_hash(path, current) == digest
                if not signature or not digest:
                    result["reason"] = "snapshot_missing"
                elif not unchanged or _file_signature(path) != current:
                    result["reason"] = "file_changed"
                elif _active_conflicts(path):
                    result["reason"] = "active_download"
                else:
                    os.unlink(path)
                    result["status"] = "deleted"
        except FileNotFoundError:
            result["status"] = "missing"
        except OSError:
            result.update(status="failed", reason="delete_failed")
        files.append(result)
    return {"files": files, "directories": _cleanup_empty_dirs(item)}


def _audio_tag_number(audio, key):
    values = audio.get(key)
    if not isinstance(values, (list, tuple)) or len(values) != 1:
        return None
    parts = str(values[0]).strip().split("/")
    if not 1 <= len(parts) <= 2:
        return None
    parts = [part.strip() for part in parts]
    if any(len(part) > 9 or not part.isascii() or not part.isdecimal() or int(part) <= 0 for part in parts):
        return None
    number = int(parts[0])
    if len(parts) == 2 and number > int(parts[1]):
        return None
    return number


def _qobuz_completed_files(item):
    """Read actual containers, preserving unknown verification as unknown."""
    from mutagen import File as audio_file
    rows = []
    results = item.get("verification_results", {})
    candidates = dict.fromkeys([*item.get("track_map", {}), *item.get("written_files", ())])
    for path in candidates:
        if not str(path).lower().endswith((".flac", ".mp3")):
            continue
        try:
            signature = _file_signature(path)
            audio = audio_file(path, easy=True)
            if signature is None:
                continue
            if audio is None or audio.info.length <= 0:
                raise ValueError("unreadable audio")
            info = audio.info
            title = (audio.get("title") or [os.path.splitext(os.path.basename(path))[0]])[0]
            artist = (audio.get("artist") or [""])[0]
            codec = "flac" if str(path).lower().endswith(".flac") else "mp3"
            checked = results.get(path, {})
            verified = bool(checked.get("verified") and checked.get("signature") == signature)
            row = {"id": str(item.get("track_map", {}).get(path, "")),
                "source_id": str(item.get("track_map", {}).get(path, "")), "source": "qobuz",
                "title": str(title), "artist": str(artist), "path": str(path), "codec": codec,
                "track_number": _audio_tag_number(audio, "tracknumber"),
                "disc_number": _audio_tag_number(audio, "discnumber"),
                "sample_rate": int(info.sample_rate), "bit_depth": getattr(info, "bits_per_sample", None) if codec == "flac" else None,
                "channels": info.channels, "duration": float(info.length), "size": os.path.getsize(path),
                "verified": verified, "verification_status": "verified" if verified else "unknown",
                "verification_method": checked.get("method", "unknown") if verified else "unknown"}
            if codec == "mp3":
                row["bitrate"] = getattr(info, "bitrate", None)
            rows.append(row)
        except Exception:
            try:
                if _file_signature(path) is not None:
                    rows.append({"id": str(item.get("track_map", {}).get(path, "")),
                        "source_id": str(item.get("track_map", {}).get(path, "")), "source": "qobuz",
                        "title": os.path.splitext(os.path.basename(path))[0], "artist": "", "path": str(path),
                        "codec": "unknown", "sample_rate": None, "bit_depth": None, "channels": None,
                        "track_number": None, "disc_number": None,
                        "duration": None, "size": os.path.getsize(path), "verified": False,
                        "verification_status": "unknown", "verification_method": "unknown"})
            except OSError:
                pass
    # Playlist positions can be global while disc tags still describe each
    # source album. Only renumbered playlist track tags define its order.
    if item.get("media_type") == "playlist":
        if item.get("renumber_playlist_tracks") is True:
            rows.sort(key=lambda row: (0, row["track_number"]) if row.get("track_number") is not None else (1, 0))
    else:
        rows.sort(key=lambda row: (0, row["disc_number"], row["track_number"])
                  if row.get("disc_number") is not None and row.get("track_number") is not None else (1, 0, 0))
    item["files"] = rows
    item["verified"] = bool(rows) and all(row["verified"] for row in rows)
    if len(rows) == 1:
        item["actual_quality"] = {key: rows[0][key] for key in ("codec", "sample_rate", "bit_depth", "channels")}


class _IncompleteCollectionError(RuntimeError):
    pass


class _UnavailableTrack(RuntimeError):
    def __init__(self, track_id, title):
        self.track_id = str(track_id)
        self.title = title if isinstance(title, str) else ""


class _UnavailableCollectionError(RuntimeError):
    pass


def _require_complete_collection(item, media):
    pending = list(getattr(media, "tracks", ()))
    expected_ids = item.get("catalog_occurrence_ids", [getattr(track, "id", None) for track in pending])
    if "_playable_positions" in item:
        skipped = {row["position"] for row in item.get("skipped_tracks", ())}
        expected_ids = [expected_ids[i - 1] for i in item["_playable_positions"] if i not in skipped]
    expected = Counter(str(track_id) for track_id in expected_ids if track_id is not None)
    observed = Counter()
    seen = set()
    written = {_canonical(path) for path in set(item.get("written_files", ())) | _retained_paths(item)}
    for occurrence in item.get("completed_occurrences", ()):
        path = occurrence.get("path")
        try:
            key = _canonical(path) if path else None
            if key not in seen and path and key in written and _file_signature(path) is not None and os.path.getsize(path) > 0:
                observed[str(occurrence["id"])] += 1
                seen.add(key)
        except OSError:
            pass
    missing = expected - observed
    item["expected_track_count"] = len(expected_ids)
    item["completed_track_count"] = sum((expected & observed).values())
    if not expected_ids and item.get("skipped_tracks"):
        raise _UnavailableCollectionError("No tracks are currently available.")
    if not expected_ids or sum(expected.values()) != len(expected_ids) or missing or observed - expected:
        item["missing_tracks"] = [{"id": track_id, "count": count} for track_id, count in missing.items()]
        raise _IncompleteCollectionError(
            f"Collection incomplete: {item['completed_track_count']} of {len(expected_ids)} track occurrences finished. Retry this collection."
        )


def _remember_media_folders(item, media):
    folders = [getattr(media, "folder", None), *[getattr(track, "folder", None) for track in getattr(media, "tracks", ())]]
    folders = list(dict.fromkeys(str(folder) for folder in folders if folder))
    if any(not _under(folder, item["download_root"]) for folder in folders):
        raise ValueError("The resolved output folder leaves the download root.")
    if folders:
        item["task_folders"] = folders
        item["task_folder"] = folders[0]


def _complete_qobuz_metadata(client, item=None):
    """Page collections on this owned client only; preserve global patches."""
    original = getattr(client, "get_metadata", None)
    if original is None:
        return

    async def complete(item_id, media_type):
        response = await original(item_id, media_type)
        if media_type not in ("album", "playlist"):
            if item is not None:
                item["_catalog_loaded"] = True
                # A track can become unavailable after the playlist was read.
                # Do not infer this from an exception, 404 or missing field.
                if (media_type == "track" and item["media_type"] in ("album", "playlist")
                        and isinstance(response, dict) and response.get("streamable") is False
                        and str(response.get("id")) == str(item_id)):
                    raise _UnavailableTrack(item_id, response.get("title"))
            return response
        from search_quality import complete_collection
        response, tracks = await complete_collection(client, item_id, media_type, first=response)
        if item is not None and str(item_id) == str(item.get("source_id", item["item_id"])) and media_type == item["media_type"]:
            item["_catalog_loaded"] = True
            # Freeze the original page order once. Size/duration lookups later
            # in the task must not change the download's completion criteria.
            if "catalog_occurrence_ids" not in item:
                ids = [track.get("id") for track in tracks]
                positions = [i for i, track in enumerate(tracks, 1) if track.get("streamable") is not False]
                skipped = [{"position": i, "title": track["title"] if isinstance(track.get("title"), str) else ""}
                           for i, track in enumerate(tracks, 1) if track.get("streamable") is False]
                resume = item.get("_resume")
                if resume and (ids != resume["ids"] or positions != resume["positions"]):
                    raise _recovery_error("recovery_context_changed")
                item.update(catalog_occurrence_ids=ids, _playable_positions=positions,
                            expected_track_count=len(positions), skipped_tracks=skipped)
                if skipped and not positions:
                    item["name"] = response.get("name") or response.get("title") or item.get("name", "")
                    item["completed_track_count"] = 0
                    raise _UnavailableCollectionError("No tracks are currently available.")
            # Filter before parsing album/track metadata: delisted rows can be
            # tombstones without an album, ISRC or any other playable fields.
            tracks = [track for track in tracks if track.get("streamable") is not False]
        response = copy.deepcopy(response)
        response["tracks"] = {**(response.get("tracks") if isinstance(response.get("tracks"), dict) else {}),
            "items": tracks, "total": len(tracks), "offset": 0}
        return response

    client.get_metadata = complete


def _record_failure(item: dict, paths):
    # A later task can write to the same path. Check file identity again
    # when deleting leftovers from this failed run (#87).
    remaining = {}
    for path in set(paths).intersection(item.get("written_files", ())):
        try:
            signature = _file_signature(path)
            if signature is not None:
                remaining[path] = signature
        except OSError:
            continue
    item["failed_files"] = remaining
    item["failure_id"] = uuid4().hex
    item["status"] = "failed"
    download_history.finish(item)
    _failed.append(item)


def _remove_failures(items):
    """Share file ownership checks between individual and queue-wide deletion."""
    if not items:
        return 0
    active_paths = _active_paths()
    deleted = set()
    for item in items:
        for path, signature in list(item["failed_files"].items()):
            try:
                if _canonical(path) in active_paths:
                    continue
                if _file_signature(path) == signature:
                    os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            del item["failed_files"][path]
        if not item["failed_files"]:
            deleted.add(item["failure_id"])
            _recovery_offers.pop(item["failure_id"], None)
    _failed[:] = [item for item in _failed if item["failure_id"] not in deleted]
    return len(deleted)


@router.delete("/failed/{failure_id}")
async def delete_failed_download(failure_id: str):
    item = _failed_record(failure_id)
    if item is None:
        raise HTTPException(404, "Failed download not found")
    if not _remove_failures([item]):
        raise HTTPException(409, "Some failed files could not be removed")
    return {"status": "deleted"}


def start_worker():
    global _download_worker_started, _worker_task
    if not _download_worker_started or (_worker_task is not None and _worker_task.done()):
        _download_worker_started = True
        _worker_task = asyncio.get_event_loop().create_task(_download_worker())


async def _rip_qobuz_collection(media, item, cfg):
    limit = track_limit(cfg.session.downloads.max_connections)
    if not hasattr(media, "tracks"):
        item["peak_parallel_tracks"] = 1
        return await media.rip()
    item["track_count"] = len(media.tracks)
    item["tracks_downloaded"] = item["_transferred"] = len(item.get("_retained_qobuz", {}))
    _transfer_progress(item)
    locks = {}
    retained_paths = {_canonical(path) for path in _retained_paths(item)}
    pause = _pause_events.setdefault(item["item_id"], asyncio.Event())

    async def gate():
        while pause.is_set():
            _check_cancelled(item["item_id"])
            await asyncio.sleep(.05)
        _check_cancelled(item["item_id"])

    async def rip(pending):
        await gate()
        try:
            track = await pending.resolve()
            if track is None:
                return
            if not track.download_path:
                track._set_download_path()
            # Duplicate playlist occurrences/custom names may resolve to one
            # path. Serialize their entire write/tag lifecycle, not just HTTP.
            key = os.path.normcase(os.path.realpath(track.download_path))
            if key in retained_paths:
                raise _recovery_error("recovery_context_changed")
            async with locks.setdefault(key, asyncio.Lock()):
                await gate()
                item["active_track_count"] = item.get("active_track_count", 0) + 1
                try:
                    await track.rip()
                    item["tracks_downloaded"] += 1
                    _transfer_progress(item)
                finally:
                    item["active_track_count"] -= 1
        except Exception as error:
            if not isinstance(error, _IncompleteTransferError) or not item.get("_recent_errors"):
                download_history.note_exception(item, error)
            logger.error("Error downloading collection track: %s", type(error).__name__)

    await media.preprocess()
    await bounded_map(media.tracks, rip, item.get("_live_limit") or limit)
    if item.get("skipped_tracks"):
        item["skipped_tracks"].sort(key=lambda row: row["position"])
    await media.postprocess()


class _QobuzPreparationError(Exception):
    """Only stable codes cross the download status and history boundaries."""

    def __init__(self, reason, status=None):
        self.reason = reason
        self.status = status
        super().__init__(reason)


async def _controlled_task(item_id, operation):
    task = asyncio.create_task(operation)
    _rip_tasks[item_id] = task
    try:
        return await task
    except asyncio.CancelledError:
        # Re-queue can clear the shared event before the old task unwinds.
        # Distinguish a cancelled child from shutdown cancelling this worker.
        if not asyncio.current_task().cancelling():
            raise _CancelledError(item_id)
        raise


async def _prepare_qobuz(item, cfg):
    from qobuz_session import classify_failure

    item_id, media_type = item['item_id'], item['media_type']
    pause = _pause_events.setdefault(item_id, asyncio.Event())

    async def gate():
        while pause.is_set():
            _check_cancelled(item_id)
            await asyncio.sleep(.05)
        _check_cancelled(item_id)

    async def resolve():
        client = QobuzClient(cfg)
        login = True
        try:
            await login_for_request(client)
            login = False
            await gate()
            if hasattr(client, "_request_file_url"):
                _observe_qobuz_variants(client)
            _complete_qobuz_metadata(client, item)
            pending = {"track": PendingSingle, "album": PendingAlbum, "playlist": PendingPlaylist}[media_type](
                item_id, client, cfg, get_db())
            # A single cover transfer may publish two files (#152).
            from streamrip.media.artwork import published_cover
            def remember_cover(path):
                files = item.setdefault("written_files", [])
                if path not in files:
                    files.append(path)
                item.setdefault("task_folder", os.path.dirname(path))
            token = published_cover.set(remember_cover)
            try:
                media = await pending.resolve()
            finally:
                published_cover.reset(token)
            if media is None:
                raise _QobuzPreparationError('catalog')
            return client, media
        except BaseException as error:
            await close_client(client)
            # Once the catalog is read, resolve() can create folders and write
            # covers. Never replay those operations or an audio transfer.
            if (not isinstance(error, Exception) or isinstance(error, _QobuzPreparationError)
                    or item.get('_catalog_loaded')):
                raise
            _, reason, status = classify_failure(client if login else None, error)
            if isinstance(error, HTTPException) and error.status_code == 401:
                reason = 'credentials_rejected'
            elif not login and reason in ('authentication_failed', 'invalid_response'):
                reason = 'catalog'
            if reason in ('connection', 'dns', 'timeout', 'proxy'):
                proxy.forget_route(client)
            raise _QobuzPreparationError(reason, status) from None

    def retryable(error):
        return (isinstance(error, _QobuzPreparationError)
                and error.reason in ('connection', 'dns', 'timeout', 'proxy', 'service_unavailable')
                # A 200 response can still break while reading the body.
                and error.status in (None, 200, 502, 503, 504))

    item['phase'] = 'resolving'
    result = await read_catalog(item, resolve, gate, retryable)
    item.pop('phase', None)
    return result


async def _download_worker():
    global _active_item
    guard = ServiceGuard()
    while True:
        item = None
        async with _queue_lock:
            for q in _download_queue:
                if q["status"] == "queued" and not q.get("paused") and not q.get("_cancel_pending"):
                    q["status"] = "downloading"
                    item = q
                    break

        if item is None:
            await asyncio.sleep(0.5)
            continue

        item_id = item["item_id"]
        media_type = item["media_type"]
        quality = item["quality"]
        _downloading[item_id] = item
        _active_item = item
        download_history.start(item)
        client = None
        _progress_poll = None
        try:
            if media_type in ("album", "playlist"):
                item["_live_limit"] = LiveLimit(item, get_config().session.downloads.max_connections)
            else:
                item.update(initial_parallel_tracks=1, max_parallel_tracks=1, peak_parallel_tracks=0)
            source_context = _recovery_context_signature(item.get("source", "qobuz"))
            if item.get("_recovery_expected_context") and item["_recovery_expected_context"] != source_context:
                raise _recovery_error("recovery_context_changed")
            item["_recovery_source_context"] = source_context
            if item.get("source") == "apple_music":
                item["_service_guard"] = guard
                previous = guard.observed
                await _download_apple_item(item)
                guard = ServiceGuard()
                _check_cancelled(item_id)
                await asyncio.to_thread(_completed_snapshot, item)
                _check_cancelled(item_id)
                item["status"] = "completed"
                item["paused"] = False
                _completed.append(item)
                continue
            # Settings can change while this task is running. Estimate,
            # transfer and retries must all use the queued quality (#80).
            cfg = copy.deepcopy(get_config())
            cfg.session.qobuz.quality = quality
            _remember_download_root(item, cfg.session.downloads.folder)
            item["renumber_playlist_tracks"] = cfg.session.metadata.renumber_playlist_tracks
            # Queue items stay serial; only this collection's tracks overlap.
            # The outer gate enforces the live limit. A snapshot semaphore of
            # one inside streamrip would silently block a later increase.
            cfg.session.downloads.max_connections = 5 if "_live_limit" in item else 1
            cfg.session.downloads.concurrency = True
            # Disable rich terminal progress bars (we poll files instead)
            cfg.session.cli.progress_bars = False
            single_key = f"{item.get('source_id', item_id)}:1"
            single_override = item.get("_recovery_overrides", {}).get(single_key) if media_type == "track" else None
            if single_override:
                cfg.session.qobuz.quality = single_override["_profile"]
            client, media = await _controlled_task(item_id, _prepare_qobuz(item, cfg))
            _check_cancelled(item_id)

            # Playlist has no .folder/.meta; its resolved pending tracks own
            # the authoritative folder. Keep all anchors inside this task root.
            _remember_media_folders(item, media)
            _bind_qobuz_occurrences(item, media)
            if item.get('_retained_qobuz'):
                await _read_task(_restore_retained_qobuz, item)
            if media_type == "track" and single_override:
                if not same_variant(getattr(media.downloadable, "_qrip_variant", None), single_override["to"]):
                    raise _recovery_error("recovery_context_changed")

            # Set display name from resolved media metadata
            if media_type == "album":
                item["name"] = media.meta.album
                item["album"] = media.meta.albumartist
            elif media_type == "playlist":
                item["name"] = media.name
                item["album"] = ""
            elif media_type == "track":
                item["name"] = media.meta.title
                item["album"] = media.meta.album.album if media.meta.album else ""

            # Wait out a pause requested before the transfer started.
            pause_ev = _pause_events.setdefault(item_id, asyncio.Event())
            while pause_ev.is_set() and not _cancel_events.get(item_id, asyncio.Event()).is_set():
                item["paused"] = True
                await asyncio.sleep(0.2)
            _check_cancelled(item_id)

            # Estimate total size + poll this task's files for progress
            selective = item.get("_recovery_overrides") or item.get("_resume")
            total_size = 0 if selective and media_type != "track" else await _estimate_size(client, item_id, media_type, cfg.session.qobuz.quality)
            _check_cancelled(item_id)

            item.update(phase="downloading", speed="0", total=total_size, progress_percent=0)
            rip_task = asyncio.create_task(_rip_qobuz_collection(media, item, cfg))
            _rip_tasks[item_id] = rip_task
            _progress_poll = asyncio.create_task(
                _poll_progress(item, total_size)
            )
            try:
                await rip_task
            except asyncio.CancelledError:
                # The cancel endpoint aborted rip_task. The task is done —
                # fall through; _check_cancelled below triggers the cleanup.
                pass
            except _IncompleteTransferError:
                # A single track propagates this error. Collections catch
                # it themselves, but both must reach the same retry logic.
                pass

            # Album/playlist internals swallow exceptions, so a cancelled
            # rip can complete normally — check the flag explicitly.
            _check_cancelled(item_id)

            # Stop the writer observer before looking up durations. A slow
            # metadata request must not leave the last speed on screen.
            _progress_poll.cancel()
            await asyncio.gather(_progress_poll, return_exceptions=True)
            _progress_poll = None
            _check_cancelled(item_id)
            _update_size(item)
            item.update(phase="processing", speed="0")
            expected = await _fetch_expected_durations(client, item_id, media_type)
            _check_cancelled(item_id)

            # Verify every downloaded audio file (FLAC structure + duration
            # vs the official Qobuz value) and re-download broken tracks
            # individually — a single re-download lands back in the same
            # folder/name, since it uses the same metadata and templates.
            item["phase"] = "verifying"
            failures = await asyncio.to_thread(_verify_item, item, expected)
            if any(path in _retained_paths(item) for path, _, _ in failures):
                raise _recovery_error('recovery_context_changed')
            _check_cancelled(item_id)
            retry_errors = {}
            for attempt in range(2):
                if not failures:
                    break
                _check_cancelled(item_id)
                item["phase"] = "retrying"
                targets = list(failures)
                for path, track_id, _ in targets:
                    try:
                        _check_cancelled(item_id)
                        await _redownload_track(path, track_id, media, client, cfg,
                            occurrence_key=item.get("_path_keys", {}).get(path))
                        retry_errors.pop(path, None)
                    except _CancelledError:
                        raise
                    except Exception:
                        retry_errors[path] = "The original-quality retry failed."
                item["phase"] = "verifying"
                retried_paths = {path for path, _, _ in targets}
                failures = [row for row in failures if row[0] not in retried_paths]
                failures.extend(await asyncio.to_thread(_verify_item, item, expected, paths=retried_paths))
            if failures:
                failures = await _finish_qobuz_recovery(item, failures, media, client, cfg, expected)
            # A confirmed task retries the original task but only exact listed
            # occurrences receive a lower source override. Final validation is mandatory.
            if not failures and item.get("_recovery_overrides"):
                for path, key in item.get("_path_keys", {}).items():
                    override = item["_recovery_overrides"].get(key)
                    if not override or override["mode"] != "confirmed":
                        continue
                    probe = await probe_media(path, variant=override["to"])
                    if probe["strict_decode"] != "passed" or not same_variant(probe.get("actual_variant"), override["to"]):
                        failures.append((path, item.get("track_map", {}).get(path, ""), "The confirmed original variant failed validation."))
                    else:
                        item.setdefault("quality_recoveries", []).append({"title": item.get("_path_titles", {}).get(path, os.path.basename(path)),
                            "path": path, "from": override["from"], "to": override["to"], "reason_code": override["reason_code"], "mode": "confirmed"})

            if failures:
                # Broken after retries: drop the bad files, keep the good
                # ones, and fail the item listing what's wrong.
                for path, _, _ in failures:
                    try:
                        if os.path.exists(path):
                            os.remove(path)
                    except OSError:
                        pass
                item["error"] = "Verification failed:\n" + "\n".join(
                    f"{os.path.basename(path)}: {reason}"
                    + (f"; retry failed: {retry_errors[path]}" if path in retry_errors else "")
                    for path, _, reason in failures
                )
                logger.error("%s: %s", item["name"], item["error"])
                download_history.remember_error(item, {"stage": "verification"})
                _record_failure(item, (path for path, _, _ in failures))
            else:
                if item.get('_retained_qobuz'):
                    await _read_task(_check_retained_qobuz, item)
                if media_type in ("album", "playlist"):
                    _require_complete_collection(item, media)
                item.update(phase="publication", speed="0")
                _qobuz_completed_files(item)
                await asyncio.to_thread(_completed_snapshot, item)
                _check_cancelled(item_id)
                # No await between claiming retained outputs and completion:
                # cancellation must only remove this retry's new writes (#147).
                item['written_files'] = set(item.get('written_files', ())) | _retained_paths(item)
                _update_size(item)
                item.pop("phase", None)
                item.update(status="completed", progress_percent=100, speed="0")
                _completed.append(item)

        except _CancelledError:
            if item.get("source") == "apple_music":
                guard = ServiceGuard()
            # Final sweep once rip has fully unwound. Runs in a thread so
            # the orphaned transfer thread's handle-closing can't block us.
            if item.get("source") != "apple_music":
                await asyncio.to_thread(_cleanup_partial, item)
            item["status"] = "cancelled"
        except Exception as e:
            if isinstance(e, HTTPException) and isinstance(e.detail, dict) and str(e.detail.get("code", "")).startswith("recovery_"):
                item["error_code"] = e.detail["code"]
                item["error"] = e.detail["message"]
            elif item.get("source") == "apple_music":
                from apple_music import public_error
                from apple_download_diagnostics import download_diagnostic, sanitize_diagnostic
                safe = public_error(e)
                item["error"] = safe["message"]
                item["error_code"] = safe["code"]
                item["failure_diagnostic"] = sanitize_diagnostic(item.get("failure_diagnostic") or
                    item.get("_download_diagnostic") or download_diagnostic(e, stage=item.get("phase"),
                        attempt=item.get("_download_attempt", 1), quality=item.get("quality"),
                        flac=item.get("_apple_flac", False)))
            else:
                if isinstance(e, _UnavailableCollectionError):
                    item["error_code"] = "collection_unavailable"
                    item["error"] = str(e)
                elif isinstance(e, _QobuzPreparationError):
                    item["error_code"] = "qobuz_" + e.reason
                    item["error"] = "Could not prepare the Qobuz download."
                    reason = ("timeout" if e.reason == "timeout" else "network"
                              if e.reason in ("connection", "dns", "proxy", "tls") else "http" if e.status else "unknown")
                    download_history.remember_error(item, {"stage": "catalog", "reason": reason,
                        "exceptions": [{"http_status": e.status}]})
                elif isinstance(e, (_IncompleteCollectionError, _RecoveryTransportError, _IncompleteTransferError)):
                    item["error"] = str(e)
                    item["error_code"] = "collection_incomplete" if isinstance(e, _IncompleteCollectionError) else "connection_failed"
                else:
                    item["error"] = "The Qobuz operation failed. Retry at the original quality."
                    item["error_code"] = "connection_failed" if isinstance(e, (RequestException, TimeoutError)) else "request_failed"
            if not item.get("_recent_errors") and not item.get("failure_diagnostic"):
                download_history.note_exception(item, e, item.get("phase", "unknown"))
            _record_failure(item, item.get("transfer_errors", {}))
            if item.get("_service_guard") is guard:
                if guard.observed == previous:
                    guard.observe(item.get("failure_diagnostic"))
                if guard.tripped:
                    item["service_interrupted"] = True
                    _hold_apple_queue(guard)
                    item["_checking_service"] = True
                    try:
                        item["service_health"] = await check_health(guard)
                    finally:
                        item.pop("_checking_service", None)
                    if item["service_health"] in ("expired", "logged_out"):
                        from apple_integration import get_provider
                        get_provider().note_inactive_session(item["service_health"])
                    guard = ServiceGuard()
        finally:
            try:
                remove_artwork_tempdirs()  # Retries still need the embedded artwork.
            except OSError:
                logger.warning("Could not remove temporary artwork", exc_info=True)
            if _progress_poll is not None:
                _progress_poll.cancel()
                await asyncio.gather(_progress_poll, return_exceptions=True)
            raw_directory = item.pop("_raw_directory", None)
            if raw_directory:
                await asyncio.to_thread(shutil.rmtree, raw_directory, True)
            _downloading.pop(item_id, None)
            item.pop("_live_limit", None)
            item.pop("_service_guard", None)
            _active_item = None
            _rip_tasks.pop(item_id, None)
            # The worker outlives every rip, so an unclosed session here
            # leaks for the whole process lifetime (issue #77).
            if client is not None:
                await close_client(client)
            # Keep pause/cancel events — background cleanup tasks watch them
            # to hand off when the item is re-queued.

        await asyncio.sleep(0.1)


async def _download_apple_item(item):
    from apple_integration import get_provider
    from auth import apple_settings
    cfg = copy.deepcopy(get_config()).session
    options = {
        "download_folder": cfg.downloads.folder,
        "max_parallel_tracks": track_limit(cfg.downloads.max_connections),
        "disc_subdirectories": cfg.downloads.disc_subdirectories,
        "folder_format": cfg.filepaths.folder_format,
        "track_format": cfg.filepaths.track_format,
        "embed_cover": cfg.artwork.embed, "embed_size": cfg.artwork.embed_size,
        "save_artwork": cfg.artwork.save_artwork,
        "saved_max_width": cfg.artwork.saved_max_width,
        "set_playlist_to_album": cfg.metadata.set_playlist_to_album,
        "renumber_playlist_tracks": cfg.metadata.renumber_playlist_tracks,
        **apple_settings(),
    }
    options["apple_quality"] = item.get("quality", options.get("apple_quality", 2))
    options["apple_flac"] = item.get("_apple_flac", options.get("apple_flac", False)) and options["apple_quality"] != 3
    _remember_download_root(item, cfg.downloads.folder)
    item_id = item["item_id"]
    await _controlled_task(item_id, get_provider().download_item(
        item, options,
        _pause_events.setdefault(item_id, asyncio.Event()),
        _cancel_events.setdefault(item_id, asyncio.Event()),
    ))


async def _fetch_expected_durations(
    client: QobuzClient, item_id: str, media_type: str
) -> dict[str, float]:
    """Official per-track durations from Qobuz metadata ({track_id: seconds})."""
    try:
        if media_type == "track":
            resp = await client.get_metadata(item_id, "track")
            dur = resp.get("duration")
            return {str(item_id): float(dur)} if dur else {}
        resp = await client.get_metadata(item_id, media_type)
        from search_quality import complete_collection
        _, items = await complete_collection(client, item_id, media_type, first=resp)
        return {
            str(t["id"]): float(t["duration"])
            for t in items
            if t.get("id") and t.get("duration")
        }
    except Exception:
        return {}


async def _redownload_track(path, track_id, media, client, cfg, *, use_cd=False, occurrence_key=None) -> str:
    """Retry using the original album/playlist metadata and output path (#81)."""
    if not track_id:
        raise ValueError("missing track ID for re-download")
    pending = next(
        (p for p in getattr(media, "tracks", []) if str(p.id) == track_id and (occurrence_key is None or getattr(p, "key", None) == occurrence_key)),
        None,
    )
    if pending is None:
        pending = PendingSingle(track_id, client, cfg, get_db())
    elif use_cd:
        pending = pending.with_config(cfg) if isinstance(pending, _OccurrencePending) else replace(pending, config=cfg)
    track = await pending.resolve()
    if track is None:
        raise ValueError(f"failed to resolve track {track_id}")
    if occurrence_key and _active_item is not None:
        _active_item.setdefault("_track_keys", {})[id(track)] = occurrence_key
        override = _active_item.get("_recovery_overrides", {}).get(occurrence_key)
        if override and not same_variant(getattr(track.downloadable, "_qrip_variant", None), override["to"]):
            raise _RecoveryTransportError("The proposed original variant is no longer available.")
    # PendingSingle may otherwise retry into a different album directory;
    # playlist filenames can also depend on their original position.
    track.folder = os.path.dirname(path)
    await track.preprocess()
    track.download_path = path
    await track.download()
    await track.postprocess()
    return track.meta.title


def _verify_item(
    item: dict, expected: dict[str, float], *, paths: Iterable[str] | None = None,
) -> list[tuple[str, str, str]]:
    """Verify audio files. Returns [(path, track_id, reason)] failures.

    Runs in a worker thread — file I/O and CRC math never block the loop.
    """
    failures: list[tuple[str, str, str]] = []
    track_map = item.get("track_map", {})
    if paths is None:
        # Fallback (patch didn't fire): every audio-looking written file.
        paths = track_map or [
            p
            for p in item.get("written_files", [])
            if p.lower().endswith((".flac", ".mp3", ".m4a"))
        ]
    paths = list(dict.fromkeys(paths))
    item["verification_index"] = item["verification_checked"] = 0
    item["verification_count"] = item["verification_total"] = len(paths)
    results = item.setdefault("verification_results", {})
    for index, path in enumerate(paths, 1):
        item["verification_index"] = index
        track_id = track_map.get(path, "")
        exp = expected.get(track_id) if track_id else None
        if not os.path.exists(path):
            err = "file missing"
        elif path in item.get("transfer_errors", {}):
            err = item["transfer_errors"][path]
        else:
            err = verify_audio(path, exp,
                transfer_complete=item.get("transfer_complete", {}).get(path, False))
        method = ("flac_crc_duration" if exp else "flac_crc") if path.lower().endswith(".flac") else "mp3_duration" if path.lower().endswith(".mp3") and exp else "unknown"
        try:
            signature = _file_signature(path)
        except OSError:
            signature = None
        results[path] = {"verified": not err and method != "unknown" and signature is not None,
                         "method": method, "signature": signature}
        item["verification_checked"] = index
        if err:
            logger.warning("Verification failed for track %s (%s): %s", track_id, path, err)
            failures.append((path, track_id, err))

    return failures


class ClearCompletedRequest(BaseModel):
    delete_files: bool = False


@router.post("/completed/clear")
async def clear_completed(req: ClearCompletedRequest):
    """Clear the completed list, optionally deleting the downloaded files."""
    if req.delete_files:
        # Both providers share directories. Only unchanged files belonging to
        # this completed run may be removed; never rmtree a shared folder.
        retained = []
        results = []
        outcomes = [(item, _delete_completed_files(item)) for item in _completed]
        deleted = {row["path"] for _, result in outcomes for row in result["files"] if row["status"] == "deleted"}
        for item, result in outcomes:
            # An older completion can refer to a file replaced by a later
            # completed run. If that owner's snapshot deleted it, the old
            # record needs no redundant second cleanup click (#115).
            for row in result["files"]:
                if row.get("reason") == "file_changed" and row["path"] in deleted:
                    row["status"] = "deleted"
                    row.pop("reason", None)
            results.append({"item_id": item.get("item_id"), "source": item.get("source", "qobuz"), **result})
            if any(row["status"] in ("retained", "failed") for row in result["files"] + result["directories"]):
                item["cleanup"] = result
                retained.append(item)
        _completed[:] = retained
        if retained:
            return {"status": "partial", "retained_items": len(retained), "results": results}
        return {"status": "cleared", "retained_items": 0, "results": results}
    else:
        _completed.clear()
    return {"status": "cleared"}


async def _estimate_size(client: QobuzClient, item_id: str, media_type: str, quality: int) -> float:
    """Estimate total download size in MB by summing track sizes.

    Playlists are skipped: each get_downloadable call is rate-limited
    (60/min), so a 500-track playlist would idle for minutes before the
    first file. Their progress shows downloaded-only instead.
    """
    try:
        if media_type == "playlist":
            return 0
        if media_type == "track":
            downloadables = [await client.get_downloadable(item_id, quality)]
        else:
            resp = await client.get_metadata(item_id, media_type)
            tracks = resp.get("tracks", {})
            track_ids = [t.get("id") for t in tracks.get("items", [])]
            count = resp.get("tracks_count", tracks.get("total", len(track_ids)))
            if not track_ids or len(track_ids) != count or not all(track_ids):
                return 0
            downloadables = []
            for tid in track_ids:
                downloadables.append(await client.get_downloadable(str(tid), quality))

        total_bytes = 0
        for d in downloadables:
            size = await d.size()
            if size <= 0:
                return 0
            total_bytes += size
        return round(total_bytes / (1024 * 1024), 1)
    except Exception as exc:
        # A partial sum is not the task's total. Leave it unknown rather
        # than making progress exceed 100% when another lookup fails (#80).
        logger.info("Total size unavailable for %s (%s)", item_id, type(exc).__name__)
        return 0


def _transfer_progress(item):
    """Keep transfer progress independent of mutable, tagged file sizes (#169)."""
    if item.get("phase") != "downloading":
        return
    count = item.get("track_count", 1)
    done = max(item.get("_transferred", 0), item.get("tracks_downloaded", 0))
    if count and done >= count:
        item.update(phase="processing", progress_percent=100, speed="0")
        return
    total = item.get("total", 0)
    fraction = item.get("downloaded", 0) / total if total > 0 else done / max(1, count)
    # Keep the previous high-water mark when tags invalidate the estimate
    # or a retry truncates its destination. Only confirmed EOF gets 100%.
    item["progress_percent"] = max(item.get("progress_percent", 0), min(99, round(100 * fraction, 2)))


def _update_size(item: dict) -> float:
    """Current audio size in MiB, counting each output path once (#80)."""
    current_bytes = 0
    for path in set(item.get("written_files", [])):
        if not path.lower().endswith((".flac", ".mp3", ".m4a")):
            continue
        try:
            current_bytes += os.path.getsize(path)
        except OSError:
            pass
    current_mb = current_bytes / (1024 * 1024)
    item["downloaded"] = round(current_mb, 1)
    _transfer_progress(item)
    if item.get("total", 0) > 0 and item["downloaded"] > item["total"]:
        # Embedded artwork/tags can also make final files exceed their
        # transfer sizes. Stop presenting that estimate as a known total.
        item["total"] = 0
    return current_mb


async def _poll_progress(item: dict, total_size: float) -> None:
    """Observe final file sizes separately from received audio bytes (#169)."""
    item["total"] = total_size
    last_bytes = 0
    last_time = time.monotonic()
    try:
        while True:
            await asyncio.sleep(1)
            _update_size(item)
            now = time.monotonic()
            current = item.get("_audio_bytes", 0)
            elapsed = now - last_time
            if item.get("phase") == "downloading" and not item.get("paused") and elapsed > 0:
                speed = max(0, current - last_bytes) / 1048576 / elapsed
                item["speed"] = f"{speed:.1f}"
            else:
                item["speed"] = "0"
            last_bytes, last_time = current, now
    except asyncio.CancelledError:
        pass
