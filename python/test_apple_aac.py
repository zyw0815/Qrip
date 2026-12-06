"""Apple quality ceilings include original AAC below ALAC (#113)."""
import asyncio
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from apple_music import AppleMusicError
import apple_provider as p
import auth
import apple_integration
import download as d
from streamrip.config import Config


def stream(codec='aac', bitrate=256000, origin='asset-enhanced-hls'):
    return SimpleNamespace(codec=SimpleNamespace(value=codec), bitrate=bitrate,
        origin=SimpleNamespace(value=origin), audio_group=None)


def alac(rate=44100, depth=16):
    value = stream('alac-lossless', origin='wrapper-hls')
    value.audio_group = f'audio-alac-stereo-{rate}-{depth}'
    return value


class AacCeilingTests(unittest.TestCase):
    def select(self, streams, quality=2, item=None, attrs=None):
        item = item if item is not None else {'source_id': '1', 'quality': quality}
        return p.AppleMusicProvider()._select_attempt_source(streams,
            {'id': '1', 'attributes': attrs or {}}, item, quality)

    def test_each_alac_ceiling_accepts_an_original_aac_only_source(self):
        source = stream()
        for quality in range(3):
            with self.subTest(quality=quality):
                selected, context = self.select([source], quality)
                self.assertIs(selected, source)
                self.assertEqual(context['cap'], quality)
                self.assertNotIn('from', context)

    def test_highest_available_alac_under_both_caps_precedes_aac(self):
        cd, mid, high, over = alac(), alac(96000, 24), alac(192000, 24), alac(384000, 24)
        for quality, expected in [(0, cd), (1, mid), (2, high)]:
            with self.subTest(quality=quality):
                selected, _ = self.select([stream(), over, cd, high, mid], quality)
                self.assertIs(selected, expected)
        self.assertIs(self.select([stream(), cd])[0], cd)

    def test_aac_is_allowed_when_the_only_alac_exceeds_the_ceiling(self):
        source = stream()
        self.assertIs(self.select([alac(96000, 24), source], 0)[0], source)

    def test_explicit_aac_ceiling_stays_aac_even_if_alac_is_available(self):
        source = stream()
        self.assertIs(self.select([alac(), source], 3)[0], source)

    def test_incomplete_or_unknown_lossless_discovery_does_not_claim_aac_only(self):
        for streams, attrs in [([stream(), stream('alac')], {}),
                ([stream()], {'audioTraits': ['lossless']}),
                ([stream()], {'audioTraits': ['hi-res-lossless']})]:
            with self.subTest(attrs=attrs), self.assertRaises(AppleMusicError) as error:
                self.select(streams, attrs=attrs)
            self.assertEqual(error.exception.code, 'source_quality_unknown')

    def test_alac_retry_never_switches_to_aac_when_original_source_disappears(self):
        item = {'source_id': '1', 'quality': 2}
        self.select([alac(), stream()], item=item)
        with self.assertRaises(AppleMusicError) as error:
            self.select([stream()], item=item)
        self.assertEqual(error.exception.code, 'recovery_context_changed')

    def test_selected_aac_remains_pinned_on_retries(self):
        item = {'source_id': '1', 'quality': 2}
        source = stream()
        self.select([source], item=item)
        self.assertIs(self.select([alac(), source], item=item)[0], source)
        with self.assertRaises(AppleMusicError) as error:
            self.select([stream(bitrate=128000)], item=item)
        self.assertEqual(error.exception.code, 'recovery_context_changed')


