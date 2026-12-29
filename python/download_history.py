"""Small, non-replayable local failure summaries. Never persist a queue item (#164)."""
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time

from apple_download_diagnostics import download_diagnostic, sanitize_diagnostic

_LOCK = threading.RLock()
_MAX_BYTES = 512 * 1024
_MAX_ROWS = 32
_MAX_ERRORS = 8
_MAX_TIME = 8_640_000_000_000_000
_LOG = logging.getLogger(__name__)


def _path():
    from auth import _DATA_DIR
    return Path(_DATA_DIR) / "download-failures.json"


def _number(value, low=0, high=_MAX_TIME):
    return type(value) is int and low <= value <= high


def _service_status(event):
    # Only describe the response we actually saw; don't probe or reset a service.
    if not event.get("service"):
        return "unknown"
    code = event.get("bridge_code")
    if event.get("http_status") in (401, 403) and code in ("session_expired", "authentication_required"):
        return "session_required"
    specific = {"worker_busy": "busy", "worker_timeout": "timeout", "worker_unavailable": "unavailable"}
    if code in specific:
        return specific[code]
    return "http_error" if event.get("http_status", 0) >= 400 else "unknown"


def _event(raw):
    # Reuse the same allowlist on admission and on reload from an untrusted disk file.
    diagnostic = sanitize_diagnostic({"stage": raw.get("stage"), "attempt": raw.get("attempt"),
        "reason": raw.get("reason"), "exceptions": [raw]})
    safe = {key: diagnostic[key] for key in ("stage", "reason", "attempt")}
    safe.update({k: v for k, v in diagnostic["exceptions"][0].items() if k != "type" or v != "UnknownError"})
    safe["service_status"] = _service_status(safe)
    for key, low, high in (("offset_ms", 0, _MAX_TIME), ("active", 0, 5), ("limit", 1, 5)):
        if _number(raw.get(key), low, high):
            safe[key] = raw[key]
    return safe


def _record(raw):
    if not isinstance(raw, dict) or raw.get("source") not in ("apple_music", "qobuz"):
        return None
    if raw.get("media_type") not in ("track", "album", "playlist"):
        return None
    safe = {key: raw[key] for key in ("source", "media_type")}
    for key, low, high in (("started_ms", 1, _MAX_TIME), ("failed_ms", 1, _MAX_TIME),
            ("elapsed_ms", 0, _MAX_TIME), ("initial_limit", 1, 5), ("final_limit", 1, 5), ("peak", 0, 5)):
        if not _number(raw.get(key), low, high):
            return None
        safe[key] = raw[key]
    errors = raw.get("errors")
    safe["errors"] = [_event(e) for e in errors[-_MAX_ERRORS:] if isinstance(e, dict)] if isinstance(errors, list) else []
    return safe


def read():
    with _LOCK:
        try:
            with _path().open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                return []
            doc = json.loads(data)
            if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int or doc["schema_version"] != 1:
                return []
            rows = doc.get("records")
            return [safe for raw in rows[:_MAX_ROWS] if (safe := _record(raw))] if isinstance(rows, list) else []
        except (FileNotFoundError, ValueError, RecursionError):
            return []


def append(record):
    safe = _record(record)
    if not safe:
        return
    with _LOCK:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [safe, *read()[:_MAX_ROWS - 1]]
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".download-failures-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"schema_version": 1, "records": rows}, stream)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def clear():
    with _LOCK:
        _path().unlink(missing_ok=True)


def start(item):
    item.update(_started_ms=time.time_ns() // 1_000_000, _started_at=time.monotonic(), _recent_errors=[])


def _elapsed(item):
    now = time.monotonic()
    return max(0, int((now - item.get("_started_at", now)) * 1000))


def remember_error(item, diagnostic):
    safe = sanitize_diagnostic(diagnostic)
    rows = safe["exceptions"]
    cause = next((row for row in rows if row.get("service") or "http_status" in row), rows[0] if rows else {})
    live = item.get("_live_limit")
    active = live.active if live else item.get("active_track_count", 0)
    if item.get("media_type") == "track" and safe["stage"] == "transfer" and item.get("peak_parallel_tracks"):
        active = 1
    event = _event({**safe, **cause, "offset_ms": _elapsed(item), "active": active,
        "limit": item.get("max_parallel_tracks", 1)})
    errors = item.setdefault("_recent_errors", [])
    errors.append(event)
    del errors[:-_MAX_ERRORS]


def note_exception(item, exc, stage="transfer"):
    remember_error(item, download_diagnostic(exc, stage=stage))


def finish(item):
    now = time.time_ns() // 1_000_000
    if not item.get("_recent_errors"):
        remember_error(item, item.get("failure_diagnostic") or {"stage": item.get("phase")})
    record = _record(dict(source=item.get("source", "qobuz"), media_type=item.get("media_type", "track"),
        started_ms=item.get("_started_ms", now), failed_ms=now, elapsed_ms=_elapsed(item),
        initial_limit=item.get("initial_parallel_tracks", 1), final_limit=item.get("max_parallel_tracks", 1),
        peak=item.get("peak_parallel_tracks", 0), errors=item.get("_recent_errors")))
    if record:
        item["failure_context"] = record
        try:
            append(record)
        except OSError:
            # Never lose the live failure or stop the queue on a read-only profile.
            _LOG.warning("Could not save the download failure summary")
