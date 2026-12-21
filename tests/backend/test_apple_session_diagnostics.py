"""Offline manual-login diagnostics. No real accounts, guests or passwords (#122)."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import apple_integration as apple
import apple_session_diagnostics as diag
from apple_music import AppleMusicError


class SanitizerTests(unittest.TestCase):
    def tearDown(self):
        diag.clear()

    def test_only_fixed_fields_are_remembered_and_native_values_are_bounded(self):
        value = {'operation': 'login', 'stage': 'native_auth', 'outcome': 'failed', 'code': 'session_login_failed',
            'http_status': 502, 'native_code': 'authentication_failed', 'password': 'private-secret',
            'native': {'stage': 'callback_rejected', 'callback_failure': 'unhandled_dialog', 'apple_error_code': -42,
                'response_type': 4, 'hsa2_requested': False, 'credential_callbacks': 2, 'dialog_callbacks': True,
                'unmatched_dialogs': 100, 'dialog_text': 'private-secret'},
            'exceptions': [{'type': 'private-secret', 'http_status': 403, 'message': 'private-secret'}]}
        diag.remember(value)
        result = diag.latest()
        self.assertEqual(result['native']['apple_error_code'], -42)
        self.assertNotIn('dialog_callbacks', result['native'])
        self.assertNotIn('unmatched_dialogs', result['native'])
        self.assertEqual(result['exceptions'][0]['type'], 'UnknownError')
        self.assertNotIn('private', json.dumps(result))
        result['native']['apple_error_code'] = 99
        self.assertEqual(diag.latest()['native']['apple_error_code'], -42)
        self.assertIsNone(diag.sanitize({'operation': 'private', 'code': []}))

    def test_journal_parser_accepts_only_native_event_not_messages_or_other_records(self):
        lines = [json.dumps({'event': 'other', 'message': 'private-secret'}), json.dumps({
            'event': 'session.auth_diagnostic', 'stage': 'native_response', 'callback_failure': 'none',
            'apple_error_code': 'Some(-42)', 'response_type': 'Some(4)', 'credential_callbacks': 1,
            'dialog_callbacks': 0, 'unmatched_dialogs': 0, 'hsa2_requested': True, 'known_dialog_selected': False,
            'message': 'private-secret', 'timestamp': 'private-secret'})]
        result = diag.parse_native_log('\n'.join(lines))
        self.assertEqual(result['apple_error_code'], -42)
        self.assertEqual(result['response_type'], 4)
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual(diag.parse_native_log('x' * 131073), {})
        self.assertEqual(diag.parse_native_log('{bad json}\n[]'), {})


class RequestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        diag.clear()

    def tearDown(self):
        diag.clear()

    async def request(self, respond, value, path='/session/login'):
        original = httpx.AsyncClient
        with patch.object(apple, 'wrapper_url', return_value='http://127.0.0.1:18080'), \
                patch('gamdl.api.wrapper.WrapperApi.validate_info'), \
                patch.object(apple.httpx, 'AsyncClient', side_effect=lambda **kw: original(transport=httpx.MockTransport(respond), **kw)):
            return await apple.wrapper_request('POST', path, {'password': 'private-secret'}, diagnostic=value)

    async def test_failed_http_responses_keep_exact_service_reason_without_raw_body(self):
        for status, service, expected in [(502, 'authentication_failed', 'session_login_failed'),
                (503, 'worker_busy', 'session_busy'), (502, 'session_validation_api_request_failed', 'session_validation_failed'), (429, 'untrusted-private', 'session_rate_limited'),
                (500, [], 'session_service_failed'), (403, 'session_expired', 'session_login_failed'),
                (400, 'invalid_auth_code', 'invalid_code')]:
            value = diag.begin('login')
            def respond(request):
                return httpx.Response(200, json={}) if request.url.path == '/info' else httpx.Response(status,
                    json={'error': {'code': service, 'message': 'private-secret', 'auth': {'stage': 'native_response', 'apple_error_code': -42}}})
            with self.subTest(status=status, service=service), self.assertRaises(AppleMusicError) as error:
                await self.request(respond, value)
            diag.capture(error.exception, value)
            self.assertEqual(diag.latest()['code'], expected)
            self.assertEqual(diag.latest()['http_status'], status)
            self.assertNotIn('private', json.dumps(apple.safe_http_error(error.exception).detail))

    async def test_timeout_transport_identity_and_invalid_json_are_not_password_errors(self):
        cases = [('timeout', 'session_timeout'), ('transport', 'session_transport_failed'),
            ('identity', 'session_service_failed'), ('json', 'session_invalid_response')]
        for kind, expected in cases:
            value = diag.begin('login')
            def respond(request):
                if kind == 'timeout': raise httpx.ReadTimeout('private-secret', request=request)
                if kind == 'transport': raise httpx.ConnectError('private-secret', request=request)
                if request.url.path == '/info': return httpx.Response(503 if kind == 'identity' else 200, json={})
                return httpx.Response(200, text='private-secret invalid JSON')
            with self.subTest(kind=kind), self.assertRaises(AppleMusicError) as error:
                await self.request(respond, value)
            diag.capture(error.exception, value)
            self.assertEqual(diag.latest()['code'], expected)
            self.assertNotIn('private', json.dumps(diag.latest()))
            if kind == 'identity': self.assertEqual(value['stage'], 'runtime_identity')

    async def test_manual_login_challenge_connect_failure_success_and_logout(self):
        runtime = SimpleNamespace()
        async def denied(*args, diagnostic=None, **kwargs):
            if args[:2] == ('GET', '/session'):
                return 200, {'state': 'logged_out'}
            diagnostic.update(stage='native_auth', http_status=502, native_code='authentication_failed')
            raise AppleMusicError('session_login_failed', 'fixed message')
        with patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                patch('apple_runtime.get_runtime', return_value=runtime), \
                patch.object(diag, 'prepare_native_log', new=AsyncMock()), patch.object(diag, 'collect_native_log', new=AsyncMock()), \
                patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=denied)):
            with self.assertRaises(apple.HTTPException) as error:
                await apple.login_apple(apple.LoginInput(username='+8612345678901', password='private-secret'))
            self.assertEqual(error.exception.detail['session_diagnostic']['http_status'], 502)
            self.assertEqual((await apple.apple_session_diagnostics())['apple_session']['stage'], 'native_auth')
            self.assertNotIn('private', json.dumps(error.exception.detail))
        with patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                patch('apple_runtime.get_runtime', return_value=runtime), \
                patch.object(diag, 'prepare_native_log', new=AsyncMock()), \
                patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {'state': 'logged_out'}), (202, {'challenge_id': 'private-challenge'})])):
            response = await apple.login_apple(apple.LoginInput(username='synthetic', password='private-secret'))
            self.assertEqual(json.loads(response.body)['challenge_id'], 'private-challenge')
            self.assertEqual(diag.latest()['outcome'], 'challenge')
            self.assertNotIn('private', json.dumps(diag.latest()))
        with patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                patch('apple_runtime.get_runtime', return_value=runtime), patch.object(diag, 'prepare_native_log', new=AsyncMock()), \
                patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {}))), \
                patch.object(apple, '_connect', new=AsyncMock(side_effect=RuntimeError('private-secret'))):
            with self.assertRaises(apple.HTTPException) as error:
                await apple.challenge_apple(apple.ChallengeInput(challenge_id='private-challenge', code='123456'))
            self.assertEqual(error.exception.detail['session_diagnostic']['stage'], 'connect')
            self.assertEqual(diag.latest()['code'], 'session_connect_failed')
        with patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                patch('apple_runtime.get_runtime', return_value=runtime), patch.object(diag, 'prepare_native_log', new=AsyncMock()), \
                patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {'state': 'logged_out'}), (200, {})])), \
                patch('auth.set_apple_setting'), patch.object(apple, '_connect', new=AsyncMock(return_value={'authenticated': True})):
            await apple.login_apple(apple.LoginInput(username='synthetic', password='private-secret'))
            self.assertIsNone(diag.latest())
            self.assertIsNone((await apple.apple_session_diagnostics())['apple_session'])

    async def test_owned_windows_logging_requires_only_normal_reopen_and_never_restarts_service(self):
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / 'owner.json'; record.touch()
            runtime = SimpleNamespace(wsl=SimpleNamespace(record_path=record, run=lambda: None),
                _file=AsyncMock(side_effect=['restart_required', 'available']))
            first, second = diag.begin('login'), diag.begin('login')
            await diag.prepare_native_log(runtime, first)
            await diag.prepare_native_log(runtime, second)
            self.assertEqual(first['native_log'], 'restart_required')
            self.assertEqual(second['native_log'], 'restart_required')
            self.assertNotIn(b'systemctl restart', diag.ENABLE_JOURNAL)
            self.assertNotIn(b'systemctl stop', diag.ENABLE_JOURNAL)
            self.assertNotIn(b'rm ', diag.ENABLE_JOURNAL)
            record.unlink()
            value = diag.begin('login'); await diag.prepare_native_log(runtime, value)
            self.assertEqual(value['native_log'], 'external')
            self.assertEqual(runtime._file.await_count, 2)

    async def test_native_log_collection_is_failure_only_bounded_and_read_only(self):
        event = json.dumps({'event': 'session.auth_diagnostic', 'stage': 'callback_rejected',
            'callback_failure': 'unhandled_dialog', 'apple_error_code': 'Some(-42)', 'message': 'private-secret'})
        runtime = SimpleNamespace(wsl=SimpleNamespace(run=lambda: None), _file=AsyncMock(return_value=event))
        value = {**diag.begin('login'), 'native_code': 'authentication_failed', 'native_log': 'available'}
        await diag.collect_native_log(runtime, value)
        self.assertEqual(value['native']['apple_error_code'], -42)
        self.assertNotIn('private', json.dumps(diag.remember({**value, 'code': 'session_login_failed'})))
        self.assertIn('/usr/bin/journalctl', runtime._file.call_args.args)
        value = {**diag.begin('login'), 'native_code': 'worker_busy', 'native_log': 'available'}
        await diag.collect_native_log(runtime, value)
        self.assertEqual(runtime._file.await_count, 1)

    async def test_diagnostic_read_endpoint_requires_the_desktop_capability(self):
        import server
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://127.0.0.1') as client:
            with patch.object(server, '_API_TOKEN', 'synthetic-capability'):
                denied = await client.get('/apple/session-diagnostics')
                accepted = await client.get('/apple/session-diagnostics', headers={'Authorization': 'Bearer synthetic-capability'})
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(accepted.status_code, 200)
        self.assertIsNone(accepted.json()['apple_session'])
        self.assertEqual(accepted.json()['apple_session_lifecycle']['schema_version'], 1)
        self.assertIsInstance(accepted.json()['apple_session_lifecycle']['events'], list)

    async def test_invalid_code_and_logout_clear_stale_failures_without_retaining_challenges(self):
        diag.remember({'operation': 'login', 'code': 'session_timeout', 'stage': 'request', 'outcome': 'failed'})
        with patch.object(apple, 'ensure_idle'), self.assertRaises(apple.HTTPException) as error:
            await apple.challenge_apple(apple.ChallengeInput(challenge_id='private-challenge', code='x'))
        self.assertEqual(error.exception.status_code, 422)
        self.assertEqual(diag.latest()['operation'], 'challenge')
        self.assertEqual(diag.latest()['stage'], 'input')
        with patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                patch.object(apple, '_restore_disabled', False), patch.object(apple, '_restore_state', {}), \
                patch('auth.set_apple_setting'), patch.object(apple, 'get_provider', return_value=SimpleNamespace(close=AsyncMock())), \
                patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {}), (200, {'state': 'logged_out'})])):
            await apple.logout_apple()
        self.assertIsNone(diag.latest())


class SessionValidationTests(unittest.TestCase):
    def test_legacy_and_new_validation_failures_never_become_password_errors(self):
        for native in ['session_validation_failed', *diag.VALIDATION_CODES]:
            value = diag.begin('login')
            result = diag.response_failure(502, {'error': {'code': native, 'retryable': True,
                'restart_required': False, 'body': 'private-token'}}, value)
            self.assertEqual(result, 'session_validation_failed')
            safe = diag.sanitize({**value, 'code': result})
            self.assertEqual(safe['stage'], 'session_validation')
            self.assertEqual(safe['native_code'], native)
            self.assertEqual(safe['http_status'], 502)
            if native in diag.VALIDATION_CODES:
                self.assertEqual((safe['validation_stage'], safe['validation_reason']), diag.VALIDATION_CODES[native])
            self.assertNotIn('private', json.dumps(safe))
        value = diag.begin('login')
        diag.response_failure(502, {'error': {'code': 'session_validation_private-secret'}}, value)
        self.assertNotIn('native_code', value)
        self.assertNotIn('validation_stage', value)

    def test_validation_fields_are_fixed_enums_at_the_report_boundary(self):
        self.assertNotIn('validation_stage', diag.sanitize({'operation': 'login', 'code': 'session_validation_failed',
            'validation_stage': 'private-secret', 'validation_reason': ['request_failed']}))


class AutomaticRestoreSchemaTests(unittest.TestCase):
    def test_automatic_fields_are_whitelisted_and_recovered_state_is_retained(self):
        value = {'operation':'restore','code':'session_restore_failed','stage':'runtime_prepare','outcome':'recovered',
            'automatic':True,'attempt':4,'restore_code':'runtime_health_failed','password':'private-secret'}
        safe = diag.sanitize(value)
        self.assertEqual(safe['automatic'], True)
        self.assertEqual(safe['attempt'], 4)
        self.assertEqual(safe['restore_code'], 'runtime_health_failed')
        self.assertEqual(safe['outcome'], 'recovered')
        self.assertNotIn('private', json.dumps(safe))
        for bad in [-1, 0, 5, True, '4', [], None]:
            self.assertNotIn('attempt', diag.sanitize({**value, 'attempt':bad}))
        safe = diag.sanitize({**value,'automatic':'true','restore_code':'private-secret'})
        self.assertNotIn('automatic', safe)
        self.assertNotIn('restore_code', safe)
