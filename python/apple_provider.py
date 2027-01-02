"""Apple Music's catalog and lossless adapter for the shared Qrip queue (#101).

Gamdl's terminal/download callbacks are synchronous. Transfer control therefore
lives at its public Streamer async-iterator boundary, not in a callback that
would block FastAPI's event loop. Publication only happens after verification.
"""

import asyncio
from datetime import date
import os
from pathlib import Path
import re
import shutil
import string
import sys
import time
from uuid import uuid4
import errno
import hashlib
import json
import stat
from urllib.parse import urljoin, urlsplit

from pathvalidate import sanitize_filename
from streamrip.metadata.edition import display_text, edition_fields, blocked_label
from streamrip.metadata.util import sampling_rate_for_path, FilenameTrackNumber

from artist_catalog import apple_credits, artist_id
from apple_music import AppleMusicBackend, AppleMusicError, inspect_alac, public_error
from apple_download_diagnostics import download_diagnostic, sanitize_diagnostic
from parallel_downloads import bounded_map, track_limit
from download_history import remember_error
from catalog_retry import read_catalog
from apple_output import output_candidate, publication_failure, validate_root, PublicationWorkspace, TemplateComponent
import apple_session_lifecycle as session_lifecycle


PAGE_SIZE = 20
MAX_TRACKS = 10000
QUALITY_CAPS = ((44100, 16), (96000, 24), (192000, 24))
# Append rather than shift persisted ALAC indices (#113).
AAC_QUALITY = 3
MEDIA_TYPES = {"track": "songs", "album": "albums", "playlist": "playlists"}
SEARCH_TYPES = {**MEDIA_TYPES, "artist": "artists"}
QUALITY_TTL = 600
QUALITY_ERROR_TTL = 30
QUALITY_JOB_LIMIT = 64


# Only stable application-owned text crosses into queue failures. Native/HTTP
# errors can contain account data or signed URLs, even on deterministic errors.
_FAILURE_MESSAGES = {
    "aac_unavailable": "No original stereo AAC stream is available for this track.",
    "invalid_aac": "The downloaded file is not readable AAC audio.",
    "source_quality_unknown": "The original source quality could not be confirmed. Retry without lowering the quality limit.",
    "lossless_unavailable": "No original ALAC stream is available within the selected quality limit.",
    "invalid_id": "Invalid Apple Music catalog identifier.",
    "invalid_url": "Enter an Apple Music song, album or playlist link.",
    "unsupported_url": "Only catalog songs, albums and playlists are supported.",
    "unsupported_media": "Only catalog songs, albums and playlists are supported.",
    "invalid_quality": "Invalid Apple Music lossless quality limit.",
    "invalid_template": "The output template contains an unsupported placeholder or path.",
    "unsafe_path": "The output destination is not a safe path inside the download folder.",
    "ffmpeg_missing": "The bundled audio verifier could not be found.",
    "not_authenticated": "Connect an Apple Music account first.",
    "session_restore_required": "Restore the saved Apple Music session in Settings before retrying.",
    "authentication_failed": "Apple Music authentication failed.",
    "subscription_required": "An active Apple Music subscription is required.",
    "dependencies_missing": "The Apple Music runtime dependencies are unavailable.",
    "lossless_required": "Only original lossless audio is supported.",
    "drm_configuration_failed": "The local audio decryption runtime could not be initialized.",
    "drm_metadata_missing": "The selected stream has no usable audio decryption metadata.",
    "connection_failed": "Could not connect to Apple Music or its local runtime.",
    "license_failed": "The audio license or decryption request failed.",
    "quality_mismatch": "The decoded audio does not match the selected original ALAC stream.",
    "quality_limit_exceeded": "The actual original audio exceeds the selected quality ceiling.",
    "duration_mismatch": "The downloaded audio duration differs from catalog metadata.",
    "invalid_alac": "The downloaded file is not readable ALAC audio.",
    "audio_verification_failed": "Audio decoding, lossless conversion or integrity verification failed.",
    "transfer_incomplete": "The original audio transfer did not finish completely.",
    "metadata_unavailable": "Apple Music returned no catalog metadata for this track.",
    "output_path_too_long": "The output path is too long. Choose a shorter download folder or template.",
    "output_source_missing": "The verified temporary file disappeared before the final write. Retry the download.",
    "output_destination_missing": "The destination became unavailable during the final write. Check the drive and retry.",
    "operation_failed": "The Apple Music track could not be downloaded.",
    "runtime_busy": "The local audio service remained busy. Wait, then retry the task.",
    "recovery_context_changed": "The original audio or recovery context changed. Retry at the original quality.",
    "recovery_failed": "The confirmed original lossless variant could not be downloaded.",
}
_NON_RETRYABLE = {
    "aac_unavailable", "output_path_too_long", "output_source_missing", "output_destination_missing",
    "lossless_unavailable", "invalid_id", "invalid_url", "unsupported_url", "unsupported_media",
    "invalid_quality", "invalid_template", "unsafe_path", "ffmpeg_missing", "not_authenticated", "session_restore_required",
    "authentication_failed", "subscription_required", "dependencies_missing", "lossless_required",
    "drm_configuration_failed", "drm_metadata_missing", "recovery_context_changed", "quality_limit_exceeded", "runtime_busy",
}


def _track_failure(error, diagnostic=None):
    code = public_error(error)["code"]
    if code not in _FAILURE_MESSAGES:
        code = "operation_failed"
    return {"code": code, "message": _FAILURE_MESSAGES[code],
        "diagnostic": sanitize_diagnostic(diagnostic) if diagnostic else download_diagnostic(error)}


def _capture_download_failure(error, item, options, quality, stage, *, source=None, actual=None):
    limit = None
    if type(quality) is int and 0 <= quality < len(QUALITY_CAPS):
        rate, depth = QUALITY_CAPS[quality]
        limit = {"codec": "alac", "sample_rate": rate, "bit_depth": depth}
    item["_download_diagnostic"] = download_diagnostic(error, stage=stage,
        attempt=item.get("_download_attempt", 1), quality=quality,
        flac=options.get("apple_flac", False), source=source, actual=actual, limit=limit,
        license_status=item.get("_download_license_status"))


def _error(code, message):
    return AppleMusicError(code, message)


def _first(payload):
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise _error("metadata_unavailable", "Apple Music returned no catalog item.")
    return data[0]


def catalog_item(raw, media_type):
    """Never advertise exact sample specs from catalog audioTraits alone."""
    attrs = raw.get("attributes") or {}
    art = attrs.get("artwork") or {}
    cover = art.get("url", "")
    if isinstance(cover, str):
        cover = cover.replace("{w}", "600").replace("{h}", "600").replace("{f}", "jpg")
    relationships = raw.get("relationships")
    artists = relationships.get("artists") if isinstance(relationships, dict) else None
    credits = apple_credits(artists.get("data"), attrs.get("artistName")) if (
        media_type in ("track", "album") and isinstance(artists, dict)) else []
    return {
        "id": str(raw.get("id", "")), "source": "apple_music", "type": media_type,
        **({"artists": credits} if credits else {}),
        "title": attrs.get("name", ""),
        "artist": attrs.get("artistName") or attrs.get("curatorName") or "",
        "album_title": attrs.get("albumName", ""),
        "year": attrs.get("releaseDate", ""),
        "tracks_count": attrs.get("trackCount", 0),
        "duration": (attrs.get("durationInMillis") or 0) / 1000,
        "label": attrs.get("recordLabel", ""), "cover": cover,
        "bit_depth": None, "sampling_rate": None,
        "audio_traits": attrs.get("audioTraits", []),
        "url": attrs.get("url", ""),
    }


def parse_url(url):
    from gamdl.media.url import AppleMusicUrlInfo
    from gamdl.media.exceptions import UnsupportedMediaError

    try:
        parsed = AppleMusicUrlInfo.parse(url)
    except UnsupportedMediaError:
        raise _error("invalid_url", "Enter an Apple Music song, album or playlist link.") from None
    if parsed.type == "song" or (parsed.type == "album" and parsed.sub_id):
        return "track", parsed.sub_id or parsed.id
    if parsed.type in ("album", "playlist"):
        return parsed.type, parsed.id
    raise _error("unsupported_url", "Only catalog songs, albums and playlists are supported.")


def _validate_id(item_id, media_type):
    if media_type not in MEDIA_TYPES:
        raise _error("unsupported_media", "Only songs, albums and playlists are supported.")
    pattern = r"pl\.(?:[0-9a-z]{32}|u-[a-zA-Z0-9]+)" if media_type == "playlist" else r"[0-9]+"
    if not isinstance(item_id, str) or not re.fullmatch(pattern, item_id):
        raise _error("invalid_id", "Invalid Apple Music catalog identifier.")


def stream_specs(stream):
    codec = getattr(getattr(stream, "codec", None), "value", "")
    if codec not in {"alac", "alac-lossless", "alac-hires"}:
        return None
    native = getattr(stream, "_qrip_native_specs", None)
    if isinstance(native, tuple) and len(native) == 2 and all(type(value) is int for value in native) and 8000 <= native[0] <= 384000 and native[1] in (16, 20, 24, 32):
        return native
    group = getattr(stream, "audio_group", None)
    match = re.fullmatch(r"audio-alac-(?:stereo-)?(\d+(?:\.\d+)?)-(16|20|24|32)", group or "", re.I)
    if not match:
        return None
    rate = float(match[1])
    rate = 44.1 if rate == 44 else rate
    rate = round(rate * 1000) if rate < 1000 else int(rate)
    return (rate, int(match[2])) if 8000 <= rate <= 384000 else None


def lossless_variants(streams, quality):
    """Return distinct provider-offered ALAC specs, highest first.

    Source/origin aliases at the same native specification are NOT another
    quality step. Keep their best representative, without storing signed URLs.
    """
    if type(quality) is not int or not 0 <= quality < len(QUALITY_CAPS):
        raise _error("invalid_quality", "Invalid Apple Music lossless quality limit.")
    max_rate, max_depth = QUALITY_CAPS[quality]
    unique = {}
    for stream in streams:
        spec = stream_specs(stream)
        if not spec or spec[0] > max_rate or spec[1] > max_depth:
            continue
        existing = unique.get(spec)
        if existing is None or (getattr(stream, "bitrate", 0) or 0) > (getattr(existing, "bitrate", 0) or 0):
            unique[spec] = stream
    return [unique[spec] for spec in sorted(unique, reverse=True)]


def variant_spec(stream):
    spec = stream_specs(stream)
    if spec is None:
        raise _error("lossless_unavailable", "The stream has no confirmed native ALAC specification.")
    return {"codec": "alac", "sample_rate": spec[0], "bit_depth": spec[1]}


def next_lossless_variant(streams, quality, current):
    """One real, strictly lower source spec; never a local conversion."""
    for stream in lossless_variants(streams, quality):
        candidate = variant_spec(stream)
        if candidate["sample_rate"] <= current["sample_rate"] and candidate["bit_depth"] <= current["bit_depth"] and (candidate["sample_rate"], candidate["bit_depth"]) != (current["sample_rate"], current["bit_depth"]):
            return stream
    return None


def _stream_profile(stream):
    origin = getattr(stream, "origin", None)
    return {"origin": getattr(origin, "value", "unknown"), "audio_group": getattr(stream, "audio_group", "")}


def select_lossless(streams, quality):
    """Choose an original variant under BOTH limits; never resample it."""
    if type(quality) is not int or not 0 <= quality < len(QUALITY_CAPS):
        raise _error("invalid_quality", "Invalid Apple Music lossless quality limit.")
    candidates = lossless_variants(streams, quality)
    if not candidates:
        raise _error("lossless_unavailable", "No original ALAC stream is available within the selected quality limit.")
    return candidates[0]


