"""Settings writes must succeed before any running collection observes them (#164)."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
import auth
import config_api
import download
import parallel_downloads as parallel
from streamrip.config import Config
from test_album_layout import album, song
from test_parallel_downloads import AppleParallelHarness, QobuzParallelHarness


async def save(value):
    return await config_api.update_config(config_api.UpdateConfigRequest(key='max_parallel_tracks', value=value))


class LiveQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = Config.defaults()
        self.cfg.session.downloads.max_connections = 5
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / 'settings.toml'
        self.enterContext(patch.object(auth, '_QRIP_SETTINGS_PATH', str(self.file)))
        self.enterContext(patch.object(config_api, 'get_config', return_value=self.cfg))
        auth._save_settings(self.cfg)
        self.item = {'item_id': 'active', 'media_type': 'album'}
        self.enterContext(patch.object(download, '_active_item', self.item))

    async def test_disk_failure_does_not_change_memory_or_leave_a_temporary_file(self):
        before = self.file.read_bytes()
        with patch.object(auth.os, 'replace', side_effect=PermissionError('secret path')):
            with self.assertRaises(HTTPException) as caught:
                await save(1)
        self.assertNotIn('secret', str(caught.exception.detail))
        self.assertEqual(self.cfg.session.downloads.max_connections, 5)
        self.assertEqual(before, self.file.read_bytes())
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])

    async def test_resize_while_running_pause_and_failed_save(self):
        live = parallel.LiveLimit(self.item, 1)
        self.item['_live_limit'] = live
        started = asyncio.Queue()
        gates = [asyncio.Event() for _ in range(10)]

        async def work(i):
            started.put_nowait(i)
            await gates[i].wait()
            return i

        async def take(n):
            return [await asyncio.wait_for(started.get(), 1) for _ in range(n)]

        task = asyncio.create_task(parallel.bounded_map(range(10), work, live))
        try:
            self.assertEqual(await take(1), [0])
            await save(5)
            self.assertEqual(await take(4), [1, 2, 3, 4])
            with patch.object(config_api, '_save_settings', side_effect=OSError()):
                with self.assertRaises(HTTPException):
                    await save(2)
            self.assertEqual(live.value, 5)
            await save(1)
            for gate in gates[:4]:
                gate.set()
            await asyncio.sleep(.01)
            self.assertTrue(started.empty())
            download._set_paused(self.item, True)
            await save(4)
            gates[4].set()
            await asyncio.sleep(.01)
            self.assertTrue(started.empty())
            download._set_paused(self.item, False)
            self.assertEqual(await take(4), [5, 6, 7, 8])
            await save(2)
            for gate in gates:
                gate.set()
            self.assertEqual(await asyncio.wait_for(task, 1), list(range(10)))
            self.assertEqual(self.item['peak_parallel_tracks'], 5)
            self.assertEqual(live.active, 0)
            reloaded = Config.defaults()
            auth._load_settings(reloaded)
            self.assertEqual(reloaded.session.downloads.max_connections, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            download._pause_events.pop('active', None)

    async def test_all_25_transitions_preserve_order_and_complete_once(self):
        for before in range(1, 6):
            for after in range(1, 6):
                with self.subTest(before=before, after=after):
                    gate = parallel.LiveLimit(self.item, before)
                    seen = []
                    reached = asyncio.Event()
                    released = asyncio.Event()

                    async def run(i):
                        seen.append(i)
                        if len(seen) == before:
                            reached.set()
                        await released.wait()
                        await asyncio.sleep(0)
                        return i

                    task = asyncio.create_task(parallel.bounded_map(range(15), run, gate))
                    await asyncio.wait_for(reached.wait(), 1)
                    gate.resize(after)
                    await asyncio.sleep(0)
                    self.assertEqual(len(seen), max(before, after))
                    released.set()
                    self.assertEqual(await asyncio.wait_for(task, 1), list(range(15)))
                    self.assertEqual(seen, list(range(15)))
                    self.assertEqual(gate.active, 0)

    async def test_cancel_while_paused_before_admission_and_empty_batch(self):
        self.item['paused'] = True
        gate = parallel.LiveLimit(self.item, 5)
        self.assertEqual(await parallel.bounded_map([], None, gate), [])
        task = asyncio.create_task(parallel.bounded_map(range(20), None, gate))
        await asyncio.sleep(.01)
        gate.resize(1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        self.assertEqual(gate.active, 0)
        self.assertEqual(self.item['peak_parallel_tracks'], 0)

    async def test_first_child_failure_drains_siblings_waiting_for_slots(self):
        gate = parallel.LiveLimit(self.item, 2)
        both = asyncio.Event()
        ended = []

        async def run(i):
            try:
                if i == 0:
                    await both.wait()
                    raise ValueError('fixture')
                both.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                ended.append(i)
        with self.assertRaises(ValueError):
            await asyncio.wait_for(parallel.bounded_map(range(20), run, gate), 1)
        self.assertEqual(gate.active, 0)
        self.assertEqual(sorted(ended), [0, 1])

    async def test_failed_post_keeps_confirmed_value_for_get_and_live_task(self):
        import httpx
        from fastapi import FastAPI
        app = FastAPI()
        app.include_router(config_api.router, prefix='/config')
        self.item['_live_limit'] = parallel.LiveLimit(self.item, 5)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            with patch.object(auth.os, 'replace', side_effect=OSError('secret')):
                response = await client.post('/config/update', json={'key':'max_parallel_tracks','value':1})
            self.assertEqual(response.status_code, 500)
            self.assertNotIn('secret', response.text)
            self.assertEqual((await client.get('/config/')).json()['max_parallel_tracks'], 5)
            self.assertEqual(self.item['max_parallel_tracks'], 5)
            self.assertEqual((await client.post('/config/update', json={'key':'max_parallel_tracks','value':2})).status_code, 200)
            self.assertEqual(self.item['max_parallel_tracks'], 2)



class LiveAppleQueueTests(AppleParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_terminal_failures_defer_rest_of_collection_and_keep_successful_outputs(self):
        from apple_service_health import ServiceGuard
        from apple_music import AppleMusicError
        for limit in (1, 5):
            with self.subTest(limit=limit):
                guard = ServiceGuard()
                item = {'item_id':'apple_music:album:20','source_id':'20','media_type':'album','quality':2,
                        '_service_guard': guard}
                item['_live_limit'] = parallel.LiveLimit(item, limit)
                rows = [song(str(i + 1)) for i in range(12)]
                attempts = {}
                async def fixture(raw, directory, quality, options, state, *args):
                    ident = raw['id']
                    attempts[ident] = attempts.get(ident, 0) + 1
                    if ident in ('2', '3'):
                        state['_download_diagnostic'] = {'stage': 'transfer', 'attempt': attempts[ident], 'reason': 'http',
                            'exceptions': [{'type': 'GamdlApiResponseError', 'http_status': 502,
                                            'service': 'wrapper', 'operation': 'wrapper_context'}]}
                        raise AppleMusicError('operation_failed', 'synthetic failure')
                    if ident != '1':
                        await asyncio.sleep(.02)
                    path = directory / 'fixture.m4a'
                    path.write_bytes(b'fixture')
                    return path, {'codec':'alac','sample_rate':44100,'bit_depth':16,'size':7}, None
                with patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(), rows))), \
                        patch.object(self.provider, '_recovery_candidates_unlocked', AsyncMock(return_value=[])), \
                        patch.object(self.provider, '_download_song', side_effect=fixture):
                    with self.assertRaises(AppleMusicError) as raised:
                        await self.provider.download_item(item, {'download_folder':str(self.root / str(limit)),
                            'max_parallel_tracks': limit}, asyncio.Event(), asyncio.Event())
                self.assertEqual(raised.exception.code, 'collection_incomplete')
                self.assertTrue(guard.tripped)
                self.assertEqual((attempts['2'], attempts['3']), (3, 3))
                self.assertGreater(item['service_deferred'], 0)
                self.assertEqual(len(attempts) + item['service_deferred'], 12)
                self.assertEqual({f['id'] for f in item['failed_tracks']}, {'2', '3'})
                self.assertEqual(len(item['files']), len(attempts) - 2)
                self.assertEqual(item['files'][0]['id'], '1')
                self.assertTrue(all(Path(f['path']).read_bytes() == b'fixture' for f in item['files']))


    async def test_serial_start_expands_with_distinct_per_track_state_and_ordered_outputs(self):
        item = {'item_id':'apple_music:album:20','source_id':'20','media_type':'album','quality':2}
        item['_live_limit'] = parallel.LiveLimit(item, 1)
        rows = [song(str(i + 1)) for i in range(8)]
        states = []
        opened = asyncio.Event()

        async def fixture(raw, directory, quality, options, state, pause, cancel, completed):
            states.append(state)
            if len(states) == 1:
                download.update_parallel_limit(5)
            if len(states) == 5:
                opened.set()
            await asyncio.wait_for(opened.wait(), 1)
            path = directory / 'fixture.m4a'
            path.write_bytes(b'fixture')
            return path, {'codec':'alac','sample_rate':44100,'bit_depth':16,'size':7}, None

        with patch.object(download, '_active_item', item), \
                patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(), rows))), \
                patch.object(self.provider, '_download_song', side_effect=fixture):
            await asyncio.wait_for(self.provider.download_item(item, {'download_folder':str(self.root),
                'max_parallel_tracks':1}, asyncio.Event(), asyncio.Event()), 4)
        self.assertEqual(item['peak_parallel_tracks'], 5)
        self.assertEqual([x['id'] for x in item['files']], [str(i+1) for i in range(8)])
        self.assertEqual(len({id(state) for state in states}), 8)
        self.assertNotIn('_live_limit', download._public_item(item))


class LiveQobuzQueueTests(QobuzParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_serial_start_expands_and_pause_resume_does_not_reset_target(self):
        self.item['_live_limit'] = parallel.LiveLimit(self.item, 1)
        seen = []
        opened = asyncio.Event()
        async def transfer(i, path):
            seen.append(i)
            if i == 0:
                download._set_paused(self.item, True)
                download.update_parallel_limit(4)
                await asyncio.sleep(.01)
                self.assertEqual(seen, [0])
                download._set_paused(self.item, False)
            if len(seen) == 4:
                opened.set()
            await asyncio.wait_for(opened.wait(), 1)
        with patch.object(download, '_active_item', self.item):
            await asyncio.wait_for(download._rip_qobuz_collection(self.media(12, transfer), self.item, self.cfg), 3)
        self.assertEqual(self.item['tracks_downloaded'], 12)
        self.assertEqual(self.item['peak_parallel_tracks'], 4)
        self.assertEqual(self.item['max_parallel_tracks'], 4)
