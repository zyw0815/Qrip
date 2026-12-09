"""Offline protocol and native ALAC regressions for the optional backend (#100)."""

import asyncio
from contextlib import asynccontextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from apple_music import AppleMusicBackend, AppleMusicError, inspect_alac, public_error, song_id_from_url


HAS_GAMDL = importlib.util.find_spec("gamdl") is not None
HAS_FFMPEG = shutil.which("ffmpeg") is not None
URL = "https://music.apple.com/cn/album/example/535790918?i=535791118"
TOKEN = "local-test-access-token"


@unittest.skipUnless(HAS_GAMDL, "optional Gamdl dependency required")
class PolicyTests(unittest.IsolatedAsyncioTestCase):
    def test_song_link_and_album_track_link(self):
        self.assertEqual(song_id_from_url(URL), "535791118")
        self.assertEqual(song_id_from_url("https://music.apple.com/cn/song/535791118"), "535791118")

    def test_lookalike_host_and_non_song_links_are_rejected(self):
        for url in ("https://music.apple.com.evil.invalid/cn/song/123", "https://example.com/123",
                    "https://music.apple.com/cn/album/example/535790918"):
            with self.subTest(url=url), self.assertRaises(AppleMusicError):
                song_id_from_url(url)

    async def test_aac_is_not_a_download_option(self):
        with self.assertRaises(AppleMusicError) as caught:
            await AppleMusicBackend(Path("unused")).download(URL, "aac")
        self.assertEqual(caught.exception.code, "lossless_required")

    def test_arbitrary_upstream_errors_are_not_echoed(self):
        result = public_error(RuntimeError("token=secret; https://signed.invalid/file?key=secret"))
        self.assertNotIn("secret", str(result))

    def test_drm_configuration_is_not_misreported_as_license_refusal(self):
        from gamdl.drm.exceptions import DrmConfigurationError, DrmLicenseError
        error = DrmConfigurationError("secret-material")
        self.assertEqual(public_error(error)["code"], "drm_configuration_failed")
        try:
            from gamdl.api.exceptions import GamdlApiResponseError
            try:
                raise GamdlApiResponseError("secret-material", status_code=403)
            except GamdlApiResponseError as cause:
                raise DrmLicenseError("secret-material") from cause
        except DrmLicenseError as error:
            safe = public_error(error)
        self.assertEqual(safe["diagnostics"][1]["http_status"], 403)
        self.assertNotIn("secret-material", str(safe))

    async def test_failed_token_replacement_preserves_current_session(self):
        backend = AppleMusicBackend(Path("unused"))
        previous = SimpleNamespace(storefront="cn", aclose=AsyncMock())
        backend.api, backend.mode = previous, "native"
        with patch("gamdl.api.AppleMusicApi.create", new=AsyncMock(side_effect=RuntimeError("rejected"))):
            with self.assertRaises(RuntimeError):
                await backend.connect_token("bad-token")
        self.assertIs(backend.api, previous)
        previous.aclose.assert_not_awaited()

    async def test_inactive_subscription_is_rejected_and_candidate_closed(self):
        backend = AppleMusicBackend(Path("unused"))
        candidate = SimpleNamespace(active_subscription=False, aclose=AsyncMock())
        with patch("gamdl.api.AppleMusicApi.create", new=AsyncMock(return_value=candidate)):
            with self.assertRaises(AppleMusicError) as caught:
                await backend.connect_token("test-only")
        self.assertEqual(caught.exception.code, "subscription_required")
        self.assertIsNone(backend.api)
        candidate.aclose.assert_awaited_once()

    async def test_license_diagnostics_keep_only_numeric_status(self):
        import httpx
        from gamdl.api.constants import APPLE_MUSIC_LICENSE_URL
        backend = AppleMusicBackend(Path("unused"))
        response = httpx.Response(200, json={"status": -1002, "license": "secret-material", "token": "secret-material"},
            request=httpx.Request("POST", APPLE_MUSIC_LICENSE_URL))
        await backend._license_response(response)
        self.assertEqual(backend.last_license_status, {"http_status": 200, "apple_status": -1002})
        self.assertNotIn("secret-material", str(backend.last_license_status))
        response = httpx.Response(200, json={"status": "secret-material"},
            request=httpx.Request("POST", APPLE_MUSIC_LICENSE_URL))
        await backend._license_response(response)
        self.assertEqual(backend.last_license_status, {"http_status": 200})

    async def test_unrelated_responses_are_not_inspected(self):
        import httpx
        backend = AppleMusicBackend(Path("unused"))
        response = httpx.Response(200, content=b'not JSON: secret-material',
            request=httpx.Request("GET", "https://example.invalid/"))
        await backend._license_response(response)
        self.assertIsNone(backend.last_license_status)

    async def test_successful_token_session_installs_observer(self):
        import httpx
        backend = AppleMusicBackend(Path("unused"))
        async with httpx.AsyncClient() as client:
            api = SimpleNamespace(active_subscription=True, storefront="cn", aclose=AsyncMock(),
                http=SimpleNamespace(client=client))
            with patch("gamdl.api.AppleMusicApi.create", new=AsyncMock(return_value=api)):
                await backend.connect_token("test-only-token")
            self.assertIn(backend._license_response, client.event_hooks["response"])
            await backend.close()

    async def test_new_download_does_not_reuse_previous_license_status(self):
        backend = AppleMusicBackend(Path("unused"))
        backend.last_license_status = {"http_status": 200, "apple_status": -1002}
        with patch.object(backend, "_song", new=AsyncMock(side_effect=AppleMusicError("test", "test-only"))):
            with self.assertRaises(AppleMusicError):
                await backend.download(URL)
        self.assertIsNone(backend.last_license_status)