def select_aac(streams):
    """Use the original AAC-LC HLS source, not web DRM, HE-AAC or transcoding."""
    candidates = [stream for stream in streams
        if getattr(getattr(stream, "codec", None), "value", None) == "aac"
        and getattr(getattr(stream, "origin", None), "value", None) in
            {"wrapper-hls", "asset-enhanced-hls", "asset-standard-hls"}]
    if not candidates:
        raise _error("aac_unavailable", _FAILURE_MESSAGES["aac_unavailable"])
    return max(candidates, key=lambda stream: getattr(stream, "bitrate", 0) or 0)


def inspect_aac(path, expected_ms=None):
    from mutagen.mp4 import MP4
    try:
        info = MP4(path).info
        if info.codec != "mp4a.40.2" or info.sample_rate <= 0 or info.length <= 0 or info.bitrate <= 0:
            raise ValueError("not AAC-LC")
        if expected_ms and abs(info.length - expected_ms / 1000) > 2:
            raise _error("duration_mismatch", "AAC duration differs from catalog metadata.")
        return {"codec": "aac", "sample_rate": info.sample_rate, "bit_depth": None,
            "bitrate": info.bitrate, "channels": info.channels, "duration": float(info.length),
            "size": Path(path).stat().st_size}
    except AppleMusicError:
        raise
    except Exception:
        raise _error("invalid_aac", _FAILURE_MESSAGES["invalid_aac"]) from None


async def _transfer_plan(source):
    from gamdl.media import HlsStream
    if not isinstance(source, HlsStream):
        return {"planned_parts": 1, "expected_bytes": None, "length_basis": "response_content_length"}
    # Read the same memoized manifest consumed by Streamer, but retain only
    # structural counts. The signed part URLs never leave this local scope.
    from gamdl.stream.streamer import _plan
    parts = await _plan(source)
    complete_ranges = bool(parts) and all(start is not None and end is not None for _, start, end in parts)
    return {"planned_parts": len(parts),
        "expected_bytes": sum(end - start + 1 for _, start, end in parts) if complete_ranges else None,
        "length_basis": "manifest_ranges" if complete_ranges else "unknown"}


def _transfer_receipt(plan, progress, path, normal_eof, decryption_method):
    expected = plan.get("expected_bytes")
    if expected is None and plan.get("length_basis") == "response_content_length" and progress is not None:
        expected = progress.total_bytes
    stored = path.stat().st_size if path.is_file() else 0
    receipt = {"normal_eof": normal_eof, "length_basis": plan.get("length_basis", "unknown"),
        "expected_bytes": expected, "emitted_bytes": getattr(progress, "emitted_bytes", 0),
        "stored_bytes": stored, "completed_parts": getattr(progress, "completed_parts", 0),
        "total_parts": getattr(progress, "total_parts", plan.get("planned_parts", 0)),
        "decryption_method": decryption_method, "complete": None}
    if not normal_eof or receipt["total_parts"] <= 0 or receipt["completed_parts"] != receipt["total_parts"] or receipt["emitted_bytes"] != stored:
        receipt["complete"] = False
    elif expected is not None:
        receipt["complete"] = stored == expected
    return receipt


def collection_signature(records):
    identities = [(row.get("type"), str(row.get("id", ""))) for row in records]
    return hashlib.sha256(json.dumps(identities, separators=(",", ":")).encode()).hexdigest()


def _catalog_context_matches(item, records, *, require_signature=False):
    source_id = item.get("source_id") or item["item_id"].split(":")[-1]
    signature = collection_signature(records)
    occurrences = {f"{source_id}:{index + 1}": str(raw.get("id", "")) for index, raw in enumerate(records)}
    for key, context in item.get("_recovery_context", {}).items():
        if context.get("collection_signature") != signature and (require_signature or context.get("collection_signature") is not None):
            return False
        if context.get("collection_size", len(records)) != len(records) or occurrences.get(key) != context.get("id"):
            return False
    return True


def _song_progress(item, percent):
    # An isolated worker owns one song even when the live parallel limit is
    # currently 1. Its playlist position must not count as extra transfers.
    count = max(item.get("track_count", 1), 1)
    done = item.get("tracks_downloaded", 0) if count > 1 else 0
    value = (100 * done + min(100, max(0, percent or 0))) / count
    item["progress_percent"] = max(item.get("progress_percent", 0), round(value, 2))


def _collection_progress(item, rows, retained_count, retained_bytes, skipped_count):
    """Report only active network workers, not completed transfers tagging files."""
    active = [row["state_item"] for row in rows if row.get("active")]
    transfers = [state for state in active if state.get("phase") == "downloading"]
    count = len(rows) + retained_count - skipped_count
    item["track_count"] = count
    item["active_track_count"] = len(active)
    item["current_track"] = next((state["current_track"] for state in active if state.get("current_track")), "")
    item["downloaded"] = round(retained_bytes / 1048576 + sum(
        row["state_item"].get("downloaded", 0) for row in rows), 2)
    progress = 100 * retained_count + sum(row["state_item"].get("progress_percent", 0) for row in rows)
    item["progress_percent"] = max(item["progress_percent"], min(100, round(progress / max(count, 1), 2)))
    item["speed"] = str(round(sum(float(state.get("speed", 0)) for state in transfers), 2))
    if transfers:
        item["phase"] = "downloading"
    elif any(state.get("phase") == "retrying" for state in active):
        item["phase"] = "retrying"
    elif not active or any(state.get("phase") in ("output", "resolving") for state in active):
        item["phase"] = "resolving"
    else:
        item["phase"] = "processing"


def _unavailable_song(error, row, state):
    # A missing ALAC variant, a playback/HTTP error or sparse metadata alone
    # is not a delisting. Only use the catalog's typed availability result.
    try:
        from gamdl.media.exceptions import MediaNotFoundError, MediaNotStreamableError
    except ImportError:
        return False
    return (isinstance(error, (MediaNotFoundError, MediaNotStreamableError))
            and state.get("phase") in ("resolving", "retrying")
            and bool(row["record"].get("id")) and isinstance(row["song_attrs"].get("name"), str)
            and bool(row["song_attrs"]["name"].strip()))


def _published_signature(path, root):
    path = Path(path)
    try:
        info = path.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_size > 0
                and path.resolve() == path and root in path.parents):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except FileNotFoundError:
        return None
    raise _error("recovery_context_changed", "A previously downloaded file changed.")


def _resume_apple_files(resume, signature, root, *, starting):
    if not resume:
        return {}
    if resume["signature"] != signature:
        raise _error("recovery_context_changed", "The original collection contents or order changed.")
    retained = {}
    for index, (row, saved) in resume["files"].items():
        current = _published_signature(row["path"], root)
        if starting and current is None:
            continue  # The user removed this file; it needs downloading again.
        if not current or current != saved:
            raise _error("recovery_context_changed", "A previously downloaded file changed.")
        retained[index] = row
    return retained


def _component(template, values):
    """Only simple placeholders: no format traversal, slash or dot paths."""
    if not isinstance(template, str) or len(template) > 1024:
        raise _error("invalid_template", "Invalid output filename template.")
    parts = []
    try:
        for literal, field, spec, conversion in string.Formatter().parse(template):
            parts.append((literal, None))
            if field is not None:
                if field not in values or conversion or (spec and not re.fullmatch(r"0?[1-4]d", spec)):
                    raise ValueError()
                value = values[field]
                if isinstance(value, str):
                    value = display_text(value)
                parts.append((format(value, spec) if spec else str(value), field))
    except (ValueError, KeyError, TypeError):
        raise _error("invalid_template", "Unsupported placeholder in output filename template.") from None
    if sys.platform == 'win32':
        return TemplateComponent(parts)
    # Treat both platform separators as characters, never user-created paths.
    value = "".join(text for text, _ in parts).replace("/", "_").replace("\\", "_")
    value = sanitize_filename(value, platform="universal", max_len=180, fs_encoding="utf-8").strip(" .")
    return value or "Untitled"


def _disc_number(value):
    return value if type(value) is int and 0 < value <= MAX_TRACKS else 1


def _release_date(value):
    if isinstance(value, str):
        try:
            if re.fullmatch(r"[0-9]{4}", value) and int(value) > 0:
                return value
            return date.fromisoformat(re.split(r"[T ]", value, maxsplit=1)[0]).isoformat()
        except ValueError:
            pass
    return None


def _album_folder_attrs(metadata, records):
    """One selected edition owns the folder; song dates still own tags (#136)."""
    attrs = metadata.get("attributes") or {}
    songs = [row.get("attributes") or {} for row in records if row.get("type") == "songs"]

    def common(key):
        values = [row.get(key) for row in songs]
        return values[0] if values and isinstance(values[0], str) and values[0] and all(value == values[0] for value in values) else None

    return {
        "id": str(metadata.get("id", "")),
        "albumName": attrs.get("name") or common("albumName") or "Unknown",
        "upc": attrs.get("upc"),
        "isSingle": attrs.get("isSingle"),
        "contentRating": attrs.get("contentRating") or ("explicit" if any(
            song.get("contentRating") == "explicit" for song in songs) else None),
        "albumArtistName": attrs.get("artistName") or common("albumArtistName") or common("artistName") or "Unknown",
        "composerName": attrs.get("composerName") or common("composerName") or "Unknown",
        # If the parent date is absent, only unanimous song dates are safe.
        "releaseDate": _release_date(attrs.get("releaseDate")) or _release_date(common("releaseDate")) or "Unknown",
    }


def _single_folder_attrs(record, item):
    from apple_tags import catalog_album
    album_id, attrs = catalog_album(record)
    cached = item.get("_am_album_metadata", {}).get(album_id)
    if cached:
        attrs = {**attrs, **(cached.get("attributes") or {})}
    # Reuse an explicit relationship/cache only. An unavailable optional album
    # must not turn an otherwise playable single into a download error (#136).
    if album_id and attrs:
        return _album_folder_attrs({"id": album_id, "attributes": attrs}, [record])
    return None


def _folder_values(attrs, actual, extension):
    return {
        "albumartist": attrs.get("albumArtistName") or attrs.get("artistName") or "Unknown",
        "artist": attrs.get("albumArtistName") or attrs.get("artistName") or "Unknown",
        "title": attrs.get("albumName") or attrs.get("name") or "Unknown",
        "album": attrs.get("albumName") or attrs.get("name") or "Unknown",
        "year": str(attrs.get("releaseDate", ""))[:4] if attrs.get("releaseDate") != "Unknown" else "Unknown",
        "id": str(attrs.get("id", "")),
        "bit_depth": actual.get("bit_depth") or "Unknown",
        "sampling_rate": sampling_rate_for_path(actual["sample_rate"] / 1000 if actual.get("sample_rate") else None),
        "container": extension.lstrip("."),
        "albumcomposer": attrs.get("composerName") or "Unknown",
    }


