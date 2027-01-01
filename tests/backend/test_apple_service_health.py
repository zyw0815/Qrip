"""Only terminal local-service failures count, not retry counters (#165)."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from apple_service_health import ServiceGuard, check_health
from apple_session_lifecycle import Recorder
from apple_session_diagnostics import sanitize


def failure(**fields):
    return {'stage': 'transfer', 'attempt': 3, 'exceptions': [
        dict({'type': 'GamdlApiResponseError', 'service': 'wrapper',
              'operation': 'wrapper_context', 'http_status': 502}, **fields)]}


class ServiceHealthTests(unittest.IsolatedAsyncioTestCase):
    def test_only_consecutive_terminal_failures_of_the_same_local_operation(self):
        for reset in (None, {}, {'exceptions': None}, {'exceptions': [True, 1, {}]}, failure(service='apple_music'), failure(service='cdn'),
                failure(operation='wrapper_session'), failure(operation='wrapper_playback'),
                failure(bridge_code='session_expired'), failure(bridge_code='authentication_required'),
                failure(bridge_code='worker_busy'), failure(bridge_code='invalid_params'),
                failure(bridge_retryable=False), *[failure(http_status=n) for n in (200, 401, 403, 404, 429, 500, 503)]):
            with self.subTest(reset=reset):
                guard = ServiceGuard()
                guard.observe(failure())
                self.assertFalse(guard.tripped)
                guard.observe(reset)
                guard.observe(failure())
                self.assertFalse(guard.tripped)
                guard.observe(failure(http_status=504))
                self.assertTrue(guard.tripped)
                guard.observe(None)  # Another already admitted track finished late.
                self.assertTrue(guard.tripped)

    def test_old_or_ambiguous_failure_cannot_trip_a_new_run(self):
        guard = ServiceGuard()
        with patch('apple_service_health.monotonic', side_effect=[0, 300]):
            guard.observe(failure())
            guard.observe(failure())
        self.assertFalse(guard.tripped)
        mixed = failure()
        mixed['exceptions'].append({'service': 'apple_music', 'http_status': 403})
        guard.observe(mixed)
        self.assertFalse(guard.tripped)

    async def test_probe_is_bounded_read_only_and_does_not_change_authentication(self):
        async def hang(*a, **kw):
            await asyncio.Event().wait()
        for response, expected in [((200, {'state': 'authenticated', 'operations': 0}), 'session_only'),
                ((200, {'state': 'expired'}), 'expired'), ((202, {'state': 'restoring'}), 'busy'),
                ((200, {'state': 'logged_out'}), 'logged_out'), ((200, {'state': 'private'}), 'invalid'),
                ((200, {'state': 'authenticated', 'operations': True}), 'invalid'),
                (RuntimeError('private'), 'unavailable'), (hang, 'timeout')]:
            guard = ServiceGuard()
            guard.observe(failure())
            guard.observe(failure())
            recorder = Recorder()
            probe = AsyncMock(return_value=response) if isinstance(response, tuple) else AsyncMock(side_effect=response)
            with patch('apple_integration.wrapper_request', probe), patch('apple_session_lifecycle.get_recorder', return_value=recorder):
                await asyncio.wait_for(check_health(guard, timeout=.05), 1)
            self.assertEqual(probe.await_count, 1)
            self.assertEqual(probe.await_args.args, ('GET', '/session'))
            event = recorder.snapshot()['events'][-1]
            self.assertEqual(event['health_result'], expected)
            self.assertEqual(event['worker_operation'], 'context')
            self.assertEqual(event['failure_streak'], 2)
            self.assertNotIn('private', json.dumps(event))
            self.assertTrue(guard.tripped)

    def test_structural_diagnostics_reject_private_strings_and_invalid_counters(self):
        for bad in (True, -1, 1.5, 1000001, 'PRIVATE', {}, []):
            row = dict(operation='restore', code='session_busy', session_state='PRIVATE', session_blocker='PRIVATE',
                       operations=bad, operation_count=bad, health_result='PRIVATE', account='PRIVATE')
            result = sanitize(row)
            self.assertEqual(result, {'schema_version': 1, 'operation': 'restore', 'code': 'session_busy'})
            history = Recorder()
            history.record('service_health_checked', **row)
            event = history.snapshot()['events'][-1]
            self.assertNotIn('operations', event)
            self.assertNotIn('operation_count', event)
            self.assertNotIn('PRIVATE', json.dumps(event))


    async def test_session_http_errors_preserve_only_explicit_state_and_safe_status(self):
        from apple_music import AppleMusicError
        for status, code, expected in [(403, 'authentication_required', 'logged_out'), (401, 'session_expired', 'expired'),
                    (503, 'worker_busy', 'busy'), (403, None, 'unavailable'), (502, 'internal_error', 'unavailable')]:
            async def reject(*args, diagnostic=None):
                diagnostic.update(http_status=status, native_code=code, other='PRIVATE')
                raise AppleMusicError('session_service_failed', 'PRIVATE')
            guard = ServiceGuard()
            guard.observe(failure())
            guard.observe(failure())
            history = Recorder()
            with patch('apple_integration.wrapper_request', reject), patch('apple_session_lifecycle.get_recorder', return_value=history):
                result = await check_health(guard)
            event = history.snapshot()['events'][-1]
            self.assertEqual(result, expected)
            self.assertEqual(event['http_status'], status)
            self.assertEqual(event['health_result'], expected)
            self.assertNotIn('PRIVATE', str(event))
