"""Apple Music's catalog and lossless adapter for the shared Qrip queue (#101).

Gamdl's terminal/download callbacks are synchronous. Transfer control therefore
lives at its public Streamer async-iterator boundary, not in a callback that
would block FastAPI's event loop. Publication only happens after verification.
"""

import asyncio
import os
from pathlib import Path
import re
import shutil
import string
import sys
import time
from urllib.parse import urljoin, urlsplit
from tempfile import TemporaryDirectory

from pathvalidate import sanitize_filename

from apple_music import AppleMusicBackend, AppleMusicError, inspect_alac, public_error


PAGE_SIZE = 20
MAX_TRACKS = 10000
QUALITY_CAPS = ((44100, 16), (96000, 24), (192000, 24))
MEDIA_TYPES = {"track": "songs", "album": "albums", "playlist": "playlists"}
QUALITY_TTL = 600
QUALITY_ERROR_TTL = 30
QUALITY_JOB_LIMIT = 64


# Only stable application-owned text crosses into queue failures. Native/HTTP
# errors can contain account data or signed URLs, even on deterministic errors.
_FAILURE_MESSAGES = {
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
    "authentication_failed": "Apple Music authentication failed.",
    "subscription_required": "An active Apple Music subscription is required.",
    "dependencies_missing": "The Apple Music runtime dependencies are unavailable.",
    "lossless_required": "Only original lossless audio is supported.",
    "drm_configuration_failed": "The local audio decryption runtime could not be initialized.",
    "drm_metadata_missing": "The selected stream has no usable audio decryption metadata.",
    "connection_failed": "Could not connect to Apple Music or its local runtime.",
    "license_failed": "The ALAC license or decryption request failed.",
    "quality_mismatch": "The decoded audio does not match the selected original ALAC stream.",
    "duration_mismatch": "The downloaded audio duration differs from catalog metadata.",
    "invalid_alac": "The downloaded file is not readable ALAC audio.",
    "audio_verification_failed": "Audio decoding, lossless conversion or integrity verification failed.",
    "metadata_unavailable": "Apple Music returned no catalog metadata for this track.",
    "operation_failed": "The Apple Music track could not be downloaded.",
}
_NON_RETRYABLE = {
    "lossless_unavailable", "invalid_id", "invalid_url", "unsupported_url", "unsupported_media",
    "invalid_quality", "invalid_template", "unsafe_path", "ffmpeg_missing", "not_authenticated",
    "authentication_failed", "subscription_required", "dependencies_missing", "lossless_required",
    "drm_configuration_failed", "drm_metadata_missing",
}