def output_path(root, attrs, options, extension, actual=None, *, playlist_name=None,
        folder_attrs=None, folder_actual=None, disc_number=None):
    validate_root(root)
    actual = actual or {}
    folder_extension = (".flac" if folder_actual.get("codec") == "flac" else ".m4a") if folder_actual is not None else extension
    folder_values = _folder_values(folder_attrs if folder_attrs is not None else attrs,
        folder_actual if folder_actual is not None else actual, folder_extension)
    track_values = {
        **_folder_values(attrs, actual, extension), "artist": attrs.get("artistName") or "Unknown",
        "title": attrs.get("name") or "Unknown",
        "tracknumber": FilenameTrackNumber(attrs.get("trackNumber") or 0), "track": FilenameTrackNumber(attrs.get("trackNumber") or 0),
        "discnumber": _disc_number(attrs.get("discNumber")), "disc": _disc_number(attrs.get("discNumber")),
        "composer": attrs.get("composerName") or "Unknown",
        "explicit": " (Explicit) " if attrs.get("contentRating") == "explicit" else "",
    }
    if playlist_name is not None:
        # Playlist names are literal metadata, not user templates. Formatting a
        # fixed placeholder keeps braces, separators and dot paths harmless.
        folders = [_component("{playlist}", {"playlist": playlist_name})]
    else:
        folder_template = options.get("folder_format", "{albumartist} - {title} ({year})")
        if not isinstance(folder_template, str) or folder_template.startswith(("/", "\\")):
            raise _error("invalid_template", "The folder template must be relative to the download folder.")
        album = folder_attrs if folder_attrs is not None else attrs
        specs = folder_actual if folder_actual is not None else actual
        folder_values.update(edition_fields(folder_values["title"], album.get("upc"),
            "single" if album.get("isSingle") is True else None, album.get("contentRating") == "explicit",
            folder_values["bit_depth"], folder_values["sampling_rate"], specs.get("codec"), folder_template))
        components = folder_template.replace("\\", "/").split("/") if folder_template else []
        if any(part in {".", ".."} for part in components):
            raise _error("invalid_template", "Parent-directory paths are not allowed in folder templates.")
        folders = [_component(part, folder_values) for part in components if part]
    filename = _component(options.get("track_format", "{artist} - {title}"), track_values)
    candidate = output_candidate(root, folders, filename, extension,
        f"CD{_disc_number(disc_number)}" if disc_number is not None else None)
    # Existing symlinks must not redirect writes or cleanup outside this root.
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise _error("unsafe_path", "The output path leaves the download folder.")
    return candidate


async def _gate(pause_event, cancel_event, item=None):
    while pause_event.is_set():
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        if item is not None:
            item["paused"], item["speed"] = True, "0"
        await asyncio.sleep(.05)
    if cancel_event.is_set():
        raise asyncio.CancelledError()
    if item is not None:
        item["paused"] = False


