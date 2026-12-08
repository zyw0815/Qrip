"""Original ALAC parameters and catalog-tag recovery regressions (#120)."""
import asyncio
import struct
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from apple_music import AppleMusicError
from apple_provider import AppleMusicProvider, stream_specs


def box(kind, payload):
    return struct.pack('>I4s', 8 + len(payload), kind) + payload


def initialization(rate=44100, depth=24, encrypted=False):
    cookie = struct.pack('>IBBBBBBHIII', 4096, 0, depth, 40, 10, 14, 2, 255, 0, 0, rate)
    children = box(b'alac', b'\0' * 4 + cookie)
    if encrypted:
        children += box(b'sinf', box(b'frma', b'alac'))
    # The generic sample-entry size may differ from the ALAC decoder cookie.
    entry = box(b'enca' if encrypted else b'alac', b'\0' * 16 + struct.pack('>HHII', 2, 16, 0, 44100 << 16) + children)
    result = box(b'stsd', b'\0' * 4 + struct.pack('>I', 1) + entry)
    for kind in (b'stbl', b'minf', b'mdia', b'trak', b'moov'):
        result = box(kind, result)
    return box(b'ftyp', b'M4A \0\0\0\0') + result


class SourceSpecTests(unittest.IsolatedAsyncioTestCase):
    def test_decoder_cookie_overrides_sample_entry_and_group_name(self):
        from apple_audio import alac_init_specs
        for encrypted in (False, True):
            self.assertEqual(alac_init_specs(initialization(encrypted=encrypted)), (44100, 24))

    def test_malformed_or_unrelated_bytes_never_become_audio_specs(self):
        from apple_audio import alac_init_specs
        for data in (b'', initialization()[:-1], box(b'free', initialization()), b'alac' + b'\0' * 64):
            self.assertIsNone(alac_init_specs(data))

    async def test_probe_uses_initialization_not_entire_audio(self):
        from apple_audio import probe_stream_specs
        stream = SimpleNamespace(get_init_segment=AsyncMock(return_value=initialization()),
            codec=SimpleNamespace(value='alac'), audio_group='audio-alac-stereo-44100-16')
        self.assertEqual(await probe_stream_specs(stream), (44100, 24))
        self.assertEqual(stream_specs(stream), (44100, 24))
        stream.get_init_segment.assert_awaited_once()

    async def test_unavailable_header_does_not_certify_manifest_label(self):
        from apple_audio import probe_stream_specs
        stream = SimpleNamespace(get_init_segment=AsyncMock(side_effect=TimeoutError),
            codec=SimpleNamespace(value='alac'), audio_group='audio-alac-stereo-44100-16')
        self.assertIsNone(await probe_stream_specs(stream))
        self.assertEqual(stream_specs(stream), (44100, 16))  # selection hint, not verified maximum

    async def test_quality_query_reports_actual_cookie_and_origin(self):
        from gamdl.media import Song
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(aclose=AsyncMock())
        stream = SimpleNamespace(get_init_segment=AsyncMock(return_value=initialization()),
            codec=SimpleNamespace(value='alac'), audio_group='audio-alac-stereo-44100-16')
        raw = {'id': '1', 'type': 'songs', 'attributes': {'name': 'Fixture'}}
        try:
            with patch.object(Song, 'get_streams', new=AsyncMock(return_value=[stream])):
                await provider._probe_quality('1', provider._quality_epoch, raw)
            row = provider._cached_quality('1')
            self.assertEqual((row['bit_depth'], row['sampling_rate']), (24, 44.1))
            self.assertEqual(row['quality_source'], 'initialization')
        finally:
            await provider.close()

    async def test_query_without_header_is_unknown_not_false_16bit_maximum(self):
        from gamdl.media import Song
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(aclose=AsyncMock())
        stream = SimpleNamespace(get_init_segment=AsyncMock(return_value=None),
            codec=SimpleNamespace(value='alac'), audio_group='audio-alac-stereo-44100-16')
        try:
            with patch.object(Song, 'get_streams', new=AsyncMock(return_value=[stream])):
                await provider._probe_quality('1', provider._quality_epoch, {'id': '1', 'type': 'songs'})
            row = provider._cached_quality('1')
            self.assertEqual(row['quality_status'], 'unknown')
            self.assertIsNone(row['bit_depth'])
        finally:
            await provider.close()

    async def test_initialization_request_never_inherits_auth_or_cookies(self):
        import httpx
        from apple_audio import bounded_get
        requests = []
        def response(request):
            requests.append(request)
            return httpx.Response(200, content=initialization())
        async with httpx.AsyncClient(transport=httpx.MockTransport(response), headers={'Authorization': 'private'},
                cookies={'account': 'private'}, auth=('private', 'private')) as client:
            self.assertEqual(await bounded_get(client, 'https://audio.example/init'), initialization())
        self.assertNotIn('authorization', requests[0].headers)
        self.assertNotIn('cookie', requests[0].headers)
        self.assertTrue(requests[0].headers['range'].startswith('bytes=0-'))

    async def test_oversized_body_bad_ranges_and_insecure_redirect_are_rejected(self):
        import httpx
        from apple_audio import bounded_get, MAX_INIT_BYTES
        for response in (
            httpx.Response(200, headers={'content-length': str(MAX_INIT_BYTES + 1)}),
            httpx.Response(206, headers={'content-range': 'bytes 99-100/200'}, content=b'xx'),
            httpx.Response(302, headers={'location': 'http://unsafe.example/init'}),
        ):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
                with self.assertRaises(Exception):
                    await bounded_get(client, 'https://audio.example/init')
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
            with self.assertRaises(ValueError):
                await bounded_get(client, 'https://audio.example/init', byte_range=f'0-{MAX_INIT_BYTES}')


class TagFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.raw = {'id': '1636809293', 'type': 'songs', 'attributes': {
            'name': 'Fixture', 'artistName': 'Artist', 'albumName': 'Album',
            'trackNumber': 1, 'discNumber': 1, 'durationInMillis': 1000,
            'composerName': 'Composer', 'isrc': 'TEST123', 'contentRating': 'clean'}}

    def test_same_catalog_song_supplies_real_tags_without_invented_values(self):
        from apple_tags import catalog_tags
        tags = catalog_tags(self.raw, '1636809293')
        self.assertEqual((tags.title, tags.artist, tags.album, tags.title_id), ('Fixture', 'Artist', 'Album', 1636809293))
        self.assertEqual(tags.composer, 'Composer')
        self.assertFalse(tags.explicit)
        self.assertIsNone(tags.track_total)

    def test_wrong_identity_or_incomplete_catalog_cannot_hide_failure(self):
        from apple_tags import catalog_tags
        for raw in ({**self.raw, 'id': '2'}, {'id': '1636809293', 'attributes': {'name': 'Only title'}}):
            with self.assertRaises(ValueError):
                catalog_tags(raw, '1636809293')

    async def test_playback_failure_recovers_tags_and_retains_safe_warning(self):
        from apple_tags import resolve_tags
        error = RuntimeError('private token and signed URL')
        error._qrip_request_diagnostic = {'service': 'wrapper', 'operation': 'wrapper_playback',
            'bridge_code': 'playback_failed', 'bridge_retryable': True}
        song = SimpleNamespace(id='1636809293')
        with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(side_effect=error)):
            tags, warning = await resolve_tags(song, self.raw, None, None)
        self.assertEqual(tags.title, 'Fixture')
        self.assertEqual(warning[0]['code'], 'catalog_tags_fallback')
        self.assertNotIn('private', str(warning))

    async def test_authentication_and_unrelated_failures_are_not_swallowed(self):
        from apple_tags import resolve_tags
        for code in ('authentication_required', 'session_expired', 'worker_timeout', None):
            error = RuntimeError('private')
            error._qrip_request_diagnostic = {'service': 'wrapper', 'operation': 'wrapper_playback', 'bridge_code': code}
            with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(side_effect=error)), self.assertRaises(RuntimeError):
                await resolve_tags(SimpleNamespace(id='1636809293'), self.raw, None, None)

    async def test_http_authentication_failure_is_not_hidden_by_playback_code(self):
        from apple_tags import resolve_tags
        for status in (401, 403):
            error = RuntimeError('private')
            error.status_code = status
            error._qrip_request_diagnostic = {'service': 'wrapper', 'operation': 'wrapper_playback',
                'bridge_code': 'playback_failed'}
            with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(side_effect=error)), self.assertRaises(RuntimeError):
                await resolve_tags(SimpleNamespace(id='1636809293'), self.raw, None, None)

    async def test_cancellation_is_not_replaced_with_catalog_tags(self):
        from apple_tags import resolve_tags
        with patch('gamdl.download.TagResolver.get_tags', new=AsyncMock(side_effect=asyncio.CancelledError)), self.assertRaises(asyncio.CancelledError):
            await resolve_tags(SimpleNamespace(id='1636809293'), self.raw, None, None)


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for actual audio fixtures')
class VerifiedAudioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'audio.m4a'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'sine=frequency=440:sample_rate=44100:duration=1', '-ac', '2', '-c:a', 'alac',
            '-sample_fmt', 's32p', '-bits_per_raw_sample', '24', str(self.path)], check=True)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def verify(self, quality=2, confirmed=False):
        provider = AppleMusicProvider()
        provider._original_failure_evidence = AsyncMock()
        provider._record_source_attempt = AsyncMock()
        prepared = {'_prepared': True, 'selected_codec': 'alac-lossless', 'attrs': {'durationInMillis': 1000},
            'quality': quality, 'source_specs': (44100, 16), 'source_specs_verified': confirmed,
            'source_variant': {'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16},
            'attempt_state': {'variant': {'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16}},
            'context_key': 'fixture', 'raw_path': self.path}
        item = {'_recovery_context': {'fixture': {}}, '_download_attempt': 1}
        try:
            return await provider._verify_song(self.path, prepared, {'apple_flac': False}, item,
                asyncio.Event(), asyncio.Event())
        finally:
            await provider.close()

    async def test_valid_24bit_file_with_16bit_manifest_passes_under_24bit_ceiling(self):
        _, actual, _ = await self.verify()
        self.assertEqual((actual['sample_rate'], actual['bit_depth']), (44100, 24))
        self.assertTrue(actual['verified'])
        self.assertEqual(actual['warnings'], [{'code': 'manifest_quality_mismatch'}])
        self.assertEqual(len(actual['pcm_sha256']), 64)

    async def test_actual_ceiling_is_still_enforced(self):
        with self.assertRaises(AppleMusicError) as caught:
            await self.verify(quality=0)
        self.assertEqual(caught.exception.code, 'quality_limit_exceeded')

    async def test_actual_file_cannot_disagree_with_confirmed_decoder_parameters(self):
        with self.assertRaises(AppleMusicError) as caught:
            await self.verify(confirmed=True)
        self.assertEqual(caught.exception.code, 'quality_mismatch')

    async def test_truncated_audio_is_not_accepted_as_a_metadata_warning(self):
        self.path.write_bytes(self.path.read_bytes()[:-1500])
        with self.assertRaises(AppleMusicError):
            await self.verify()