class FixtureHandler(SimpleHTTPRequestHandler):
    transfer_started = None
    release_transfer = None

    def log_message(self, *_args):
        pass

    def copyfile(self, source, output):
        try:
            while block := source.read(1024):
                output.write(block)
                output.flush()
                if self.transfer_started is not None:
                    self.transfer_started.set()
                    if not self.release_transfer.wait(5):
                        return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


@unittest.skipUnless(HAS_GAMDL and HAS_FFMPEG, "Gamdl and FFmpeg required for native audio fixtures")
class NativeLosslessTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_dir = tempfile.TemporaryDirectory()
        cls.fixtures = Path(cls.fixture_dir.name)
        for codec, rate, fmt in (("alac", 44100, "s16p"), ("alac", 96000, "s32p"), ("aac", 44100, "fltp")):
            path = cls.fixtures / f"{codec}-{rate}.mp4"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                f"sine=frequency=440:sample_rate={rate}:duration=4", "-c:a", codec,
                "-sample_fmt", fmt, "-movflags", "+empty_moov+default_base_moof+skip_trailer",
                "-frag_duration", "250000", str(path)], check=True)
        broken = cls.fixtures / "broken.mp4"
        broken.write_bytes((cls.fixtures / "alac-96000.mp4").read_bytes()[:-7])

    @classmethod
    def tearDownClass(cls):
        cls.fixture_dir.cleanup()

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.backend = AppleMusicBackend(self.root)
        self.backend.api = SimpleNamespace(storefront="cn", aclose=AsyncMock())
        self.backend.mode = "native"

    async def asyncTearDown(self):
        await self.backend.close()
        self.directory.cleanup()

    @asynccontextmanager
    async def source(self, filename="alac-96000.mp4", codec="alac-hires", duration=4000, hold_transfer=False):
        from gamdl.download import Tags
        from gamdl.media import HttpStream, Song, SongCodec

        started, release = threading.Event(), threading.Event()
        handler = type("Handler", (FixtureHandler,), {
            "transfer_started": started if hold_transfer else None,
            "release_transfer": release if hold_transfer else None,
        })
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(handler, directory=str(self.fixtures)))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        song = Song.from_metadata({"id": "535791118", "type": "songs", "attributes": {
            "name": "Fixture", "artistName": "Offline", "albumName": "Fixtures",
            "durationInMillis": duration, "playParams": {"id": "535791118", "kind": "song"},
        }}, api=self.backend.api)
        source = HttpStream(f"http://127.0.0.1:{server.server_port}/{filename}", codec=SongCodec(codec))
        try:
            with patch.object(Song, "from_id", return_value=song), \
                 patch.object(Song, "get_stream", new=AsyncMock(return_value=source)), \
                 patch.object(Song, "get_cover", new=AsyncMock(return_value=None)), \
                 patch.object(Song, "get_lyrics", new=AsyncMock(return_value=None)), \
                 patch("gamdl.download.tag_resolver.TagResolver.get_tags", new=AsyncMock(return_value=Tags(title="Fixture"))):
                yield started
        finally:
            release.set()
            await asyncio.to_thread(server.shutdown)
            thread.join()
            server.server_close()

    async def test_native_download_mux_tag_verify_and_publish_24bit_96khz(self):
        phases, progress = [], []
        async with self.source():
            result = await self.backend.download(URL, on_phase=phases.append, on_progress=progress.append)
        self.assertEqual((result["codec"], result["sample_rate"], result["bit_depth"]), ("alac", 96000, 24))
        self.assertIn("muxing", phases)
        self.assertIn("tagging", phases)
        self.assertIn("verifying", phases)
        self.assertTrue(progress)
        self.assertEqual(len(list(self.root.iterdir())), 1)
        # Independent decoder: output PCM must match the generated source.
        def pcm(path):
            return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path), "-f", "s32le", "-"])
        self.assertEqual(pcm(result["path"]), pcm(self.fixtures / "alac-96000.mp4"))

    async def test_standard_16bit_44100hz_alac(self):
        async with self.source("alac-44100.mp4", "alac-lossless"):
            result = await self.backend.download(URL, "alac-lossless")
        self.assertEqual((result["sample_rate"], result["bit_depth"]), (44100, 16))

    async def test_aac_container_cannot_be_published_as_alac(self):
        async with self.source("aac-44100.mp4", "alac-hires"):
            with self.assertRaises(AppleMusicError) as caught:
                await self.backend.download(URL)
        self.assertEqual(caught.exception.code, "invalid_alac")
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_claimed_aac_result_is_rejected_even_with_alac_request(self):
        async with self.source("aac-44100.mp4", "aac"):
            with self.assertRaises(AppleMusicError) as caught:
                await self.backend.download(URL)
        self.assertEqual(caught.exception.code, "quality_mismatch")
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_hires_request_rejects_standard_rate(self):
        async with self.source("alac-44100.mp4", "alac-hires"):
            with self.assertRaises(AppleMusicError) as caught:
                await self.backend.download(URL, "alac-hires")
        self.assertEqual(caught.exception.code, "quality_mismatch")
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_generic_alac_request_checks_claimed_hires_tier(self):
        async with self.source("alac-44100.mp4", "alac-hires"):
            with self.assertRaises(AppleMusicError) as caught:
                await self.backend.download(URL)
        self.assertEqual(caught.exception.code, "quality_mismatch")

    async def test_duration_mismatch_never_publishes(self):
        async with self.source(duration=40000):
            with self.assertRaises(AppleMusicError) as caught:
                await self.backend.download(URL)
        self.assertEqual(caught.exception.code, "duration_mismatch")
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_truncated_native_stream_never_publishes(self):
        async with self.source("broken.mp4"):
            with self.assertRaises((ValueError, OSError, RuntimeError)):
                await self.backend.download(URL)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_cancel_cleans_only_task_files(self):
        previous = self.root / "previous.m4a"
        previous.write_bytes(b"not owned by this task")
        # Hold the actual HTTP body after its first write. A progress callback
        # depends on native buffering and can arrive only after a complete body
        # on some platforms, making a timed slow server a scheduling race.
        async with self.source(hold_transfer=True) as started:
            task = asyncio.create_task(self.backend.download(URL))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                self.assertFalse(task.done(), "Cancellation must interrupt an active transfer")
                self.assertTrue(any(self.root.glob(".qrip-apple-*")))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                # Keep fixture patches alive until the task has settled, even
                # when the assertion fails, so no orphan can run real lookups.
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(list(self.root.iterdir()), [previous])
        self.assertEqual(previous.read_bytes(), b"not owned by this task")

    async def test_existing_destination_is_preserved(self):
        async with self.source():
            result = await self.backend.download(URL)
            before = Path(result["path"]).read_bytes()
            with self.assertRaises(AppleMusicError) as caught:
                await self.backend.download(URL)
        self.assertEqual(caught.exception.code, "file_exists")
        self.assertEqual(Path(result["path"]).read_bytes(), before)