async def _thread(function, *args, **kwargs):
    """A cancelled await must not abandon a writer using our temporary files."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def ffmpeg_path():
    override = os.environ.get("QRIP_FFMPEG")
    if override:
        return override
    if getattr(sys, "frozen", False):
        root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        candidate = root / "audio-tools" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffmpeg")


async def _ffmpeg(*args):
    binary = ffmpeg_path()
    if not binary:
        raise _error("ffmpeg_missing", "The bundled audio verifier could not be found.")
    proc = await asyncio.create_subprocess_exec(binary, "-nostdin", "-v", "error", *map(str, args),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, _error_output = await proc.communicate()
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        raise
    if proc.returncode:
        # FFmpeg diagnostics can include signed URLs or private paths.
        error = _error("audio_verification_failed", "Audio decoding or lossless conversion failed.")
        error.exit_code = proc.returncode
        raise error
    return output


async def pcm_hash(path):
    output = await _ffmpeg("-xerror", "-err_detect", "explode", "-i", path,
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "pcm_s32le", "-f", "hash", "-hash", "sha256", "-")
    value = output.decode("ascii", errors="replace").strip()
    if not re.fullmatch(r"SHA256=[0-9a-fA-F]{64}", value):
        raise _error("audio_verification_failed", "The audio verifier returned no PCM checksum.")
    return value[7:].lower()


def _catalog_extra(raw):
    from apple_tags import catalog_album
    album_id, album = catalog_album(raw)
    return {key: str(value) for key, value in (("UPC", album.get("upc")), ("LABEL", album.get("recordLabel")),
        ("ITUNESALBUMID", album_id))
        if isinstance(value, (str, int)) and str(value)}


_UNWANTED_TAGS = {"COMMENT", "DESCRIPTION", "LYRICS", "UNSYNCEDLYRICS", "TITLE_SORT",
    "COMPOSER_SORT", "TITLESORT", "COMPOSERSORT", "COMPOSERSORTORDER", "TITLESORTORDER"}


def _mp4_extra(path, extra):
    from mutagen.mp4 import MP4
    audio = MP4(path)
    # gamdl switches cnID from four to eight bytes above signed int32.
    # Some readers interpret the high four bytes as a second catalog ID
    # even alongside a valid text tag. Keep exactly one representation.
    ids = audio.get("cnID")
    if ids:
        for key in list(audio):
            if key.casefold() == "----:com.apple.itunes:itunescatalogid":
                del audio[key]
        if ids[0] > 0x7fffffff:
            del audio["cnID"]
            audio["----:com.apple.iTunes:ITUNESCATALOGID"] = [str(ids[0]).encode("ascii")]
    # A remux can retain fields from the source even when Tags omits them.
    for key in list(audio.keys()):
        if key in ("©cmt", "©lyr", "sonm", "soco") or key.split(":")[-1].upper() in _UNWANTED_TAGS:
            del audio[key]
    for key, value in extra.items():
        audio[f"----:com.apple.iTunes:{key}"] = [value.encode("utf-8")]
    audio.save()


def _flac_tags(path, tags, artwork, extra=None):
    from mutagen.flac import FLAC, Picture

    audio = FLAC(path)
    for key in list(audio.keys()):
        if key.upper() in _UNWANTED_TAGS:
            del audio[key]
    fields = {
        "title": "title", "artist": "artist", "album": "album", "album_artist": "albumartist",
        "composer": "composer", "copyright": "copyright", "release_date": "date",
        "isrc": "isrc", "genre": "genre",
        "track_number": "tracknumber", "track_total": "tracktotal", "disc_number": "discnumber", "disc_total": "disctotal",
        "title_id": "APPLE_TITLE_ID", "artist_id": "APPLE_ARTIST_ID", "album_id": "APPLE_ALBUM_ID",
        "genre_id": "APPLE_GENRE_ID", "composer_id": "APPLE_COMPOSER_ID", "xid": "XID",
        "artist_sort": "ARTISTSORT", "album_sort": "ALBUMSORT",
        "compilation": "COMPILATION", "gapless": "GAPLESS", "explicit": "EXPLICIT",
        "rating": "ITUNESADVISORY", "storefront": "APPLE_STOREFRONT", "media_type": "APPLE_MEDIA_TYPE",
    }
    for key, name in fields.items():
        value = getattr(tags, key, None)
        if value is not None and value != ():
            audio[name] = list(value) if isinstance(value, tuple) else str(int(value)) if isinstance(value, bool) else str(value)
    for key, value in (extra or {}).items():
        audio[key] = value
    if getattr(tags, "title_id", None):
        audio["ITUNESCATALOGID"] = str(tags.title_id)
    if getattr(tags, "album_id", None):
        audio["ITUNESALBUMID"] = str(tags.album_id)
    if artwork:
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/png" if artwork.startswith(b"\x89PNG") else "image/jpeg", artwork
        audio.clear_pictures()
        audio.add_picture(picture)
    audio.save()


def _check_publication_destination(root, destination):
    if not destination.resolve().is_relative_to(root.resolve()) or destination.is_symlink():
        raise _error('unsafe_path', 'The output path leaves the download folder.')


def _publish(files, root, backup_dir, *, created_dirs_out=None, retain_backups=None):
    """Commit verified files synchronously, with owned backups for replacements."""
    files = list(files)
    originals, written, created_dirs = [], [], []
    operation, staged, destination = 'source_check', None, None
    try:
        # Fail before moving any existing output when a staged file is missing.
        for staged, destination in files:
            operation = 'source_check'
            if staged.is_symlink() or not stat.S_ISREG(staged.stat().st_mode):
                raise _error('unsafe_path', 'The staged output is not a regular file.')
            operation = 'destination_check'
            _check_publication_destination(root, destination)
        for index, (staged, destination) in enumerate(files):
            operation = 'destination_check'
            _check_publication_destination(root, destination)
            operation = 'mkdir'
            missing = []
            parent = destination.parent
            while parent != root and not parent.exists():
                missing.append(parent)
                parent = parent.parent
            destination.parent.mkdir(parents=True, exist_ok=True)
            created_dirs.extend(reversed(missing))
            operation = 'destination_check'
            _check_publication_destination(root, destination)
            if destination.exists():
                if not destination.is_file() or destination.is_symlink():
                    raise _error('unsafe_path', 'The output destination is not a regular file.')
                operation = 'backup'
                backup = backup_dir / str(index)
                os.replace(destination, backup)
                originals.append((backup, destination))
            operation = 'replace'
            os.replace(staged, destination)
            written.append(destination)
    except BaseException as primary:
        error = publication_failure(primary, operation, root,
            destination if operation == 'backup' else staged,
            backup if operation == 'backup' else destination)
        restore_failed, rollback_errors = [], 0
        for backup, target in reversed(originals):
            try:
                _check_publication_destination(root, target)
                os.replace(backup, target)
            except (OSError, AppleMusicError):
                restore_failed.append((backup, target)); rollback_errors += 1
        backed_up = {target for _, target in originals}
        for path in reversed(written):
            if path in backed_up:
                continue
            try:
                _check_publication_destination(root, path)
                path.unlink(missing_ok=True)
            except (OSError, AppleMusicError):
                rollback_errors += 1
        retained = False
        if restore_failed and retain_backups is not None:
            retain_backups(restore_failed)
            retained = True
        for directory in reversed(created_dirs):
            try:
                if directory.resolve().is_relative_to(root.resolve()) and not directory.is_symlink():
                    directory.rmdir()
            except OSError:
                pass
        error._qrip_output_diagnostic.update(rollback='failed' if rollback_errors else
            'completed' if originals or written else 'not_needed', rollback_errors=rollback_errors,
            backups_retained=retained)
        if error is primary:
            raise
        raise error from primary
    if created_dirs_out is not None:
        created_dirs_out.extend(str(directory) for directory in created_dirs)
    return [str(path) for path in written]


class AppleMusicProvider(AppleMusicBackend):
    def status(self):
        result = {**super().status(), "lossless_only": False, "aac_supported": True}
        if self._session_recovery_required:
            result.update(authenticated=False, session_recovery_required=True)
        return result

    def __init__(self):
        super().__init__(Path("~/Music/Qrip"))
        self._session_recovery_required = False
        self._quality_epoch = 0
        self._quality_cache = {}
        self._quality_song_jobs = {}
        self._quality_collections = {}
        self._quality_collection_jobs = {}
        self._quality_semaphore = asyncio.Semaphore(1)

    def _require_session(self):
        super()._require_session()
        if self._session_recovery_required:
            raise _error('session_restore_required', _FAILURE_MESSAGES['session_restore_required'])

    def note_inactive_session(self, state):
        # Only an explicit result of the local session read, never a bare 502.
        if state not in ("expired", "logged_out") or self._session_recovery_required:
            return
        self._session_recovery_required = True
        from apple_session_diagnostics import remember
        remember({'operation': 'download', 'stage': 'download', 'outcome': 'failed',
                  'code': 'session_restore_required', 'session_state': state})
        session_lifecycle.record('authentication_lost', operation='download', session_state=state,
                                 code='session_restore_required')

    def _note_session_failure(self, error):
        # A source-specific Apple 403 is not logout. Only the trusted local
        # service's explicit unauthenticated/expired response invalidates us (#129).
        for row in download_diagnostic(error)['exceptions']:
            if (row.get('service') == 'wrapper' and row.get('http_status') in (401, 403)
                    and row.get('bridge_code') in ('authentication_required', 'session_expired')):
                if not self._session_recovery_required:
                    self._session_recovery_required = True
                    from apple_session_diagnostics import remember
                    remember({'operation': 'download', 'stage': 'download', 'outcome': 'failed',
                        'code': 'session_restore_required', 'http_status': row['http_status'],
                        'native_code': row['bridge_code'], 'exceptions': [row]})
                    session_lifecycle.record('authentication_lost', operation='download', http_status=row['http_status'],
                        native_code=row['bridge_code'], code='session_restore_required')
                    return True
                return False
        return False

    async def _close(self):
        # A replacement account must never inherit another account's manifest
        # results, or allow an old background request to refill its cache.
        was_connected = self.api is not None
        self._quality_epoch += 1
        jobs = set(self._quality_song_jobs.values()) | set(self._quality_collection_jobs.values())
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._quality_song_jobs.clear()
        self._quality_collection_jobs.clear()
        self._quality_cache.clear()
        self._quality_collections.clear()
        try:
            await super()._close()
        finally:
            self._session_recovery_required = False
            if was_connected:
                session_lifecycle.record('session_closed')

    def _cached_quality(self, song_id):
        cached = self._quality_cache.get(song_id)
        if cached and cached[0] > time.monotonic():
            return dict(cached[1])
        return None

    @staticmethod
    def _quality_row(song_id, status="pending"):
        return {"id": song_id, "bit_depth": None, "sampling_rate": None, "quality_status": status}

    async def _quality_turn(self):
        # Downloads own _lock for their full lifecycle. No new manifest
        # queries start while a download is active; one in-flight read can
        # finish, and all later reads yield to the shared serial worker.
        while self._lock.locked():
            await asyncio.sleep(.1)

    async def _streams(self, song):
        from apple_audio import probe_stream_specs
        streams = await song.get_streams(wrapper_api=self.wrapper)
        seen = {}
        count = 0
        for stream in streams:
            if getattr(getattr(stream, 'codec', None), 'value', '') not in {'alac', 'alac-lossless', 'alac-hires'}:
                continue
            key = getattr(stream, 'url', None)
            if key and key in seen:
                if seen[key] is not None:
                    stream._qrip_native_specs = seen[key]
                continue
            if count >= 32:
                continue
            spec = await probe_stream_specs(stream)
            count += 1
            if key:
                seen[key] = spec
        return streams

    async def _probe_quality(self, song_id, epoch, raw=None):
        result = self._quality_row(song_id, "unknown")
        try:
            async with self._quality_semaphore:
                await self._quality_turn()
                if epoch != self._quality_epoch or self.api is None:
                    return
                from gamdl.media import Song
                if raw is None:
                    raw = await self._metadata(song_id, "track")
                song = Song.from_metadata(raw, api=self.api)
                streams = await self._streams(song)
                alac = [stream for stream in streams if getattr(getattr(stream, 'codec', None), 'value', '').startswith('alac')]
                specs = [value for stream in alac if (value := getattr(stream, '_qrip_native_specs', None))]
                if specs:
                    rate, depth = max(specs)
                    result.update(codec="alac", bit_depth=depth, sampling_rate=rate / 1000,
                        quality_source="initialization", quality_status="complete" if len(specs) == len(alac) else "partial")
                elif any(getattr(getattr(stream, "codec", None), "value", "").startswith("alac") for stream in streams) or \
                        set((raw.get("attributes") or {}).get("audioTraits") or []) & {"lossless", "hi-res-lossless"}:
                    pass  # Unknown ALAC specs must not be advertised as an AAC maximum.
                else:
                    try:
                        select_aac(streams)
                    except AppleMusicError:
                        result["quality_status"] = "unavailable"
                    else:
                        # Manifest bandwidth includes overhead; do not pretend
                        # it is the decoded AAC bitrate or infer a sample rate.
                        result.update(codec="aac", quality_status="complete", quality_source="manifest")
        except asyncio.CancelledError:
            raise
        except Exception:
            # Availability failures contain no trustworthy numeric quality;
            # audioTraits and arbitrary exception text are never substituted.
            pass
        if epoch == self._quality_epoch and self.api is not None:
            ttl = QUALITY_TTL if result["quality_status"] == "complete" else QUALITY_ERROR_TTL
            self._quality_cache[song_id] = (time.monotonic() + ttl, result)
            while len(self._quality_cache) > MAX_TRACKS:
                self._quality_cache.pop(next(iter(self._quality_cache)))

    def _ensure_quality_job(self, song_id, raw=None):
        if self._cached_quality(song_id):
            return None
        existing = self._quality_song_jobs.get(song_id)
        if existing is not None and not existing.done():
            return existing
        active = sum(not task.done() for task in self._quality_song_jobs.values())
        if active >= QUALITY_JOB_LIMIT:
            return None
        task = asyncio.create_task(self._probe_quality(song_id, self._quality_epoch, raw))
        self._quality_song_jobs[song_id] = task
        task.add_done_callback(lambda finished: self._quality_song_jobs.pop(song_id, None)
            if self._quality_song_jobs.get(song_id) is finished else None)
        return task

    async def _collection_quality(self, item_id, media_type, epoch):
        key = (media_type, item_id)
        try:
            async with self._quality_semaphore:
                await self._quality_turn()
                _, records = await self._track_records(item_id, media_type, gate=self._quality_turn)
            if epoch != self._quality_epoch:
                return
            self._quality_collections[key] = {
                "expires": time.monotonic() + QUALITY_TTL,
                "records": [{"id": str(row.get("id", "")), "type": row.get("type")} for row in records],
            }
            for raw in records:
                if epoch != self._quality_epoch:
                    return
                if raw.get("type") != "songs":
                    continue
                task = self._ensure_quality_job(str(raw.get("id", "")), raw)
                if task is not None:
                    # Polling/closing an unrelated collection must not cancel a
                    # song lookup shared with another visible search result.
                    await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:
            if epoch == self._quality_epoch:
                self._quality_collections[key] = {"expires": time.monotonic() + QUALITY_ERROR_TTL,
                    "records": [], "error": True}

    async def quality(self, item_id, media_type="track"):
        self._require_session()
        _validate_id(item_id, media_type)
        now = time.monotonic()
        for key, entry in list(self._quality_collections.items()):
            if entry["expires"] <= now and key not in self._quality_collection_jobs:
                self._quality_collections.pop(key, None)
        while len(self._quality_collections) > 64:
            removable = next((key for key in self._quality_collections if key not in self._quality_collection_jobs), None)
            if removable is None:
                break
            self._quality_collections.pop(removable)
        base = {"id": item_id, "source": "apple_music", "type": media_type,
            "bit_depth": None, "sampling_rate": None, "quality_status": "pending",
            "checked_tracks": 0, "total_tracks": 1 if media_type == "track" else 0,
            "quality_source": "initialization", "tracks": []}
        if media_type == "track":
            self._ensure_quality_job(item_id)
            rows = [self._cached_quality(item_id) or self._quality_row(item_id)]
        else:
            key = (media_type, item_id)
            collection = self._quality_collections.get(key)
            task = self._quality_collection_jobs.get(key)
            if not collection or (collection["expires"] <= time.monotonic() and (task is None or task.done())):
                if task is None or task.done():
                    # Bound background work created by a large search page.
                    # Later polls can start skipped work once jobs settle.
                    active = sum(not job.done() for job in self._quality_collection_jobs.values())
                    if active < 32:
                        self._quality_collections.pop(key, None)
                        task = asyncio.create_task(self._collection_quality(item_id, media_type, self._quality_epoch))
                        self._quality_collection_jobs[key] = task
                        task.add_done_callback(lambda finished: self._quality_collection_jobs.pop(key, None)
                            if self._quality_collection_jobs.get(key) is finished else None)
                return base
            if collection.get("error"):
                return {**base, "quality_status": "unknown"}
            rows = [self._cached_quality(row["id"]) or self._quality_row(row["id"])
                if row["type"] == "songs" else self._quality_row(row["id"], "unavailable")
                for row in collection["records"]]
            base["total_tracks"] = len(rows)
            # Retrying a short-lived failed cache does not require re-fetching
            # the entire album/playlist's catalog relationship.
            if task is None or task.done():
                for row in collection["records"]:
                    if row["type"] == "songs":
                        self._ensure_quality_job(row["id"])
        base["tracks"] = rows
        base["checked_tracks"] = sum(row["quality_status"] != "pending" for row in rows)
        known = [row for row in rows if row["quality_status"] in ('complete', 'partial') and (row.get('bit_depth') or row.get('codec') == 'aac')]
        if known:
            best = max(known, key=lambda row: (bool(row["bit_depth"]), row["sampling_rate"] or 0, row["bit_depth"] or 0))
            base.update(codec=best.get("codec"), bit_depth=best["bit_depth"], sampling_rate=best["sampling_rate"],
                quality_source=best.get('quality_source', 'manifest'))
        statuses = {row["quality_status"] for row in rows}
        if not rows or statuses == {"unavailable"}:
            base["quality_status"] = "unavailable"
        elif statuses == {"complete"}:
            base["quality_status"] = "complete"
        elif base["checked_tracks"] == 0:
            base["quality_status"] = "pending"
        elif known or "pending" in statuses:
            base["quality_status"] = "partial"
        else:
            base["quality_status"] = "unknown"
        return base

    async def _metadata(self, item_id, media_type):
        self._require_session()
        _validate_id(item_id, media_type)
        function = {"track": self.api.get_song, "album": self.api.get_album, "playlist": self.api.get_playlist}[media_type]
        return _first(await function(item_id))

    async def search(self, query, media_type="album", offset=0):
        self._require_session()
        if media_type not in SEARCH_TYPES or type(offset) is not int or offset < 0 or offset > 10000:
            raise _error("invalid_search", "Invalid Apple Music search parameters.")
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise _error("invalid_search", "Enter a search term of at most 512 characters.")
        key = SEARCH_TYPES[media_type]
        raw = await self.api.get_search_results(query.strip(), types=key, limit=PAGE_SIZE, offset=offset)
        group = (raw.get("results") or {}).get(key) or {}
        results = [catalog_item(row, media_type) for row in group.get("data", []) if isinstance(row, dict)]
        scanned = len(group.get("data", []))
        visible = [row for row in results if not blocked_label(row.get("label"))]
        total = group.get("meta", {}).get("total")
        has_more = bool(group.get("next"))
        page = {"results": visible, "total": total if type(total) is int else offset + scanned + int(has_more),
            "has_more": has_more, "total_is_estimate": type(total) is not int}
        if len(visible) != scanned:
            page.update(next_offset=offset + scanned, total_is_estimate=True)
        return page

    async def item_artists(self, item_id, media_type):
        self._require_session()
        _validate_id(item_id, media_type)
        # Search often omits relationships. Read only this item's artists,
        # rather than fetching a whole album or querying each search result.
        page = await self.api.get_extended_api_data(
            f"/v1/catalog/{self.api.storefront}/{MEDIA_TYPES[media_type]}/{item_id}/artists")
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise _error("metadata_unavailable", "Missing artist relationship.")
        rows = page["data"]
        credits = apple_credits(rows)
        if not credits and len(rows) == 1 and isinstance(rows[0], dict):
            # Some relationship responses are ID-only; request just the name.
            ident = rows[0].get("id")
            if rows[0].get("type") == "artists" and artist_id(ident) and int(ident):
                artist = _first(await self.api.get_artist(ident, include="", views=""))
                if artist.get("id") == ident:
                    return apple_credits([artist])
        return credits

    async def artist_releases(self, ident):
        from artist_catalog import apple_releases
        self._require_session()
        if not artist_id(ident):
            raise _error("invalid_id", "Invalid artist identifier.")
        artist, rows = await apple_releases(self.api, ident)
        results = [{**catalog_item(row, "album"), "release_type": kind} for row, kind in rows]
        results = [row for row in results if not blocked_label(row.get("label"))]
        catalog = {"artist": catalog_item(artist, "artist"), "results": results,
                   "total": len(results), "complete": True}
        storefront = getattr(self.api, "storefront", None)
        if isinstance(storefront, str) and re.fullmatch("[a-zA-Z]{2}", storefront):
            catalog["storefront"] = storefront.lower()
        return catalog

    async def resolve(self, url):
        media_type, item_id = parse_url(url)
        raw = await self._metadata(item_id, media_type)
        return {"type": media_type, "data": catalog_item(raw, media_type)}

    async def _track_records(self, item_id, media_type, *, gate=None, download=None):
        async def fetch(method, *args):
            if download is None:
                return await method(*args)
            # Gamdl retries ordinary GET connection errors and 5xx responses.
            # Only a proxy tunnel failure escapes that policy (#166). Replay
            # the affected catalog page, never a previous page or a POST.
            from gamdl.api.exceptions import GamdlTransportError
            import httpx

            def proxy_reset(error):
                return (isinstance(error, GamdlTransportError) and error.service == "apple_music"
                        and error.status_code is None and isinstance(error.__cause__, httpx.ProxyError)
                        and not re.search(r"\b4\d\d\b", str(error.__cause__)))

            return await read_catalog(download, lambda: method(*args), gate, proxy_reset)

        raw = await fetch(self._metadata, item_id, media_type)
        if media_type == "track":
            return raw, [raw]
        page = (raw.get("relationships") or {}).get("tracks") or {"data": []}
        rows, seen = [], set()
        for _ in range(101):
            if gate:
                await gate()
            data = page.get("data")
            if not isinstance(data, list):
                raise _error("invalid_pagination", "Apple Music returned an invalid track list.")
            if download is not None and any(not isinstance(row, dict) for row in data):
                raise _error("invalid_pagination", "Apple Music returned an invalid track list.")
            rows.extend(row for row in data if isinstance(row, dict))
            if len(rows) > MAX_TRACKS:
                raise _error("collection_too_large", "This collection exceeds the 10000-track limit.")
            cursor = page.get("next")
            if cursor is None:
                return raw, rows
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise _error("invalid_pagination", "Apple Music returned a repeated track-list cursor.")
            parsed = urlsplit(urljoin("https://amp-api.music.apple.com/", cursor))
            if parsed.scheme != "https" or parsed.netloc != "amp-api.music.apple.com":
                raise _error("invalid_pagination", "Apple Music returned an untrusted track-list cursor.")
            seen.add(cursor)
            page = await fetch(self.api.get_extended_api_data, cursor)
        raise _error("collection_too_large", "This collection exceeds the 100-page limit.")

    async def tracks(self, item_id, media_type="album"):
        if media_type not in {"album", "playlist"}:
            raise _error("unsupported_media", "Only albums and playlists have expandable track lists.")
        _, records = await self._track_records(item_id, media_type)
        return {"tracks": [{**catalog_item(row, "track"),
            **(self._cached_quality(str(row.get("id", ""))) or self._quality_row(str(row.get("id", "")), "unknown"))}
            for row in records if row.get("type") == "songs"]}

    async def _recovery_candidates_unlocked(self, item, options):
        if item.get("quality", options.get("apple_quality", 2)) == AAC_QUALITY:
            return []  # Lossless recovery must never change an explicit AAC task.
        from gamdl.media import Song
        from quality_recovery import assess_recovery, same_variant
        choices = []
        eligible_contexts = [context for context in item.get("_recovery_context", {}).values()
            if context.get("session_epoch") == self._quality_epoch and context.get("cap") == item.get("quality")
            and assess_recovery(context.get("attempts", []), automatic_used=bool(context.get("confirmed_attempted")))["eligible"]]
        if not eligible_contexts:
            return []
        try:
            source_id = item.get("source_id") or item["item_id"].split(":")[-1]
            _, current_records = await self._track_records(source_id, item.get("media_type", "track"))
            if not _catalog_context_matches(item, current_records, require_signature=True):
                return []
        except asyncio.CancelledError:
            raise
        except Exception:
            return []
        for key, context in item.get("_recovery_context", {}).items():
            if context.get("session_epoch") != self._quality_epoch or context.get("cap") != item.get("quality"):
                continue
            assessment = assess_recovery(context.get("attempts", []), automatic_used=bool(context.get("confirmed_attempted")))
            if not assessment["eligible"]:
                continue
            try:
                raw = await self._metadata(context["id"], "track")
                streams = await self._streams(Song.from_metadata(raw, api=self.api))
                # A proposal must still refer to the exact original selection,
                # not an unrelated replacement with the same display quality.
                if not any(stream_specs(stream) and same_variant(variant_spec(stream), context["from"])
                    and _stream_profile(stream) == context.get("profile") for stream in streams):
                    continue
                lower = next_lossless_variant(streams, context["cap"], context["from"])
                if lower is not None:
                    choices.append({"key": key, "id": context["id"], "title": context["title"],
                        "from": dict(context["from"]), "to": variant_spec(lower)})
                    context["reason_code"] = assessment["reason_code"]
                    context["candidate_profile"] = _stream_profile(lower)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Unknown/failed discovery never guesses a CD tier or skips a
                # missing candidate. The original failure remains visible.
                continue
        return choices

    async def recovery_candidates(self, item, options):
        self._require_session()
        async with self._lock:
            choices = await self._recovery_candidates_unlocked(item, options)
            item["recovery"] = {"eligible": bool(choices), "reason_code":
                item["_recovery_context"][choices[0]["key"]].get("reason_code", "original_audio_ambiguous") if choices else "recovery_unavailable"}
            return choices

    async def validate_recovery(self, item, options, tracks):
        self._require_session()
        if not isinstance(tracks, list) or not tracks or any(not isinstance(row, dict) or not isinstance(row.get("key"), str) for row in tracks):
            return False
        profiles = {row["key"]: item.get("_recovery_context", {}).get(row["key"], {}).get("candidate_profile") for row in tracks}
        current = await self.recovery_candidates(item, options)
        if any(profile is None or profile != item.get("_recovery_context", {}).get(key, {}).get("candidate_profile") for key, profile in profiles.items()):
            return False
        fields = ("key", "id", "title", "from", "to")
        safe = lambda rows: sorted(({key: row.get(key) for key in fields} for row in rows), key=lambda row: row["key"])
        return safe(current) == safe(tracks)

    def _recovery_track(self, raw, item, quality):
        key = raw.get("qrip_occurrence_key") or f"{item.get('source_id', raw.get('id', ''))}:{item.get('track_index', 1)}"
        context = item.setdefault("_recovery_context", {}).setdefault(key, {
            "key": key, "id": str(raw.get("id", "")),
            "title": (raw.get("attributes") or {}).get("name", ""),
            "cap": quality, "session_epoch": self._quality_epoch, "attempts": [],
            "collection_signature": raw.get("qrip_collection_signature"),
            "collection_size": raw.get("qrip_collection_size", 1),
        })
        if context.get("id") != str(raw.get("id", "")) or context.get("key") != key or context.get("cap") != quality:
            raise _error("recovery_context_changed", "The original catalog occurrence changed.")
        if raw.get("qrip_collection_signature") and context.get("collection_signature") != raw["qrip_collection_signature"]:
            raise _error("recovery_context_changed", "The original collection order changed.")
        return context

    def _select_attempt_source(self, streams, raw, item, quality):
        from quality_recovery import same_variant, strictly_lower, normalize_variant
        context = self._recovery_track(raw, item, quality)
        override = item.get("_recovery_overrides", {}).get(context["key"])
        target = context.get("from")
        if override is not None:
            if context.get("session_epoch") != self._quality_epoch:
                raise _error("recovery_context_changed", "The authenticated recovery session changed.")
            if not target or not same_variant(override.get("from"), target) or not strictly_lower(override.get("to"), target):
                raise _error("recovery_context_changed", "The confirmed recovery context changed.")
            if override.get("mode") != "confirmed" or override.get("reason_code") not in ("repeated_truncation", "original_audio_ambiguous", "stable_source_corruption"):
                raise _error("recovery_context_changed", "The recovery action was not explicitly confirmed.")
            target = normalize_variant(override["to"])
            context["confirmed_attempted"] = True
        if target is None and (quality == AAC_QUALITY or context.get("aac_source") is not None
                or not lossless_variants(streams, quality)):
            if quality != AAC_QUALITY and context.get("aac_source") is None:
                alac = [stream for stream in streams
                    if getattr(getattr(stream, "codec", None), "value", "").startswith("alac")]
                traits = set((raw.get("attributes") or {}).get("audioTraits") or [])
                # Missing/unknown advertised ALAC is incomplete discovery, not
                # proof that a network/license failure made this an AAC-only song.
                if any(stream_specs(stream) is None for stream in alac) or \
                        (not alac and traits & {"lossless", "hi-res-lossless"}):
                    raise _error("source_quality_unknown", _FAILURE_MESSAGES["source_quality_unknown"])
            source = select_aac(streams)
            profile = {**_stream_profile(source), "bitrate": getattr(source, "bitrate", None)}
            if context.setdefault("aac_source", profile) != profile:
                raise _error("recovery_context_changed", "The original AAC source changed. Retry the task explicitly.")
            return source, context
        if target is None:
            source = select_lossless(streams, quality)
            context["from"], context["profile"] = variant_spec(source), _stream_profile(source)
        else:
            matching = [stream for stream in streams if stream_specs(stream) and same_variant(variant_spec(stream), target)
                and stream_specs(stream)[0] <= QUALITY_CAPS[quality][0] and stream_specs(stream)[1] <= QUALITY_CAPS[quality][1]]
            profile = context.get("profile") if override is None else context.get("candidate_profile")
            matching = [stream for stream in matching if _stream_profile(stream) == profile]
            if not matching:
                raise _error("recovery_context_changed", "The exact original lossless variant is no longer available.")
            source = max(matching, key=lambda stream: getattr(stream, "bitrate", 0) or 0)
        context["cap"], context["session_epoch"] = quality, self._quality_epoch
        return source, context

    @staticmethod
    def _fault_class(error, stage):
        from gamdl.api.exceptions import GamdlApiError, GamdlTransportError, GamdlAuthenticationError
        if isinstance(error, OSError) and error.errno is not None:
            return "permission" if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS) else "io"
        if isinstance(error, GamdlAuthenticationError):
            return "auth"
        if isinstance(error, GamdlTransportError):
            return "network"
        if isinstance(error, GamdlApiError):
            return "auth" if getattr(error, "status_code", None) in (401, 403) else "http"
        code = public_error(error)["code"]
        if code in ("authentication_failed", "subscription_required", "not_authenticated"):
            return "auth"
        if code in ("license_failed", "drm_metadata_missing"):
            return "license"
        if code in ("dependencies_missing", "drm_configuration_failed"):
            return "runtime"
        if code == "ffmpeg_missing":
            return "tool"
        if code in ("quality_mismatch", "quality_limit_exceeded", "duration_mismatch", "invalid_template", "unsafe_path"):
            return "metadata"
        if stage == "transfer":
            # This exact native message means a range ended normally with too
            # few bytes, not a known reset/status/license/runtime exception.
            return "truncation_unknown" if str(error) == "Streaming byte range was incomplete" else "network"
        if stage in ("muxing", "tagging", "artwork"):
            return "postprocess"
        if stage == "conversion":
            return "conversion"
        return "runtime"

    async def _record_source_attempt(self, item, context, state, raw_path=None):
        from quality_recovery import probe_media
        if state.get("recorded"):
            return
        evidence = {"attempt_id": state["attempt_id"], "variant": state.get("variant"),
            "fault_class": state.get("fault_class", "runtime"), "stage": "original",
            "failure_signature": state.get("failure_signature"),
            "postprocess_untouched": True if raw_path is not None and Path(raw_path).is_file() else None,
            "transfer_complete": state.get("transfer", {}).get("complete"),
            "source_certain": state.get("transfer", {}).get("complete") is True,
            # Temari/CBC(S) does not expose a plaintext-authenticity proof.
            "plaintext_certain": state.get("plaintext_certain") is True,
            "strict_decode": state.get("strict_decode", "unknown"), "tools_healthy": False,
            "integrity": state.get("integrity", "unknown"), "raw_sha256": None, "audio_sha256": None,
            "raw_fingerprint_complete": False, "fingerprint_complete": False}
        if raw_path is not None and Path(raw_path).is_file() and Path(raw_path).stat().st_size:
            probe = state.get("raw_probe") or await probe_media(raw_path, variant=state.get("variant"))
            evidence.update({key: probe.get(key) for key in ("raw_sha256", "audio_sha256", "tools_healthy",
                "raw_fingerprint_complete", "fingerprint_complete", "actual_variant", "non_truncation_proven")})
            evidence["raw_strict_decode"] = probe.get("strict_decode", "unknown")
            if state.get("fault_class") == "truncation_unknown":
                evidence["strict_decode"] = probe.get("strict_decode", "unknown")
            if probe.get("strict_decode") in ("tool_error", "io_error", "unsupported"):
                evidence["fault_class"] = {"tool_error": "tool", "io_error": "io", "unsupported": "unsupported"}[probe["strict_decode"]]
        if state.get("transfer"):
            evidence["transfer"] = dict(state["transfer"])
        if state.get("compatibility_result"):
            evidence["compatibility_result"] = state["compatibility_result"]
        context.setdefault("attempts", []).append(evidence)
        context["attempts"] = context["attempts"][-8:]
        state["recorded"] = True

    async def _download_song(self, raw, directory, quality, options, item, pause_event, cancel_event, completed_bytes):
        context = self._recovery_track(raw, item, quality)
        state = {"attempt_id": uuid4().hex, "stage": "selection", "recorded": False}
        try:
            return await self._download_song_attempt(raw, directory, quality, options, item,
                pause_event, cancel_event, completed_bytes, state)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Capture before recovery probing replaces stage/exception context.
            # Only fixed structural fields reach the UI, never raw stderr (#120).
            if "_download_diagnostic" not in item:
                item["_download_license_status"] = self.last_license_status
                _capture_download_failure(error, item, options, quality,
                    state.get("diagnostic_stage", state["stage"]), source=state.get("variant"))
            if quality != AAC_QUALITY and state.get("codec") != "aac" and not state.get("recorded"):
                state["fault_class"] = self._fault_class(error, state["stage"])
                if state["fault_class"] == "truncation_unknown" and (directory / "stream.fmp4").is_file():
                    # Collection transfer stays prepare-only. Probe a retained
                    # snapshot later in the common batch verification phase.
                    retained = directory.parent / (directory.name + "-source.fmp4")
                    os.replace(directory / "stream.fmp4", retained)
                    item.setdefault("_am_pending_probes", []).append((context["key"], state, str(retained)))
                    state["failure_signature"] = "incomplete_range"
                else:
                    await self._record_source_attempt(item, context, state)
            raise

    async def _download_song_attempt(self, raw, directory, quality, options, item, pause_event, cancel_event, completed_bytes, state):
        from apple_tags import resolve_tags, optional_metadata, catalog_album, artwork_bytes
        from gamdl.media import Song
        from gamdl.muxer import Muxer
        from gamdl.stream import Streamer
        from gamdl.drm import Drm

        gate = lambda: _gate(pause_event, cancel_event, item)
        await gate()
        song = Song.from_metadata(raw, api=self.api)
        streams = await self._streams(song)
        source, context = self._select_attempt_source(streams, raw, item, quality)
        state.update(codec=source.codec.value,
            variant=None if source.codec.value == "aac" else variant_spec(source), stage="transfer")
        item["phase"] = "downloading"
        raw_path = directory / "stream.fmp4"
        plan = await _transfer_plan(source)
        drm = None if self.wrapper else Drm.from_widevine(self.api)
        streamer = Streamer(source, concurrency=1, drm=drm, wrapper_api=self.wrapper)
        normal_eof, progress, decryption_method = False, None, None
        try:
            async with streamer:
                decryption_method = streamer.decryption_method
                with raw_path.open("wb") as output:
                    while True:
                        await gate()
                        try:
                            chunk = await anext(streamer)
                        except StopAsyncIteration:
                            normal_eof = True
                            break
                        await gate()
                        output.write(chunk)
                        progress = streamer.progress
                        item["downloaded"] = round((completed_bytes + progress.emitted_bytes) / 1048576, 2)
                        item["total"] = round((completed_bytes + progress.total_bytes) / 1048576, 2) if progress.total_bytes and item.get("track_count") == 1 else 0
                        item["speed"] = f"{progress.speed / 1048576:.2f}"
                        _song_progress(item, progress.percentage)
            progress = streamer.progress
        finally:
            try:
                progress = streamer.progress
            except RuntimeError:
                pass
            receipt = _transfer_receipt(plan, progress, raw_path, normal_eof, decryption_method)
            state.update(transfer=receipt, plaintext_certain=decryption_method == "none")
        item["speed"] = "0"
        if receipt["complete"] is False:
            raise _error("transfer_incomplete", "The original audio transfer did not finish completely.")
        _song_progress(item, 100)
        item["phase"] = "muxing"
        await gate()
        staged = directory / "audio.m4a"
        state["stage"] = "muxing"
        state["diagnostic_stage"] = "muxing"
        muxer = Muxer()
        await _thread(muxer.remux_file, raw_path, staged)
        # Retain the untouched post-decryption fMP4 until batch verification;
        # normal remuxing may repair END trailers and tagging changes metadata.
        await gate()
        state["stage"] = "tagging"
        state["diagnostic_stage"] = "tagging"
        album_cache = item.setdefault('_am_album_metadata', {})
        album_attempted = False

        async def load_album(album_id):
            nonlocal album_attempted
            if album_id not in album_cache:
                if album_attempted:
                    return None
                album_attempted = True
                try:
                    record = await self._metadata(album_id, 'album')
                except AppleMusicError as error:
                    if error.code == 'metadata_unavailable':
                        raise ValueError('Album metadata unavailable') from error
                    raise
                if str(record.get('id')) != album_id or not isinstance(record.get('attributes'), dict):
                    raise ValueError('Album identity mismatch')
                if len(album_cache) >= 128:
                    album_cache.pop(next(iter(album_cache)))
                album_cache[album_id] = record
            return album_cache[album_id]

        tags, warnings = await resolve_tags(song, raw, source.codec, self.wrapper,
            album_loader=load_album, genre_lookup=options.get("_genre_lookup"),
            track_lookup=options.get("_track_lookup"))
        album_id, album_attrs = catalog_album(raw)
        needs_upc = options.get("save_artwork") or any(
            field in options.get("folder_format", "") for field in ("{barcode}", "{upc}"))
        if needs_upc and album_id and not album_attrs.get("upc") and album_id not in album_cache and not album_attempted:
            await optional_metadata('album_metadata', lambda: load_album(album_id), warnings, missing_ok=True)
        if album_id in album_cache:
            # A genre-only refresh must not drop embedded artwork/UPC/label
            # when the optional response omits those existing fields (#149).
            raw = {**raw, 'qrip_album_id': album_id,
                'qrip_album_attributes': {**album_attrs, **album_cache[album_id]['attributes']}}
        attrs = raw.get("attributes") or {}
        if tags.explicit is None and attrs.get("contentRating") in {"explicit", "clean"}:
            from dataclasses import replace
            tags = replace(tags, explicit=attrs["contentRating"] == "explicit")
        playlist = raw.get("qrip_playlist")
        if playlist:
            from dataclasses import replace
            overrides = {}
            if options.get("set_playlist_to_album", True):
                overrides["album"] = overrides["album_sort"] = playlist["name"]
            if options.get("renumber_playlist_tracks", True):
                overrides.update(track_number=playlist["position"], track_total=playlist["total"])
            tags = replace(tags, **overrides)
        from apple_tags import library_tags
        tags = library_tags(tags, raw)
        extra = _catalog_extra(raw)
        if tags.album_id:
            extra.setdefault("ITUNESALBUMID", str(tags.album_id))
        state["diagnostic_stage"] = "artwork"
        cover = None
        if options.get("embed_cover", True) or options.get("save_artwork", False):
            cover_warnings = []
            cover = await optional_metadata('artwork', song.get_cover, cover_warnings, missing_ok=True)
            if cover is None:
                album_id, album_attrs = catalog_album(raw)
                if album_id and not album_attrs:
                    album = await optional_metadata('album_metadata', lambda: load_album(album_id), warnings)
                    album_attrs = (album or {}).get('attributes') or {}
                async def album_cover():
                    from gamdl.media import Cover
                    artwork = album_attrs.get('artwork')
                    return Cover.from_metadata(artwork) if isinstance(artwork, dict) else None
                cover = await optional_metadata('artwork', album_cover, cover_warnings)
            if cover is None:
                warnings.extend(row for row in cover_warnings if not any(old['code'] == row['code'] for old in warnings))
        embedded = None
        if cover is not None and options.get("embed_cover", True):
            size = {"thumbnail": 250, "small": 600, "large": 1400, "original": "max"}.get(options.get("embed_size"), 1400)
            embedded = await optional_metadata('artwork', lambda: artwork_bytes(cover, size), warnings)
        await gate()
        item["phase"] = "tagging"
        state["diagnostic_stage"] = "tagging"
        await _thread(muxer.tag, staged, tags=tags, cover_bytes=embedded)
        await _thread(_mp4_extra, staged, extra)
        await gate()
        artwork = None
        state["stage"] = "artwork"
        state["diagnostic_stage"] = "artwork"
        if cover is not None and options.get("save_artwork", False):
            # Resize locally from a single original, never upscale a small cover.
            async def external_cover():
                notices = []
                data = await optional_metadata("artwork", lambda: artwork_bytes(cover, "max"), notices)
                if data is None:
                    width = options.get("saved_max_width", 1400)
                    size = width if width in (250, 600, 1400) else 1400
                    data = await optional_metadata("artwork", lambda: artwork_bytes(cover, size), warnings)
                return data

            cache = options.get("_album_cover")
            if cache is None:
                data = await external_cover()
                if data:
                    artwork = directory / "cover.jpg"
                    await _thread(artwork.write_bytes, data)
            else:
                # Keep one original in the album workspace, not one large
                # temporary copy per song. A retried track can discard its own
                # attempt directory without losing the shared artwork.
                async with cache["lock"]:
                    if "path" not in cache:
                        data = await external_cover()
                        if data:
                            await _thread(cache["target"].write_bytes, data)
                        cache["path"] = cache["target"] if data else None
                    artwork = cache["path"]
        prepared = {"_prepared": True, "attrs": attrs, "source_specs": stream_specs(source),
            "source_specs_verified": getattr(source, '_qrip_native_specs', None) is not None,
            "warnings": warnings,
            "selected_codec": source.codec.value, "tags": tags, "embedded": embedded,
            "extra": extra, "quality": quality, "size": staged.stat().st_size,
            "raw_path": raw_path, "transfer": receipt, "source_variant": state["variant"],
            "source_profile": _stream_profile(source), "plaintext_verified": decryption_method == "none",
            "license_status": self.last_license_status,
            "attempt_state": state, "context_key": context["key"]}
        if options.get("_defer_verification"):
            return staged, prepared, artwork
        return await self._verify_song(staged, prepared, options, item, pause_event, cancel_event, artwork)

    async def _original_failure_evidence(self, error, prepared, item):
        from quality_recovery import probe_media
        from gamdl.muxer import Muxer
        state = prepared["attempt_state"]
        context = item["_recovery_context"][prepared["context_key"]]
        state.update(stage="original", fault_class=self._fault_class(error, "original"))
        code = public_error(error)["code"]
        raw_path = prepared["raw_path"]
        if code not in ("quality_mismatch", "quality_limit_exceeded", "duration_mismatch", "ffmpeg_missing"):
            # Check an independent SAME-SPEC compatibility remux without tags.
            # A raw END-trailer quirk alone is never source-corruption evidence.
            source_check = raw_path.parent / "compatibility-check.m4a"
            try:
                state["raw_probe"] = await probe_media(raw_path, variant=state["variant"])
                await _thread(Muxer().remux_file, raw_path, source_check)
                independent = await probe_media(source_check, variant=state["variant"])
                state["strict_decode"] = independent["strict_decode"]
                if not independent.get("tools_healthy"):
                    state["fault_class"] = "tool"
                elif independent["strict_decode"] == "passed":
                    state.update(fault_class="validator_disagreement", compatibility_result="same_spec_passed")
                elif independent["strict_decode"] == "media_invalid":
                    state.update(fault_class="original_ambiguity", failure_signature="alac_sample_invalid",
                        compatibility_result="same_spec_decode_failed")
                else:
                    state["fault_class"] = {"io_error": "io", "unsupported": "unsupported", "tool_error": "tool"}.get(independent["strict_decode"], "runtime")
            except asyncio.CancelledError:
                raise
            except Exception as independent_error:
                state["fault_class"] = self._fault_class(independent_error, "muxing")
                state["compatibility_result"] = "same_spec_check_unavailable"
        await self._record_source_attempt(item, context, state, raw_path)

    async def _verify_song(self, staged, prepared, options, item, pause_event, cancel_event, artwork=None):
        if not prepared.get("_prepared"):
            return staged, prepared, artwork
        gate = lambda: _gate(pause_event, cancel_event, item)
        await gate()
        item["phase"] = "verifying"
        item["_download_license_status"] = prepared.get("license_status")
        prepared.get("attempt_state", {})["diagnostic_stage"] = "verification"
        if prepared.get("selected_codec") == "aac":
            actual = None
            try:
                actual = inspect_aac(staged, prepared["attrs"].get("durationInMillis"))
                actual.update(pcm_sha256=await pcm_hash(staged), selected_codec="aac", verified=True)
                if prepared.get('warnings'):
                    actual['warnings'] = list(prepared['warnings'])
            except Exception as error:
                _capture_download_failure(error, item, options, prepared["quality"], "verification",
                    source=prepared.get("source_variant"), actual=actual)
                raise
            await gate()
            # A persisted FLAC preference applies only to ALAC, never AAC (#113).
            return staged, actual, artwork
        attrs, quality = prepared["attrs"], prepared["quality"]
        state = prepared["attempt_state"]
        context = item["_recovery_context"][prepared["context_key"]]
        actual = None
        try:
            actual = inspect_alac(staged, attrs.get("durationInMillis"))
            cap_rate, cap_depth = QUALITY_CAPS[quality]
            if actual["sample_rate"] > cap_rate or actual["bit_depth"] > cap_depth:
                raise _error("quality_limit_exceeded", _FAILURE_MESSAGES['quality_limit_exceeded'])
            different = (actual["sample_rate"], actual["bit_depth"]) != prepared["source_specs"]
            if prepared.get('source_specs_verified') and different:
                raise _error("quality_mismatch", "The decoded audio does not match the selected original ALAC stream.")
            checksum = await pcm_hash(staged)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _capture_download_failure(error, item, options, quality, "verification",
                source=prepared.get("source_variant"), actual=actual)
            await self._original_failure_evidence(error, prepared, item)
            raise
        await gate()
        state.update(stage="original", strict_decode="passed", integrity="valid", fault_class="none",
            compatibility_result="same_spec_passed")
        try:
            if options.get("apple_flac", False):
                state["stage"] = "conversion"
                state["diagnostic_stage"] = "conversion"
                item["phase"] = "converting"
                converted = staged.parent / "audio.flac"
                await _ffmpeg("-y", "-i", staged, "-map", "0:a:0", "-vn", "-c:a", "flac",
                    "-sample_fmt", "s16" if actual["bit_depth"] <= 16 else "s32",
                    "-bits_per_raw_sample", actual["bit_depth"], "-map_metadata", "0", converted)
                await _thread(_flac_tags, converted, prepared["tags"], prepared["embedded"], prepared["extra"])
                await gate()
                item["phase"] = "verifying"
                from verify import verify_audio
                failure = await _thread(verify_audio, str(converted), (attrs.get("durationInMillis") or 0) / 1000)
                if failure or await pcm_hash(converted) != checksum:
                    raise _error("audio_verification_failed", "The FLAC conversion failed CRC, duration or PCM comparison.")
                staged = converted
                actual["codec"] = "flac"
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _capture_download_failure(error, item, options, quality, "conversion",
                source=prepared.get("source_variant"), actual=actual)
            state["fault_class"] = self._fault_class(error, "conversion")
            await self._record_source_attempt(item, context, state, prepared["raw_path"])
            raise
        await self._record_source_attempt(item, context, state, prepared["raw_path"])
        actual.update(size=staged.stat().st_size, pcm_sha256=checksum,
            selected_codec=prepared["selected_codec"], verified=True)
        warnings = list(prepared.get('warnings') or [])
        if different:
            warnings.append({'code': 'manifest_quality_mismatch'})
        if warnings:
            actual['warnings'] = warnings
        override = item.get("_recovery_overrides", {}).get(prepared["context_key"])
        if override:
            actual["_quality_recovery"] = {"from": dict(context["from"]), "to": dict(prepared["source_variant"]),
                "reason_code": override["reason_code"], "mode": override["mode"]}
        return staged, actual, artwork

    async def download_item(self, item, options, pause_event, cancel_event):
        for key in ("failure_diagnostic", "_download_diagnostic", "_download_license_status", "_download_attempt", "_am_album_metadata"):
            item.pop(key, None)
        quality = item.get("quality", options.get("apple_quality", 2))
        if type(quality) is not int or not 0 <= quality <= AAC_QUALITY:
            raise _error("invalid_quality", "Invalid Apple Music lossless quality limit.")
        if quality == AAC_QUALITY:
            options = {**options, "apple_flac": False}
        media_type = item.get("media_type", "track")
        source_id = item.get("source_id") or item["item_id"].split(":")[-1]
        item['phase'] = 'output'
        root = Path(options.get("download_folder", "~/Music/Qrip")).expanduser().absolute()
        validate_root(root)
        root = root.resolve()
        validate_root(root)
        gate = lambda: _gate(pause_event, cancel_event, item)
        collection = media_type != "track"
        from apple_tags import AlbumGenreLookup, TrackTagLookup, complete_disc_count
        async with self._lock:
            self._require_session()
            await session_lifecycle.observe('download_started', operation='download')
            item["phase"] = "output"
            try:
                root.mkdir(parents=True, exist_ok=True)
            except OSError as primary:
                error = publication_failure(primary, 'mkdir', root, destination=root)
                if error is primary:
                    raise
                raise error from primary
            self.last_license_status = None
            await gate()
            item["phase"] = "resolving"
            metadata, records = await self._track_records(source_id, media_type, gate=gate, download=item)
            storefront = getattr(self.api, "storefront", None)
            preparation_options = {**options, "_defer_verification": collection,
                "_genre_lookup": AlbumGenreLookup(storefront),
                "_track_lookup": TrackTagLookup(storefront, records)}
            overrides = item.get("_recovery_overrides", {})
            contexts = item.get("_recovery_context", {})
            if overrides and (not set(overrides).issubset(contexts) or any(contexts[key].get("session_epoch") != self._quality_epoch for key in overrides)):
                raise _error("recovery_context_changed", "The confirmed recovery session or occurrence changed.")
            if contexts and not _catalog_context_matches(item, records, require_signature=bool(overrides)):
                raise _error("recovery_context_changed", "The original collection contents or order changed.")
            signature = collection_signature(records)
            for key, context in contexts.items():
                context["attempts"] = []
                context["session_epoch"] = self._quality_epoch
                context["confirmed_attempted"] = key in overrides
            item.pop("quality_recoveries", None)
            attrs = metadata.get("attributes") or {}
            item.update(name=attrs.get("name", source_id), album=attrs.get("albumName") or attrs.get("artistName", ""),
                track_count=len(records), tracks_completed=0, tracks_downloaded=0, downloaded=0, total=0,
                speed="0", phase="resolving", progress_percent=0, download_root=str(root),
                verification_checked=0, verification_total=0, verification_index=0, verification_count=0)
            if not records:
                raise _error("empty_collection", "Apple Music returned an empty collection.")
            if media_type == "album" and not attrs.get("discCount"):
                total = complete_disc_count(records, attrs.get("trackCount"))
                if total:
                    attrs = {**attrs, "discCount": total}
            folder_attrs = (_album_folder_attrs(metadata, records) if media_type == "album"
                else _single_folder_attrs(metadata, item) if media_type == "track" else None)
            split_discs = media_type == "album" and options.get("disc_subdirectories", True) and max(
                (_disc_number((record.get("attributes") or {}).get("discNumber")) for record in records), default=1) > 1
            limit = track_limit(options.get("max_parallel_tracks", 1)) if collection else 1
            live = item.get("_live_limit") if collection else None
            # Even a serial start can expand later. Allocate per-row state
            # before the first admission instead of sharing the parent dict.
            isolated = live is not None or limit > 1
            item["max_parallel_tracks"] = live.value if live else limit
            for key, default in (("_recovery_context", {}), ("_am_pending_probes", []), ("_am_album_metadata", {})):
                item.setdefault(key, default)
            resume = item.get("_resume")
            published_by_index = await _thread(_resume_apple_files, resume, signature, root, starting=True) if resume else {}
            retained = {index: resume["files"][index] for index in published_by_index}
            seen_paths = {Path(row["path"]) for row in published_by_index.values()}
            retained_bytes = sum(row["size"] for row in published_by_index.values())
            completed_bytes = retained_bytes
            item["tracks_completed"] = item["tracks_downloaded"] = len(published_by_index)
            item["progress_percent"] = round(100 * len(published_by_index) / len(records), 2)
            skipped, staged_files, failures = [], [], []
            item["phase"] = "output"
            with PublicationWorkspace(root) as workspace:
                temp = workspace.path
                if media_type == "album" and not split_discs:
                    preparation_options["_album_cover"] = {"lock": asyncio.Lock(), "target": temp / "cover.jpg"}
                backup = temp / "backups"
                backup.mkdir()

                async def prepare(row, start_attempt=0):
                    state_item = row["state_item"]
                    for attempt in range(start_attempt, 3):
                        await gate()
                        directory = temp / f"{row['index']}-{attempt}"
                        state_item.pop("_download_diagnostic", None)
                        if isolated:
                            state_item.update(downloaded=0, speed="0")
                        state_item["_download_attempt"] = attempt + 1
                        self.last_license_status = None
                        state_item["phase"] = "output"
                        directory.mkdir()
                        try:
                            state_item["track_index"] = row["index"] + 1
                            state_item["current_track"] = row["song_attrs"].get("name", "")
                            state_item["phase"] = "resolving"
                            if attempt:
                                state_item["phase"], state_item["retry_attempt"] = "retrying", attempt
                            self._require_session()
                            staged, actual, artwork = await self._download_song(row["record"], directory,
                                quality, preparation_options, state_item, pause_event, cancel_event, 0 if isolated else completed_bytes)
                            await gate()
                            item["_download_attempt"] = attempt + 1
                            return {**row, "staged": staged, "actual": actual, "artwork": artwork,
                                "directory": directory, "attempt": attempt}
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            if collection and attempt == 0 and _unavailable_song(exc, row, state_item):
                                skipped.append({"position": row["index"] + 1, "title": row["song_attrs"]["name"]})
                                item["track_count"] = len(records) - len(skipped)
                                shutil.rmtree(directory)
                                return None
                            if self._note_session_failure(exc):
                                await session_lifecycle.observe('service_observed', operation='download')
                            safe = _track_failure(exc, state_item.get("_download_diagnostic") or download_diagnostic(exc,
                                stage=state_item.get("phase"), attempt=attempt + 1, quality=quality,
                                flac=options.get("apple_flac", False)))
                            remember_error(item, safe["diagnostic"])
                            if self._session_recovery_required:
                                safe.update(code='session_restore_required', message=_FAILURE_MESSAGES['session_restore_required'])
                            terminal = safe["code"] in _NON_RETRYABLE
                            if attempt == 2 or terminal:
                                row["terminal_diagnostic"] = safe["diagnostic"]
                                failures.append({"id": str(row["record"].get("id", "")),
                                    "title": row["song_attrs"].get("name", ""), **safe})
                            shutil.rmtree(directory)
                            if terminal:
                                break
                    return None

                rows = []
                # Phase one: every track transfers, remuxes and tags privately.
                # No collection track is decoded/converted until this ends.
                for index, record in enumerate(records):
                    await gate()
                    if index in published_by_index:
                        continue
                    if record.get("type") != "songs":
                        failures.append({"id": str(record.get("id", "")), "code": "unsupported_media"})
                        continue
                    song_attrs = dict(record.get("attributes") or {})
                    if media_type == "album":
                        for key, value in (("albumName", attrs.get("name")), ("albumArtistName", attrs.get("artistName")), ("releaseDate", attrs.get("releaseDate"))):
                            if value and not song_attrs.get(key):
                                song_attrs[key] = value
                    song_attrs["id"] = str(record.get("id", ""))
                    record = {**record, "attributes": song_attrs,
                        "qrip_occurrence_key": f"{source_id}:{index + 1}",
                        "qrip_collection_signature": signature, "qrip_collection_size": len(records)}
                    if media_type == "album":
                        record["qrip_album_attributes"] = attrs
                        record["qrip_album_id"] = str(metadata.get('id', source_id))
                    path_attrs = song_attrs
                    playlist_name = attrs.get("name", source_id) if media_type == "playlist" else None
                    if media_type == "playlist":
                        record["qrip_playlist"] = {"name": playlist_name, "position": index + 1, "total": len(records)}
                        path_attrs = dict(song_attrs)
                        if options.get("set_playlist_to_album", True):
                            path_attrs["albumName"] = playlist_name
                        if options.get("renumber_playlist_tracks", True):
                            path_attrs["trackNumber"] = index + 1
                    extension = ".flac" if options.get("apple_flac", False) else ".m4a"
                    # Validate templates before spending any transfer bytes.
                    output_path(root, path_attrs, options, extension, playlist_name=playlist_name,
                        folder_attrs=folder_attrs, disc_number=_disc_number(song_attrs.get("discNumber")) if split_discs else None)
                    state_item = dict(item) if isolated else item
                    if isolated:
                        state_item.update(track_count=1, downloaded=0, progress_percent=0, speed="0")
                    rows.append({"index": index, "record": record, "song_attrs": song_attrs,
                        "path_attrs": path_attrs, "playlist_name": playlist_name, "extension": extension,
                        "state_item": state_item})

                async def prepare_row(row):
                    nonlocal completed_bytes
                    guard = item.get("_service_guard")
                    if guard and guard.tripped:
                        # Finish publishing verified tracks. Unstarted rows are
                        # deferred, not fabricated failures or completed tracks.
                        item["service_deferred"] = item.get("service_deferred", 0) + 1
                        return None
                    row["active"] = True
                    if live is None or live.value == 1:
                        item["track_index"] = row["index"] + 1
                    if not collection:
                        item["peak_parallel_tracks"] = 1
                    try:
                        result = await prepare(row)
                        if guard:
                            guard.observe(row.get("terminal_diagnostic") if result is None else None)
                        if result is not None:
                            completed_bytes += result["actual"]["size"]
                            item["tracks_downloaded"] += 1
                            if isolated:
                                row["state_item"].update(downloaded=result["actual"]["size"] / 1048576,
                                    progress_percent=100, speed="0")
                            else:
                                item["downloaded"] = round(completed_bytes / 1048576, 2)
                        return result
                    finally:
                        row["active"] = False
                        row["state_item"]["speed"] = "0"

                async def progress():
                    while True:
                        if not pause_event.is_set():
                            _collection_progress(item, rows, len(retained), retained_bytes, len(skipped))
                        else:
                            item["speed"] = "0"
                        await asyncio.sleep(.1)

                poll = asyncio.create_task(progress()) if isolated else None
                try:
                    prepared_rows = [row for row in await bounded_map(rows, prepare_row, live or limit) if row is not None]
                finally:
                    if poll is not None:
                        poll.cancel()
                        await asyncio.gather(poll, return_exceptions=True)
                item["downloaded"] = round(completed_bytes / 1048576, 2)
                item["active_track_count"] = 0
                item["speed"] = "0"
                if item["tracks_downloaded"] == len(records) - len(skipped) and item["tracks_downloaded"]:
                    item["progress_percent"] = 100
                if skipped:
                    item["skipped_tracks"] = sorted(skipped, key=lambda track: track["position"])
                    item["expected_track_count"] = len(records) - len(skipped)
                    if len(skipped) == len(records):
                        raise _error("collection_unavailable", "No tracks are currently available.")

                # Phase two: decode/verify each prepared track; only a failed
                # track is re-downloaded, never its already-verified siblings.
                item.update(phase="verifying", speed="0", verification_total=len(prepared_rows),
                    verification_count=len(prepared_rows), verification_checked=0)
                for key, state, probe_path in item.pop("_am_pending_probes", []):
                    await gate()
                    await self._record_source_attempt(item, item["_recovery_context"][key], state, probe_path)
                recovery_records, verified_rows = [], []
                for verification_index, row in enumerate(prepared_rows, 1):
                    await gate()
                    item["verification_index"] = verification_index
                    item["current_track"] = row["song_attrs"].get("name", "")
                    while row is not None:
                        state_item = row["state_item"]
                        state_item["_download_attempt"] = row["attempt"] + 1
                        state_item.pop("_download_diagnostic", None)
                        item["_download_attempt"] = row["attempt"] + 1
                        item.pop("_download_diagnostic", None)
                        try:
                            staged, actual, artwork = (row["staged"], row["actual"], row["artwork"])
                            if collection:
                                staged, actual, artwork = await self._verify_song(staged, actual, options,
                                    state_item, pause_event, cancel_event, artwork)
                            await gate()
                            verified_rows.append({**row, "staged": staged, "actual": actual, "artwork": artwork})
                            item["tracks_completed"] += 1
                            item["actual_quality"] = {key: actual[key] for key in ("codec", "sample_rate", "bit_depth", "channels", "bitrate") if key in actual}
                            break
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            if self._note_session_failure(exc):
                                await session_lifecycle.observe('service_observed', operation='download')
                            safe = _track_failure(exc, state_item.get("_download_diagnostic") or download_diagnostic(exc,
                                stage=state_item.get("phase"), attempt=row["attempt"] + 1, quality=quality,
                                flac=options.get("apple_flac", False)))
                            remember_error(item, safe["diagnostic"])
                            if self._session_recovery_required:
                                safe.update(code='session_restore_required', message=_FAILURE_MESSAGES['session_restore_required'])
                            if safe["code"] in _NON_RETRYABLE or row["attempt"] == 2:
                                failures.append({"id": str(row["record"].get("id", "")),
                                    "title": row["song_attrs"].get("name", ""), **safe})
                                break
                            shutil.rmtree(row["directory"])
                            row = await prepare(row, row["attempt"] + 1)
                    item["verification_checked"] = verification_index
                    item["phase"], item["speed"] = "verifying", "0"
                # Resolve album quality placeholders once, after verification. Mixed
                # source specs must not scatter one album into several folders (#136).
                # A selective retry must keep the already published album folder
                # even if the missing song has a different native specification.
                folder_specs = published_by_index.values() if retained else (row["actual"] for row in verified_rows)
                folder_actual = max(folder_specs,
                    key=lambda actual: (actual.get("bit_depth") or 0, actual.get("sample_rate") or 0), default=None)
                if folder_attrs and not folder_attrs.get("upc"):
                    cached = item.get("_am_album_metadata", {}).get(folder_attrs.get("id")) or {}
                    folder_attrs["upc"] = (cached.get("attributes") or {}).get("upc")
                covered = set()
                for row in verified_rows:
                    await gate()
                    staged, actual, artwork = row["staged"], row["actual"], row["artwork"]
                    extension = ".flac" if actual["codec"] == "flac" else ".m4a"
                    row_folder_attrs = _single_folder_attrs(row["record"], item) if media_type == "track" else folder_attrs
                    destination = output_path(root, row["path_attrs"], options, extension, actual,
                        playlist_name=row["playlist_name"], folder_attrs=row_folder_attrs,
                        folder_actual=folder_actual if media_type == "album" else None,
                        disc_number=_disc_number(row["song_attrs"].get("discNumber")) if split_discs else None)
                    original = destination
                    suffix = row["index"] + 1
                    while destination in seen_paths:
                        destination = original.with_name(f"{original.stem} [{suffix}]{extension}")
                        suffix += 1
                    seen_paths.add(destination)
                    staged_files.append((staged, destination))
                    if artwork and destination.parent not in covered:
                        from streamrip.media.artwork import make_sidecars
                        code = (row_folder_attrs or {}).get("upc")
                        images = await _thread(make_sidecars, artwork, code, options.get("saved_max_width", 1400))
                        for name, image in images.items():
                            staged_files.append((image, destination.parent / name))
                        covered.add(destination.parent)
                    recovery = actual.pop("_quality_recovery", None)
                    if recovery:
                        recovery_records.append({"title": row["song_attrs"].get("name", ""),
                            "path": str(destination), **recovery})
                    published_by_index[row["index"]] = {"id": str(row["record"]["id"]), "title": row["song_attrs"].get("name", ""),
                        "artist": row["song_attrs"].get("artistName", ""), "path": str(destination), **actual}
                published = [published_by_index[i] for i in sorted(published_by_index)]
                if failures:
                    # Discovery can await network; finish it BEFORE the atomic
                    # commit so cancellation cannot follow publication (#102).
                    choices = [] if self._session_recovery_required else await self._recovery_candidates_unlocked(item, options)
                    item["recovery"] = {"eligible": bool(choices), "reason_code":
                        item["_recovery_context"][choices[0]["key"]].get("reason_code", "original_audio_ambiguous") if choices else "recovery_unavailable"}
                await gate()
                item["created_dirs"] = []
                item["task_folders"] = sorted({str(path.parent) for _, path in staged_files if path.parent != root})
                item.update(phase="publication", speed="0")
                item.pop("_download_diagnostic", None)
                # Recheck just before publication; a cancelled retry never owns
                # earlier files, even when two occurrences have the same ID.
                if retained:
                    await _thread(_resume_apple_files, {"signature": signature, "files": retained}, signature, root, starting=False)
                    await gate()
                written = _publish(staged_files, root, backup, created_dirs_out=item["created_dirs"], retain_backups=workspace.retain)
                item["publication_complete"] = True
                item["written_files"] = set(written) | {row["path"] for row, _ in retained.values()}
                item["completed_track_count"] = len(published)
                item["files"] = published
                if recovery_records:
                    item["quality_recoveries"] = recovery_records
                item["downloaded"] = round(sum(row["size"] for row in published) / 1048576, 2)
                item["total"] = item["downloaded"]
                item["progress_percent"], item["speed"] = 100, "0"
                item.pop("retry_attempt", None)
                if failures:
                    if collection and published_by_index:
                        item["_apple_resume"] = {"signature": signature, "files": {
                            index: (row, _published_signature(row["path"], root))
                            for index, row in published_by_index.items()}}
                    item["failed_tracks"] = failures
                    item["failure_diagnostic"] = failures[0].get("diagnostic", download_diagnostic(None))
                    if media_type == "track" and len(failures) == 1:
                        code = failures[0]["code"]
                        raise _error(code, _FAILURE_MESSAGES.get(code, _FAILURE_MESSAGES["operation_failed"]))
                    raise _error("collection_incomplete", "One or more tracks failed download or verification.")
                item.pop("phase", None)
                item.pop("_download_diagnostic", None)
                return {"files": published, "tracks_completed": len(published),
                    "lossless_only": all(row["codec"] != "aac" for row in published)}


_provider = None


def get_apple_provider():
    global _provider
    if _provider is None:
        _provider = AppleMusicProvider()
    return _provider
