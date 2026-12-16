"""Experimental Apple Music backend; ALAC only, independent of Qobuz (#100)."""

import asyncio
import errno
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory

from mutagen.mp4 import MP4
from pathvalidate import sanitize_filename
from apple_download_diagnostics import observe_download_requests
from apple_worker import install_client, busy_timeout


LOSSLESS_CODECS = {"alac", "alac-lossless", "alac-hires"}


class AppleMusicError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def public_error(error: Exception) -> dict:
    """Upstream exceptions may contain signed URLs; never echo arbitrary text."""
    if isinstance(error, AppleMusicError):
        return {"code": error.code, "message": str(error)}
    if isinstance(error, OSError) and (error.errno == errno.ENAMETOOLONG or getattr(error, 'winerror', None) == 206):
        return {'code': 'output_path_too_long', 'message': 'The local output path is too long. Choose a shorter folder or template.'}
    try:
        from gamdl.api.exceptions import GamdlAuthenticationError, GamdlTransportError
        from gamdl.drm.exceptions import DrmError, DrmConfigurationError, DrmMetadataError
        from gamdl.media.exceptions import StreamNotAvailableError
    except ImportError:
        return {"code": "dependencies_missing", "message": "Install requirements-apple-music.txt first."}

    if busy_timeout(error):
        code, message = 'runtime_busy', 'The local audio service remained busy. Wait, then retry the task.'
    elif isinstance(error, GamdlAuthenticationError):
        code, message = "authentication_failed", "Apple Music authentication failed."
    elif isinstance(error, GamdlTransportError):
        code, message = "connection_failed", "Could not connect to Apple Music or Wrapper."
    elif isinstance(error, StreamNotAvailableError):
        code, message = "lossless_unavailable", "No playable ALAC stream is available."
    elif isinstance(error, DrmConfigurationError):
        code, message = "drm_configuration_failed", "The local DRM runtime could not be initialized."
    elif isinstance(error, DrmMetadataError):
        code, message = "drm_metadata_missing", "The stream has no usable DRM signaling for this client."
    elif isinstance(error, DrmError):
        code, message = "license_failed", "The ALAC license or decryption request failed."
    else:
        code, message = "operation_failed", "Apple Music operation failed."
    # Preserve only structural diagnostics, not exception text/response bodies.
    # This separates a missing packaged module from a refused ALAC license (#100).
    chain, current = [], error
    for _ in range(4):
        if current is None:
            break
        entry = {"type": type(current).__name__}
        status = getattr(current, "status_code", None)
        if type(status) is int and 100 <= status <= 599:
            entry["http_status"] = status
        chain.append(entry)
        current = current.__cause__
    return {"code": code, "message": message, "diagnostics": chain}


def song_id_from_url(url: str) -> str:
    from gamdl.media.exceptions import UnsupportedMediaError
    from gamdl.media.url import AppleMusicUrlInfo

    try:
        parsed = AppleMusicUrlInfo.parse(url)
    except UnsupportedMediaError:
        raise AppleMusicError("invalid_url", "A valid Apple Music song URL is required.") from None
    if parsed.type == "song":
        return parsed.id
    if parsed.type == "album" and parsed.sub_id:
        return parsed.sub_id
    raise AppleMusicError("unsupported_url", "Use a song link, including an album link with ?i=.")


def inspect_alac(path: Path, expected_ms: int | None = None, *, hires: bool = False) -> dict:
    """Inspect the actual container, not a filename or claimed download codec."""
    try:
        info = MP4(path).info
        sample_rate, bit_depth = info.sample_rate, info.bits_per_sample
        duration = float(info.length)
        if info.codec != "alac" or sample_rate <= 0 or bit_depth <= 0 or duration <= 0:
            raise ValueError("not ALAC")
        if hires and sample_rate <= 48000:
            raise AppleMusicError("quality_mismatch", "The downloaded file is not Hi-Res ALAC.")
        if expected_ms and abs(duration - expected_ms / 1000) > 2:
            raise AppleMusicError("duration_mismatch", "ALAC duration differs from catalog metadata.")
    except AppleMusicError:
        raise
    except Exception:
        raise AppleMusicError("invalid_alac", "The downloaded file is not a readable ALAC file.") from None
    return {"codec": "alac", "sample_rate": sample_rate, "bit_depth": bit_depth,
            "channels": info.channels, "duration": duration, "size": path.stat().st_size}


