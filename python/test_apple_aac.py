"""Explicit AAC is independent of original-lossless selection (#113)."""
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
