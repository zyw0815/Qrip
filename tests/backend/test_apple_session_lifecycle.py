"""Bounded recovery history without accounts, raw logs or live guest commands (#129)."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import apple_integration as apple
import apple_session_diagnostics as diagnostics


class LifecycleTests(unittest.TestCase):
    def test_history_is_bounded_private_and_survives_recovery_and_backend_restart(self):
        from apple_session_lifecycle import Recorder
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'history.json'
            recorder = Recorder(path)
            for _ in range(80):
                recorder.record('download_started', operation='download', password='private-secret', url='private-secret')
            recorder.record('authentication_lost', native_code='authentication_required', http_status=403)
            diagnostics.clear()
            recorder.record('session_connected')
            restored = Recorder(path)
            events = restored.snapshot()['events']
            self.assertEqual(len(events), 64)
            self.assertEqual([row['event'] for row in events[-3:]], ['authentication_lost', 'session_connected', 'backend_started'])
            self.assertTrue(all(a['sequence'] < b['sequence'] for a, b in zip(events, events[1:])))
            self.assertNotIn('private', path.read_text())
            events.clear()
            self.assertEqual(len(restored.snapshot()['events']), 64)

    def test_corrupt_or_unwritable_storage_does_not_break_session_operations(self):
        from apple_session_lifecycle import Recorder
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'history.json'
            path.write_text('{broken private-secret')
            recorder = Recorder(path)
            self.assertEqual(recorder.snapshot()['events'][0]['event'], 'backend_started')
            with patch('apple_session_lifecycle.os.replace', side_effect=PermissionError('private-secret')):
                recorder.record('session_connected')
            self.assertEqual(recorder.snapshot()['events'][-1]['event'], 'session_connected')
            self.assertEqual(list(Path(directory).glob('.session-lifecycle-*')), [])

    def test_export_schema_rejects_unknown_fields_and_non_integer_values(self):
        from apple_session_lifecycle import sanitize_lifecycle
        report = {'schema_version': 1, 'password': 'private-secret', 'events': [{
            'event': 'authentication_lost', 'sequence': 1, 'timestamp_ms': 1000, 'elapsed_ms': 10,
            'native_code': 'authentication_required', 'http_status': 403, 'account': 'private-secret',
            'service': {'observation': 'available', 'runtime_kind': 'lima', 'main_pid': 44,
                'restarts': True, 'result': 'private-secret', 'children': [{'pid': 45, 'started_ticks': 99, 'command': 'private-secret'}]},
        }, {'event': 'private-secret', 'sequence': 2}, {'event': 'session_connected', 'sequence': True}]}
        value = sanitize_lifecycle(report)
        self.assertEqual(len(value['events']), 1)
        self.assertEqual(value['events'][0]['service']['children'], [{'pid': 45, 'started_ticks': 99}])
        self.assertNotIn('restarts', value['events'][0]['service'])
        self.assertNotIn('private', json.dumps(value))
        self.assertIsNone(sanitize_lifecycle({'events': 'private-secret'}))

    def test_process_snapshot_keeps_only_fixed_properties_and_bounded_child_identities(self):
        from apple_session_lifecycle import parse_service_snapshot
        text = 'MainPID=44\nExecMainStartTimestampMonotonic=1234\nNRestarts=2\nActiveState=active\nResult=success\nExecMainStatus=0\nChild=45,99\nChild=45,99\nEnvironment=private-secret\nChild=private-secret\n'
        value = parse_service_snapshot(text)
        self.assertEqual(value['main_pid'], 44)
        self.assertEqual(value['started_monotonic_us'], 1234)
        self.assertEqual(value['restarts'], 2)
        self.assertEqual(value['children'], [{'pid': 45, 'started_ticks': 99}])
        self.assertNotIn('private', json.dumps(value))
        self.assertEqual(parse_service_snapshot('private-secret'), {'observation': 'unavailable'})


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import apple_session_lifecycle as lifecycle
        self.lifecycle = lifecycle
        self.recorder = lifecycle.Recorder()
        self.patch = patch.object(lifecycle, 'get_recorder', return_value=self.recorder)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_managed_lima_observation_is_read_only_and_does_not_replay_native_requests(self):
        runtime = SimpleNamespace(_lima=lambda: ('limactl', '/private/path', 'fixture', 'qrip-wrapper-live.service'),
            _command=AsyncMock(return_value='MainPID=44\nActiveState=active\nChild=45,99\n'))
        with patch('apple_runtime.get_runtime', return_value=runtime):
            await self.lifecycle.observe('download_started')
        event = self.recorder.snapshot()['events'][-1]
        self.assertEqual(event['service']['main_pid'], 44)
        args = runtime._command.call_args
        self.assertEqual(args.args, ('shell', 'fixture', '/bin/sh', '-s', '--', 'user', 'qrip-wrapper-live.service'))
        script = args.kwargs['input'].decode()
        self.assertNotIn(' restart', script)
        self.assertNotIn(' start ', script)
        self.assertNotIn(' stop ', script)
        self.assertNotIn('/session', script)
        self.assertIn('/proc/', script)

    async def test_unavailable_external_and_windows_guests_do_not_start_or_repair_runtime(self):
        for runtime, expected in [(SimpleNamespace(_lima=lambda: None), 'external'),
                (SimpleNamespace(wsl=SimpleNamespace(run=AsyncMock())), 'unavailable'),
                (SimpleNamespace(_lima=lambda: ('limactl', '', 'fixture', 'qrip.service'),
                    _command=AsyncMock(side_effect=TimeoutError('private-secret'))), 'unavailable')]:
            with self.subTest(expected=expected), patch('apple_runtime.get_runtime', return_value=runtime):
                await self.lifecycle.observe('service_observed')
                event = self.recorder.snapshot()['events'][-1]
                self.assertEqual(event['service']['observation'], expected)
                self.assertNotIn('private', json.dumps(event))
                if hasattr(runtime, 'wsl'): runtime.wsl.run.assert_not_called()

    async def test_diagnostic_endpoint_retains_history_after_failure_is_cleared(self):
        self.recorder.record('authentication_lost', native_code='authentication_required', http_status=403)
        diagnostics.clear()
        result = await apple.apple_session_diagnostics()
        self.assertIsNone(result['apple_session'])
        self.assertEqual(result['apple_session_lifecycle']['events'][-1]['event'], 'authentication_lost')

    async def test_failed_and_successful_restore_attempts_are_recorded_without_credentials(self):
        value = diagnostics.begin('restore')
        diagnostics.capture(TimeoutError('private-secret'), value)
        self.recorder.record('session_connected')
        diagnostics.clear()
        events = self.recorder.snapshot()['events']
        self.assertEqual([event['event'] for event in events[-3:]],
            ['session_request_started', 'session_request_failed', 'session_connected'])
        self.assertEqual(events[-2]['operation'], 'restore')
        self.assertNotIn('private', json.dumps(events))

    async def test_connect_step_and_shutdown_cancellation_survive_successful_recovery(self):
        self.recorder.record('restore_state_changed', restore_state='failed', code='session_restore_cancelled')
        value = {**diagnostics.begin('restore'), 'stage': 'connect', 'http_status': 200,
            'connect_step': 'account_validation', 'connect_service': 'apple_music', 'connect_http_status': 502}
        diagnostics.capture(RuntimeError('private-secret'), value)
        diagnostics.clear()
        events = self.recorder.snapshot()['events']
        self.assertTrue(any(row.get('code') == 'session_restore_cancelled' for row in events))
        self.assertEqual(events[-1]['connect_step'], 'account_validation')
        self.assertEqual(events[-1]['connect_service'], 'apple_music')
        self.assertEqual(events[-1]['http_status'], 200)
        self.assertEqual(events[-1]['connect_http_status'], 502)
        self.assertNotIn('private', json.dumps(events))

    async def test_close_reopen_and_failed_auto_restore_retain_failure_stage_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'history.json'
            previous = self.lifecycle.Recorder(path)
            previous.record('session_connected')
            previous.record('backend_stopping')
            previous.record('session_closed')
            self.recorder = self.lifecycle.Recorder(path)
            with patch.object(self.lifecycle, 'get_recorder', return_value=self.recorder), \
                    patch.object(apple, '_restore_attempted', False), patch.object(apple, '_restore_disabled', False), \
                    patch.object(apple, '_restore_task', None), patch.object(apple, '_restore_retry_handle', None), \
                    patch.object(apple, '_restore_retry_step', 0), patch.object(apple, '_RESTORE_DELAYS', ()), \
                    patch.object(apple, '_restore_once', new=AsyncMock(side_effect=apple.AppleMusicError('runtime_unavailable', 'fixed message'))), \
                    patch('auth.apple_settings', return_value={'apple_connected': True}), \
                    patch.dict('os.environ', {'QRIP_API_TOKEN': 'private-capability'}):
                try:
                    await apple.restore_saved_session()
                    self.lifecycle.account_status({'authenticated': False}, apple.apple_restore_status())
                    events = self.recorder.snapshot()['events']
                    self.assertEqual(len([row for row in events if row['event'] == 'backend_started']), 2)
                    failed = next(row for row in events if row['event'] == 'session_request_failed')
                    self.assertEqual((failed['automatic'], failed['stage']), (True, 'runtime_prepare'))
                    self.assertTrue(any(row['event'] == 'restore_retry_scheduled' and row['retry_delay_s'] == 30 for row in events))
                    self.assertFalse(events[-1]['authenticated'])
                    self.assertTrue(events[-1]['saved_session'])
                    self.assertNotIn('private', json.dumps(events))
                finally:
                    apple._cancel_restore_retry()

    async def test_startup_skip_reason_and_account_transitions_are_not_lost_to_poll_noise(self):
        with patch.object(apple, '_restore_attempted', False), patch.object(apple, '_restore_disabled', False), \
                patch.object(apple, '_restore_task', None), patch.dict('os.environ', {'QRIP_API_TOKEN': 'synthetic'}), \
                patch('auth.apple_settings', return_value={}):
            await apple.restore_saved_session()
        events = self.recorder.snapshot()['events']
        self.assertTrue(any(row['event'] == 'restore_skipped' and row['reason'] == 'no_saved_session' for row in events))
        for _ in range(80):
            self.lifecycle.account_status({'authenticated': False}, {'state': 'not_needed', 'saved_session': False})
        self.lifecycle.account_status({'authenticated': True}, {'state': 'complete', 'saved_session': True})
        events = self.recorder.snapshot()['events']
        self.assertEqual(len([row for row in events if row['event'] == 'account_status']), 2)
        self.assertTrue(events[-1]['authenticated'])
