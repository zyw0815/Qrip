"""Bounded multi-track downloads and lifecycle isolation (#137)."""
import asyncio
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from apple_provider import AppleMusicProvider
import auth
import config_api
from streamrip.config import Config
from test_album_layout import song, album


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_and_api_expose_shared_serial_setting(self):
        cfg = Config.defaults(); cfg.session.downloads.max_connections = 1
        with patch.object(config_api, 'get_config', return_value=cfg):
            self.assertEqual((await config_api.get_config_all()).get('max_parallel_tracks'), 1)


class AppleParallelHarness:
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.provider = AppleMusicProvider(); self.provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        self.addAsyncCleanup(self.provider.close)

    async def run_download(self, limit, count=8, transfer=None, cancel=None):
        active = peak = 0
        async def fake(raw, directory, quality, options, item, pause, cancel, completed):
            nonlocal active, peak
            active += 1; peak = max(peak, active)
            try:
                await asyncio.sleep(.02)
                path = directory/'fake.m4a'; path.write_bytes(b'fixture')
                return path, {'codec': 'alac', 'sample_rate': 44100, 'bit_depth': 16, 'size': 7}, None
            finally: active -= 1
        rows = [song(str(i+1)) for i in range(count)]
        item = {'item_id': 'apple_music:album:20', 'source_id': '20', 'media_type': 'album', 'quality': 2}
        self.last_item = item
        with patch.object(self.provider, '_track_records', AsyncMock(return_value=(album(), rows))), \
                patch.object(self.provider, '_download_song', side_effect=transfer or fake):
            await self.provider.download_item(item, {'download_folder': str(self.root), 'max_parallel_tracks': limit},
                asyncio.Event(), cancel or asyncio.Event())
        return item, peak


