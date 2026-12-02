from dataclasses import replace
from collections.abc import Iterable
from collections import Counter
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StrictInt
from requests.exceptions import ChunkedEncodingError
import sys
import os
import asyncio
import shutil
import stat
import time
import copy
import logging
import http.client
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
from auth import get_config, close_client
from verify import verify_audio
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
_pause_events: dict[str, asyncio.Event] = {}
_cancel_events: dict[str, asyncio.Event] = {}
# The item currently being ripped — the only place a download can happen.
_active_item: dict | None = None
# item_id -> in-flight rip task, so cancel can abort it immediately.
_rip_tasks: dict[str, asyncio.Task] = {}
# Generation counter per item_id — bumped on each /add so that cleanup
# tasks from an old run never touch a re-queued task's files.
_item_gen: dict[str, int] = {}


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

    def cb(size):
        # Runs in the transfer thread — blocking here blocks the transfer.
        while pause_ev.is_set() and not cancel_ev.is_set():
            time.sleep(0.1)
        if cancel_ev.is_set():
            raise _CancelledError(item_id)
        callback(size)

    # fast_async_download is a coroutine — run it on a fresh loop inside
    # the worker thread so the event loop stays responsive.
    coro = _orig_fast_async_download(path, url, headers, cb)

    async def transfer():
        short_responses = item.setdefault("short_responses", {})
        short_responses.pop(path, None)
        try:
            await asyncio.to_thread(asyncio.run, coro)
        except Exception as exc:
            # Track.download catches transfer errors itself. Preserve the
            # cause so a failed retry doesn't become a tagger error (#82).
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
        complete = expected_size > 0 and received_size == expected_size
        item.setdefault("transfer_complete", {})[self.download_path] = complete
        transfer_errors = item.setdefault("transfer_errors", {})
        if expected_size > 0 and received_size != expected_size:
            transfer_errors[self.download_path] = (
                f"incomplete transfer: received {received_size} of {expected_size} bytes"
            )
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
    if req.source == "apple_music":
        from auth import apple_settings
        from apple_integration import get_provider
        if not get_provider().status()["authenticated"]:
            raise HTTPException(401, {"code": "not_authenticated", "message": "Connect Apple Music first."})
        if req.media_type not in ("track", "album", "playlist"):
            raise HTTPException(422, "Unsupported media type")
        q = apple_settings()["apple_quality"] if req.quality is None else req.quality
        if type(q) is not int or not 0 <= q <= 2:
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
        _download_queue.append(item)
    start_worker()
    return {"status": "queued", "position": len(_download_queue)}


@router.get("/status")
async def download_status():
    return {
        "downloading": list(_downloading.values()),
        "queue": [q for q in _download_queue if q["status"] == "queued"],
        "completed": list(_completed),
        "failed": list(_failed),
    }


@router.post("/{item_id}/pause")
async def pause_download(item_id: str):
    _pause_events.setdefault(item_id, asyncio.Event()).set()
    item = _downloading.get(item_id)
    if item is not None:
        item["paused"] = True
    return {"status": "paused"}


@router.post("/{item_id}/resume")
async def resume_download(item_id: str):
    _pause_events.setdefault(item_id, asyncio.Event()).clear()
    item = _downloading.get(item_id)
    if item is not None:
        item["paused"] = False
        item["speed"] = "0"
    return {"status": "resumed"}


@router.post("/{item_id}/cancel")
async def cancel_download(item_id: str):
    # Queue items: just remove. Downloading items: delete the file being
    # written right away (the transfer thread's with-block closes the handle
    # when its callback raises, so deleting here is safe), then signal cancel.
    async with _queue_lock:
        current = _downloading.get(item_id)
        if current is not None and current.get("publication_complete"):
            # Atomic publication won the race. A late cancel must not report
            # success while leaving the fully verified output behind (#101).
            return {"status": "finishing"}
        item = _downloading.pop(item_id, None)
        for i, q in enumerate(_download_queue):
            if q is item or (q["item_id"] == item_id and q["status"] == "queued"):
                _download_queue.pop(i)
                break
    _cancel_events.setdefault(item_id, asyncio.Event()).set()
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
        cancel_ev = _cancel_events.get(item_id, asyncio.Event())
        gen = _item_gen.get(item_id, 0)
        asyncio.get_running_loop().create_task(
            _sweep_cancelled(item, cancel_ev, gen)
        )
    return {"status": "cancelled"}