def _track_failure(error):
    code = public_error(error)["code"]
    if code not in _FAILURE_MESSAGES:
        code = "operation_failed"
    return {"code": code, "message": _FAILURE_MESSAGES[code]}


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
    return {
        "id": str(raw.get("id", "")), "source": "apple_music", "type": media_type,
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
    group = getattr(stream, "audio_group", None)
    match = re.fullmatch(r"audio-alac-(?:stereo-)?(\d+(?:\.\d+)?)-(16|20|24|32)", group or "", re.I)
    if not match:
        return None
    rate = float(match[1])
    rate = 44.1 if rate == 44 else rate
    rate = round(rate * 1000) if rate < 1000 else int(rate)
    return (rate, int(match[2])) if 8000 <= rate <= 384000 else None


def select_lossless(streams, quality):
    """Choose an original variant under BOTH limits; never resample it."""
    if type(quality) is not int or not 0 <= quality < len(QUALITY_CAPS):
        raise _error("invalid_quality", "Invalid Apple Music lossless quality limit.")
    max_rate, max_depth = QUALITY_CAPS[quality]
    candidates = [(s, stream_specs(s)) for s in streams]
    candidates = [(s, spec) for s, spec in candidates if spec and 8000 <= spec[0] <= max_rate and spec[1] <= max_depth]
    if not candidates:
        raise _error("lossless_unavailable", "No original ALAC stream is available within the selected quality limit.")
    return max(candidates, key=lambda entry: (*entry[1], getattr(entry[0], "bitrate", 0) or 0))[0]


def _component(template, values):
    """Only simple placeholders: no format traversal, slash or dot paths."""
    if not isinstance(template, str) or len(template) > 1024:
        raise _error("invalid_template", "Invalid output filename template.")
    parts = []
    try:
        for literal, field, spec, conversion in string.Formatter().parse(template):
            parts.append(literal)
            if field is not None:
                if field not in values or conversion or (spec and not re.fullmatch(r"0?[1-4]d", spec)):
                    raise ValueError()
                value = values[field]
                parts.append(format(value, spec) if spec else str(value))
    except (ValueError, KeyError, TypeError):
        raise _error("invalid_template", "Unsupported placeholder in output filename template.") from None
    # Treat both platform separators as characters, never user-created paths.
    value = "".join(parts).replace("/", "_").replace("\\", "_")
    value = sanitize_filename(value, platform="universal", max_len=180, fs_encoding="utf-8").strip(" .")
    return value or "Untitled"


def output_path(root, attrs, options, extension, actual=None, *, playlist_name=None):
    actual = actual or {}
    folder_values = {
        "albumartist": attrs.get("albumArtistName") or attrs.get("artistName") or "Unknown",
        "artist": attrs.get("albumArtistName") or attrs.get("artistName") or "Unknown",
        "title": attrs.get("albumName") or attrs.get("name") or "Unknown",
        "album": attrs.get("albumName") or attrs.get("name") or "Unknown",
        "year": str(attrs.get("releaseDate", ""))[:4],
        "id": str(attrs.get("id", "")),
        "bit_depth": actual.get("bit_depth", "Unknown"),
        "sampling_rate": actual.get("sample_rate", 0) / 1000 if actual.get("sample_rate") else "Unknown",
        "container": extension.lstrip("."),
        "albumcomposer": attrs.get("composerName") or "Unknown",
    }
    track_values = {
        **folder_values, "artist": attrs.get("artistName") or "Unknown",
        "title": attrs.get("name") or "Unknown",
        "tracknumber": int(attrs.get("trackNumber") or 0), "track": int(attrs.get("trackNumber") or 0),
        "discnumber": int(attrs.get("discNumber") or 1), "disc": int(attrs.get("discNumber") or 1),
        "composer": attrs.get("composerName") or "Unknown",
        "explicit": " (Explicit) " if attrs.get("contentRating") == "explicit" else "",
    }
    if playlist_name is not None:
        # Playlist names are literal metadata, not user templates. Formatting a
        # fixed placeholder keeps braces, separators and dot paths harmless.
        folder = _component("{playlist}", {"playlist": playlist_name})
    else:
        folder_template = options.get("folder_format", "{albumartist} — {title} ({year})")
        if not isinstance(folder_template, str) or folder_template.startswith(("/", "\\")):
            raise _error("invalid_template", "The folder template must be relative to the download folder.")
        components = folder_template.replace("\\", "/").split("/") if folder_template else []
        if any(part in {".", ".."} for part in components):
            raise _error("invalid_template", "Parent-directory paths are not allowed in folder templates.")
        folder = Path(*(_component(part, folder_values) for part in components))
    filename = _component(options.get("track_format", "{artist} — {title}"), track_values)
    candidate = root / folder / (filename + extension)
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
        raise _error("audio_verification_failed", "Audio decoding or lossless conversion failed.")
    return output


async def pcm_hash(path):
    output = await _ffmpeg("-xerror", "-err_detect", "explode", "-i", path,
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "pcm_s32le", "-f", "hash", "-hash", "sha256", "-")
    value = output.decode("ascii", errors="replace").strip()
    if not re.fullmatch(r"SHA256=[0-9a-fA-F]{64}", value):
        raise _error("audio_verification_failed", "The audio verifier returned no PCM checksum.")
    return value[7:].lower()


def _catalog_extra(raw):
    albums = ((raw.get("relationships") or {}).get("albums") or {}).get("data") or []
    album = raw.get("qrip_album_attributes") or ((albums[0].get("attributes") or {}) if albums else {})
    return {key: str(value) for key, value in (("UPC", album.get("upc")), ("LABEL", album.get("recordLabel")))
        if isinstance(value, (str, int)) and str(value)}


def _mp4_extra(path, extra):
    if not extra:
        return
    from mutagen.mp4 import MP4
    audio = MP4(path)
    for key, value in extra.items():
        audio[f"----:com.apple.iTunes:{key}"] = [value.encode("utf-8")]
    audio.save()


def _flac_tags(path, tags, artwork, extra=None):
    from mutagen.flac import FLAC, Picture

    audio = FLAC(path)
    fields = {
        "title": "title", "artist": "artist", "album": "album", "album_artist": "albumartist",
        "composer": "composer", "copyright": "copyright", "release_date": "date",
        "isrc": "isrc", "lyrics": "lyrics", "comment": "comment", "genre": "genre",
        "track_number": "tracknumber", "track_total": "tracktotal", "disc_number": "discnumber", "disc_total": "disctotal",
        "title_id": "APPLE_TITLE_ID", "artist_id": "APPLE_ARTIST_ID", "album_id": "APPLE_ALBUM_ID",
        "genre_id": "APPLE_GENRE_ID", "composer_id": "APPLE_COMPOSER_ID", "xid": "XID",
        "title_sort": "TITLESORT", "artist_sort": "ARTISTSORT", "album_sort": "ALBUMSORT", "composer_sort": "COMPOSERSORT",
        "compilation": "COMPILATION", "gapless": "GAPLESS", "explicit": "EXPLICIT",
        "rating": "ITUNESADVISORY", "storefront": "APPLE_STOREFRONT", "media_type": "APPLE_MEDIA_TYPE",
    }
    for key, name in fields.items():
        value = getattr(tags, key, None)
        if value is not None and value != ():
            audio[name] = list(value) if isinstance(value, tuple) else str(int(value)) if isinstance(value, bool) else str(value)
    for key, value in (extra or {}).items():
        audio[key] = value
    if artwork:
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/png" if artwork.startswith(b"\x89PNG") else "image/jpeg", artwork
        audio.clear_pictures()
        audio.add_picture(picture)
    audio.save()


def _publish(files, root, backup_dir, *, created_dirs_out=None):
    """No await during publication: cancellation cannot leave half a commit.

    Existing outputs are moved to private backup storage and restored if any
    replacement fails. A cancelled transfer never gets this far (#101).
    """
    originals, written, created_dirs = [], [], []
    try:
        for index, (staged, destination) in enumerate(files):
            if not destination.resolve().is_relative_to(root.resolve()) or destination.is_symlink():
                raise _error("unsafe_path", "The output path leaves the download folder.")
            missing = []
            parent = destination.parent
            while parent != root and not parent.exists():
                missing.append(parent)
                parent = parent.parent
            destination.parent.mkdir(parents=True, exist_ok=True)
            created_dirs.extend(reversed(missing))
            if destination.exists():
                if not destination.is_file():
                    raise _error("unsafe_path", "The output destination is not a regular file.")
                backup = backup_dir / str(index)
                os.replace(destination, backup)
                originals.append((backup, destination))
            os.replace(staged, destination)
            written.append(destination)
    except BaseException:
        for path in reversed(written):
            path.unlink(missing_ok=True)
        for backup, destination in reversed(originals):
            os.replace(backup, destination)
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
    if created_dirs_out is not None:
        created_dirs_out.extend(str(directory) for directory in created_dirs)
    return [str(path) for path in written]


class AppleMusicProvider(AppleMusicBackend):
    def __init__(self):
        super().__init__(Path("~/Music/Qrip"))
        self._quality_epoch = 0
        self._quality_cache = {}
        self._quality_song_jobs = {}
        self._quality_collections = {}
        self._quality_collection_jobs = {}
        self._quality_semaphore = asyncio.Semaphore(1)

    async def _close(self):
        # A replacement account must never inherit another account's manifest
        # results, or allow an old background request to refill its cache.
        self._quality_epoch += 1
        jobs = set(self._quality_song_jobs.values()) | set(self._quality_collection_jobs.values())
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._quality_song_jobs.clear()
        self._quality_collection_jobs.clear()
        self._quality_cache.clear()
        self._quality_collections.clear()
        await super()._close()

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
                streams = await song.get_streams(wrapper_api=self.wrapper)
                specs = [value for stream in streams if (value := stream_specs(stream))]
                if specs:
                    rate, depth = max(specs)
                    result.update(bit_depth=depth, sampling_rate=rate / 1000, quality_status="complete")
                else:
                    result["quality_status"] = "unavailable"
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
            "quality_source": "manifest", "tracks": []}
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
        complete = [row for row in rows if row["quality_status"] == "complete"]
        if complete:
            best = max(complete, key=lambda row: (row["sampling_rate"], row["bit_depth"]))
            base.update(bit_depth=best["bit_depth"], sampling_rate=best["sampling_rate"])
        statuses = {row["quality_status"] for row in rows}
        if not rows or statuses == {"unavailable"}:
            base["quality_status"] = "unavailable"
        elif statuses == {"complete"}:
            base["quality_status"] = "complete"
        elif base["checked_tracks"] == 0:
            base["quality_status"] = "pending"
        elif complete or "pending" in statuses:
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
        if media_type not in MEDIA_TYPES or type(offset) is not int or offset < 0 or offset > 10000:
            raise _error("invalid_search", "Invalid Apple Music search parameters.")
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise _error("invalid_search", "Enter a search term of at most 512 characters.")
        key = MEDIA_TYPES[media_type]
        raw = await self.api.get_search_results(query.strip(), types=key, limit=PAGE_SIZE, offset=offset)
        group = (raw.get("results") or {}).get(key) or {}
        results = [catalog_item(row, media_type) for row in group.get("data", []) if isinstance(row, dict)]
        total = group.get("meta", {}).get("total")
        has_more = bool(group.get("next"))
        return {"results": results, "total": total if type(total) is int else offset + len(results) + int(has_more),
            "has_more": has_more, "total_is_estimate": type(total) is not int}

    async def resolve(self, url):
        media_type, item_id = parse_url(url)
        raw = await self._metadata(item_id, media_type)
        return {"type": media_type, "data": catalog_item(raw, media_type)}

    async def _track_records(self, item_id, media_type, *, gate=None):
        raw = await self._metadata(item_id, media_type)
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
            page = await self.api.get_extended_api_data(cursor)
        raise _error("collection_too_large", "This collection exceeds the 100-page limit.")

    async def tracks(self, item_id, media_type="album"):
        if media_type not in {"album", "playlist"}:
            raise _error("unsupported_media", "Only albums and playlists have expandable track lists.")
        _, records = await self._track_records(item_id, media_type)
        return {"tracks": [{**catalog_item(row, "track"),
            **(self._cached_quality(str(row.get("id", ""))) or self._quality_row(str(row.get("id", "")), "unknown"))}
            for row in records if row.get("type") == "songs"]}

    async def _download_song(self, raw, directory, quality, options, item, pause_event, cancel_event, completed_bytes):
        from gamdl.download import TagResolver
        from gamdl.media import Song
        from gamdl.muxer import Muxer
        from gamdl.stream import Streamer
        from gamdl.drm import Drm

        gate = lambda: _gate(pause_event, cancel_event, item)
        await gate()
        song = Song.from_metadata(raw, api=self.api)
        streams = await song.get_streams(wrapper_api=self.wrapper)
        source = select_lossless(streams, quality)
        item["phase"] = "downloading"
        raw_path = directory / "stream.fmp4"
        drm = None if self.wrapper else Drm.from_widevine(self.api)
        async with Streamer(source, concurrency=1, drm=drm, wrapper_api=self.wrapper) as streamer:
            with raw_path.open("wb") as output:
                while True:
                    await gate()
                    try:
                        chunk = await anext(streamer)
                    except StopAsyncIteration:
                        break
                    # Cancellation/pause may arrive while awaiting the network.
                    await gate()
                    output.write(chunk)
                    progress = streamer.progress
                    item["downloaded"] = round((completed_bytes + progress.emitted_bytes) / 1048576, 2)
                    # Remaining collection sizes are unknown until resolved;
                    # don't manufacture a 100% estimate from just this track.
                    item["total"] = round((completed_bytes + progress.total_bytes) / 1048576, 2) if progress.total_bytes and item.get("track_count") == 1 else 0
                    item["speed"] = f"{progress.speed / 1048576:.2f}"
                    item["progress_percent"] = round(100 * ((item.get("track_index", 1) - 1) + progress.percentage / 100) / max(item.get("track_count", 1), 1), 2)
        await gate()
        staged = directory / "audio.m4a"
        item["phase"] = "muxing"
        muxer = Muxer()
        await _thread(muxer.remux_file, raw_path, staged)
        raw_path.unlink(missing_ok=True)
        await gate()
        tags = await TagResolver(wrapper_api=self.wrapper).get_tags(song, codec=source.codec)
        attrs = raw.get("attributes") or {}
        if tags.explicit is None and attrs.get("contentRating") in {"explicit", "clean"}:
            from dataclasses import replace
            tags = replace(tags, explicit=attrs["contentRating"] == "explicit")
        playlist = raw.get("qrip_playlist")
        if playlist:
            from dataclasses import replace
            overrides = {}
            if options.get("set_playlist_to_album", True):
                overrides["album"] = playlist["name"]
            if options.get("renumber_playlist_tracks", True):
                overrides.update(track_number=playlist["position"], track_total=playlist["total"])
            tags = replace(tags, **overrides)
        extra = _catalog_extra(raw)
        if attrs.get("hasLyrics"):
            lyrics = await song.get_lyrics()
            if lyrics is not None:
                from dataclasses import replace
                from gamdl.media import LyricsFormat
                tags = replace(tags, lyrics=lyrics.render(LyricsFormat.TEXT, embedded=True))
        cover = await song.get_cover() if options.get("embed_cover", True) or options.get("save_artwork", False) else None
        embedded = None
        if cover is not None and options.get("embed_cover", True):
            size = {"thumbnail": 250, "small": 600, "large": 1400, "original": "max"}.get(options.get("embed_size"), 1400)
            embedded = await cover.get_cover_bytes(width=size, height=size, format="jpg")
        await gate()
        item["phase"] = "tagging"
        await _thread(muxer.tag, staged, tags=tags, cover_bytes=embedded)
        await _thread(_mp4_extra, staged, extra)
        await gate()
        artwork = None
        if cover is not None and options.get("save_artwork", False):
            size = options.get("saved_max_width", -1)
            size = "max" if size in (-1, "Original (no resize)") else int(size)
            data = await cover.get_cover_bytes(width=size, height=size, format="jpg")
            if data:
                artwork = directory / "cover.jpg"
                artwork.write_bytes(data)
        prepared = {"_prepared": True, "attrs": attrs, "source_specs": stream_specs(source),
            "selected_codec": source.codec.value, "tags": tags, "embedded": embedded,
            "extra": extra, "quality": quality, "size": staged.stat().st_size}
        if options.get("_defer_verification"):
            return staged, prepared, artwork
        return await self._verify_song(staged, prepared, options, item, pause_event, cancel_event, artwork)

    async def _verify_song(self, staged, prepared, options, item, pause_event, cancel_event, artwork=None):
        # Legacy internal test doubles may supply an already-verified result.
        # Real transfers always carry _prepared and must take the full path.
        if not prepared.get("_prepared"):
            return staged, prepared, artwork
        gate = lambda: _gate(pause_event, cancel_event, item)
        await gate()
        item["phase"] = "verifying"
        attrs, quality = prepared["attrs"], prepared["quality"]
        actual = inspect_alac(staged, attrs.get("durationInMillis"))
        cap_rate, cap_depth = QUALITY_CAPS[quality]
        if actual["sample_rate"] > cap_rate or actual["bit_depth"] > cap_depth or (actual["sample_rate"], actual["bit_depth"]) != prepared["source_specs"]:
            raise _error("quality_mismatch", "The decoded audio does not match the selected original ALAC stream.")
        checksum = await pcm_hash(staged)
        await gate()
        if options.get("apple_flac", False):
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
        actual.update(size=staged.stat().st_size, pcm_sha256=checksum,
            selected_codec=prepared["selected_codec"], verified=True)
        return staged, actual, artwork

    async def download_item(self, item, options, pause_event, cancel_event):
        quality = item.get("quality", options.get("apple_quality", 2))
        if type(quality) is not int or not 0 <= quality < len(QUALITY_CAPS):
            raise _error("invalid_quality", "Invalid Apple Music lossless quality limit.")
        media_type = item.get("media_type", "track")
        source_id = item.get("source_id") or item["item_id"].split(":")[-1]
        root = Path(options.get("download_folder", "~/Music/Qrip")).expanduser().resolve()
        gate = lambda: _gate(pause_event, cancel_event, item)
        collection = media_type != "track"
        preparation_options = {**options, "_defer_verification": collection}
        async with self._lock:
            self._require_session()
            root.mkdir(parents=True, exist_ok=True)
            self.last_license_status = None
            await gate()
            metadata, records = await self._track_records(source_id, media_type, gate=gate)
            attrs = metadata.get("attributes") or {}
            item.update(name=attrs.get("name", source_id), album=attrs.get("albumName") or attrs.get("artistName", ""),
                track_count=len(records), tracks_completed=0, tracks_downloaded=0, downloaded=0, total=0,
                speed="0", phase="resolving", progress_percent=0, download_root=str(root),
                verification_checked=0, verification_total=0, verification_index=0, verification_count=0)
            if not records:
                raise _error("empty_collection", "Apple Music returned an empty collection.")
            published, staged_files, failures, completed_bytes, seen_paths = [], [], [], 0, set()
            with TemporaryDirectory(prefix=".qrip-apple-", dir=root) as temp:
                temp = Path(temp)
                backup = temp / "backups"
                backup.mkdir()

                async def prepare(row, start_attempt=0):
                    for attempt in range(start_attempt, 3):
                        await gate()
                        directory = temp / f"{row['index']}-{attempt}"
                        directory.mkdir()
                        try:
                            item["track_index"] = row["index"] + 1
                            item["current_track"] = row["song_attrs"].get("name", "")
                            if attempt:
                                item["phase"], item["retry_attempt"] = "retrying", attempt
                            staged, actual, artwork = await self._download_song(row["record"], directory,
                                quality, preparation_options, item, pause_event, cancel_event, completed_bytes)
                            await gate()
                            return {**row, "staged": staged, "actual": actual, "artwork": artwork,
                                "directory": directory, "attempt": attempt}
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            safe = _track_failure(exc)
                            terminal = safe["code"] in _NON_RETRYABLE
                            if attempt == 2 or terminal:
                                failures.append({"id": str(row["record"].get("id", "")), **safe})
                            shutil.rmtree(directory)
                            if terminal:
                                break
                    return None

                prepared_rows = []
                # Phase one: every track transfers, remuxes and tags privately.
                # No collection track is decoded/converted until this ends.
                for index, record in enumerate(records):
                    await gate()
                    if record.get("type") != "songs":
                        failures.append({"id": str(record.get("id", "")), "code": "unsupported_media"})
                        continue
                    song_attrs = dict(record.get("attributes") or {})
                    if media_type == "album":
                        for key, value in (("albumName", attrs.get("name")), ("albumArtistName", attrs.get("artistName")), ("releaseDate", attrs.get("releaseDate"))):
                            if value and not song_attrs.get(key):
                                song_attrs[key] = value
                    song_attrs["id"] = str(record.get("id", ""))
                    record = {**record, "attributes": song_attrs}
                    if media_type == "album":
                        record["qrip_album_attributes"] = attrs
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
                    output_path(root, path_attrs, options, extension, playlist_name=playlist_name)
                    row = await prepare({"index": index, "record": record, "song_attrs": song_attrs,
                        "path_attrs": path_attrs, "playlist_name": playlist_name, "extension": extension})
                    if row is not None:
                        prepared_rows.append(row)
                        completed_bytes += row["actual"]["size"]
                        item["tracks_downloaded"] += 1
                        item["downloaded"] = round(completed_bytes / 1048576, 2)

                # Phase two: decode/verify each prepared track; only a failed
                # track is re-downloaded, never its already-verified siblings.
                item.update(phase="verifying", speed="0", verification_total=len(prepared_rows),
                    verification_count=len(prepared_rows), verification_checked=0)
                for verification_index, row in enumerate(prepared_rows, 1):
                    await gate()
                    item["verification_index"] = verification_index
                    item["current_track"] = row["song_attrs"].get("name", "")
                    while row is not None:
                        try:
                            staged, actual, artwork = (row["staged"], row["actual"], row["artwork"])
                            if collection:
                                staged, actual, artwork = await self._verify_song(staged, actual, options,
                                    item, pause_event, cancel_event, artwork)
                            await gate()
                            destination = output_path(root, row["path_attrs"], options, row["extension"], actual,
                                playlist_name=row["playlist_name"])
                            original = destination
                            suffix = row["index"] + 1
                            while destination in seen_paths:
                                destination = original.with_name(f"{original.stem} [{suffix}]{row['extension']}")
                                suffix += 1
                            seen_paths.add(destination)
                            staged_files.append((staged, destination))
                            if artwork and not any(path == destination.parent / "cover.jpg" for _, path in staged_files):
                                staged_files.append((artwork, destination.parent / "cover.jpg"))
                            published.append({"id": str(row["record"]["id"]), "title": row["song_attrs"].get("name", ""),
                                "artist": row["song_attrs"].get("artistName", ""), "path": str(destination), **actual})
                            item["tracks_completed"] += 1
                            item["actual_quality"] = {key: actual[key] for key in ("codec", "sample_rate", "bit_depth", "channels")}
                            break
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            safe = _track_failure(exc)
                            if safe["code"] in _NON_RETRYABLE or row["attempt"] == 2:
                                failures.append({"id": str(row["record"].get("id", "")), **safe})
                                break
                            shutil.rmtree(row["directory"])
                            row = await prepare(row, row["attempt"] + 1)
                    item["verification_checked"] = verification_index
                    item["phase"], item["speed"] = "verifying", "0"
                await gate()
                item["created_dirs"] = []
                item["task_folders"] = sorted({str(path.parent) for _, path in staged_files if path.parent != root})
                written = _publish(staged_files, root, backup, created_dirs_out=item["created_dirs"])
                item["publication_complete"] = True
                item["written_files"] = set(written)
                item["files"] = published
                item["downloaded"] = round(sum(row["size"] for row in published) / 1048576, 2)
                item["total"] = item["downloaded"]
                item["progress_percent"], item["speed"] = 100, "0"
                item.pop("retry_attempt", None)
                if failures:
                    item["failed_tracks"] = failures
                    if media_type == "track" and len(failures) == 1:
                        code = failures[0]["code"]
                        raise _error(code, _FAILURE_MESSAGES.get(code, _FAILURE_MESSAGES["operation_failed"]))
                    raise _error("collection_incomplete", "One or more tracks could not be downloaded losslessly.")
                item.pop("phase", None)
                return {"files": published, "tracks_completed": len(published), "lossless_only": True}


_provider = None


def get_apple_provider():
    global _provider
    if _provider is None:
        _provider = AppleMusicProvider()
    return _provider
