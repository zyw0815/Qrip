"""Whole-queue controls cover artist selections and independent tasks (#139)."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx
import auth
import apple_integration
from apple_provider import _gate
import download as d
from streamrip.config import Config


class QueueControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patches = ExitStack(); self.addCleanup(self.patches.close)
        for field, value in {'_download_queue': [], '_downloading': {}, '_completed': [], '_failed': [],
                             '_pause_events': {}, '_cancel_events': {}, '_item_gen': {}, '_rip_tasks': {},
                             '_queue_lock': asyncio.Lock(), '_control_lock': asyncio.Lock(), '_retry_lock': asyncio.Lock(),
                             '_active_item': None, '_recovery_offers': {}}.items():
            self.patches.enter_context(patch.object(d, field, value))
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.cfg = Config.defaults(); self.cfg.session.qobuz.quality = 4
        self.cfg.session.downloads.folder = self.tmp.name
        self.patches.enter_context(patch.object(d, 'get_config', return_value=self.cfg))
        self.patches.enter_context(patch.object(d, 'start_worker'))
        self.patches.enter_context(patch.object(d, '_recovery_context_signature', return_value='context'))
        self.patches.enter_context(patch.object(d, '_completed_snapshot'))
        self.patches.enter_context(patch.object(auth, 'apple_settings', return_value={'apple_quality': 2, 'apple_flac': False}))
        self.provider = SimpleNamespace(status=lambda: {'authenticated': True}, download_item=AsyncMock())
        self.patches.enter_context(patch.object(apple_integration, 'get_provider', return_value=self.provider))

    async def add(self, ident='1', source='qobuz', media_type='track'):
        await d.add_to_queue(d.DownloadRequest(item_id=ident, source=source, media_type=media_type))
        return d._download_queue[-1]

    def record_failure(self, item):
        d._record_failure(item, [])

    async def until(self, predicate):
        async def wait():
            while not predicate(): await asyncio.sleep(.01)
        await asyncio.wait_for(wait(), 4)

    def worker(self):
        task = asyncio.create_task(d._download_worker())
        async def stop():
            task.cancel(); await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(stop)
        return task

    async def test_repeated_local_502_holds_only_queued_apple_and_preserves_manual_pause(self):
        import apple_session_lifecycle as lifecycle
        events = lifecycle.Recorder()
        self.patches.enter_context(patch.object(lifecycle, 'get_recorder', return_value=events))
        probe = self.patches.enter_context(patch.object(apple_integration, 'wrapper_request', new=AsyncMock(
            return_value=(200, {'state': 'authenticated', 'operations': 3, 'secret': 'DO_NOT_EXPORT'}))))
        rows = [await self.add(str(n), 'apple_music') for n in range(5)]
        await d.pause_download(rows[3]['item_id'])
        other = await self.add('700')
        # Let the worker reach Qobuz, but never use a real network client.
        self.patches.enter_context(patch.object(d, 'QobuzClient', side_effect=RuntimeError('qobuz tested')))
        def fail(item, *_):
            if item in rows[:2]:
                item['failure_diagnostic'] = {'stage': 'transfer', 'attempt': 3, 'exceptions': [
                    {'type': 'GamdlApiResponseError', 'service': 'wrapper', 'operation': 'wrapper_context', 'http_status': 502}]}
                raise RuntimeError('DO_NOT_EXPORT')
        self.provider.download_item.side_effect = fail
        self.worker()
        await self.until(lambda: other['status'] == 'failed')
        self.assertEqual([i['status'] for i in rows], ['failed', 'failed', 'queued', 'queued', 'queued'])
        self.assertEqual([bool(i.get('service_hold')) for i in rows[2:]], [True, False, True])
        self.assertTrue(all(i['paused'] for i in rows[2:]))
        probe.assert_awaited_once()
        self.assertEqual(probe.await_args.args, ('GET', '/session'))
        event = next(e for e in events.snapshot()['events'] if e['event'] == 'service_health_checked')
        self.assertEqual((event['session_state'], event['operations'], event['health_result']), ('authenticated', 3, 'busy'))
        self.assertNotIn('DO_NOT_EXPORT', str(events.snapshot()))
        extra = await self.add('6', 'apple_music')
        self.assertTrue(extra['service_hold'])
        apple_integration.ensure_idle(restoring=True)
        await d.cancel_download(rows[4]['item_id'])
        # One explicit retry can test the connection without draining the queue.
        self.provider.download_item.side_effect = None
        await d.retry_download(rows[1]['failure_id'])
        await self.until(lambda: len(d._completed) == 1)
        self.assertEqual(d._completed[0]['source_id'], rows[1]['source_id'])
        self.assertTrue(rows[2]['service_hold'])
        app = FastAPI()
        app.include_router(d.router, prefix='/download')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://local') as client:
            value = (await client.get('/download/status')).json()
            self.assertEqual(sum(bool(q.get('service_hold')) for q in value['queue']), 2)
            result = await client.post('/download/resume-apple-queue')
            self.assertEqual(result.json()['affected'], 2)
        await self.until(lambda: len(d._completed) == 3)
        self.assertEqual(d._completed[1:], [rows[2], extra])
        self.assertTrue(rows[3]['paused'])
        self.assertEqual(rows[4]['status'], 'cancelled')

    async def test_explicitly_expired_probe_requires_recovery_before_resume(self):
        from apple_provider import AppleMusicProvider
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        self.addAsyncCleanup(provider.close)
        self.patches.enter_context(patch.object(apple_integration, 'get_provider', return_value=provider))
        self.patches.enter_context(patch.object(apple_integration.session_diagnostics, '_last', None))
        self.patches.enter_context(patch.object(apple_integration, 'wrapper_request',
            new=AsyncMock(return_value=(200, {'state': 'expired'}))))
        async def fail(item, *_):
            item['failure_diagnostic'] = {'stage': 'transfer', 'exceptions': [{'type': 'GamdlApiResponseError',
                'service': 'wrapper', 'operation': 'wrapper_context', 'http_status': 502}]}
            raise RuntimeError('fixture')
        self.patches.enter_context(patch.object(provider, 'download_item', side_effect=fail))
        rows = [await self.add(str(i), 'apple_music') for i in range(3)]
        self.worker()
        await self.until(lambda: len(d._failed) == 2 and not d._downloading)
        self.assertTrue(provider.status()['session_recovery_required'])
        self.assertFalse(provider.status()['authenticated'])
        self.assertEqual(rows[1]['service_health'], 'expired')
        with self.assertRaises(apple_integration.HTTPException):
            await d.resume_apple_queue()
        self.assertTrue(rows[2]['service_hold'])
        apple_integration.ensure_idle(restoring=True)
        await d.control_downloads('pause')
        apple_integration.ensure_idle(restoring=True)
        with self.assertRaises(apple_integration.HTTPException):
            await d.control_downloads('resume')
        self.assertTrue(rows[2]['paused'])

    async def test_service_hold_is_not_a_login_or_logout_permission(self):
        row = await self.add('10', 'apple_music')
        row.update(paused=True, service_hold=True)
        apple_integration.ensure_idle(restoring=True)
        with self.assertRaises(apple_integration.HTTPException):
            apple_integration.ensure_idle()
        async with apple_integration._session_lock:
            with self.assertRaises(apple_integration.HTTPException):
                await d.resume_apple_queue()
            with self.assertRaises(apple_integration.HTTPException):
                await d.resume_download(row['item_id'])
            with self.assertRaises(apple_integration.HTTPException):
                await d.control_downloads('resume')
        self.assertTrue(row['paused'])
        await d.control_downloads('cancel')
        self.assertFalse(d._pending_items())
        self.assertFalse((await self.add('11', 'apple_music')).get('paused'))


    async def test_live_http_update_current_collection_then_handoff_and_redacted_failure_history(self):
        import config_api
        import download_history
        from parallel_downloads import bounded_map

        self.cfg.session.downloads.max_connections = 1
        self.patches.enter_context(patch.object(config_api, 'get_config', return_value=self.cfg))
        self.patches.enter_context(patch.object(auth, '_QRIP_SETTINGS_PATH', str(Path(self.tmp.name) / 'settings.toml')))
        self.patches.enter_context(patch.object(download_history, '_path', return_value=Path(self.tmp.name) / 'history.json'))
        app = FastAPI()
        app.include_router(d.router, prefix='/download')
        app.include_router(config_api.router, prefix='/config')
        admitted = []
        release = asyncio.Event()
        next_task = []

        async def fixture(item, options, pause, cancel):
            if item['media_type'] == 'track':
                next_task.append(item['max_parallel_tracks'])
                return
            async def handle(i):
                admitted.append(i)
                await release.wait()
                if i == 0:
                    download_history.remember_error(item, {'stage':'transfer', 'reason':'http', 'attempt':3,
                        'exceptions':[{'service':'wrapper', 'operation':'wrapper_context', 'http_status':502,
                            'message':'secret', 'headers':'secret'}]})
            await bounded_map(range(8), handle, item['_live_limit'])
            raise RuntimeError('secret')

        self.provider.download_item.side_effect = fixture
        first = await self.add('15', 'apple_music', 'album')
        await self.add('16', 'apple_music', 'track')
        self.worker()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            await self.until(lambda: len(admitted) == 1)
            response = await client.post('/config/update', json={'key':'max_parallel_tracks','value':4})
            self.assertEqual(response.status_code, 200)
            await self.until(lambda: len(admitted) == 4)
            active = (await client.get('/download/status')).json()['downloading'][0]
            self.assertEqual((active['initial_parallel_tracks'], active['max_parallel_tracks']), (1, 4))
            self.assertNotIn('_live_limit', active)
            self.assertEqual(next_task, [])
            release.set()
            await self.until(lambda: len(d._completed) == len(d._failed) == 1)
            self.assertEqual(next_task, [1])
            self.assertEqual(admitted, list(range(8)))
            self.assertNotIn('_live_limit', first)
            history = await client.get('/download/failure-history')
            self.assertNotIn('secret', history.text)
            report, = history.json()['records']
            self.assertEqual(report['peak'], 4)
            self.assertEqual(report['errors'][0]['active'], 4)
            self.assertEqual(report['errors'][0]['service_status'], 'http_error')
            self.assertEqual(report['errors'][0]['operation'], 'wrapper_context')
            self.assertEqual(report, (await client.get('/download/status')).json()['failed'][0]['failure_context'])


    async def test_artist_batch_and_independent_submissions_share_one_flat_queue(self):
        result = await d.add_album_batch(d.AlbumBatchRequest(source='qobuz', item_ids=['1', '2', '1']))
        await self.add('3', 'apple_music')
        self.assertEqual(set(result), {'results'})
        self.assertEqual([x['status'] for x in result['results']], ['queued', 'queued', 'already_queued'])
        status = await d.download_status()
        self.assertNotIn('batches', status)
        self.assertEqual(len(status['queue']), 3)
        self.assertFalse(any('batch_id' in row for row in status['queue']))

    async def test_pause_all_covers_both_sources_active_artist_and_independent_tasks(self):
        await d.add_album_batch(d.AlbumBatchRequest(source='qobuz', item_ids=['1', '2']))
        await self.add('3', 'apple_music'); await self.add('4')
        first = d._download_queue[0]; first['status'] = 'downloading'; d._downloading['1'] = first
        result = await d.control_downloads('pause')
        self.assertEqual(result, {'status': 'paused', 'affected': 4})
        self.assertTrue(all(item['paused'] for item in d._pending_items()))
        self.assertTrue(all(event.is_set() for event in d._pause_events.values()))

    async def test_global_resume_also_resumes_individually_paused_tasks(self):
        a = await self.add('1'); b = await self.add('2', 'apple_music')
        await d.pause_download(a['item_id']); await d.control_downloads('pause')
        self.assertEqual((await d.control_downloads('resume'))['affected'], 2)
        self.assertFalse(a['paused']); self.assertFalse(b['paused'])
        self.assertFalse(any(event.is_set() for event in d._pause_events.values()))

    async def test_individual_resume_after_stop_all_does_not_start_other_tasks(self):
        a = await self.add('1'); b = await self.add('2')
        await d.control_downloads('pause'); await d.resume_download(a['item_id'])
        self.assertFalse(a['paused']); self.assertTrue(b['paused'])

    async def test_new_submission_after_stop_is_a_new_user_action(self):
        a = await self.add('1'); await d.control_downloads('pause')
        b = await self.add('2')
        self.assertTrue(a['paused']); self.assertFalse(b.get('paused', False))
        self.assertFalse(d._pause_events['2'].is_set())

    async def test_paused_queue_stays_visible_and_private_flags_are_not_exposed(self):
        row = await self.add('1'); await d.control_downloads('pause')
        row['_cancel_pending'] = True
        status = await d.download_status()
        self.assertTrue(status['queue'][0]['paused'])
        self.assertNotIn('_cancel_pending', str(status)); self.assertNotIn('_generation', str(status))

    async def test_empty_controls_are_safe_noops(self):
        for action in ['pause', 'resume', 'cancel', 'retry']:
            result = await d.control_downloads(action)
            self.assertNotIn('error', result)
        self.assertEqual((await d.control_downloads('retry'))['results'], [])
        self.assertEqual((await d.control_downloads('cancel'))['cancelled'], 0)

    async def test_cancel_all_removes_failures_but_keeps_completed_files_and_records(self):
        a = await self.add('1'); b = await self.add('2', 'apple_music'); c = await self.add('3'); e = await self.add('4')
        path = Path(self.tmp.name)/'finished.flac'; path.write_bytes(b'kept')
        c.update(status='completed', written_files=[str(path)]); d._completed.append(c)
        self.record_failure(e)
        response = await d.control_downloads('cancel')
        self.assertEqual(response, {'status': 'cancelled', 'cancelled': 2, 'finishing': 0,
                                    'failed_deleted': 1, 'failed_retained': 0})
        self.assertEqual(path.read_bytes(), b'kept'); self.assertEqual(d._completed, [c])
        self.assertFalse(d._failed)
        self.assertFalse(d._pending_items())
        self.assertEqual((await d.control_downloads('cancel'))['cancelled'], 0)

    async def test_delete_all_http_with_only_failures_from_both_sources(self):
        for source in ('apple_music', 'qobuz'):
            self.record_failure(await self.add('1', source))
        app = FastAPI(); app.include_router(d.router, prefix='/download')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/download/control/cancel')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {'status': 'cancelled', 'cancelled': 0, 'finishing': 0,
                                               'failed_deleted': 2, 'failed_retained': 0})
            self.assertEqual((await client.get('/download/status')).json()['failed'], [])
            self.assertEqual((await client.post('/download/control/cancel')).json()['failed_deleted'], 0)
            self.assertEqual((await client.post('/download/control/retry')).json()['results'], [])

    async def test_delete_all_protects_good_and_replaced_files_and_can_retry_partial_cleanup(self):
        good, bad, replaced, locked = [Path(self.tmp.name) / name for name in
                                       ('good.flac', 'bad.flac', 'replaced.flac', 'locked.flac')]
        for path in (good, bad, replaced, locked):
            path.write_bytes(b'original')
        first, second = await self.add('1'), await self.add('2')
        first['written_files'] = list(map(str, (good, bad, replaced, locked)))
        d._record_failure(first, map(str, (bad, replaced, locked)))
        self.record_failure(second)
        for item in (first, second):
            d._recovery_offers[item['failure_id']] = {'item': item}
        replaced.write_bytes(b'new download')
        with patch.object(d, '_active_item', {'written_files': [str(locked)]}):
            result = await d.control_downloads('cancel')
        self.assertEqual((result['failed_deleted'], result['failed_retained']), (1, 1))
        self.assertEqual(d._failed, [first])
        self.assertEqual(list(d._recovery_offers), [first['failure_id']])
        self.assertEqual(list(first['failed_files']), [str(locked)])
        self.assertFalse(bad.exists())
        with patch.object(d.os, 'unlink', side_effect=PermissionError):
            self.assertEqual((await d.control_downloads('cancel'))['failed_retained'], 1)
        self.assertTrue(locked.exists())
        self.assertEqual((await d.control_downloads('cancel'))['failed_deleted'], 1)
        self.assertFalse(locked.exists()); self.assertFalse(d._failed); self.assertFalse(d._recovery_offers)
        self.assertEqual(good.read_bytes(), b'original')
        self.assertEqual(replaced.read_bytes(), b'new download')

    async def test_single_delete_does_not_remove_another_failure_for_the_same_track(self):
        first = await self.add('1'); self.record_failure(first)
        later = await self.add('1'); self.record_failure(later)
        await d.delete_failed_download(first['failure_id'])
        self.assertEqual(d._failed, [later])
        with self.assertRaises(d.HTTPException) as err:
            await d.delete_failed_download(first['failure_id'])
        self.assertEqual(err.exception.status_code, 404)
        self.assertEqual((await d.control_downloads('cancel'))['failed_deleted'], 1)
        self.assertFalse(d._failed)

    async def test_delete_all_leaves_failures_added_while_cancelling(self):
        old = await self.add('1'); self.record_failure(old)
        await self.add('2')
        original = d._cancel_download
        async def cancel(*args, **kwargs):
            self.record_failure(await self.add('1'))
            return await original(*args, **kwargs)
        with patch.object(d, '_cancel_download', side_effect=cancel):
            result = await d.control_downloads('cancel')
        self.assertEqual(result['failed_deleted'], 1)
        self.assertEqual(len(d._failed), 1)
        self.assertNotEqual(d._failed[0]['failure_id'], old['failure_id'])

    async def test_publication_wins_over_global_cancel_and_reports_finishing(self):
        first = await self.add('1', 'apple_music'); second = await self.add('2')
        first.update(status='downloading', publication_complete=True); d._downloading[first['item_id']] = first
        result = await d.control_downloads('cancel')
        self.assertEqual((result['cancelled'], result['finishing']), (1, 1))
        self.assertFalse(d._cancel_events[first['item_id']].is_set())
        self.assertNotIn('_cancel_pending', first)

    async def test_cancel_expected_identity_does_not_cancel_requeued_run(self):
        old = await self.add('1'); await d.cancel_download('1'); new = await self.add('1')
        self.assertNotEqual(old['_generation'], new['_generation'])
        self.assertEqual((await d._cancel_download('1', expected=old))['status'], 'not_found')
        self.assertFalse(d._cancel_events['1'].is_set()); self.assertEqual(new['status'], 'queued')

    async def test_cancel_freezes_snapshot_during_qobuz_cleanup_but_not_later_enqueues(self):
        first = await self.add('1'); second = await self.add('2', 'apple_music')
        first['status'] = 'downloading'; d._downloading['1'] = first
        order = []
        async def perform(item, *args): order.append(item['source_id'])
        self.provider.download_item = perform
        with patch.object(d, '_sweep_cancelled', AsyncMock()):
            cancel = asyncio.create_task(d.control_downloads('cancel'))
            await self.until(lambda: first['status'] == 'cancelled')
            later = await self.add('3', 'apple_music'); self.worker()
            await self.until(lambda: len(d._completed) == 1)
            self.assertEqual(order, ['3']); result = await cancel
        self.assertEqual(result['cancelled'], 2); self.assertEqual(second['status'], 'cancelled')
        self.assertEqual(later['status'], 'completed')

    async def test_cancelled_controller_releases_scheduling_flags(self):
        a = await self.add('1'); b = await self.add('2')
        entered = asyncio.Event()
        async def cancel(*args, **kwargs):
            entered.set(); await asyncio.sleep(100)
        with patch.object(d, '_cancel_download', side_effect=cancel):
            control = asyncio.create_task(d.control_downloads('cancel')); await entered.wait()
            self.assertTrue(all(item['_cancel_pending'] for item in (a, b)))
            control.cancel(); await asyncio.gather(control, return_exceptions=True)
        self.assertTrue(all('_cancel_pending' not in item for item in (a, b)))

    async def test_old_cleanup_cannot_delete_new_generation_after_cancel(self):
        old = await self.add('1'); event = d._cancel_events['1']; generation = old['_generation']
        await d.control_downloads('cancel'); await self.add('1')
        with patch.object(d, '_cleanup_partial') as cleanup:
            await d._sweep_cancelled(old, event, generation); cleanup.assert_not_called()

    async def test_retry_all_keeps_both_providers_quality_context_and_apple_flac(self):
        q = await self.add('1'); a = await self.add('1', 'apple_music')
        q.update(quality=1, _recovery_context={'key': {'candidate': {'_profile': 1}}})
        a.update(quality=0, _apple_flac=True)
        self.record_failure(q); self.record_failure(a)
        self.cfg.session.qobuz.quality = 4
        result = await d.control_downloads('retry')
        self.assertEqual([x['status'] for x in result['results']], ['queued', 'queued'])
        q_new, a_new = d._pending_items()
        self.assertEqual(q_new['quality'], 1); self.assertEqual(q_new['_recovery_context'], q['_recovery_context'])
        self.assertIsNot(q_new['_recovery_context'], q['_recovery_context'])
        self.assertEqual((a_new['item_id'], a_new['quality'], a_new['_apple_flac']), ('apple_music:track:1', 0, True))
        self.assertFalse(d._failed)

    async def test_retry_failure_is_retained_and_others_continue_without_private_errors(self):
        a = await self.add('1', 'apple_music'); b = await self.add('2', 'apple_music')
        self.record_failure(a); self.record_failure(b)
        with patch.object(d, '_add_to_queue', AsyncMock(side_effect=[RuntimeError('private signed url'), {'status': 'queued'}])):
            result = await d.control_downloads('retry')
        self.assertEqual([x['status'] for x in result['results']], ['failed', 'queued'])
        self.assertEqual(d._failed, [a]); self.assertNotIn('private', str(result))

    async def test_retry_skips_already_queued_task_without_deleting_failure(self):
        old = await self.add('1'); self.record_failure(old); await self.add('1')
        result = await d.control_downloads('retry')
        self.assertEqual(result['results'][0]['status'], 'already_queued')
        self.assertEqual(d._failed, [old]); self.assertEqual(len(d._pending_items()), 1)

    async def test_concurrent_global_and_single_retries_enqueue_once(self):
        a = await self.add('1'); b = await self.add('2'); self.record_failure(a); self.record_failure(b)
        await asyncio.gather(d.control_downloads('retry'), d.control_downloads('retry'), d.retry_download(a['failure_id']))
        self.assertFalse(d._failed)
        self.assertEqual([x['_generation'] for x in d._pending_items()], [2, 2])

    async def test_retry_uses_failure_snapshot_not_new_failure_created_during_request(self):
        first = await self.add('1'); second = await self.add('2'); third = await self.add('3')
        self.record_failure(first); self.record_failure(second)
        original = d._retry_failed
        async def retry(row):
            if row is first: self.record_failure(third)
            return await original(row)
        with patch.object(d, '_retry_failed', side_effect=retry): result = await d.control_downloads('retry')
        self.assertEqual(len(result['results']), 2); self.assertEqual(d._failed, [third])

    async def test_http_global_routes_are_distinct_from_individual_controls(self):
        await self.add('1'); await self.add('2', 'apple_music')
        app = FastAPI(); app.include_router(d.router, prefix='/download')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            self.assertEqual((await client.post('/download/control/invalid')).status_code, 422)
            result = (await client.post('/download/control/pause')).json()
            self.assertEqual(result['affected'], 2)
            status = (await client.get('/download/status')).json()
            self.assertNotIn('batches', status); self.assertTrue(all(x['paused'] for x in status['queue']))
            await client.post('/download/1/resume')
            self.assertFalse(d._pause_events['1'].is_set()); self.assertTrue(d._pause_events['apple_music:track:2'].is_set())

    async def test_apple_worker_skips_paused_queue_then_global_resume_processes_all(self):
        await self.add('1', 'apple_music'); await self.add('2', 'apple_music')
        await d.control_downloads('pause'); order = []
        async def perform(item, *args): order.append(item['source_id'])
        self.provider.download_item = perform; self.worker()
        await asyncio.sleep(.06); self.assertEqual(order, [])
        await d.control_downloads('resume'); await self.until(lambda: len(d._completed) == 2)
        self.assertEqual(order, ['1', '2'])

    async def test_running_apple_pause_resume_cancel_unwinds_without_failure(self):
        await self.add('1', 'apple_music'); await self.add('2', 'apple_music')
        ticks = []
        async def perform(item, options, pause, cancel):
            while True:
                await _gate(pause, cancel, item); ticks.append(1); await asyncio.sleep(.01)
        self.provider.download_item = perform; self.worker()
        await self.until(lambda: len(ticks) >= 2); await d.control_downloads('pause')
        await asyncio.sleep(.05); frozen = len(ticks); await asyncio.sleep(.06)
        self.assertEqual(len(ticks), frozen)
        await d.control_downloads('resume'); await self.until(lambda: len(ticks) > frozen)
        result = await d.control_downloads('cancel'); self.assertEqual(result['cancelled'], 2)
        await self.until(lambda: not d._rip_tasks)
        self.assertFalse(d._failed); self.assertFalse(d._pending_items())

    def offline_album(self, login, resolve=None):
        self.clients = []
        def new_client(cfg):
            session = SimpleNamespace(closed=False)
            session.close = AsyncMock(side_effect=lambda: setattr(session, 'closed', True))
            client = SimpleNamespace(login=login, session=session)
            self.clients.append(client)
            return client
        self.rip = AsyncMock()
        album = SimpleNamespace(meta=SimpleNamespace(album='Album', albumartist='Artist'), rip=self.rip)
        for name, value in {
            'QobuzClient': new_client,
            'PendingAlbum': lambda *_: SimpleNamespace(resolve=resolve or AsyncMock(return_value=album)),
            '_estimate_size': AsyncMock(return_value=0), '_fetch_expected_durations': AsyncMock(return_value={}),
            '_verify_item': lambda *_: [], '_qobuz_completed_files': lambda *_: None,
            '_bind_qobuz_occurrences': lambda *_: None, '_require_complete_collection': lambda *_: None,
            'remove_artwork_tempdirs': lambda: None,
        }.items():
            self.patches.enter_context(patch.object(d, name, value))
        return album

    async def test_cached_proxy_reset_recovers_same_album_without_requeue(self):
        import aiohttp
        import proxy
        import streamrip.client.qobuz as qobuz
        route = 'http://proxy.invalid'
        probe = AsyncMock(side_effect=[False, True])
        login = AsyncMock(side_effect=[aiohttp.ServerDisconnectedError('private'), None])
        for module, name, value in [(proxy, '_detected', True), (proxy, '_proxy', route),
                (proxy._sr_client, 'PROXY_URL', route), (qobuz, 'PROXY_URL', route),
                (proxy, '_can_reach', probe), (proxy, '_system_proxies', lambda: [route]),
                (proxy, '_orig_login', login)]:
            self.patches.enter_context(patch.object(module, name, value))
        self.offline_album(lambda: proxy._patched_login(self.clients[-1]))
        item = await self.add('123', media_type='album')
        self.worker()
        await self.until(lambda: item.get('phase') == 'reconnecting' or d._failed)
        self.assertFalse(d._failed)
        self.assertEqual((await d.download_status())['downloading'][0]['reconnect_attempt'], 1)
        await d.pause_download('123')
        await asyncio.sleep(1.1)
        self.assertEqual(login.await_count, 1)
        await d.resume_download('123')
        await self.until(lambda: d._completed or d._failed)
        self.assertEqual(d._completed, [item])
        self.assertNotIn('reconnect_attempt', item)
        self.assertEqual([call.args[0] for call in probe.await_args_list], [None, route])
        self.assertEqual(len(self.clients), 2)
        for client in self.clients:
            client.session.close.assert_awaited_once()
        self.rip.assert_awaited_once()

    async def test_cancel_during_reconnect_allows_immediate_same_id_requeue(self):
        self.offline_album(AsyncMock(side_effect=[TimeoutError(), None]))
        original = await self.add('123', media_type='album')
        self.worker()
        await self.until(lambda: original.get('phase') == 'reconnecting' or d._failed)
        self.assertFalse(d._failed)
        with patch.object(d, '_sweep_cancelled', AsyncMock()):
            cancel = asyncio.create_task(d.cancel_download('123'))
            await self.until(lambda: not d._downloading)
            fresh = await self.add('123', media_type='album')
            await cancel
            await self.until(lambda: d._completed or d._failed)
        self.assertEqual(original['status'], 'cancelled')
        self.assertEqual(d._completed, [fresh])
        self.assertFalse(d._failed)
        self.rip.assert_awaited_once()

    async def test_catalog_outage_stops_after_three_retries_and_advances_queue(self):
        import aiohttp
        resolve = AsyncMock(side_effect=aiohttp.ServerDisconnectedError('SECRET_URL'))
        self.offline_album(AsyncMock(), resolve)
        with patch('catalog_retry.DELAYS', (.01, .01, .01)):
            first = await self.add('123', media_type='album')
            await self.add('456', media_type='album')
            self.worker()
            await self.until(lambda: len(d._failed) == 2)
        self.assertEqual(resolve.await_count, 8)
        self.assertEqual(first['error_code'], 'qobuz_connection')
        self.assertNotIn('SECRET_URL', str((await d.download_status())['failed']))
        self.assertEqual(first['failure_context']['errors'][-1]['reason'], 'network')
        self.assertEqual(first['failure_context']['errors'][-1]['stage'], 'catalog')
        self.rip.assert_not_awaited()

    async def test_qobuz_interrupted_page_reopens_session_without_replaying_output(self):
        import aiohttp
        self.offline_album(AsyncMock())
        calls = []
        async def resolve(ident, client):
            calls.append(client)
            await client.get_metadata(ident, 'album')
            raise TimeoutError('cover write has already started')
        def pending(ident, client, *_):
            return SimpleNamespace(resolve=lambda: resolve(ident, client))
        metadata = AsyncMock(side_effect=[aiohttp.ServerDisconnectedError(),
            {'tracks': {'items': [{'id': 1}], 'total': 1}}])
        def new_client(_):
            return SimpleNamespace(login=AsyncMock(), get_metadata=metadata)
        with patch.object(d, 'QobuzClient', new_client), patch.object(d, 'PendingAlbum', pending), \
                patch('catalog_retry.DELAYS', (.01, .01, .01)):
            await self.add('123', media_type='album')
            self.worker()
            await self.until(lambda: d._failed)
        self.assertEqual(len(calls), 2)
        self.assertIsNot(calls[0], calls[1])
        self.rip.assert_not_awaited()

    async def test_qobuz_http_queue_reconnects_after_local_disconnect(self):
        import aiohttp
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        requests = []
        async def handle(request):
            requests.append(request.method)
            if len(requests) == 1:
                request.transport.close()
            return web.json_response({'ok': True})
        server = web.Application()
        server.router.add_post('/catalog', handle)
        app = FastAPI()
        app.include_router(d.router, prefix='/download')
        async with TestServer(server) as upstream, httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://testserver') as api:
            async def login():
                async with aiohttp.ClientSession() as session:
                    async with session.post(upstream.make_url('/catalog')) as response:
                        await response.json()
            self.offline_album(login)
            response = await api.post('/download/add', json={'item_id': '456', 'media_type': 'album'})
            self.assertEqual(response.json()['status'], 'queued')
            self.worker()
            await self.until(lambda: len(requests) == 1)
            await self.until(lambda: d._download_queue[0].get('phase') == 'reconnecting' or d._failed)
            status = (await api.get('/download/status')).json()
            self.assertEqual(status['downloading'][0]['reconnect_attempt'], 1)
            await self.until(lambda: d._completed or d._failed)
            status = (await api.get('/download/status')).json()
            self.assertEqual(status['completed'][0]['quality'], 4)
            self.assertEqual(status['failed'], [])
            self.assertEqual(len(requests), 2)
            self.rip.assert_awaited_once()

    async def test_qobuz_interrupted_login_body_retries_but_refusals_do_not(self):
        import aiohttp
        errors = [aiohttp.ServerFingerprintMismatch(b'a', b'b', 'localhost', 443),
                  aiohttp.ClientHttpProxyError(None, (), status=407),
                  aiohttp.ClientResponseError(None, (), status=429),
                  aiohttp.ClientPayloadError('truncated'), None]

        async def login():
            error = errors.pop(0)
            if isinstance(error, aiohttp.ClientPayloadError):
                self.clients[-1].login_http_status = 200
            if error:
                raise error

        self.offline_album(login)
        for ident in ('101', '102', '103', '104'):
            await self.add(ident, media_type='album')
        with patch('catalog_retry.DELAYS', (.01, .01, .01)):
            self.worker()
            await self.until(lambda: len(d._failed) + len(d._completed) == 4)
        self.assertEqual([f['error_code'] for f in d._failed],
                         ['qobuz_tls', 'qobuz_proxy', 'qobuz_rate_limited'])
        self.assertEqual([c['item_id'] for c in d._completed], ['104'])
        self.rip.assert_awaited_once()

    async def test_qobuz_rejection_and_unavailable_catalog_are_not_connection_retries(self):
        from streamrip.exceptions import AuthenticationError
        login = AsyncMock(side_effect=[AuthenticationError('SECRET'), None])
        self.offline_album(login, AsyncMock(return_value=None))
        await self.add('123', media_type='album')
        await self.add('456', media_type='album')
        self.worker()
        await self.until(lambda: len(d._failed) == 2)
        self.assertEqual([f['error_code'] for f in d._failed], ['qobuz_credentials_rejected', 'qobuz_catalog'])
        self.assertEqual(login.await_count, 2)
        self.assertNotIn('SECRET', str(d._failed))
        self.rip.assert_not_awaited()

    async def test_qobuz_worker_resumes_original_quality_after_queued_pause(self):
        await d.add_album_batch(d.AlbumBatchRequest(source='qobuz', item_ids=['1', '2']))
        await d.control_downloads('pause'); order = []
        def pending(ident, client, cfg, db):
            async def rip(): order.append((ident, cfg.session.qobuz.quality))
            return SimpleNamespace(resolve=AsyncMock(return_value=SimpleNamespace(
                meta=SimpleNamespace(album='Album', albumartist='Artist'), rip=rip)))
        with patch.object(d, 'QobuzClient', return_value=SimpleNamespace(login=AsyncMock())), \
             patch.object(d, 'PendingAlbum', side_effect=pending), patch.object(d, '_bind_qobuz_occurrences'), \
             patch.object(d, '_estimate_size', AsyncMock(return_value=0)), patch.object(d, '_fetch_expected_durations', AsyncMock(return_value={})), \
             patch.object(d, '_verify_item', return_value=[]), patch.object(d, '_require_complete_collection'), \
             patch.object(d, '_qobuz_completed_files'), patch.object(d, 'close_client', AsyncMock()), patch.object(d, 'remove_artwork_tempdirs'):
            worker = self.worker()
            try:
                await asyncio.sleep(.05); self.assertFalse(order)
                self.cfg.session.qobuz.quality = 1; await d.control_downloads('resume')
                await self.until(lambda: len(d._completed) == 2)
                self.assertEqual(order, [('1', 4), ('2', 4)])
            finally:
                worker.cancel(); await asyncio.gather(worker, return_exceptions=True)

    async def test_terminal_records_lingering_during_worker_cleanup_are_not_controlled(self):
        completed = await self.add('1'); failed = await self.add('2'); pending = await self.add('3')
        completed['status'] = 'completed'; d._completed.append(completed); self.record_failure(failed)
        d._downloading.update({'1': completed, '2': failed})
        self.assertEqual((await d.control_downloads('pause'))['affected'], 1)
        self.assertNotIn('paused', completed); self.assertNotIn('paused', failed)
        self.assertEqual((await d.control_downloads('cancel'))['cancelled'], 1)
        self.assertEqual(completed['status'], 'completed'); self.assertEqual(failed['status'], 'failed')
        self.assertEqual((await d._cancel_download('1', expected=completed))['status'], 'finishing')
        self.assertEqual((await d._cancel_download('2', expected=failed))['status'], 'not_found')