class AacSelectionTests(unittest.TestCase):
    def test_aac_uses_best_stereo_hls_without_web_or_he_substitution(self):
        best = stream()
        self.assertIs(p.select_aac([stream(bitrate=128000), best,
            stream('aac-web', 320000, 'webplayback'), stream('aac-he', 64000)]), best)

    def test_aac_never_transcodes_alac_or_silently_uses_he(self):
        for candidate in (stream('alac'), stream('aac-he'), stream('aac-web')):
            with self.subTest(codec=candidate.codec.value), self.assertRaises(AppleMusicError) as error:
                p.select_aac([candidate])
            self.assertEqual(error.exception.code, 'aac_unavailable')

    def test_lossless_selection_still_rejects_aac(self):
        with self.assertRaises(AppleMusicError) as error:
            p.select_lossless([stream()], 2)
        self.assertEqual(error.exception.code, 'lossless_unavailable')

    def test_provider_reports_aac_support_without_changing_experimental_backend(self):
        self.assertFalse(p.AppleMusicProvider().status()['lossless_only'])

    def test_aac_setting_switches_off_flac_without_shifting_legacy_caps(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(auth, '_config', None), \
                patch.object(auth, '_apple_settings', dict(auth._APPLE_DEFAULTS)), \
                patch.object(auth, '_QRIP_SETTINGS_PATH', str(Path(folder) / 'settings.toml')), \
                patch.object(auth, '_QRIP_CONFIG_PATH', str(Path(folder) / 'credentials.toml')):
            self.assertEqual(auth.apple_settings()['apple_quality'], 2)
            auth.set_apple_setting('apple_flac', True)
            auth.set_apple_setting('apple_quality', 3)
            auth._config = None
            self.assertEqual(auth.apple_settings()['apple_quality'], 3)
            self.assertFalse(auth.apple_settings()['apple_flac'])
            with self.assertRaises(ValueError):
                auth.set_apple_setting('apple_flac', True)
            for cap in range(3):
                auth.set_apple_setting('apple_quality', cap)
                self.assertEqual(auth.apple_settings()['apple_quality'], cap)


class AacQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_and_transfer_errors_never_trigger_aac_fallback(self):
        from gamdl.media import Song
        # Load Downloader's constructor alias before mocking the public module;
        # otherwise a first import could cache the mock for later native tests.
        import gamdl.download
        raw = {'id': '1', 'type': 'songs', 'attributes': {}}
        for stage in ['discovery', 'transfer']:
            for code in ['connection_failed', 'license_failed', 'authentication_failed']:
                with self.subTest(stage=stage, code=code), tempfile.TemporaryDirectory() as folder:
                    provider = p.AppleMusicProvider()
                    provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
                    error = p._error(code, 'simulated failure')
                    sources = AsyncMock(side_effect=error) if stage == 'discovery' else AsyncMock(return_value=[alac(), stream()])
                    item = {'source_id': '1', 'quality': 2}
                    try:
                        with patch.object(Song, 'get_streams', new=sources), \
                                patch('gamdl.stream.Streamer', side_effect=error), \
                                self.assertRaises(AppleMusicError) as caught:
                            await provider._download_song(raw, Path(folder), 2, {}, item,
                                asyncio.Event(), asyncio.Event(), 0)
                        self.assertEqual(caught.exception.code, code)
                        self.assertTrue(all('aac_source' not in value for value in item['_recovery_context'].values()))
                    finally:
                        await provider.close()

    async def test_publication_uses_actual_codec_for_single_and_mixed_collections(self):
        # Publication-only fixtures: decoding and real media are tested separately.
        records = [{'id': str(index), 'type': 'songs', 'attributes': {'name': f'Song {index}',
            'artistName': 'Artist', 'albumName': 'Album'}} for index in [1, 2]]
        metadata = {'id': '9', 'attributes': {'name': 'Collection', 'artistName': 'Artist'}}
        for kind in ['track', 'album', 'playlist']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                provider = p.AppleMusicProvider()
                provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
                async def prepared(raw, directory, *_):
                    codec = 'aac' if raw['id'] == '1' else 'flac'
                    path = directory / ('audio.m4a' if codec == 'aac' else 'audio.flac')
                    path.write_bytes(b'publication-fixture')
                    return path, {'codec': codec, 'sample_rate': 44100,
                        'bit_depth': None if codec == 'aac' else 16, 'size': path.stat().st_size,
                        'verified': True}, None
                item = {'item_id': f'apple_music:{kind}:9', 'source_id': '9', 'media_type': kind, 'quality': 2}
                try:
                    with patch.object(provider, '_track_records', new=AsyncMock(return_value=(metadata, records[:1] if kind == 'track' else records))), \
                            patch.object(provider, '_download_song', side_effect=prepared):
                        result = await provider.download_item(item, {'download_folder': folder, 'apple_flac': True},
                            asyncio.Event(), asyncio.Event())
                    self.assertFalse(result['lossless_only'])
                    for row in item['files']:
                        self.assertEqual(Path(row['path']).suffix, '.m4a' if row['codec'] == 'aac' else '.flac')
                        self.assertTrue(Path(row['path']).is_file())
                    self.assertEqual(item['quality'], 2)
                finally:
                    await provider.close()

    async def test_mixed_collection_reports_alac_maximum_and_keeps_aac_track_badge(self):
        provider = p.AppleMusicProvider()
        provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        provider._quality_collections[('album', '9')] = {'expires': time.monotonic() + 600,
            'records': [{'id': '1', 'type': 'songs'}, {'id': '2', 'type': 'songs'}]}
        provider._quality_cache = {
            '1': (time.monotonic() + 600, {'id': '1', 'codec': 'aac', 'quality_status': 'complete', 'bit_depth': None, 'sampling_rate': None}),
            '2': (time.monotonic() + 600, {'id': '2', 'codec': 'alac', 'quality_status': 'complete', 'bit_depth': 24, 'sampling_rate': 96}),
        }
        try:
            result = await provider.quality('9', 'album')
            self.assertEqual(result['codec'], 'alac')
            self.assertEqual(result['sampling_rate'], 96)
            self.assertEqual(result['tracks'][0]['codec'], 'aac')
            self.assertEqual(result['quality_status'], 'complete')
        finally:
            await provider.close()

    async def test_manifest_aac_uses_the_same_complete_quality_model_without_fake_specs(self):
        from gamdl.media import Song
        provider = p.AppleMusicProvider()
        provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        raw = {'id': '1', 'type': 'songs', 'attributes': {}}
        try:
            with patch.object(Song, 'get_streams', new=AsyncMock(return_value=[stream()])):
                await provider._probe_quality('1', provider._quality_epoch, raw)
                result = await provider.quality('1')
            self.assertEqual(result['quality_status'], 'complete')
            self.assertEqual(result['codec'], 'aac')
            self.assertIsNone(result['sampling_rate'])
            self.assertIsNone(result['bit_depth'])
            self.assertNotIn('bitrate', result)
        finally:
            await provider.close()

    async def test_queued_aac_and_format_are_not_changed_by_later_settings(self):
        settings = {'apple_quality': 3, 'apple_flac': True}
        provider = SimpleNamespace(status=lambda: {'authenticated': True}, download_item=AsyncMock())
        queue = []
        with patch.object(auth, 'apple_settings', side_effect=lambda: dict(settings)), \
                patch.object(apple_integration, 'get_provider', return_value=provider), \
                patch.object(apple_integration, '_session_lock', asyncio.Lock()), \
                patch.object(d, 'get_config', return_value=Config.defaults()), \
                patch.object(d, '_queue_lock', asyncio.Lock()), patch.object(d, '_downloading', {}), \
                patch.object(d, '_download_queue', queue), patch.object(d, 'start_worker'):
            await d.add_to_queue(d.DownloadRequest(item_id='123', media_type='track', source='apple_music'))
            settings.update(apple_quality=2, apple_flac=False)
            await d._download_apple_item(queue[0])
            item, options, *_ = provider.download_item.call_args.args
            self.assertEqual(item['quality'], 3)
            self.assertEqual(options['apple_quality'], 3)
            self.assertFalse(options['apple_flac'])

    async def test_aac_has_no_lossless_recovery_candidates(self):
        provider = p.AppleMusicProvider()
        self.assertEqual(await provider._recovery_candidates_unlocked({'quality': 3}, {}), [])


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required for actual AAC fixtures')
class AacVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_aac_is_verified_and_never_converted_by_flac_preference(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'audio.m4a'
            subprocess.run([shutil.which('ffmpeg'), '-v', 'error', '-f', 'lavfi', '-i',
                'sine=frequency=440:duration=1', '-c:a', 'aac', '-b:a', '256k', str(path)], check=True)
            prepared = {'_prepared': True, 'selected_codec': 'aac',
                'attrs': {'durationInMillis': 1000}, 'quality': 3}
            provider = p.AppleMusicProvider()
            actual_path, actual, _ = await provider._verify_song(path, prepared,
                {'apple_flac': True}, {}, asyncio.Event(), asyncio.Event())
            self.assertEqual(actual_path, path)
            self.assertEqual(actual['codec'], 'aac')
            self.assertTrue(actual['verified'])
            self.assertIsNone(actual['bit_depth'])
            self.assertGreater(actual['bitrate'], 0)
            self.assertFalse((path.parent / 'audio.flac').exists())

    async def test_non_aac_and_duration_mismatch_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            for codec in ('aac', 'alac'):
                path = Path(folder) / (codec + '.m4a')
                subprocess.run([shutil.which('ffmpeg'), '-v', 'error', '-f', 'lavfi', '-i',
                    'sine=duration=0.25', '-c:a', codec, str(path)], check=True)
                with self.subTest(codec=codec), self.assertRaises(AppleMusicError):
                    p.inspect_aac(path, 10000 if codec == 'aac' else 250)