@router.post("/{item_id}/retry")
async def retry_download(item_id: str):
    for f in _failed:
        if item_id in (f["item_id"], f.get("failure_id")):
            result = await add_to_queue(DownloadRequest(
                item_id=f.get("source_id", f["item_id"]), media_type=f.get("media_type", "track"),
                quality=f.get("quality"), source=f.get("source", "qobuz"),
            ))
            if result["status"] == "queued" and f in _failed:
                _failed.remove(f)
            return result
    return {"status": "not_found"}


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
    signatures, realpaths = {}, {}
    for path in set(item.get("written_files", ())):
        try:
            signature = _file_signature(path)
            if signature is not None:
                signatures[str(path)] = signature
                realpaths[str(path)] = _canonical(path)
        except (OSError, TypeError):
            pass
    item["completed_files"] = signatures
    item["completed_realpaths"] = realpaths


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
    folder = active.get("task_folder")
    root = active.get("download_root")
    # A resolving re-download may not know its individual paths yet. Protect
    # its shared album/playlist folder, but not an unrelated whole root.
    return bool(folder and (not root or _canonical(folder) != _canonical(root)) and _under(path, folder))


def _protected_roots(item):
    roots = {row.get("download_root") for row in [item, *_completed, *_downloading.values()]}
    current = _safe_root()
    if current:
        roots.add(current)
    return {_canonical(root) for root in roots if root}


def _cleanup_empty_dirs(item):
    """Prune only empty task ancestors, bounded by the task's original root."""
    root = item.get("download_root")
    if not root:
        return  # Old records without a boundary may unlink by signature only.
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
        active_folder = (_active_item or {}).get("task_folder")
        if any(_under(path, directory) for path in active) or (active_folder and _under(active_folder, directory)):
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
        except OSError:
            pass  # A shared folder or raced writer keeps all its contents.


def _delete_completed_files(item):
    active = _active_paths()
    root = item.get("download_root")
    for path, signature in item.get("completed_files", {}).items():
        if not path or _active_conflicts(path):
            continue
        if root and not _under(path, root):
            continue
        recorded = item.get("completed_realpaths", {}).get(path)
        if recorded is not None and _canonical(path) != recorded:
            continue
        try:
            if _file_signature(path) == signature:
                os.unlink(path)
        except OSError:
            pass
    _cleanup_empty_dirs(item)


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


def _require_complete_collection(item, media):
    pending = list(getattr(media, "tracks", ()))
    expected_ids = item.get("catalog_occurrence_ids", [getattr(track, "id", None) for track in pending])
    expected = Counter(str(track_id) for track_id in expected_ids if track_id is not None)
    observed = Counter()
    seen = set()
    written = {_canonical(path) for path in item.get("written_files", ())}
    for occurrence in item.get("completed_occurrences", ()):
        path = occurrence.get("path")
        try:
            key = (str(occurrence["id"]), _canonical(path)) if path else None
            if key not in seen and path and _canonical(path) in written and _file_signature(path) is not None and os.path.getsize(path) > 0:
                observed[str(occurrence["id"])] += 1
                seen.add(key)
        except OSError:
            pass
    missing = expected - observed
    item["expected_track_count"] = len(expected_ids)
    item["completed_track_count"] = sum((expected & observed).values())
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
            return response
        from search_quality import complete_collection
        response, tracks = await complete_collection(client, item_id, media_type, first=response)
        if item is not None and str(item_id) == str(item.get("source_id", item["item_id"])) and media_type == item["media_type"]:
            # PlaylistMetadata filters unstreamable entries. Freeze the full
            # catalog occurrence list before that filtering can hide a track.
            item.setdefault("catalog_occurrence_ids", [track.get("id") for track in tracks])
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
    _failed.append(item)


@router.delete("/failed/{failure_id}")
async def delete_failed_download(failure_id: str):
    for item in _failed:
        if item["failure_id"] != failure_id:
            continue
        active_paths = {
            os.path.normcase(os.path.realpath(path))
            for path in (_active_item or {}).get("written_files", ())
        }
        for path, signature in list(item["failed_files"].items()):
            if os.path.normcase(os.path.realpath(path)) in active_paths:
                continue
            try:
                if _file_signature(path) == signature:
                    os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            del item["failed_files"][path]
        if item["failed_files"]:
            raise HTTPException(409, "Some failed files could not be removed")
        _failed.remove(item)
        return {"status": "deleted"}
    raise HTTPException(404, "Failed download not found")


def start_worker():
    global _download_worker_started, _worker_task
    if not _download_worker_started or (_worker_task is not None and _worker_task.done()):
        _download_worker_started = True
        _worker_task = asyncio.get_event_loop().create_task(_download_worker())


