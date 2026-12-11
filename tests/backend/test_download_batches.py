"""Batch control uses the real queue, routes, cancellation and worker (#139)."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
import httpx
import auth
import apple_integration
from apple_provider import _gate
import download as d
from streamrip.config import Config


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patches = ExitStack(); self.addCleanup(self.patches.close)
        for field, value in {'_batches': {}, '_download_queue': [], '_downloading': {}, '_completed': [], '_failed': [],
                             '_pause_events': {}, '_cancel_events': {}, '_item_gen': {}, '_rip_tasks': {},
                             '_queue_lock': asyncio.Lock(), '_batch_control_lock': asyncio.Lock(), '_retry_lock': asyncio.Lock(),
                             '_active_item': None}.items():
            self.patches.enter_context(patch.object(d, field, value))
        self.cfg = Config.defaults()
        self.cfg.session.qobuz.quality = 4
        self.patches.enter_context(patch.object(d, 'get_config', return_value=self.cfg))
        self.patches.enter_context(patch.object(d, 'start_worker'))
        self.patches.enter_context(patch.object(d, '_recovery_context_signature', return_value='context'))
        self.patches.enter_context(patch.object(d, '_completed_snapshot'))
        self.patches.enter_context(patch.object(auth, 'apple_settings', return_value={'apple_quality': 2, 'apple_flac': False}))
        self.provider = SimpleNamespace(status=lambda: {'authenticated': True}, download_item=AsyncMock())
        self.patches.enter_context(patch.object(apple_integration, 'get_provider', return_value=self.provider))

    async def batch(self, ids=('1', '2'), source='qobuz', title='Artist'):
        result = await d.add_album_batch(d.AlbumBatchRequest(source=source, item_ids=list(ids), title=title))
        return result['batch_id']

    def items(self, batch):
        return [item for item in d._visible_items() if item.get('batch_id') == batch]

    def fail(self, item):
        d._record_failure(item, [])

    async def until(self, predicate):
        async def wait():
            while not predicate(): await asyncio.sleep(.01)
        await asyncio.wait_for(wait(), 3)

    def worker(self):
        task = asyncio.create_task(d._download_worker())
        async def stop():
            task.cancel(); await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(stop)
        return task

    async def test_duplicate_skips_do_not_move_existing_run_and_all_skipped_has_no_batch(self):
        first = await self.batch()
        result = await d.add_album_batch(d.AlbumBatchRequest(source='qobuz', item_ids=['1', '3', '3']))
        self.assertEqual([x['status'] for x in result['results']], ['already_queued', 'queued', 'already_queued'])
        self.assertEqual(d._download_queue[0]['batch_id'], first)
        self.assertEqual([i['source_id'] for i in self.items(result['batch_id'])], ['3'])
        skipped = await d.add_album_batch(d.AlbumBatchRequest(source='qobuz', item_ids=['1', '3']))
        self.assertIsNone(skipped['batch_id']); self.assertEqual(len(d._batches), 2)

    async def test_all_add_failures_do_not_leave_empty_batch(self):
        self.provider.status = lambda: {'authenticated': False}
        result = await d.add_album_batch(d.AlbumBatchRequest(source='apple_music', item_ids=['1', '2']))
        self.assertIsNone(result['batch_id']); self.assertFalse(d._batches)
        self.assertEqual([x['code'] for x in result['results']], ['not_authenticated'] * 2)

    async def test_pause_resume_isolated_and_preserves_individual_pause(self):
        batch = await self.batch(); other = await self.batch(('3',))
        first, second = self.items(batch)
        d._downloading[first['item_id']] = first; first['status'] = 'downloading'
        await d.pause_download(first['item_id'])
        await d.control_batch(batch, 'pause')
        self.assertTrue(all(i['paused'] for i in self.items(batch)))
        self.assertFalse(self.items(other)[0]['paused'])
        await d.control_batch(batch, 'resume')
        self.assertTrue(first['paused']); self.assertFalse(second['paused'])
        self.assertFalse(second['batch_paused'])
        await d.resume_download(first['item_id']); self.assertFalse(first['paused'])

    async def test_individual_resume_cannot_bypass_batch_pause(self):
        batch = await self.batch()
        await d.control_batch(batch, 'pause')
        item = self.items(batch)[0]
        self.assertEqual((await d.resume_download(item['item_id']))['status'], 'paused')
        self.assertTrue(d._pause_events[item['item_id']].is_set())

    async def test_status_deduplicates_active_and_tracks_terminal_counts_and_clear(self):
        batch = await self.batch(('1', '2', '3', '4'))
        a, b, c, e = self.items(batch)
        a['status'] = 'downloading'; d._downloading[a['item_id']] = a
        b['status'] = 'completed'; d._completed.append(b)
        self.fail(c)
        await d.cancel_download(e['item_id'])
        status = await d.download_status(); summary = status['batches'][0]
        self.assertEqual(tuple(summary[k] for k in ('downloading', 'queued', 'completed', 'failed', 'cancelled')), (1, 0, 1, 1, 1))
        self.assertNotIn('_generation', str(status))
        d._downloading.clear(); a['status'] = 'cancelled'; d._failed.clear()
        await d.clear_completed(d.ClearCompletedRequest())
        self.assertFalse((await d.download_status())['batches']); self.assertFalse(d._batches)

    async def test_cancel_leaves_completed_files_failed_records_and_other_batch(self):
        batch = await self.batch(('1', '2', '3', '4'))
        other = await self.batch(('5',))
        a, b, c, e = self.items(batch)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'finished.flac'; path.write_bytes(b'kept')
            b.update(status='completed', written_files=[str(path)]); d._completed.append(b)
            self.fail(c)
            response = await d.control_batch(batch, 'cancel')
            self.assertEqual(response, {'status': 'cancelled', 'cancelled': 2, 'finishing': 0})
            self.assertEqual(path.read_bytes(), b'kept')
        self.assertIn(c, d._failed); self.assertEqual(self.items(other)[0]['status'], 'queued')
        self.assertEqual((await d.control_batch(batch, 'cancel'))['cancelled'], 0)
        self.assertEqual(d._batches[batch]['cancelled'], 2)

    async def test_publication_wins_over_cancel_and_reports_finishing(self):
        batch = await self.batch(('1', '2'), 'apple_music')
        first, second = self.items(batch)
        first.update(status='downloading', publication_complete=True); d._downloading[first['item_id']] = first
        result = await d.control_batch(batch, 'cancel')
        self.assertEqual((result['cancelled'], result['finishing']), (1, 1))
        self.assertFalse(d._cancel_events[first['item_id']].is_set())
        self.assertEqual(first['status'], 'downloading')

    async def test_cancel_expected_identity_does_not_cancel_requeued_run(self):
        old_batch = await self.batch(('1',))
        old = self.items(old_batch)[0]
        await d.cancel_download('1')
        new_batch = await self.batch(('1',))
        self.assertNotEqual(old['_generation'], self.items(new_batch)[0]['_generation'])
        self.assertEqual((await d._cancel_download('1', expected=old))['status'], 'not_found')
        self.assertFalse(d._cancel_events['1'].is_set())
        self.assertEqual(self.items(new_batch)[0]['status'], 'queued')

    async def test_pause_old_batch_does_not_touch_new_run_of_same_id(self):
        old_batch = await self.batch(('1',))
        old = self.items(old_batch)[0]; self.fail(old)
        new_batch = await self.batch(('1',))
        await d.control_batch(old_batch, 'pause')
        self.assertFalse(d._pause_events['1'].is_set())
        await d.control_batch(old_batch, 'cancel')
        self.assertEqual(self.items(new_batch)[0]['status'], 'queued')

    async def test_retry_only_own_failed_items_preserves_quality_context_and_batch(self):
        batch = await self.batch(('1', '2')); other = await self.batch(('3',))
        first, second = self.items(batch); third = self.items(other)[0]
        first['quality'] = 1; first['_recovery_context'] = {'key': {'candidate': {'_profile': 1}}}
        self.fail(first); self.fail(third)
        self.cfg.session.qobuz.quality = 4
        await d.control_batch(batch, 'pause')
        result = await d.control_batch(batch, 'retry')
        self.assertEqual([x['status'] for x in result['results']], ['queued'])
        retry = next(i for i in self.items(batch) if i['source_id'] == '1')
        self.assertEqual(retry['quality'], 1); self.assertTrue(retry['paused'])
        self.assertEqual(retry['_recovery_context'], first['_recovery_context'])
        self.assertIsNot(retry['_recovery_context'], first['_recovery_context'])
        self.assertEqual(d._failed, [third]); self.assertEqual(second['status'], 'queued')

    async def test_apple_retry_preserves_flac_ceiling_and_source_raw_id(self):
        batch = await self.batch(('123',), 'apple_music'); old = self.items(batch)[0]
        old.update(quality=0, _apple_flac=True); self.fail(old)
        result = await d.control_batch(batch, 'retry')
        self.assertEqual(result['results'][0]['status'], 'queued')
        new = self.items(batch)[0]
        self.assertEqual((new['item_id'], new['quality'], new['_apple_flac']), ('apple_music:album:123', 0, True))

    async def test_retry_failure_is_retained_and_report_contains_no_private_error(self):
        batch = await self.batch(('1', '2'), 'apple_music')
        for item in self.items(batch): self.fail(item)
        with patch.object(d, '_add_to_queue', AsyncMock(side_effect=[RuntimeError('private signed url'), {'status': 'queued'}])):
            result = await d.control_batch(batch, 'retry')
        self.assertEqual([x['status'] for x in result['results']], ['failed', 'queued'])
        self.assertEqual(len(d._failed), 1); self.assertNotIn('private', str(result))

    async def test_retry_skips_existing_other_batch_without_deleting_failure(self):
        batch = await self.batch(('1',)); old = self.items(batch)[0]; self.fail(old)
        other = await self.batch(('1',))
        result = await d.control_batch(batch, 'retry')
        self.assertEqual(result['results'][0]['status'], 'already_queued')
        self.assertEqual(d._failed, [old]); self.assertEqual(len(self.items(other)), 1)

    async def test_concurrent_retry_and_single_retry_enqueue_once(self):
        batch = await self.batch(('1', '2'))
        rows = self.items(batch)
        for row in rows: self.fail(row)
        await asyncio.gather(d.control_batch(batch, 'retry'), d.control_batch(batch, 'retry'), d.retry_download(rows[0]['failure_id']))
        self.assertFalse(d._failed)
        queued = [x for x in self.items(batch) if x['status'] == 'queued']
        self.assertEqual(len(queued), 2)
        self.assertEqual([x['_generation'] for x in queued], [2, 2])

    async def test_routes_reject_missing_batch_invalid_action_and_oversized_title(self):
        app = FastAPI(); app.include_router(d.router, prefix='/download')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            self.assertEqual((await client.post('/download/batch/missing/pause')).status_code, 404)
            self.assertEqual((await client.post('/download/batch/missing/delete')).status_code, 422)
            self.assertEqual((await client.post('/download/batch', json={'source':'qobuz', 'item_ids':['1'], 'title':'x'*201})).status_code, 422)
            batch = (await client.post('/download/batch', json={'source':'qobuz', 'item_ids':['1','2'], 'title':'Artist'})).json()['batch_id']
            self.assertEqual((await client.post(f'/download/batch/{batch}/pause')).status_code, 200)
            result = (await client.get('/download/status')).json()
            self.assertEqual(len(result['queue']), 2); self.assertTrue(result['batches'][0]['paused'])

    async def test_worker_skips_queued_paused_batch_and_resume_starts_it(self):
        batch = await self.batch(('1', '2'), 'apple_music'); other = await self.batch(('3',), 'apple_music')
        await d.control_batch(batch, 'pause')
        order = []
        async def perform(item, options, pause, cancel): order.append(item['source_id'])
        self.provider.download_item = perform
        self.worker()
        await self.until(lambda: len(d._completed) == 1)
        self.assertEqual(order, ['3']); self.assertEqual(len(self.items(batch)), 2)
        await d.control_batch(batch, 'resume')
        await self.until(lambda: len(d._completed) == 3)
        self.assertEqual(order, ['3', '1', '2'])

    async def test_worker_active_batch_pause_resume_and_cancel_unwinds_without_failure(self):
        batch = await self.batch(('1', '2'), 'apple_music'); other = await self.batch(('3',), 'apple_music')
        ticks = []; hold = asyncio.Event()
        async def perform(item, options, pause, cancel):
            if item['source_id'] != '1': return
            while not hold.is_set():
                await _gate(pause, cancel, item)
                ticks.append(1); await asyncio.sleep(.01)
        self.provider.download_item = perform
        self.worker(); await self.until(lambda: len(ticks) >= 2)
        await d.control_batch(batch, 'pause')
        await asyncio.sleep(.05); frozen = len(ticks); await asyncio.sleep(.08)
        self.assertEqual(len(ticks), frozen)
        await d.control_batch(batch, 'resume'); await self.until(lambda: len(ticks) > frozen)
        await d.control_batch(batch, 'pause')
        result = await d.control_batch(batch, 'cancel')
        self.assertEqual(result['cancelled'], 2)
        await self.until(lambda: len(d._completed) == 1)
        self.assertEqual(d._completed[0]['batch_id'], other); self.assertFalse(d._failed)

    async def test_old_cleanup_cannot_delete_new_generation_after_cancel(self):
        batch = await self.batch(('1',)); old = self.items(batch)[0]
        event = d._cancel_events['1']; generation = old['_generation']
        await d.control_batch(batch, 'cancel'); await self.batch(('1',))
        with patch.object(d, '_cleanup_partial') as cleanup:
            await d._sweep_cancelled(old, event, generation)
            cleanup.assert_not_called()

    async def test_qobuz_worker_skips_paused_and_uses_original_quality_on_resume(self):
        batch = await self.batch(('1', '2')); other = await self.batch(('3',))
        await d.control_batch(batch, 'pause')
        order = []
        def pending(ident, client, cfg, db):
            async def rip(): order.append((ident, cfg.session.qobuz.quality))
            return SimpleNamespace(resolve=AsyncMock(return_value=SimpleNamespace(
                meta=SimpleNamespace(album='Album', albumartist='Artist'), rip=rip)))
        with patch.object(d, 'QobuzClient', return_value=SimpleNamespace(login=AsyncMock())), \
             patch.object(d, 'PendingAlbum', side_effect=pending), patch.object(d, '_bind_qobuz_occurrences'), patch.object(d, '_estimate_size', AsyncMock(return_value=0)), \
             patch.object(d, '_fetch_expected_durations', AsyncMock(return_value={})), patch.object(d, '_verify_item', return_value=[]), \
             patch.object(d, '_require_complete_collection'), patch.object(d, '_qobuz_completed_files'), \
             patch.object(d, 'close_client', AsyncMock()), patch.object(d, 'remove_artwork_tempdirs'):
            worker = self.worker()
            try:
                await self.until(lambda: len(d._completed) == 1)
                self.assertEqual(order, [('3', 4)])
                self.cfg.session.qobuz.quality = 1
                await d.control_batch(batch, 'resume')
                await self.until(lambda: len(d._completed) == 3)
                self.assertEqual(order, [('3', 4), ('1', 4), ('2', 4)])
            finally:
                worker.cancel(); await asyncio.gather(worker, return_exceptions=True)

    async def test_cancel_freezes_queued_members_during_qobuz_cleanup_delay(self):
        batch = await self.batch(('1', '2', '3'))
        other = await self.batch(('4',), 'apple_music')
        first = self.items(batch)[0]; first['status'] = 'downloading'; d._downloading['1'] = first
        order = []
        async def perform(item, *args): order.append(item['source_id'])
        self.provider.download_item = perform
        with patch.object(d, '_sweep_cancelled', AsyncMock()):
            cancel = asyncio.create_task(d.control_batch(batch, 'cancel'))
            await self.until(lambda: first['status'] == 'cancelled')
            self.worker()
            await self.until(lambda: len(d._completed) == 1)
            self.assertEqual(order, ['4'])
            result = await cancel
        self.assertEqual(result['cancelled'], 3)
        self.assertFalse([i for i in self.items(batch) if i['status'] == 'queued'])

    async def test_pause_rechecks_members_after_waiting_for_queue_lock(self):
        batch = await self.batch(('1',))
        await d._queue_lock.acquire()
        control = asyncio.create_task(d.control_batch(batch, 'pause'))
        await asyncio.sleep(.01)
        old = d._download_queue.pop(); old['status'] = 'cancelled'
        # Simulate a replacement run while the controller waits for the lock.
        new = {**old, 'status': 'queued', 'batch_id': 'other', '_generation': 2, 'paused': False}
        d._download_queue.append(new)
        d._queue_lock.release()
        self.assertEqual((await control)['affected'], 0)
        self.assertFalse(d._pause_events['1'].is_set())

    async def test_summary_order_stays_in_creation_order_when_tasks_finish(self):
        first = await self.batch(('1',)); second = await self.batch(('2',))
        old = self.items(first)[0]; old['status'] = 'completed'; d._completed.append(old)
        self.assertEqual([row['batch_id'] for row in (await d.download_status())['batches']], [first, second])