@unittest.skipUnless(HAS_GAMDL, "optional Gamdl dependency required")
class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import httpx
        from apple_music_api import create_app

        self.backend = SimpleNamespace(status=lambda: {"authenticated": True, "lossless_only": True},
            close=AsyncMock(), connect_token=AsyncMock(return_value={"authenticated": True}),
            download=AsyncMock(return_value={"codec": "alac"}), resolve=AsyncMock(return_value={"id": "535791118"}))
        self.app = create_app(backend=self.backend, api_token=TOKEN)
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8010", headers={"Authorization": f"Bearer {TOKEN}"})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)

    async def test_requires_local_token(self):
        result = await self.client.get("/apple/status", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(result.status_code, 401)

    async def test_cross_origin_and_dns_rebinding_are_rejected(self):
        result = await self.client.get("/apple/status", headers={"Origin": "https://untrusted.invalid"})
        self.assertEqual(result.status_code, 403)
        result = await self.client.get("/apple/status", headers={"Host": "untrusted.invalid"})
        self.assertEqual(result.status_code, 400)

    async def test_missing_server_token_fails_closed(self):
        import httpx
        from apple_music_api import create_app
        app = create_app(backend=self.backend, api_token="")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            self.assertEqual((await client.get("/apple/status")).status_code, 503)

    async def test_schema_forbids_lossy_codec_and_echoing_secrets(self):
        response = await self.client.post("/apple/downloads", json={"url": URL, "codec": "aac"})
        self.assertEqual(response.status_code, 422)
        response = await self.client.post("/apple/session/token", json={"token": "secret-material", "extra": "secret-material"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("secret-material", response.text)

    async def test_token_is_forwarded_but_not_returned(self):
        response = await self.client.post("/apple/session/token", json={"token": "secret-material"})
        self.assertEqual(response.status_code, 200)
        self.backend.connect_token.assert_awaited_once_with("secret-material", None)
        self.assertNotIn("secret-material", response.text)

    async def test_download_progress_and_completed_result(self):
        def transfer(*_args, on_progress, on_phase):
            on_progress({"downloaded": 123, "percentage": 80})
            on_phase("verifying")
            return {"codec": "alac", "bit_depth": 24, "sample_rate": 96000}
        self.backend.download.side_effect = transfer
        response = await self.client.post("/apple/downloads", json={"url": URL})
        self.assertEqual(response.status_code, 202)
        task_id = response.json()["task_id"]
        await asyncio.sleep(.01)
        record = (await self.client.get(f"/apple/downloads/{task_id}")).json()
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["percentage"], 100)
        self.assertEqual(record["result"]["codec"], "alac")

    async def test_active_download_is_serial_and_cancellable(self):
        entered = asyncio.Event()
        async def transfer(*_args, **_kwargs):
            entered.set()
            await asyncio.Event().wait()
        self.backend.download.side_effect = transfer
        response = await self.client.post("/apple/downloads", json={"url": URL})
        task_id = response.json()["task_id"]
        await entered.wait()
        self.assertEqual((await self.client.post("/apple/downloads", json={"url": URL})).status_code, 409)
        self.assertEqual((await self.client.post("/apple/session/close")).status_code, 409)
        result = await self.client.post(f"/apple/downloads/{task_id}/cancel")
        self.assertEqual(result.json()["status"], "cancelled")

    async def test_failed_download_does_not_leak_upstream_error(self):
        self.backend.download.side_effect = RuntimeError("token=secret-material")
        response = await self.client.post("/apple/downloads", json={"url": URL})
        await asyncio.sleep(.01)
        result = await self.client.get(f"/apple/downloads/{response.json()['task_id']}")
        self.assertEqual(result.json()["status"], "failed")
        self.assertNotIn("secret-material", result.text)

    async def test_raw_exception_is_not_reraised_to_the_http_server(self):
        import httpx
        self.backend.resolve.side_effect = RuntimeError("signed-url=secret-material")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                base_url="http://127.0.0.1", headers={"Authorization": f"Bearer {TOKEN}"}) as client:
            result = await client.post("/apple/resolve", json={"url": URL})
        self.assertEqual(result.status_code, 502)
        self.assertNotIn("secret-material", result.text)

    async def test_unrelated_wrapper_service_never_receives_password(self):
        import httpx
        upstream = SimpleNamespace(get=AsyncMock(return_value=httpx.Response(200, json={"version": "other"}, request=httpx.Request("GET", "http://wrapper/info"))), request=AsyncMock())
        manager = AsyncMock()
        manager.__aenter__.return_value = upstream
        with patch("apple_music_api.httpx.AsyncClient", return_value=manager):
            response = await self.client.post("/apple/wrapper/login", json={"username": "local-only", "password": "secret-material"})
        self.assertEqual(response.status_code, 502)
        upstream.request.assert_not_awaited()
        self.assertNotIn("secret-material", response.text)

    async def test_wrapper_2fa_is_forwarded_and_credentials_filtered(self):
        import httpx
        info = {"version": "1.0.1", "protocol_version": 1, "architecture": "x86_64", "profile": "apple-music-1109-x86_64",
                "context_supported": True, "context_format": "temari", "decryption": "client_side"}
        upstream = SimpleNamespace(get=AsyncMock(return_value=httpx.Response(200, json=info, request=httpx.Request("GET", "http://wrapper/info"))),
            request=AsyncMock(return_value=httpx.Response(202, json={"status": "challenge", "kind": "2fa", "challenge_id": "test-challenge", "music_user_token": "secret-material"})))
        manager = AsyncMock()
        manager.__aenter__.return_value = upstream
        with patch("apple_music_api.httpx.AsyncClient", return_value=manager):
            response = await self.client.post("/apple/wrapper/login", json={"username": "local-only", "password": "secret-material"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["challenge_id"], "test-challenge")
        self.assertNotIn("secret-material", response.text)


if __name__ == "__main__":
    unittest.main()