async def _download_worker():
    global _active_item
    while True:
        item = None
        async with _queue_lock:
            for q in _download_queue:
                if q["status"] == "queued":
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
        client = None
        _progress_poll = None
        try:
            if item.get("source") == "apple_music":
                await _download_apple_item(item)
                _check_cancelled(item_id)
                item["status"] = "completed"
                item["paused"] = False
                _completed_snapshot(item)
                _completed.append(item)
                continue
            # Settings can change while this task is running. Estimate,
            # transfer and retries must all use the queued quality (#80).
            cfg = copy.deepcopy(get_config())
            cfg.session.qobuz.quality = quality
            _remember_download_root(item, cfg.session.downloads.folder)
            item["renumber_playlist_tracks"] = cfg.session.metadata.renumber_playlist_tracks
            # Serial downloads — one track at a time (like streamrip CLI)
            cfg.session.downloads.concurrency = False
            # Disable rich terminal progress bars (we poll files instead)
            cfg.session.cli.progress_bars = False
            client = QobuzClient(cfg)
            await client.login()
            _complete_qobuz_metadata(client, item)

            if media_type == "track":
                pending = PendingSingle(item_id, client, cfg, get_db())
            elif media_type == "album":
                pending = PendingAlbum(item_id, client, cfg, get_db())
            elif media_type == "playlist":
                pending = PendingPlaylist(item_id, client, cfg, get_db())
            else:
                raise ValueError(f"Unknown media_type: {media_type}")

            # Resolve metadata
            media = await pending.resolve()
            if media is None:
                raise Exception("Failed to resolve media")

            # Playlist has no .folder/.meta; its resolved pending tracks own
            # the authoritative folder. Keep all anchors inside this task root.
            _remember_media_folders(item, media)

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
            total_size = await _estimate_size(client, item_id, media_type, quality)
            _check_cancelled(item_id)

            rip_task = asyncio.create_task(media.rip())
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

            # Verify every downloaded audio file (FLAC structure + duration
            # vs the official Qobuz value) and re-download broken tracks
            # individually — a single re-download lands back in the same
            # folder/name, since it uses the same metadata and templates.
            item["phase"] = "verifying"
            expected = await _fetch_expected_durations(client, item_id, media_type)
            failures = await asyncio.to_thread(_verify_item, item, expected)
            _check_cancelled(item_id)
            retry_errors = {}
            cd_errors = {}
            cd_tracks = {}
            retry_qualities = (quality, quality, 2) if quality > 2 else (quality, quality)
            for attempt, retry_quality in enumerate(retry_qualities, 1):
                use_cd = retry_quality != quality
                targets = failures
                if use_cd:
                    targets = [
                        row for row in failures
                        if row[1] and row[0] in item.get("transfer_errors", {})
                        and item.get("short_responses", {}).get(row[0])
                    ]
                if not targets:
                    break
                _check_cancelled(item_id)
                retry_cfg = cfg
                if use_cd:
                    retry_cfg = copy.deepcopy(cfg)
                    retry_cfg.session.qobuz.quality = retry_quality
                    item["total"] = 0  # The original byte estimate is no longer applicable.
                item["phase"] = "cd_retry" if use_cd else "retrying"
                for path, _, _ in targets:
                    try:
                        if os.path.exists(path):
                            os.remove(path)
                    except OSError:
                        pass
                for path, track_id, _ in targets:
                    _check_cancelled(item_id)
                    try:
                        title = await _redownload_track(
                            path, track_id, media, client, retry_cfg, use_cd=use_cd,
                        )
                        if use_cd:
                            cd_tracks[path] = title
                        else:
                            retry_errors.pop(path, None)
                    except _CancelledError:
                        raise
                    except Exception as exc:
                        if use_cd:
                            cd_errors[path] = (path, track_id, str(exc))
                        else:
                            retry_errors[path] = str(exc)
                        logger.exception("Retry %d failed for %s", attempt, path)
                _check_cancelled(item_id)
                item["phase"] = "verifying"
                retried_paths = {path for path, _, _ in targets}
                # Files which already passed were never touched by this retry.
                failures = [row for row in failures if row[0] not in retried_paths]
                failures.extend(await asyncio.to_thread(
                    _verify_item, item, expected, paths=retried_paths,
                ))
                _check_cancelled(item_id)

            # Report only tracks that passed validation after a full CD retry.
            unverified = {path for path, _, _ in failures}
            failures.extend(
                (path, row[1], "CD download could not finish")
                for path, row in cd_errors.items() if path not in unverified
            )
            if cd_tracks:
                item["cd_fallbacks"] = [
                    {"path": os.path.basename(path), "title": title}
                    for path, title in cd_tracks.items() if path not in unverified
                ]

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
                    + (f"; CD retry failed: {cd_errors[path][2]}" if path in cd_errors else "")
                    for path, _, reason in failures
                )
                logger.error("%s: %s", item["name"], item["error"])
                _record_failure(item, (path for path, _, _ in failures))
            else:
                if media_type in ("album", "playlist"):
                    _require_complete_collection(item, media)
                _update_size(item)
                _qobuz_completed_files(item)
                _completed_snapshot(item)
                item["status"] = "completed"
                _completed.append(item)

        except _CancelledError:
            # Final sweep once rip has fully unwound. Runs in a thread so
            # the orphaned transfer thread's handle-closing can't block us.
            if item.get("source") != "apple_music":
                await asyncio.to_thread(_cleanup_partial, item)
            item["status"] = "cancelled"
        except Exception as e:
            if item.get("source") == "apple_music":
                from apple_music import public_error
                safe = public_error(e)
                item["error"] = safe["message"]
                item["error_code"] = safe["code"]
            else:
                item["error"] = str(e)
                if isinstance(e, _IncompleteCollectionError):
                    item["error_code"] = "collection_incomplete"
            _record_failure(item, item.get("transfer_errors", {}))
        finally:
            try:
                remove_artwork_tempdirs()  # Retries still need the embedded artwork.
            except OSError:
                logger.warning("Could not remove temporary artwork", exc_info=True)
            if _progress_poll is not None:
                _progress_poll.cancel()
                await asyncio.gather(_progress_poll, return_exceptions=True)
            _downloading.pop(item_id, None)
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
        "folder_format": cfg.filepaths.folder_format,
        "track_format": cfg.filepaths.track_format,
        "embed_cover": cfg.artwork.embed, "embed_size": cfg.artwork.embed_size,
        "save_artwork": cfg.artwork.save_artwork,
        "saved_max_width": cfg.artwork.saved_max_width,
        "set_playlist_to_album": cfg.metadata.set_playlist_to_album,
        "renumber_playlist_tracks": cfg.metadata.renumber_playlist_tracks,
        **apple_settings(),
    }
    _remember_download_root(item, cfg.downloads.folder)
    item_id = item["item_id"]
    task = asyncio.create_task(get_provider().download_item(
        item, options,
        _pause_events.setdefault(item_id, asyncio.Event()),
        _cancel_events.setdefault(item_id, asyncio.Event()),
    ))
    _rip_tasks[item_id] = task
    try:
        await task
    except asyncio.CancelledError:
        # Re-queue can clear the shared event before the old task unwinds.
        # Distinguish a cancelled child from shutdown cancelling this worker.
        if not asyncio.current_task().cancelling():
            raise _CancelledError(item_id)
        raise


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


