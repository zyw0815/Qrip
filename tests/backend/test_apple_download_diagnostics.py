"""Safe download feedback; no accounts, remote media or network required (#120)."""
import errno
import json
import unittest
from types import SimpleNamespace

from apple_download_diagnostics import download_diagnostic, sanitize_diagnostic


class DiagnosticTests(unittest.TestCase):
    def test_structural_exception_chain_preserves_status_not_private_details(self):
        import httpx
        response = httpx.Response(403, request=httpx.Request('GET', 'https://private.invalid/?token=secret'))
        cause = httpx.HTTPStatusError('Cookie=secret', request=response.request, response=response)
        error = RuntimeError('/Users/private/account/secret'); error.__cause__ = cause
        value = download_diagnostic(error, stage='selection', attempt=3, quality=2, flac=True)
        self.assertEqual(value['stage'], 'selection')
        self.assertEqual(value['attempt'], 3)
        self.assertEqual(value['exceptions'][1], {'type': 'HTTPStatusError', 'http_status': 403})
        self.assertNotIn('secret', json.dumps(value))
        self.assertEqual(value['quality'], 2)
        self.assertIs(value['flac'], True)

    def test_filesystem_reason_is_specific_without_paths(self):
        for number, reason in ((errno.EACCES, 'permission'), (errno.ENOSPC, 'storage'), (errno.EIO, 'io')):
            value = download_diagnostic(OSError(number, 'secret', '/private/file'), stage='publication')
            self.assertEqual(value['reason'], reason)
            self.assertEqual(value['exceptions'][0]['system_error'], errno.errorcode[number])
            self.assertNotIn('private', json.dumps(value))

    def test_exact_playback_rejection_is_recognized_without_exporting_message(self):
        from gamdl.api.exceptions import GamdlApiResponseError
        value = download_diagnostic(GamdlApiResponseError('Apple Music web playback was rejected'), stage='selection')
        self.assertEqual(value['reason'], 'playback_rejected')
        self.assertNotIn('message', value)

    def test_unknown_names_cycles_and_unbounded_values_are_rejected(self):
        secret = type('AccountSecretError', (Exception,), {})('secret')
        secret.__cause__ = secret
        value = download_diagnostic(secret, stage='secret', attempt=99999, quality=True,
            source={'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16, 'url': 'secret'},
            actual={'codec': 'alac', 'sample_rate': '44100', 'bit_depth': 16},
            license_status={'http_status': 200, 'apple_status': -1002, 'token': 'secret'})
        self.assertEqual(value['exceptions'], [{'type': 'UnknownError'}])
        self.assertEqual(value['stage'], 'unknown')
        self.assertEqual(value['attempt'], 1)
        self.assertNotIn('quality', value)
        self.assertNotIn('actual', value)
        self.assertEqual(value['source'], {'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16})
        self.assertEqual(value['license'], {'http_status': 200, 'apple_status': -1002})
        self.assertNotIn('secret', json.dumps(value).lower())
        clean = sanitize_diagnostic({'stage': 'transfer', 'exceptions': [{'type': 'RuntimeError', 'url': 'secret'}] * 50,
            'reason': 'secret', 'attempt': False, 'path': 'secret'})
        self.assertLessEqual(len(clean['exceptions']), 4)
        self.assertNotIn('secret', json.dumps(clean))


class ProviderDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_final_track_failure_keeps_stage_and_third_attempt(self):
        import asyncio
        import tempfile
        from unittest.mock import AsyncMock, patch
        from apple_provider import AppleMusicProvider
        from apple_music import AppleMusicError
        from test_apple_provider import SONG
        for stage in ('selection', 'transfer', 'muxing', 'tagging', 'lyrics', 'artwork'):
            provider = AppleMusicProvider()
            provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
            async def fail(*args):
                state = args[-1]
                state['stage'] = 'tagging' if stage in ('lyrics', 'artwork') else stage
                state['diagnostic_stage'] = stage
                raise PermissionError(errno.EACCES, 'secret', '/private/account')
            item = {'item_id': 'apple_music:track:1', 'source_id': '1', 'media_type': 'track', 'quality': 2}
            try:
                with tempfile.TemporaryDirectory() as folder, \
                        patch.object(provider, '_track_records', new=AsyncMock(return_value=(SONG, [SONG]))), \
                        patch.object(provider, '_download_song_attempt', new=AsyncMock(side_effect=fail)), \
                        patch.object(provider, '_recovery_candidates_unlocked', new=AsyncMock(return_value=[])):
                    with self.assertRaises(AppleMusicError):
                        await provider.download_item(item, {'download_folder': folder, 'apple_flac': True}, asyncio.Event(), asyncio.Event())
                failure = item['failed_tracks'][0]
                self.assertEqual(failure['title'], 'Song')
                self.assertEqual(failure['diagnostic']['stage'], stage)
                self.assertEqual(failure['diagnostic']['attempt'], 3)
                self.assertEqual(item['failure_diagnostic'], failure['diagnostic'])
                self.assertEqual(failure['diagnostic']['reason'], 'permission')
                self.assertNotIn('secret', json.dumps(failure))
            finally:
                await provider.close()

    async def test_successful_retry_does_not_export_a_previous_failure(self):
        import asyncio
        import tempfile
        from unittest.mock import AsyncMock, patch
        from apple_provider import AppleMusicProvider
        from test_apple_provider import SONG
        provider = AppleMusicProvider(); provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        calls = 0
        async def transfer(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError('secret')
            path = args[1] / 'audio.m4a'; path.write_bytes(b'fixture, not real media')
            return path, {'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16, 'size': path.stat().st_size}, None
        item = {'item_id': 'apple_music:track:1', 'source_id': '1', 'media_type': 'track', 'quality': 2}
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(provider, '_track_records', new=AsyncMock(return_value=(SONG, [SONG]))), \
                    patch.object(provider, '_download_song_attempt', new=AsyncMock(side_effect=transfer)):
                await provider.download_item(item, {'download_folder': folder}, asyncio.Event(), asyncio.Event())
            self.assertEqual(calls, 2)
            self.assertNotIn('failure_diagnostic', item)
            self.assertNotIn('_download_diagnostic', item)
        finally:
            await provider.close()

    async def test_queue_worker_preserves_pretransfer_errors_in_public_status(self):
        import asyncio
        from unittest.mock import patch
        import download as d
        from streamrip.config import Config
        async def fail(item):
            item['phase'] = 'resolving'
            raise PermissionError(errno.EACCES, 'secret', '/private/account')
        row = {'item_id': 'apple_music:track:1', 'source_id': '1', 'media_type': 'track',
            'source': 'apple_music', 'quality': 2, 'status': 'queued'}
        failures = []
        with patch.object(d, '_download_queue', [row]), patch.object(d, '_downloading', {}), \
                patch.object(d, '_failed', failures), patch.object(d, '_download_apple_item', side_effect=fail), \
                patch.object(d, '_recovery_context_signature', return_value='test-context'):
            worker = asyncio.create_task(d._download_worker())
            try:
                for _ in range(100):
                    if failures: break
                    await asyncio.sleep(.005)
                self.assertEqual(len(failures), 1)
                public = d._public_item(failures[0])
                self.assertEqual(public['failure_diagnostic']['stage'], 'catalog')
                self.assertEqual(public['failure_diagnostic']['reason'], 'permission')
                self.assertNotIn('secret', json.dumps(public))
            finally:
                worker.cancel(); await asyncio.gather(worker, return_exceptions=True)

    async def test_collection_verification_keeps_each_tracks_attempt_and_license(self):
        import asyncio
        import tempfile
        from copy import deepcopy
        from unittest.mock import AsyncMock, patch
        from apple_provider import AppleMusicProvider
        from apple_music import AppleMusicError
        from test_apple_provider import SONG, ALBUM
        records = [deepcopy(SONG), deepcopy(SONG)]
        records[1]['id'] = '2'
        records[1]['attributes']['name'] = 'Second song'
        provider = AppleMusicProvider(); provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        async def prepare(raw, directory, quality, *args):
            staged = directory / 'audio.m4a'; staged.write_bytes(b'not real audio')
            return staged, {'_prepared': True, 'selected_codec': 'aac', 'quality': quality, 'size': staged.stat().st_size,
                'attrs': raw['attributes'], 'license_status': {'http_status': 200, 'apple_status': int(raw['id'])}}, None
        item = {'item_id': 'apple_music:album:2', 'source_id': '2', 'media_type': 'album', 'quality': 2}
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(provider, '_track_records', new=AsyncMock(return_value=(ALBUM, records))), \
                    patch.object(provider, '_download_song_attempt', new=AsyncMock(side_effect=prepare)), \
                    patch.object(provider, '_recovery_candidates_unlocked', new=AsyncMock(return_value=[])), \
                    patch('apple_provider.inspect_aac', side_effect=AppleMusicError('invalid_aac', 'secret')):
                with self.assertRaises(AppleMusicError):
                    await provider.download_item(item, {'download_folder': folder}, asyncio.Event(), asyncio.Event())
            self.assertEqual(len(item['failed_tracks']), 2)
            for index, row in enumerate(item['failed_tracks'], 1):
                self.assertEqual(row['diagnostic']['stage'], 'verification')
                self.assertEqual(row['diagnostic']['attempt'], 3)
                self.assertEqual(row['diagnostic']['license']['apple_status'], index)
                self.assertNotIn('secret', json.dumps(row))
        finally:
            await provider.close()

    async def test_ffmpeg_failure_exposes_exit_code_not_stderr(self):
        from unittest.mock import AsyncMock, patch
        from apple_provider import _ffmpeg
        from apple_music import AppleMusicError
        process = SimpleNamespace(returncode=9, communicate=AsyncMock(return_value=(b'', b'private signed URL')))
        with patch('apple_provider.ffmpeg_path', return_value='fixture-ffmpeg'), \
                patch('apple_provider.asyncio.create_subprocess_exec', new=AsyncMock(return_value=process)):
            with self.assertRaises(AppleMusicError) as caught:
                await _ffmpeg('fixture')
        diagnostic = download_diagnostic(caught.exception, stage='conversion')
        self.assertEqual(diagnostic['exceptions'][0]['exit_code'], 9)
        self.assertNotIn('private', json.dumps(diagnostic))
