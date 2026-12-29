"""Only bounded scalar diagnostics survive a restart, never the queue or raw payload."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import download
import download_history as history


def row(stamp=10):
    return dict(started_ms=stamp, failed_ms=stamp + 30, elapsed_ms=30, source='apple_music',
        media_type='album', initial_limit=5, final_limit=1, peak=4, errors=[], title='secret')


class FailureHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'history.json'
        self.enterContext(patch.object(history, '_path', return_value=self.path))

    def test_wrapper_502_reports_real_parallelism_and_no_private_data(self):
        item = dict(source='apple_music', media_type='playlist', name='secret', path='/secret',
            initial_parallel_tracks=5, max_parallel_tracks=1, peak_parallel_tracks=4, active_track_count=3)
        history.start(item)
        for i in range(11):
            history.remember_error(item, dict(stage='transfer', reason='http', attempt=i % 3 + 1,
                exceptions=[dict(type='GamdlApiResponseError', service='wrapper', operation='wrapper_context',
                    http_status=502, bridge_code='secret', message='secret', url='secret')]))
        with patch.object(download, '_failed', []):
            download._record_failure(item, [])
            self.assertEqual(len(download._failed), 1)
        self.assertNotIn('secret', self.path.read_text())
        record, = history.read()
        self.assertEqual(record, item['failure_context'])
        self.assertEqual((record['initial_limit'], record['final_limit'], record['peak']), (5, 1, 4))
        self.assertEqual(len(record['errors']), 8)
        self.assertEqual(record['errors'][-1]['active'], 3)
        self.assertEqual(record['errors'][-1]['service'], 'wrapper')
        self.assertEqual(record['errors'][-1]['http_status'], 502)
        self.assertNotIn('bridge_code', record['errors'][-1])

    def test_history_bounds_restart_and_concurrent_writes(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(history.append, (row(i) for i in range(1, 33))))
        self.assertEqual({x['started_ms'] for x in history.read()}, set(range(1, 33)))
        history.append(row(33))
        self.assertEqual(len(history.read()), 32)
        self.assertEqual(history.read()[0]['started_ms'], 33)
        self.assertNotIn('secret', self.path.read_text())
        history.clear()
        self.assertEqual(history.read(), [])
        history.clear()

    def test_corrupt_oversized_or_malicious_rows_are_not_forwarded(self):
        for raw in [b'{', b'\xff', b'[]', b'0', b' ' * 1100000, b'[' * 5000, b'{"schema_version":2,"records":[]}']:
            self.path.write_bytes(raw)
            self.assertEqual(history.read(), [])
        record = row()
        record['errors'] = [None, False, {'reason': ['secret'], 'service':'secret', 'http_status': True,
            'active': 99, 'operation': 'secret', 'bridge_code': 'secret', 'attempt': {}, 'stage':'secret'}]
        self.path.write_text(json.dumps(dict(schema_version=1, records=[None, {'source': []},
            dict(record, peak=True), dict(record, elapsed_ms=-1), record])))
        self.assertEqual(len(history.read()), 1)
        self.assertNotIn('secret', json.dumps(history.read()))
        history.append(row(42))
        self.assertNotIn('secret', self.path.read_text())

    def test_replace_error_leaves_previous_file_and_live_failure_untouched(self):
        history.append(row())
        before = self.path.read_bytes()
        item = {'media_type':'track', 'error':'secret'}
        with patch.object(history.os, 'replace', side_effect=PermissionError('secret')), patch.object(download, '_failed', []):
            download._record_failure(item, [])
            self.assertEqual(download._failed, [item])
            self.assertIn('failure_context', item)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_clear_endpoint_never_deletes_failed_tasks_or_music(self):
        app = FastAPI()
        app.include_router(download.router, prefix='/download')
        client = TestClient(app)
        history.append(row())
        music = self.path.with_name('song.flac')
        music.write_bytes(b'original')
        url = '/download/failure-history'
        with patch.object(download, '_failed', [{'name':'secret','failed_files':{str(music):None}}]):
            response = client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('secret', response.text)
            self.assertEqual(len(response.json()['records']), 1)
            with patch.object(history, 'clear', side_effect=PermissionError('secret')):
                failure = client.delete(url)
                self.assertEqual(failure.status_code, 500)
                self.assertNotIn('secret', failure.text)
            self.assertEqual(client.delete(url).status_code, 200)
            self.assertEqual(client.get(url).json()['records'], [])
            self.assertEqual(len(download._failed), 1)
            self.assertEqual(music.read_bytes(), b'original')

    def test_worker_status_is_evidence_based_and_never_inferred_from_a_bare_502(self):
        for service, status, code, expected in [
            ('wrapper', 502, None, 'http_error'), ('wrapper', 502, 'session_expired', 'http_error'),
            ('wrapper', 403, 'session_expired', 'session_required'),
            ('apple_music', 403, 'session_expired', 'http_error'), ('wrapper', 503, 'worker_busy', 'busy'),
            ('wrapper', 504, 'worker_timeout', 'timeout'), ('wrapper', 503, 'worker_unavailable', 'unavailable'),
            ('secret', 502, None, 'unknown'),
        ]:
            with self.subTest(service=service, status=status, code=code):
                event = history._event(dict(service=service, http_status=status, bridge_code=code,
                    service_status='secret'))
                self.assertEqual(event['service_status'], expected)

    def test_unsafe_nested_properties_are_ignored_even_if_history_was_edited(self):
        record = row()
        record['errors'] = [dict(stage='transfer', reason='http', offset_ms=True, source={'codec':[]},
            output={'operation':{}}, exceptions=[{'service': 'secret'}], service='wrapper',
            operation='wrapper_context', http_status=502, service_status='session_required')]
        history.append(record)
        event, = history.read()[0]['errors']
        self.assertEqual(event['service_status'], 'http_error')
        self.assertNotIn('offset_ms', event)
        self.assertNotIn('secret', self.path.read_text())

    def test_history_uses_monotonic_elapsed_even_after_system_clock_change(self):
        item = {'source':'qobuz', 'media_type':'track', 'peak_parallel_tracks':1}
        with patch.object(history.time, 'monotonic', side_effect=[1, 1.5, 3]), \
                patch.object(history.time, 'time_ns', side_effect=[10**15, 10**14]):
            history.start(item)
            history.note_exception(item, TimeoutError('secret'))
            history.finish(item)
        record, = history.read()
        self.assertEqual(record['elapsed_ms'], 2000)
        self.assertEqual(record['errors'][0]['reason'], 'timeout')
        self.assertEqual(record['errors'][0]['offset_ms'], 500)
        self.assertNotIn('secret', self.path.read_text())
