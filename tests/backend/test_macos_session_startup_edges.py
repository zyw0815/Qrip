"""Recovery phase budgets, cancellation races and safe error boundaries (#145)."""
import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx

import apple_integration as apple
import apple_session_diagnostics as diagnostics
from macos_runtime_support import RESTORE_TERMINAL, RESTORE_TRANSIENT, sanitize


class BoundedOperationTests(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_value_and_exception_are_preserved(self):
        async def value(): return 7
        self.assertEqual(await apple._restore_step(value(), 1), 7)
        async def failed(): raise ValueError('synthetic failure')
        with self.assertRaisesRegex(ValueError, 'synthetic failure'):
            await apple._restore_step(failed(), 1)

    async def test_zero_or_negative_budget_never_starts_the_operation(self):
        for timeout in (0, -1):
            request = AsyncMock()
            with self.assertRaises(asyncio.TimeoutError):
                await apple._restore_step(request(), timeout)
            request.assert_not_awaited()

    async def test_timeout_waits_for_child_cleanup(self):
        cleaned = asyncio.Event()
        async def blocked():
            try: await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.set()
        with self.assertRaises(asyncio.TimeoutError):
            await apple._restore_step(blocked(), .01)
        self.assertTrue(cleaned.is_set())

    async def test_shutdown_cancels_and_joins_the_inflight_child(self):
        entered, cleaned = asyncio.Event(), asyncio.Event()
        async def blocked():
            entered.set()
            try: await asyncio.Event().wait()
            finally: cleaned.set()
        owner = asyncio.create_task(apple._restore_step(blocked(), 1))
        await entered.wait(); owner.cancel()
        with self.assertRaises(asyncio.CancelledError): await owner
        self.assertTrue(cleaned.is_set())

    async def test_child_completion_in_same_turn_does_not_swallow_external_cancellation(self):
        for failed in (False, True):
            for _ in range(20):
                entered = asyncio.Event()
                async def completed():
                    entered.set()
                    if failed: raise ValueError('synthetic failure')
                    return 1
                owner = asyncio.create_task(apple._restore_step(completed(), 1))
                await entered.wait(); owner.cancel()
                with self.assertRaises(asyncio.CancelledError): await owner

    async def test_cancelled_child_is_not_converted_into_a_timeout(self):
        async def cancelled(): raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await apple._restore_step(cancelled(), 1)


class RestoreEdgesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.events = []
        self.stack.enter_context(patch.object(apple, '_session_lock', asyncio.Lock()))
        self.stack.enter_context(patch.object(apple, '_restore_disabled', False))
        self.stack.enter_context(patch.object(apple, '_restore_task', None))
        self.stack.enter_context(patch.object(apple, '_restore_retry_handle', None))
        self.stack.enter_context(patch.object(apple, '_restore_retry_step', 0))
        self.stack.enter_context(patch.object(apple, '_restore_state', {'state': 'not_started'}))
        self.stack.enter_context(patch.object(apple, '_RESTORE_DELAYS', (0, 0, 0)))
        self.stack.enter_context(patch.object(apple, 'ensure_idle'))
        self.stack.enter_context(patch.object(apple, 'get_provider', return_value=SimpleNamespace(status=lambda: {'authenticated': False})))
        self.stack.enter_context(patch.object(apple.session_lifecycle, 'record', side_effect=lambda event, **fields: self.events.append((event, fields))))
        self.stack.enter_context(patch.object(apple.session_diagnostics, '_last', None))
        self.stack.enter_context(patch.object(apple.session_diagnostics, 'collect_native_log', new=AsyncMock()))
        self.stack.enter_context(patch.dict('os.environ', {'QRIP_DATA_DIR': self.tmp.name}))

    async def asyncTearDown(self):
        apple._cancel_restore_retry()
        if apple._restore_task is not None and not apple._restore_task.done():
            apple._restore_task.cancel()
            await asyncio.gather(apple._restore_task, return_exceptions=True)

    async def test_all_terminal_environment_codes_stop_before_session_requests(self):
        for code in sorted(RESTORE_TERMINAL):
            with self.subTest(code=code):
                runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': code}))
                with patch('apple_runtime.get_runtime', return_value=runtime), patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
                    await apple._restore_with_retries()
                self.assertEqual(apple._restore_state['code'], code)
                self.assertEqual(runtime.prepare.await_count, 1)
                self.assertIsNone(apple._restore_retry_handle)
                request.assert_not_awaited()

    async def test_nonretryable_service_failure_keeps_details_without_any_repeat(self):
        for code in sorted(RESTORE_TRANSIENT):
            with self.subTest(code=code):
                runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': code, 'retryable': False}))
                with patch('apple_runtime.get_runtime', return_value=runtime), patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
                    await apple._restore_with_retries()
                self.assertEqual(runtime.prepare.await_count, 1)
                self.assertEqual(apple._restore_state['code'], code)
                self.assertIsNone(apple._restore_retry_handle)
                self.assertIs(diagnostics.latest()['retryable'], False)
                request.assert_not_awaited()

    async def test_each_transient_environment_error_can_recover_on_the_next_attempt(self):
        for code in sorted(RESTORE_TRANSIENT - {'runtime_prepare_timeout'}):
            with self.subTest(code=code):
                runtime = SimpleNamespace(prepare=AsyncMock(side_effect=[{'state': 'failed', 'code': code}, {'state': 'ready'}]))
                with patch('apple_runtime.get_runtime', return_value=runtime), \
                        patch.object(apple, '_restore_session_once', new=AsyncMock()) as request:
                    await apple._restore_with_retries()
                self.assertEqual(runtime.prepare.await_count, 2)
                request.assert_awaited_once()
                self.assertIsNone(apple._restore_retry_handle)

    async def test_preparation_deadline_cancels_once_then_schedules_cooldown(self):
        cleaned = asyncio.Event()
        async def blocked():
            try: await asyncio.Event().wait()
            finally: cleaned.set()
        runtime = SimpleNamespace(prepare=AsyncMock(side_effect=blocked))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
                patch.object(apple, '_RESTORE_PREPARE_TIMEOUT', .01), \
                patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
            await apple._restore_with_retries()
        self.assertTrue(cleaned.is_set())
        self.assertEqual(runtime.prepare.await_count, 1)
        self.assertEqual(apple._restore_state['code'], 'runtime_prepare_timeout')
        self.assertIsNotNone(apple._restore_retry_handle)
        request.assert_not_awaited()

    async def test_environment_and_session_have_independent_time_budgets(self):
        async def prepare(): await asyncio.sleep(.3); return {'state': 'ready'}
        async def connect(*args): await asyncio.sleep(.005)
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
                patch.object(apple, '_RESTORE_PREPARE_TIMEOUT', 1), \
                patch.object(apple, '_RESTORE_TIMEOUT', .2), \
                patch.object(apple, '_RESTORE_ATTEMPT_TIMEOUT', .1), \
                patch.object(apple, '_restore_session_once', new=AsyncMock(side_effect=connect)) as session:
            await apple._restore_with_retries()
        session.assert_awaited_once()
        self.assertIsNone(apple._restore_retry_handle)

    async def test_already_connected_qrip_does_not_prepare_or_restore_again(self):
        with patch.object(apple, 'get_provider', return_value=SimpleNamespace(status=lambda: {'authenticated': True})), \
                patch('apple_runtime.get_runtime') as runtime, patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
            await apple._restore_with_retries()
        runtime.assert_not_called(); request.assert_not_awaited()
        self.assertEqual(apple._restore_state['state'], 'complete')

    async def test_busy_downloads_block_environment_and_session_actions(self):
        from fastapi import HTTPException
        with patch.object(apple, 'ensure_idle', side_effect=HTTPException(409, {'code': 'downloads_active'})), \
                patch('apple_runtime.get_runtime') as runtime, patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
            await apple._restore_with_retries(background=True)
        runtime.assert_not_called(); request.assert_not_awaited()
        self.assertEqual(apple._restore_state['code'], 'downloads_active')
        self.assertIsNotNone(apple._restore_retry_handle)

    async def test_manual_http_failure_preserves_exact_environment_code_and_stage(self):
        app = FastAPI(); app.include_router(apple.router, prefix='/apple')
        for code in sorted(RESTORE_TERMINAL | RESTORE_TRANSIENT):
            with self.subTest(code=code):
                runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': code, 'retryable': False}))
                with patch('apple_runtime.get_runtime', return_value=runtime), \
                        patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                        result = await client.post('/apple/restore')
                self.assertEqual(result.status_code, 502)
                detail = result.json()['detail']
                self.assertEqual(detail['code'], code)
                self.assertEqual(detail['session_diagnostic']['restore_code'], code)
                self.assertEqual(detail['session_diagnostic']['stage'], 'runtime_prepare')
                request.assert_not_awaited()

    async def test_unknown_or_malformed_runtime_codes_never_leak_or_crash_classification(self):
        for code in ('private-secret', None, [], {}, 7, True):
            with self.subTest(code=code):
                runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': code}))
                with patch('apple_runtime.get_runtime', return_value=runtime):
                    await apple._restore_with_retries(background=True)
                self.assertEqual(apple._restore_state['code'], 'runtime_unavailable')
                self.assertNotIn('private-secret', json.dumps(diagnostics.latest()))
                apple._cancel_restore_retry()


class DiagnosticEdgesTests(unittest.TestCase):
    def test_malformed_new_fields_are_dropped_without_exceptions(self):
        for value in (None, [], {}, True, -1, 0, 13, 1.5, 'private-secret'):
            with self.subTest(value=value):
                safe = sanitize({'ready_attempts': value, 'service': value,
                    'command': {'stage': 'guest_ready', 'state': 'failed', 'exit_code': value, 'reason': value}})
                self.assertNotIn('ready_attempts', safe)
                self.assertNotIn('private-secret', json.dumps(safe))
        for value in (1, 12):
            self.assertEqual(sanitize({'ready_attempts': value})['ready_attempts'], value)

    def test_service_numbers_and_labels_are_bounded(self):
        safe = sanitize({'service': {'observation': 'available', 'active_state': 'failed', 'result': 'exit-code',
            'main_pid': True, 'restarts': -1, 'exit_status': 2**45, 'token': 'private-secret', 'command': 'private-secret'}})
        self.assertEqual(safe['service'], {'observation': 'available', 'active_state': 'failed', 'result': 'exit-code'})

    def test_invalid_encoding_and_very_long_messages_only_produce_fixed_labels(self):
        from macos_runtime_support import failure_reason
        for value in (b'\xff\xfe private-secret', b'private-secret'*10000, None, {}, 'Connection refused'):
            self.assertEqual(failure_reason(value), 'other')
        self.assertEqual(failure_reason(b'Permission denied; Connection refused private-secret'), 'permission')
