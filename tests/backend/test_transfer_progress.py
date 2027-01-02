"""Offline transfer, tagging and verification boundaries for both providers (#169)."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import download as d
from apple_provider import _collection_progress, _song_progress
from streamrip.config import Config


class QobuzProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_last_audio_eof_not_tag_growth_finishes_the_bar(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fixture.flac'
            key = str(path)
            item = dict(item_id='offline', phase='downloading', total=10, speed='2.5', written_files=[key])
            with path.open('wb') as audio:
                audio.truncate(int(9.8 * 1048576))
            d._update_size(item)
            self.assertEqual(item['progress_percent'], 98)
            with path.open('ab') as audio:
                audio.truncate(int(10.3 * 1048576))
            d._update_size(item)
            self.assertEqual(item['total'], 0)
            self.assertEqual(item['progress_percent'], 99)
            # A short retry can temporarily truncate the output.
            path.write_bytes(b'audio')
            d._update_size(item)
            self.assertEqual(item['progress_percent'], 99)
            track = SimpleNamespace(download_path=key, meta=SimpleNamespace(info=SimpleNamespace(id='1')),
                                    downloadable=SimpleNamespace(_size=5))
            with patch.object(d, '_active_item', item), patch.object(d, '_orig_track_download', new=AsyncMock()):
                await d._patched_track_download(track)
            self.assertEqual((item['phase'], item['speed'], item['progress_percent']), ('processing', '0', 100))
            with path.open('ab') as tagged:
                tagged.truncate(12 * 1048576)
            d._update_size(item)
            self.assertEqual((item['downloaded'], item['speed'], item['progress_percent']), (12, '0', 100))

    async def test_unknown_total_playlist_reuses_verified_files_and_waits_for_last_transfer(self):
        item = dict(phase='downloading', track_count=5, tracks_downloaded=2, _transferred=2, total=0)
        d._transfer_progress(item)
        self.assertEqual(item['progress_percent'], 40)
        item['_transferred'] = 3
        d._transfer_progress(item)
        self.assertEqual((item['phase'], item['progress_percent']), ('downloading', 60))
        item['track_count'] = 4  # A later detail response marked one song unavailable.
        d._transfer_progress(item)
        self.assertEqual(item['progress_percent'], 75)
        item['_transferred'] = 4
        d._transfer_progress(item)
        self.assertEqual((item['phase'], item['progress_percent']), ('processing', 100))
        item.update(phase='retrying', total=10, downloaded=1)
        d._transfer_progress(item)
        self.assertEqual((item['phase'], item['progress_percent']), ('retrying', 100))

    async def test_threaded_chunk_meter_ignores_covers_and_stops_for_pause_and_processing(self):
        item = dict(item_id='meter', phase='downloading', speed='0')
        async def chunks(path, url, headers, callback):
            for _ in range(4):
                callback(262144)
        with tempfile.TemporaryDirectory() as folder, patch.object(d, '_active_item', item), \
                patch.object(d, '_orig_fast_async_download', new=chunks):
            await asyncio.gather(*(d._patched_fast_async_download(str(Path(folder) / filename),
                'https://example.invalid', {}, lambda size: None) for filename in ('1.flac', '2.mp3', 'cover.jpg')))
            self.assertEqual(item['_audio_bytes'], 2097152)
            self.assertNotIn('_audio_bytes', d._public_item(item))
            speeds = []
            async def tick(_):
                if len(speeds) == 4:
                    raise asyncio.CancelledError
                speeds.append(float(item['speed']))
                if len(speeds) == 2:
                    item.update(paused=True, _audio_bytes=3145728)
                if len(speeds) == 3:
                    item.update(paused=False, phase='processing', _audio_bytes=4194304)
            with patch.object(d, 'time', SimpleNamespace(monotonic=iter(range(10)).__next__)), \
                    patch.object(d.asyncio, 'sleep', new=tick):
                await d._poll_progress(item, 0)
            self.assertEqual(speeds, [0, 2, 0, 0])

    async def test_worker_waiting_for_durations_never_displays_speed_or_an_empty_bar(self):
        cfg = Config.defaults()
        item = dict(item_id='fixture', media_type='track', status='queued', quality=2, total=0)
        completed, failed, observed = [], [], []
        client = SimpleNamespace(login=AsyncMock())
        async def rip():
            item.update(speed='9.5', progress_percent=100, _transferred=1)
        media = SimpleNamespace(meta=SimpleNamespace(title='Sample', album=None), rip=rip)
        async def durations(*args):
            observed.append((item["phase"], item["speed"], item["progress_percent"]))
            await asyncio.sleep(0)
            return {}
        def verify(*args):
            observed.append((item["phase"], item["speed"], item["progress_percent"]))
            return []
        with patch.object(d, 'get_config', return_value=cfg), patch.object(d, 'QobuzClient', return_value=client), \
                patch.object(d, 'PendingSingle', return_value=SimpleNamespace(resolve=AsyncMock(return_value=media))), \
                patch.object(d, '_estimate_size', new=AsyncMock(return_value=10)), \
                patch.object(d, '_fetch_expected_durations', new=durations), patch.object(d, '_verify_item', new=verify), \
                patch.object(d, 'close_client', new=AsyncMock()), patch.object(d, 'remove_artwork_tempdirs'), \
                patch.object(d, '_download_queue', [item]), patch.object(d, '_completed', completed), \
                patch.object(d, '_failed', failed), patch.object(d, '_downloading', {}):
            task = asyncio.create_task(d._download_worker())
            try:
                for _ in range(300):
                    if completed or failed:
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(observed, [('processing', '0', 100), ('verifying', '0', 100)])
                self.assertTrue(completed)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class AppleProgressTests(unittest.TestCase):
    def test_live_serial_worker_uses_own_progress_not_original_position(self):
        item = dict(track_index=42, track_count=1, max_parallel_tracks=1)
        for percent, result in ((None, 0), (25, 25), (10, 25), (99, 99), (100, 100)):
            _song_progress(item, percent)
            self.assertEqual(item['progress_percent'], result)
        serial = dict(track_count=4, tracks_downloaded=2)
        _song_progress(serial, 50)
        self.assertEqual(serial['progress_percent'], 62.5)

    def test_parallel_progress_only_counts_speed_of_active_network_workers(self):
        item = dict(progress_percent=0)
        rows = [dict(active=True, state_item=dict(phase=phase, progress_percent=p, speed='4', downloaded=1))
                for phase, p in [('tagging', 100), ('downloading', 40)]]
        _collection_progress(item, rows, 0, 0, 0)
        self.assertEqual((item['phase'], item['progress_percent'], float(item['speed'])), ('downloading', 70, 4))
        rows[1]['state_item'].update(phase='retrying', progress_percent=0)
        _collection_progress(item, rows, 0, 0, 0)
        self.assertEqual((item['phase'], item['progress_percent'], float(item['speed'])), ('retrying', 70, 0))
        rows[1]['state_item'].update(phase='muxing', progress_percent=100)
        _collection_progress(item, rows, 0, 0, 0)
        self.assertEqual((item['phase'], item['progress_percent'], float(item['speed'])), ('processing', 100, 0))

    def test_retained_and_unavailable_do_not_distort_aggregate(self):
        item = dict(progress_percent=0)
        rows = [dict(active=True, state_item=dict(phase='downloading', progress_percent=25, downloaded=1)),
                dict(active=False, state_item=dict(phase='resolving', progress_percent=0))]
        _collection_progress(item, rows, 2, 2097152, 1)
        self.assertEqual((item['track_count'], item['downloaded'], item['progress_percent']), (3, 3, 75))