async def _redownload_track(path, track_id, media, client, cfg, *, use_cd=False) -> str:
    """Retry using the original album/playlist metadata and output path (#81)."""
    if not track_id:
        raise ValueError("missing track ID for re-download")
    pending = next(
        (p for p in getattr(media, "tracks", []) if str(p.id) == track_id),
        None,
    )
    if pending is None:
        pending = PendingSingle(track_id, client, cfg, get_db())
    elif use_cd:
        pending = replace(pending, config=cfg)
    track = await pending.resolve()
    if track is None:
        raise ValueError(f"failed to resolve track {track_id}")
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
        for item in _completed:
            _delete_completed_files(item)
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
        logger.info("Total size unavailable for %s: %s", item_id, exc)
        return 0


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
    if item.get("total", 0) > 0 and item["downloaded"] > item["total"]:
        # Embedded artwork/tags can also make final files exceed their
        # transfer sizes. Stop presenting that estimate as a known total.
        item["total"] = 0
    return current_mb


async def _poll_progress(item: dict, total_size: float) -> None:
    """Poll this task's written files to derive progress and speed.

    Sums only files written by THIS task (recorded by the transfer patch)
    — rglob'ing the whole download folder would count every album the
    user already has, inflating the progress bar and speed.
    """
    item["total"] = total_size
    last_bytes = 0.0
    last_time = time.time()
    try:
        while True:
            await asyncio.sleep(1)
            current_mb = _update_size(item)
            now = time.time()
            delta_time = now - last_time
            speed = max(0, (current_mb - last_bytes) / delta_time) if delta_time > 0 else 0
            item["speed"] = f"{speed:.1f}"
            last_bytes = current_mb
            last_time = now
    except asyncio.CancelledError:
        pass