class AppleMusicBackend:
    def __init__(self, output_root: Path):
        self.output_root = Path(output_root).expanduser().resolve()
        self.api = None
        self.wrapper = None
        self.mode = None
        self._license_status = ContextVar("apple_license_status")
        self.last_license_status = None
        self._connect_clients = []
        self._lock = asyncio.Lock()

    @property
    def last_license_status(self):
        return self._license_status.get(self._last_license_status)

    @last_license_status.setter
    def last_license_status(self, value):
        # License responses belong to the requesting track. Keep the last
        # summary for the API, but never borrow a sibling's response (#137).
        self._last_license_status = value
        self._license_status.set(value)

    async def _license_response(self, response):
        from gamdl.api.constants import APPLE_MUSIC_LICENSE_URL

        if str(response.request.url) != APPLE_MUSIC_LICENSE_URL:
            return
        # Read only the application status code. Never retain a challenge,
        # license, key URI, token, or the response body in diagnostics (#100).
        safe = {"http_status": response.status_code}
        try:
            await response.aread()
            raw = response.json()
            value = raw.get("status") if isinstance(raw, dict) else None
            if type(value) is int and -(2**31) <= value < 2**31:
                safe["apple_status"] = value
        except (ValueError, OSError):
            pass
        self.last_license_status = safe

    def _observe_license_status(self, api):
        api.http.client.event_hooks["response"].append(self._license_response)

    async def close(self):
        async with self._lock:
            await self._close()

    async def _close(self):
        try:
            if self.api is not None:
                await self.api.aclose()
        finally:
            try:
                if self.wrapper is not None:
                    await self.wrapper.aclose()
            finally:
                clients, self._connect_clients = self._connect_clients, []
                try:
                    await asyncio.gather(*(client.aclose() for client in clients))
                finally:
                    self.api = self.wrapper = self.mode = None
                    self.last_license_status = None

    async def connect_token(self, token: str, developer_token: str | None = None):
        from gamdl.api import AppleMusicApi

        async with self._lock:
            # Validate a replacement before discarding the working session.
            api = await AppleMusicApi.create(media_user_token=token, token=developer_token)
            try:
                if not api.active_subscription:
                    raise AppleMusicError("subscription_required", "An active Apple Music subscription is required.")
                self._observe_license_status(api)
                observe_download_requests(api.http)
                await self._close()
            except BaseException:
                await api.aclose()
                raise
            self.api, self.mode = api, "native"
            return self.status()

    async def connect_wrapper(self, url: str, *, diagnostic=None):
        import httpx
        from gamdl.api import AppleMusicApi
        from gamdl.api.wrapper import WrapperApi
        from apple_session_diagnostics import connect_client

        async with self._lock:
            observed = []
            clients = []
            wrapper = api = None
            try:
                if diagnostic is not None:
                    observed.append(connect_client('wrapper', diagnostic))
                    observed.append(connect_client('apple_music', diagnostic))
                clients = [client for client, _ in observed]
                worker_client = clients[0] if clients else httpx.AsyncClient(timeout=620.0)
                if not clients:
                    clients.append(worker_client)
                install_client(worker_client, url)
                wrapper = await WrapperApi.create(base_url=url,
                    client=worker_client)
                observe_download_requests(wrapper.http)
                api = await AppleMusicApi.from_wrapper(wrapper,
                    **({'client': observed[1][0]} if observed else {}))
                if not api.active_subscription:
                    raise AppleMusicError("subscription_required", "An active Apple Music subscription is required.")
                self._observe_license_status(api)
                observe_download_requests(api.http)
                await self._close()
            except BaseException:
                try:
                    if api is not None:
                        await api.aclose()
                finally:
                    try:
                        if wrapper is not None:
                            await wrapper.aclose()
                    finally:
                        await asyncio.gather(*(client.aclose() for client in (clients or [client for client, _ in observed])))
                raise
            finally:
                for _, stop in observed:
                    stop()
            self.api, self.wrapper, self.mode = api, wrapper, "wrapper"
            # External clients must outlive the factories, but not the session.
            self._connect_clients = clients
            return self.status()

    def status(self) -> dict:
        return {"authenticated": self.api is not None, "mode": self.mode,
                "storefront": self.api.storefront if self.api else None,
                "lossless_only": True}

    def _require_session(self):
        if self.api is None:
            raise AppleMusicError("not_authenticated", "Connect an Apple Music account first.")

    async def _song(self, url: str):
        from gamdl.media import Song

        song_id = song_id_from_url(url)
        self._require_session()
        song = Song.from_id(song_id, api=self.api)
        metadata = await song.get_metadata()
        attrs = metadata.get("attributes", {})
        summary = {"id": song_id, "title": attrs.get("name", song_id),
                   "artist": attrs.get("artistName", ""), "album": attrs.get("albumName", ""),
                   "duration_ms": attrs.get("durationInMillis"),
                   "audio_traits": attrs.get("audioTraits", [])}
        return song, summary

    async def resolve(self, url: str) -> dict:
        async with self._lock:
            _, summary = await self._song(url)
            return summary

    async def inspect_stream(self, url: str, codec: str = "alac") -> dict:
        from gamdl.drm import Drm
        from gamdl.media import SongCodec

        if codec not in LOSSLESS_CODECS:
            raise AppleMusicError("lossless_required", "Only ALAC codecs are allowed.")
        async with self._lock:
            song, summary = await self._song(url)
            stream = await song.get_stream(codec=SongCodec(codec), wrapper_api=self.wrapper)
            info = await stream.get_drm_info()
            return {**summary, "selected_codec": stream.codec.value, "origin": stream.origin.value,
                    "widevine_signaling": Drm.from_widevine(self.api).has_signaling(info),
                    "fairplay_signaling": bool(info.fairplay_streaming),
                    "mode": self.mode}

    async def download(self, url: str, codec: str = "alac", *, on_progress=None, on_phase=None) -> dict:
        from gamdl.download import Downloader
        from gamdl.download.publication import publish_file
        from gamdl.drm import Drm
        from gamdl.media import SongCodec

        if codec not in LOSSLESS_CODECS:
            raise AppleMusicError("lossless_required", "Only ALAC codecs are allowed.")
        async with self._lock:
            self.last_license_status = None
            song, summary = await self._song(url)
            drm = None if self.wrapper else Drm.from_widevine(self.api)
            downloader = Downloader(drm=drm, wrapper_api=self.wrapper, concurrency=1)

            def progress(observation):
                if on_progress:
                    item = observation.stream
                    on_progress({"downloaded": item.emitted_bytes, "total": item.total_bytes,
                                 "speed": item.speed, "percentage": item.percentage})

            def event(observation):
                if on_phase:
                    on_phase(observation.stage.value)

            self.output_root.mkdir(parents=True, exist_ok=True)
            name = sanitize_filename(
                f"{summary['artist']} — {summary['title']}", platform="universal",
                max_len=180, fs_encoding="utf-8",
            ).strip(" .") or summary["id"]
            destination = self.output_root / f"{name} [{summary['id']}].m4a"
            if destination.exists():
                raise AppleMusicError("file_exists", "The destination already exists; it was not overwritten.")
            # Never publish a claimed ALAC result until its real M4A metadata
            # passes inspection. AAC fallback and failed retries stay private (#100).
            with TemporaryDirectory(prefix=".qrip-apple-", dir=self.output_root) as temp:
                staged = Path(temp) / "verified.m4a"
                result = await downloader.download(
                    song, staged, codec=SongCodec(codec), overwrite=False,
                    progress_callback=progress, event_callback=event,
                )
                if result.codec is None or result.codec.value not in LOSSLESS_CODECS:
                    raise AppleMusicError("quality_mismatch", "The download did not return an ALAC codec.")
                if on_phase:
                    on_phase("verifying")
                audio = inspect_alac(staged, summary["duration_ms"],
                    hires=codec == "alac-hires" or result.codec.value == "alac-hires")
                # Publication is synchronous: cancellation cannot race a background
                # copy and leave a finished file behind a cancelled task (#100).
                if not publish_file(staged, destination, overwrite="skip"):
                    raise AppleMusicError("file_exists", "The destination already exists; it was not overwritten.")
            return {**summary, **audio, "selected_codec": result.codec.value,
                    "path": str(destination), "mode": self.mode}