class AppleParallelTests(AppleParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_each_limit_reaches_but_never_exceeds_selected_count(self):
        for limit in range(1, 6):
            with self.subTest(limit=limit):
                item, peak = await self.run_download(limit)
                self.assertEqual(peak, limit)
                self.assertEqual(len(item['files']), 8)
                self.assertEqual([row['id'] for row in item['files']], [str(i+1) for i in range(8)])


class ConfigPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_limit_roundtrips_and_corrupt_saved_values_fall_back(self):
        from pydantic import ValidationError
        with tempfile.TemporaryDirectory() as temp, patch.object(auth, '_QRIP_SETTINGS_PATH', str(Path(temp)/'settings.toml')):
            cfg = Config.defaults(); cfg.session.downloads.max_connections = 1
            for limit in range(1, 6):
                with patch.object(config_api, 'get_config', return_value=cfg):
                    await config_api.update_config(config_api.UpdateConfigRequest(key='max_parallel_tracks', value=limit))
                restored = Config.defaults(); auth._load_settings(restored)
                self.assertEqual(restored.session.downloads.max_connections, limit)
            for bad in (True, False, 0, 6, -1, '5', 2.5, 5.0, None):
                with self.subTest(bad=bad), self.assertRaises(ValidationError):
                    config_api.UpdateConfigRequest(key='max_parallel_tracks', value=bad)
            for text in ('6', '0', '-1', 'true', '2.5', '"5"'):
                Path(auth._QRIP_SETTINGS_PATH).write_text('[settings]\nmax_parallel_tracks = '+text+'\n')
                restored = Config.defaults(); auth._load_settings(restored)
                self.assertEqual(restored.session.downloads.max_connections, 1)

    async def test_actual_http_api_rejects_invalid_values_and_persists_valid_choice(self):
        import httpx
        from fastapi import FastAPI
        app = FastAPI(); app.include_router(config_api.router, prefix='/config')
        cfg = Config.defaults(); cfg.session.downloads.max_connections = 1
        with patch.object(config_api, 'get_config', return_value=cfg), patch.object(config_api, '_save_settings') as save:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost') as client:
                for invalid in (True, '3', 0, 6, 3.0):
                    response = await client.post('/config/update', json={'key': 'max_parallel_tracks', 'value': invalid})
                    self.assertEqual(response.status_code, 422)
                save.assert_not_called()
                response = await client.post('/config/update', json={'key': 'max_parallel_tracks', 'value': 5})
                self.assertEqual(response.status_code, 200)
                self.assertEqual((await client.get('/config/')).json()['max_parallel_tracks'], 5)
                save.assert_called_once_with(cfg)


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_five_limits_bound_workers_and_preserve_input_order(self):
        from parallel_downloads import bounded_map
        for limit in range(1, 6):
            active = peak = 0
            async def run(i):
                nonlocal active, peak
                active += 1; peak = max(peak, active)
                try: await asyncio.sleep(.002 * (6-i%5)); return i
                finally: active -= 1
            self.assertEqual(await bounded_map(range(17), run, limit), list(range(17)))
            self.assertEqual(peak, limit)
            self.assertEqual(active, 0)

    async def test_cancel_or_child_failure_drains_every_sibling_before_return(self):
        from parallel_downloads import bounded_map
        for cancelled in (True, False):
            active = 0; entered = asyncio.Event(); closed = []
            async def run(i):
                nonlocal active
                active += 1
                if active == 5: entered.set()
                try:
                    await entered.wait()
                    if i == 0 and not cancelled: raise ValueError('synthetic failure')
                    await asyncio.sleep(10)
                finally:
                    await asyncio.sleep(.005); active -= 1; closed.append(i)
            task = asyncio.create_task(bounded_map(range(20), run, 5))
            await entered.wait()
            if cancelled: task.cancel()
            with self.assertRaises(asyncio.CancelledError if cancelled else ValueError): await task
            self.assertEqual(active, 0)
            self.assertEqual(sorted(closed), list(range(5)))

    async def test_license_responses_are_track_local(self):
        from apple_music import AppleMusicBackend
        backend = AppleMusicBackend(Path(tempfile.gettempdir()))
        async def run(i):
            backend.last_license_status = {'http_status': 400+i}
            await asyncio.sleep(.005)
            return backend.last_license_status
        values = await asyncio.gather(*(run(i) for i in range(5)))
        self.assertEqual(values, [{'http_status': 400+i} for i in range(5)])


class AppleParallelLifecycleTests(AppleParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_retries_keep_each_tracks_diagnostic_and_attempt_count(self):
        from apple_music import AppleMusicError
        calls = {}; states = {}
        async def transfer(raw, directory, quality, options, item, pause, cancel, completed):
            ident = raw['id']; calls[ident] = calls.get(ident, 0)+1
            states.setdefault(ident, []).append(id(item))
            item['phase'] = 'tagging' if ident == '1' else 'downloading'
            await asyncio.sleep(.004)
            if ident == '1':
                item['_download_diagnostic'] = {'stage': 'tagging', 'attempt': calls[ident], 'reason': 'http',
                    'exceptions': [{'type': 'GamdlApiResponseError', 'http_status': 502}]}
                raise AppleMusicError('operation_failed', 'synthetic failure')
            if ident == '2' and calls[ident] == 1: raise OSError('transient fixture failure')
            path = directory/'file.m4a'; path.write_bytes(b'fixture')
            return path, {'codec':'alac', 'sample_rate':44100, 'bit_depth':16, 'size':7}, None
        with patch.object(self.provider, '_recovery_candidates_unlocked', AsyncMock(return_value=[])):
            try: await self.run_download(5, 5, transfer=transfer)
            except AppleMusicError as error: self.assertEqual(error.code, 'collection_incomplete')
            else: self.fail('Expected one failed track')
        self.assertEqual(self.last_item['failed_tracks'][0]['id'], '1')
        self.assertEqual(self.last_item['failed_tracks'][0]['diagnostic']['stage'], 'tagging')
        self.assertEqual(self.last_item['failed_tracks'][0]['diagnostic']['attempt'], 3)
        self.assertEqual(calls, {'1':3, '2':2, '3':1, '4':1, '5':1})
        self.assertEqual(len({values[0] for values in states.values()}), 5)
        self.assertTrue(all(len(set(values)) == 1 for values in states.values()))
        self.assertEqual(len(list(self.root.rglob('*.m4a'))), 4)
        self.assertFalse(list(self.root.glob('.qrip-apple-*')))

    async def test_cancelling_five_active_tracks_leaves_no_writers_or_published_files(self):
        active = 0; ready = asyncio.Event(); closed = []
        async def transfer(raw, directory, *args):
            nonlocal active
            active += 1
            if active == 5: ready.set()
            try:
                (directory/'partial').write_bytes(b'partial')
                await asyncio.sleep(10)
            finally:
                await asyncio.sleep(.005); active -= 1; closed.append(raw['id'])
        task = asyncio.create_task(self.run_download(5, 10, transfer=transfer))
        await ready.wait(); task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertEqual(active, 0); self.assertEqual(len(closed), 5)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_pause_stops_admitting_new_tracks_and_resumes_same_batch(self):
        from apple_provider import _gate
        pause = asyncio.Event(); cancel = asyncio.Event(); ready = asyncio.Event(); release = asyncio.Event()
        entered = []
        async def transfer(raw, directory, quality, options, state, p, c, completed):
            entered.append(raw['id'])
            if len(entered) == 5: ready.set()
            await release.wait(); await _gate(p, c, state)
            path = directory/'file.m4a'; path.write_bytes(b'fixture')
            return path, {'codec':'alac','sample_rate':44100,'bit_depth':16,'size':7},None
        rows = [song(str(i+1)) for i in range(10)]
        item = {'item_id':'apple_music:album:20','source_id':'20','media_type':'album','quality':2}
        with patch.object(self.provider,'_track_records',AsyncMock(return_value=(album(),rows))), \
                patch.object(self.provider,'_download_song',side_effect=transfer):
            task=asyncio.create_task(self.provider.download_item(item,{'download_folder':str(self.root),'max_parallel_tracks':5},pause,cancel))
            await ready.wait(); pause.set(); release.set(); await asyncio.sleep(.12)
            self.assertEqual(len(entered),5); self.assertEqual(item['speed'],'0')
            pause.clear(); await task
        self.assertEqual(len(item['files']),10)


class QobuzParallelHarness:
    async def asyncSetUp(self):
        import download
        self.d = download
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = Config.defaults(); self.cfg.session.downloads.max_connections = 5
        self.item = {'item_id':'fixture-parallel','media_type':'album','quality':4}
        download._cancel_events[self.item['item_id']] = asyncio.Event()
        download._pause_events[self.item['item_id']] = asyncio.Event()
        self.addCleanup(download._cancel_events.pop,self.item['item_id'],None)
        self.addCleanup(download._pause_events.pop,self.item['item_id'],None)

    def media(self, count, transfer, same_path=False):
        class Pending:
            async def resolve(pending):
                path = self.root/('same.flac' if same_path else f'{pending.index}.flac')
                async def rip(): await transfer(pending.index, path)
                return SimpleNamespace(download_path=str(path), _set_download_path=lambda: None, rip=rip)
        rows = []
        for i in range(count):
            pending = Pending(); pending.index = i; rows.append(pending)
        return SimpleNamespace(tracks=rows,preprocess=AsyncMock(),postprocess=AsyncMock())


class QobuzParallelTests(QobuzParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_each_limit_bounds_entire_lifecycle_and_setting_is_snapshotted(self):
        for limit in range(1,6):
            active = peak = 0
            async def transfer(i,path):
                nonlocal active, peak
                active += 1; peak=max(peak,active)
                self.cfg.session.downloads.max_connections=1  # Settings change during this task.
                try: await asyncio.sleep(.01); path.write_bytes(b'complete')
                finally: active -= 1
            self.cfg.session.downloads.max_connections=limit
            media=self.media(12,transfer)
            await self.d._rip_qobuz_collection(media,self.item,self.cfg)
            self.assertEqual(peak,limit); self.assertEqual(active,0)
            media.preprocess.assert_awaited_once(); media.postprocess.assert_awaited_once()

    async def test_duplicate_paths_are_serialized_through_tagging(self):
        active=peak=0
        async def transfer(i,path):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            try: await asyncio.sleep(.005);path.write_text(str(i))
            finally: active-=1
        await self.d._rip_qobuz_collection(self.media(9,transfer,True),self.item,self.cfg)
        self.assertEqual(peak,1)
        self.assertEqual((self.root/'same.flac').read_text(),'8')

    async def test_cancel_drains_children_and_no_next_track_is_started(self):
        ready=asyncio.Event(); active=0; started=[]
        async def transfer(i,path):
            nonlocal active
            active+=1;started.append(i)
            if active==5:ready.set()
            try:path.write_bytes(b'partial');await asyncio.sleep(10)
            finally:await asyncio.sleep(.005);active-=1
        task=asyncio.create_task(self.d._rip_qobuz_collection(self.media(20,transfer),self.item,self.cfg))
        await ready.wait(); self.d._cancel_events[self.item['item_id']].set(); task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(active,0);self.assertEqual(len(started),5)

    async def test_transfer_threads_are_joined_before_cancel_returns(self):
        import threading,time
        ready=threading.Event();closed=threading.Event()
        async def original(path,url,headers,callback):
            try:
                with open(path,'wb') as output:
                    ready.set()
                    while True:
                        output.write(b'x');callback(1);time.sleep(.003)
            finally:closed.set()
        self.d._active_item=self.item
        self.addCleanup(setattr,self.d,'_active_item',None)
        with patch.object(self.d,'_orig_fast_async_download',original):
            task=asyncio.create_task(self.d._patched_fast_async_download(str(self.root/'partial.mp3'),'http://localhost/fixture',{},lambda n:None))
            await asyncio.to_thread(ready.wait,2);task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertTrue(closed.is_set())
        size=(self.root/'partial.mp3').stat().st_size;await asyncio.sleep(.03)
        self.assertEqual((self.root/'partial.mp3').stat().st_size,size)


class SemaphoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_changing_limit_between_drained_batches_does_not_assert(self):
        from streamrip.media.semaphore import global_download_semaphore
        for limit in (1,5,2,1,4,3):
            cfg = Config.defaults().session.downloads
            cfg.concurrency = True; cfg.max_connections = limit
            sem = global_download_semaphore(cfg)
            active=peak=0
            async def transfer():
                nonlocal active,peak
                async with sem:
                    active+=1;peak=max(peak,active)
                    try:await asyncio.sleep(.003)
                    finally:active-=1
            await asyncio.gather(*(transfer() for _ in range(7)))
            self.assertEqual(peak,limit)


class RepeatedCancelTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_parent_cancellation_cannot_interrupt_child_cleanup(self):
        from parallel_downloads import bounded_map
        started=asyncio.Event();closing=asyncio.Event();closed=[]
        async def run(i):
            started.set()
            try:await asyncio.sleep(10)
            finally:
                closing.set();await asyncio.sleep(.03);closed.append(i)
        task=asyncio.create_task(bounded_map(range(5),run,5))
        await started.wait();task.cancel();await closing.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(sorted(closed),list(range(5)))


class AggregateProgressTests(AppleParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_progress_adds_active_tracks_without_last_track_overwriting_totals(self):
        ready=asyncio.Event();release=asyncio.Event();entered=0
        async def transfer(raw,directory,quality,options,state,pause,cancel,completed):
            nonlocal entered
            state.update(phase='downloading',downloaded=1,progress_percent=50,speed='2')
            entered+=1
            if entered==5:ready.set()
            await release.wait()
            path=directory/'file.m4a';path.write_bytes(b'fixture')
            return path,{'codec':'alac','sample_rate':44100,'bit_depth':16,'size':7},None
        task=asyncio.create_task(self.run_download(5,5,transfer=transfer))
        await ready.wait();await asyncio.sleep(.12)
        self.assertEqual(self.last_item['downloaded'],5)
        self.assertEqual(float(self.last_item['speed']),10)
        self.assertEqual(self.last_item['progress_percent'],50)
        self.assertEqual(self.last_item['active_track_count'],5)
        release.set();item,_=await task
        self.assertEqual(item['active_track_count'],0)
        self.assertEqual(item['tracks_downloaded'],5)


class QobuzThreadPauseTests(QobuzParallelHarness, unittest.IsolatedAsyncioTestCase):
    async def test_pausing_all_five_writers_then_cancelling_joins_them(self):
        import threading,time
        opened=0;closed=0;lock=threading.Lock();ready=threading.Event()
        async def original(path,url,headers,callback):
            nonlocal opened,closed
            try:
                with open(path,'wb') as output:
                    with lock:
                        opened+=1
                        if opened==5:ready.set()
                    while True:
                        output.write(b'x');output.flush();callback(1);time.sleep(.003)
            finally:
                with lock:closed+=1
        async def transfer(i,path):
            await self.d._patched_fast_async_download(str(path),'http://localhost/fixture',{},lambda n:None)
        self.d._active_item=self.item;self.addCleanup(setattr,self.d,'_active_item',None)
        with patch.object(self.d,'_orig_fast_async_download',original):
            task=asyncio.create_task(self.d._rip_qobuz_collection(self.media(12,transfer),self.item,self.cfg))
            self.assertTrue(await asyncio.to_thread(ready.wait,2))
            self.d._pause_events[self.item['item_id']].set();await asyncio.sleep(.05)
            sizes={p:p.stat().st_size for p in self.root.iterdir()};await asyncio.sleep(.05)
            self.assertEqual({p:p.stat().st_size for p in self.root.iterdir()},sizes)
            self.d._cancel_events[self.item['item_id']].set();task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(opened,5);self.assertEqual(closed,5)
        self.d._cleanup_partial(self.item)
        self.assertEqual(list(self.root.iterdir()),[])


class ArtworkIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_five_same_album_playlist_covers_have_independent_writers(self):
        from streamrip.metadata import Covers
        from streamrip.media.artwork import download_artwork
        active=peak=0;written=[]
        async def transfer(downloadable,path,callback):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            written.append(path)
            try:
                await asyncio.sleep(.01);Path(path).write_bytes(b'fixture-jpeg')
            finally:active-=1
        with tempfile.TemporaryDirectory() as root:
            config=Config.defaults().session.artwork;config.embed=True;config.save_artwork=False;config.embed_max_width=-1
            covers=[Covers.from_qobuz({'image':{'large':'https://example.invalid/shared.jpg',
                'small':'https://example.invalid/shared.jpg','thumbnail':'https://example.invalid/shared.jpg'}}) for _ in range(5)]
            with patch('streamrip.client.BasicDownloadable.download',new=transfer):
                results=await asyncio.gather(*(download_artwork(SimpleNamespace(headers={}),root,cover,config,True) for cover in covers))
            self.assertEqual(peak,5);self.assertEqual(len(set(written)),5)
            self.assertEqual(len({result[0] for result in results}),5)
            self.assertTrue(all(Path(result[0]).read_bytes()==b'fixture-jpeg' for result in results))
