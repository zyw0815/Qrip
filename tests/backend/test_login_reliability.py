"""Offline authentication regressions (#159). No live account or network."""
import asyncio
from contextlib import ExitStack
import json
import os
import socket
import ssl
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
from fastapi import HTTPException
import httpx

import auth
import proxy
import server
from streamrip.client.qobuz import QobuzClient
from streamrip.exceptions import AuthenticationError

PRIVATE = 'DO-NOT-EXPORT'
LOGIN = {'user': {'credential': {'parameters': {'streaming': True}}, 'email': PRIVATE + '@example.org'},
         'user_auth_token': PRIVATE}


class QobuzTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        self.folder = Path(scope.enter_context(tempfile.TemporaryDirectory()))
        self.credentials = self.folder / 'credentials.toml'
        scope.enter_context(patch.dict(os.environ, QRIP_API_TOKEN='desktop'))
        scope.enter_context(patch.multiple(auth, _config=None, _logged_in=False, _qobuz_label='', _DEV_MODE=False,
            _QRIP_CONFIG_PATH=str(self.credentials), _QRIP_SETTINGS_PATH=str(self.folder / 'settings.toml'),
            _apple_settings=dict(auth._APPLE_DEFAULTS)))
        scope.enter_context(patch.object(auth, '_qobuz_session', None, create=True))
        scope.enter_context(patch.multiple(proxy, _detected=True, _proxy=None))
        self.session = SimpleNamespace(headers={}, closed=False, close=AsyncMock())
        self.open = scope.enter_context(patch.object(QobuzClient, 'get_session', new=AsyncMock(return_value=self.session)))
        self.init = scope.enter_context(patch.object(QobuzClient, '_get_app_id_and_secrets',
            new=AsyncMock(return_value=('123456789', [PRIVATE]))))
        self.account = scope.enter_context(patch.object(QobuzClient, '_api_request', new=AsyncMock(return_value=(200, LOGIN))))
        self.check = scope.enter_context(patch.object(QobuzClient, '_request_file_url', new=AsyncMock(return_value=(200, {}))))
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://testserver')
        self.addAsyncCleanup(self.http.aclose)

    async def popup(self, **extra):
        return await self.http.post('/auth/login/google', json={'user_id': '121212', 'token': PRIVATE, **extra})

    async def provider(self):
        return (await auth.auth_status())['providers']['qobuz']

    async def report(self):
        response = await self.http.get('/auth/qobuz/diagnostics')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(PRIVATE, response.text)
        self.assertNotIn('121212', response.text)
        return response.json()

    async def test_probe_timeout_then_proxy_and_playback_denial_keep_separate_evidence(self):
        async def fake_probe(address):
            return True if address else proxy._probe_failed(None, 'timeout')
        endpoint = 'http://user:' + PRIVATE + '@127.0.0.1:7897'
        self.check.return_value = (403, {})
        with patch.object(proxy, '_detected', False), patch.object(proxy, '_system_proxies', return_value=[endpoint]), \
                patch.object(proxy, '_can_reach', side_effect=fake_probe), \
                patch('streamrip.client.client.PROXY_URL', None), patch('streamrip.client.qobuz.PROXY_URL', None):
            result = (await self.popup()).json()['detail']['qobuz_session']
            self.assertEqual(result['direct_probe'], 'timeout')
            self.assertEqual(result['route'], 'system_proxy')
            self.assertEqual(result['upstream_http_status'], 403)
            self.assertEqual(result['stage'], 'client_check')
            self.assertNotIn('127.0.0.1', json.dumps(await self.report()))
            # A cached route does not mean another direct timeout occurred.
            cached = (await self.popup()).json()['detail']['qobuz_session']
            self.assertNotIn('direct_probe', cached)

    async def test_probe_failures_do_not_leak_addresses_or_override_the_account_response(self):
        async def fake_probe(address):
            return proxy._probe_failed(address, 'proxy_http', 407) if address else proxy._probe_failed(None, 'dns')
        self.account.return_value = (429, {})
        with patch.object(proxy, '_detected', False), patch.object(proxy, '_system_proxies', return_value=[PRIVATE]), \
                patch.object(proxy, '_can_reach', side_effect=fake_probe):
            result = (await self.popup()).json()['detail']['qobuz_session']
            self.assertEqual(result['direct_probe'], 'dns')
            self.assertEqual(result['proxy_probe'], 'proxy_http')
            self.assertEqual(result['proxy_probe_http'], 407)
            self.assertEqual(result['upstream_http_status'], 429)
            self.assertEqual(result['route'], 'unverified')
            self.assertNotIn(PRIVATE, json.dumps(result))

    async def test_successful_client_check_wins_over_one_denied_candidate(self):
        self.init.return_value = ('123456789', [PRIVATE, PRIVATE + '2'])
        self.check.side_effect = [(403, {}), (200, {})]
        self.assertEqual((await self.popup()).status_code, 200)
        self.assertTrue((await self.provider())['authenticated'])
        self.assertIsNone((await self.report())['qobuz_session'])

    async def test_client_check_403_is_distinct_from_local_or_account_rejection(self):
        self.check.return_value = (403, {'message': PRIVATE})
        response = await self.popup()
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(PRIVATE, response.text)
        item = response.json()['detail']['qobuz_session']
        self.assertEqual((item['stage'], item['code'], item['upstream_http_status'], item['local_http_status']),
            ('client_check', 'qobuz_check_rejected', 403, 403))
        self.assertFalse(item['retryable'])
        self.assertEqual(item, (await self.report())['qobuz_session'])
        self.assertFalse(self.credentials.exists())
        self.session.close.assert_awaited_once()
        self.assertFalse((await self.provider())['authenticated'])

    async def test_account_rejections_and_bad_responses_do_not_look_like_bad_tokens(self):
        for status, payload, code in [(401, {}, 'qobuz_credentials_rejected'), (403, {}, 'qobuz_access_denied'),
                (429, {}, 'qobuz_rate_limited'), (503, {}, 'qobuz_service_unavailable'),
                (200, {'user': {'credential': {'parameters': {}}}}, 'qobuz_entitlement_unavailable'),
                (200, {'user': {}}, 'qobuz_invalid_response'), (200, None, 'qobuz_invalid_response')]:
            with self.subTest(status=status, code=code):
                self.account.return_value = (status, payload)
                response = await self.popup()
                self.assertEqual(response.json()['detail']['code'], code)
                self.assertNotIn(PRIVATE, response.text)
        self.check.assert_not_awaited()
        self.assertEqual(self.account.await_count, 7)

    async def test_one_failed_check_does_not_override_a_successful_login(self):
        self.init.return_value = ('123456789', ['one', 'two'])
        self.check.side_effect = [(403, {}), (200, {})]
        self.assertEqual((await self.popup()).status_code, 200)
        self.assertTrue((await self.provider())['authenticated'])
        self.assertIsNone((await self.report())['qobuz_session'])

    async def test_failed_replacement_preserves_live_and_saved_account(self):
        self.assertEqual((await self.popup()).status_code, 200)
        previous = self.credentials.read_bytes()
        self.account.return_value = (401, {})
        self.assertEqual((await self.popup(user_id='999', token='other')).status_code, 401)
        self.assertEqual(auth.get_config().session.qobuz.email_or_userid, '121212')
        self.assertEqual(auth.get_config().session.qobuz.password_or_token, PRIVATE)
        self.assertTrue((await self.provider())['authenticated'])
        self.assertEqual(previous, self.credentials.read_bytes())

    async def test_atomic_persistence_errors_do_not_publish_or_destroy_old_config(self):
        self.assertEqual((await self.popup()).status_code, 200)
        before = self.credentials.read_bytes()
        with patch('auth.os.replace', side_effect=OSError(PRIVATE)):
            reply = await self.popup(user_id='999', token='new')
        self.assertEqual(reply.json()['detail']['code'], 'qobuz_storage_failed')
        self.assertNotIn(PRIVATE, reply.text)
        self.assertEqual(before, self.credentials.read_bytes())
        self.assertEqual(auth.get_config().session.qobuz.email_or_userid, '121212')
        self.assertFalse(list(self.folder.glob('.credentials-*')))

    async def test_token_sign_in_requires_account_id_without_guessing_and_escapes_toml(self):
        response = await self.http.post('/auth/login/token', json={'token': PRIVATE})
        self.assertEqual(response.json()['detail']['code'], 'qobuz_user_id_required')
        self.account.assert_not_awaited()
        token = 'fake"\\token'
        response = await self.http.post('/auth/login/token', json={'token': token, 'user_id': '123456'})
        self.assertEqual(response.status_code, 200)
        import tomllib
        self.assertEqual(tomllib.loads(self.credentials.read_text())['qobuz']['password_or_token'], token)
        if os.name != 'nt':
            self.assertEqual(self.credentials.stat().st_mode & 0o777, 0o600)

    async def test_duplicate_sign_in_and_late_completion_after_logout(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(*args):
            entered.set()
            await release.wait()
            return 200, LOGIN
        self.account.side_effect = blocked
        pending = asyncio.create_task(self.popup())
        await asyncio.wait_for(entered.wait(), 2)
        try:
            response = await asyncio.wait_for(self.popup(), .5)
            self.assertEqual(response.status_code, 409)
            await auth.logout('qobuz')
        finally:
            release.set()
            late = await pending
        self.assertEqual(late.status_code, 409)
        self.assertFalse(self.credentials.exists())
        self.assertFalse((await self.provider())['authenticated'])
        self.account.assert_awaited_once()

    async def test_verification_deadline_closes_client_and_allows_retry(self):
        async def stuck(*args):
            await asyncio.Event().wait()
        self.account.side_effect = stuck
        with patch('qobuz_session.LOGIN_TIMEOUT', .05):
            response = await asyncio.wait_for(self.popup(), 2)
        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()['detail']['code'], 'qobuz_timeout')
        self.session.close.assert_awaited_once()
        self.account.side_effect = None
        self.assertEqual((await self.popup()).status_code, 200)

    async def cold_start(self):
        self.assertEqual((await self.popup()).status_code, 200)
        self.account.reset_mock()
        self.check.reset_mock()
        auth._config = None
        status = await self.provider()
        self.assertFalse(status['authenticated'])
        self.assertTrue(status['saved_session'])
        self.account.assert_not_awaited()

    async def test_cold_start_is_single_flight_and_only_retries_transient_failure(self):
        await self.cold_start()
        self.account.side_effect = [(503, {}), (200, LOGIN)]
        with patch('qobuz_session.RESTORE_DELAYS', (0, 0)):
            await asyncio.gather(auth.restore_saved_qobuz(), auth.restore_saved_qobuz())
        self.assertTrue((await self.provider())['authenticated'])
        self.assertEqual(self.account.await_count, 2)
        report = await self.report()
        self.assertIsNone(report['qobuz_session'])
        self.assertEqual([event['outcome'] for event in report['events'][-2:]], ['failed', 'success'])
        self.assertTrue(report['events'][-1]['automatic'])

    async def test_restore_rejected_preserves_disk_and_stops_until_explicit_retry(self):
        await self.cold_start()
        old = self.credentials.read_bytes()
        self.account.return_value = (401, {})
        await auth.restore_saved_qobuz()
        await auth.restore_saved_qobuz()
        self.account.assert_awaited_once()
        self.assertFalse((await self.provider())['authenticated'])
        self.assertEqual(old, self.credentials.read_bytes())
        self.assertEqual((await self.report())['qobuz_session']['code'], 'qobuz_credentials_rejected')
        self.account.return_value = (200, LOGIN)
        self.assertEqual((await self.http.post('/auth/restore/qobuz')).status_code, 200)
        self.assertTrue((await self.provider())['authenticated'])

    async def test_logout_during_restore_does_not_resurrect_the_account(self):
        await self.cold_start()
        entered = asyncio.Event()
        async def blocked(*args):
            entered.set()
            await asyncio.Event().wait()
        self.account.side_effect = blocked
        task = asyncio.create_task(auth.restore_saved_qobuz())
        await asyncio.wait_for(entered.wait(), 1)
        self.assertFalse((await asyncio.wait_for(self.provider(), .2))['authenticated'])
        await asyncio.wait_for(auth.logout('qobuz'), 1)
        await asyncio.gather(task, return_exceptions=True)
        self.assertFalse((await self.provider())['authenticated'])
        self.assertFalse(self.credentials.exists())

    async def test_live_account_rejection_marks_recovery_but_check_403_does_not(self):
        self.assertEqual((await self.popup()).status_code, 200)
        self.check.return_value = (403, {})
        with self.assertRaises(Exception):
            async with auth.qobuz_client():
                self.fail('denied')
        self.assertTrue((await self.provider())['authenticated'])
        self.account.return_value = (401, {})
        with self.assertRaises(AuthenticationError):
            async with auth.qobuz_client():
                self.fail('expired')
        self.assertTrue((await self.provider())['session_recovery_required'])
        self.assertFalse((await self.provider())['authenticated'])

    async def test_network_and_non_json_failures_have_precise_safe_codes(self):
        for exc, code in [(ssl.SSLCertVerificationError(PRIVATE), 'tls'),
                (aiohttp.ClientConnectorDNSError(None, socket.gaierror(PRIVATE)), 'dns'),
                (aiohttp.ClientHttpProxyError(None, (), status=407, message=PRIVATE), 'proxy'),
                (aiohttp.ContentTypeError(None, (), status=403, message=PRIVATE), 'access_denied'),
                (aiohttp.ClientConnectionError(PRIVATE), 'connection')]:
            with self.subTest(reason=code), patch.object(proxy, '_system_proxies', return_value=[]):
                proxy._detected = True
                self.account.side_effect = exc
                response = await self.popup()
                self.assertNotIn(PRIVATE, response.text)
                self.assertEqual(response.json()['detail']['code'], 'qobuz_' + code)
                self.assertNotIn(PRIVATE, json.dumps(await self.report()))
        self.check.assert_not_awaited()

    async def test_rejected_playback_only_is_never_published_as_a_verified_login(self):
        for status, code in [(401, 'check_rejected'), (404, 'client_unavailable'),
                             (429, 'rate_limited'), (502, 'service_unavailable')]:
            with self.subTest(status=status):
                self.check.return_value = status, {}
                response = await self.popup()
                self.assertNotEqual(response.status_code, 200)
                d = response.json()['detail']['qobuz_session']
                self.assertEqual(d['code'], 'qobuz_' + code)
                self.assertEqual(d['upstream_http_status'], status)
                self.assertFalse((await self.provider())['authenticated'])
        self.assertFalse(self.credentials.exists())

    async def test_malformed_entitlement_or_empty_session_is_not_a_credentials_rejection(self):
        for payload in [{'user': {'credential': {'parameters': 'malformed'}}, 'user_auth_token': PRIVATE},
                {'user': None}, {**LOGIN, 'user_auth_token': '  '}]:
            with self.subTest(fields=len(payload)):
                self.account.return_value = 200, payload
                response = await self.popup()
                self.assertEqual(response.json()['detail']['code'], 'qobuz_invalid_response')
                self.assertNotIn(PRIVATE, response.text)
        self.check.assert_not_awaited()

    async def test_qobuz_live_rejection_stops_queued_credential_replays(self):
        await self.popup()
        self.account.return_value = 401, {}
        with self.assertRaises(AuthenticationError):
            async with auth.qobuz_client():
                self.fail('expired account')
        self.account.reset_mock()
        with self.assertRaises(HTTPException) as caught:
            async with auth.qobuz_client():
                self.fail('should require explicit recovery')
        self.assertEqual(caught.exception.status_code, 401)
        self.account.assert_not_awaited()

    async def test_manual_restore_cancels_pending_automatic_retries(self):
        await self.cold_start()
        self.account.side_effect = [(503, {}), (200, LOGIN)]
        with patch('qobuz_session.RESTORE_DELAYS', (10, 10)):
            task = asyncio.create_task(auth.restore_saved_qobuz())
            for _ in range(100):
                if (await self.provider()).get('restore_state') == 'retry_wait':
                    break
                await asyncio.sleep(.01)
            self.assertEqual((await self.provider())['restore_state'], 'retry_wait')
            result = await asyncio.wait_for(self.http.post('/auth/restore/qobuz'), 1)
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.account.await_count, 2)
        self.assertTrue((await self.provider())['authenticated'])
        self.assertIsNone(auth._qobuz_session.auto_task)

    async def test_history_is_bounded_rechecked_on_reload_and_never_repairs_corrupt_credentials_silently(self):
        from qobuz_session import QobuzSession
        history = self.folder / 'history.json'
        history.write_text(json.dumps([{'operation': 'restore', 'outcome': 'failed', 'stage': 'user_login',
            'code': 'qobuz_access_denied', 'upstream_http_status': True, 'token': PRIVATE}] * 20))
        report = QobuzSession(history).snapshot()
        self.assertEqual(len(report['events']), 16)
        self.assertNotIn(PRIVATE, json.dumps(report))
        self.assertNotIn('upstream_http_status', json.dumps(report))
        history.write_text('not json')
        self.assertFalse(QobuzSession(history).snapshot()['events'])
        history.write_bytes(b'A' * 65537)
        self.assertFalse(QobuzSession(history).snapshot()['events'])

    async def test_real_request_late_rejection_cannot_sign_out_a_new_account(self):
        self.assertEqual((await self.popup()).status_code, 200)
        entered, release = asyncio.Event(), asyncio.Event()
        async def delayed():
            entered.set()
            await release.wait()
            raise AuthenticationError(PRIVATE)
        old_client = SimpleNamespace(login_stage='user_login', login_http_status=401, login=delayed)
        task = asyncio.create_task(auth.login_for_request(old_client))
        await asyncio.wait_for(entered.wait(), 1)
        self.assertEqual((await self.popup(user_id='999')).status_code, 200)
        release.set()
        with self.assertRaises(AuthenticationError):
            await task
        self.assertTrue((await self.provider())['authenticated'])
        self.assertEqual(auth.get_config().session.qobuz.email_or_userid, '999')

    async def test_credential_and_diagnostic_writes_are_independent(self):
        with patch('qobuz_session.tempfile.NamedTemporaryFile', side_effect=OSError(PRIVATE)):
            self.assertEqual((await self.popup()).status_code, 200)
        self.assertTrue(self.credentials.exists())
        self.assertEqual((await self.report())['events'][-1]['outcome'], 'success')

    async def test_automatic_attempts_stop_at_budget_and_on_rate_limit(self):
        for status, attempts in [(503, 3), (429, 1), (403, 1)]:
            self.account.side_effect = None
            self.account.return_value = 200, LOGIN
            await self.cold_start()
            self.account.return_value = status, {}
            with patch('qobuz_session.RESTORE_DELAYS', (0, 0)):
                await auth.restore_saved_qobuz()
            self.assertEqual(self.account.await_count, attempts)
            self.assertEqual((await self.provider())['restore_state'], 'failed')
            self.assertNotIn('retry_delay_s', (await self.report())['qobuz_session'])

    async def test_logout_wins_even_while_manual_login_waits_for_auto_cancellation(self):
        await self.cold_start()
        entered, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def hold(*_):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelling.set()
                await release.wait()
                raise
        self.account.side_effect = hold
        automatic = asyncio.create_task(auth.restore_saved_qobuz())
        await asyncio.wait_for(entered.wait(), 1)
        manual = asyncio.create_task(self.popup(user_id='234'))
        await asyncio.wait_for(cancelling.wait(), 1)
        self.account.side_effect = None
        logout = asyncio.create_task(auth.logout('qobuz'))
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(automatic, logout, return_exceptions=True), 2)
        self.assertEqual((await asyncio.wait_for(manual, 2)).status_code, 409)
        self.assertFalse(self.credentials.exists())
        self.assertFalse((await self.provider())['authenticated'])

    async def test_bad_credentials_file_is_not_sent_or_reported_verbatim(self):
        for data in ['[qobuz]\nemail_or_userid = [1]\npassword_or_token = "secret"', 'bad=' + PRIVATE]:
            self.credentials.write_text(data)
            auth._config = None
            self.assertFalse((await self.provider())['authenticated'])
            await auth.restore_saved_qobuz()
            self.account.assert_not_awaited()
            self.assertEqual((await self.report())['qobuz_session']['code'], 'qobuz_saved_invalid')


class AppleReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import apple_integration as apple
        from apple_session_lifecycle import Recorder
        self.apple = apple
        self.diag = apple.session_diagnostics
        self.history = Recorder()
        scope = ExitStack()
        self.scope = scope
        self.addCleanup(scope.close)
        scope.enter_context(patch.dict(os.environ, QRIP_API_TOKEN='fixture'))
        scope.enter_context(patch.multiple(apple, _session_lock=asyncio.Lock(), _pending_account=None,
            _restore_state={'state': 'not_started'}, _restore_task=None, _restore_attempted=False,
            _restore_retry_handle=None, _restore_retry_step=0, _restore_disabled=False, _RESTORE_DELAYS=(0, 0)))
        scope.enter_context(patch.object(apple, 'ensure_idle'))
        scope.enter_context(patch.object(apple, '_logout_pending', return_value=False))
        scope.enter_context(patch.object(auth, 'apple_settings', return_value={'apple_connected': True}))
        scope.enter_context(patch.object(auth, 'apple_account_label', return_value=''))
        scope.enter_context(patch.object(auth, 'set_apple_setting'))
        scope.enter_context(patch.object(apple.session_lifecycle, 'get_recorder', return_value=self.history))
        scope.enter_context(patch.object(apple.session_lifecycle, 'observe', new=AsyncMock()))
        scope.enter_context(patch.multiple(self.diag, _last=None, prepare_native_log=AsyncMock(), collect_native_log=AsyncMock()))
        self.runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}), url='http://127.0.0.1:18080')
        scope.enter_context(patch('apple_runtime.get_runtime', return_value=self.runtime))
        self.provider = SimpleNamespace(status=lambda: {'authenticated': False}, connect_wrapper=AsyncMock())
        scope.enter_context(patch.object(apple, 'get_provider', return_value=self.provider))
        self.connect = scope.enter_context(patch.object(apple, '_connect', new=AsyncMock(return_value={'authenticated': True})))
        scope.enter_context(patch('gamdl.api.wrapper.WrapperApi.validate_info'))
        self.calls = []
        self.replies = []
        def respond(request):
            if request.url.path == '/info':
                return httpx.Response(200, json={})
            self.calls.append((request.method, request.url.path))
            status, data = self.replies.pop(0)
            return httpx.Response(status, json=data)
        original = httpx.AsyncClient
        scope.enter_context(patch.object(apple.httpx, 'AsyncClient',
            side_effect=lambda **kw: original(transport=httpx.MockTransport(respond), **kw)))
        self.addCleanup(apple._cancel_restore_retry)

    async def test_saved_session_expired_identical_diagnostic_for_automatic_and_manual(self):
        for automatic in (True, False):
            with self.subTest(automatic=automatic):
                self.replies = [(200, {'state': 'expired'}), (403, {'error': {'code': 'session_expired',
                    'message': PRIVATE, 'retryable': True}})]
                if automatic:
                    await self.apple.restore_saved_session()
                else:
                    with self.assertRaises(HTTPException) as raised:
                        await self.apple.restore_apple()
                    self.assertEqual(raised.exception.status_code, 401)
                    self.assertEqual(raised.exception.detail['code'], 'session_expired')
                diag = self.diag.latest()
                self.assertEqual((diag['code'], diag['restore_code'], diag['http_status']),
                                 ('session_expired', 'session_expired', 403))
                self.assertEqual(diag['request_step'], 'restore')
                self.assertFalse(diag['retryable'])
                self.assertIsNone(self.apple._restore_retry_handle)
                self.assertNotIn(PRIVATE, json.dumps(self.history.snapshot()))
                self.assertEqual(self.calls[-2:], [('GET', '/session'), ('POST', '/session/restore')])

    async def test_reconnect_busy_authenticated_waits_then_attaches_read_only(self):
        self.scope.enter_context(patch.object(self.apple, '_RECHECK_DELAYS', (0, 0)))
        for auto in (False, True):
            for key in ('operation_count', 'operations'):
                for counts in ((2, 0), (2, 1, 0), (1, 1, 1)):
                    with self.subTest(auto=auto, key=key, counts=counts):
                        self.calls.clear()
                        self.connect.reset_mock()
                        self.replies = [(200, {'state': 'authenticated', key: n, 'user': PRIVATE}) for n in counts]
                        result = await self.apple._restore_session_once(self.runtime, {'automatic': auto, 'operation': 'restore'})
                        self.assertTrue(result['authenticated'])
                        self.assertEqual(self.calls, [('GET', '/session')] * len(counts))
                        self.connect.assert_awaited_once()
                        self.assertTrue(self.connect.await_args.args[0]['_attach_only'])
                        self.assertNotIn(PRIVATE, json.dumps(self.history.snapshot()))

    async def test_busy_recheck_never_falls_through_to_restore_or_switch(self):
        self.scope.enter_context(patch.object(self.apple, '_RECHECK_DELAYS', (0, 0)))
        initial = {'state': 'authenticated', 'operations': 2}
        for changed in [{'state': state} for state in ('expired', 'logged_out', 'challenge', 'busy', 'unknown')] + [
                {**initial, 'operations': -1}, {**initial, 'operation_count': 0}, {**initial, 'operations': '2'},
                {**initial, 'operations': 3}, {**initial, 'operations': 1}, {**initial, 'operations': True}, {'state': 'authenticated'}]:
            with self.subTest(session=changed):
                self.calls.clear()
                self.replies = [(200, initial), (200, changed), (200, changed)]
                with self.assertRaises(HTTPException):
                    await self.apple.restore_apple()
                self.assertTrue(2 <= len(self.calls) <= 3)
                self.assertTrue(all(call == ('GET', '/session') for call in self.calls))
                self.connect.assert_not_awaited()

    async def test_busy_counts_and_reason_survive_sanitized_login_failure(self):
        self.replies = [(200, {'state': 'authenticated', 'operation_count': 0, 'operations': 2, 'extra': PRIVATE})]
        with self.assertRaises(HTTPException):
            await self.apple.restore_apple()
        for value in (self.diag.latest(), self.history.snapshot()['events'][-1]):
            self.assertEqual(value['session_state'], 'authenticated')
            self.assertEqual(value['operation_count'], 0)
            self.assertEqual(value['operations'], 2)
            self.assertEqual(value['session_blocker'], 'invalid_counts')
            self.assertNotIn(PRIVATE, json.dumps(value))

    async def test_reconnect_never_treats_actual_inflight_work_as_a_stale_counter(self):
        self.scope.enter_context(patch.object(self.apple, '_RECHECK_DELAYS', (0, 0)))
        self.scope.enter_context(patch('apple_worker.has_work', return_value=True))
        self.replies = [(200, {'state': 'authenticated', 'operations': 2})] * 3
        with self.assertRaises(HTTPException):
            await self.apple.restore_apple()
        self.connect.assert_not_awaited()
        self.assertEqual(self.diag.latest()['session_blocker'], 'local_work')

    async def test_recheck_cancel_releases_lock_and_never_sends_credentials(self):
        self.scope.enter_context(patch.object(self.apple, '_RECHECK_DELAYS', (30, 30)))
        self.replies = [(200, {'state': 'authenticated', 'operations': 1})]
        task = asyncio.create_task(self.apple.restore_apple())
        async with asyncio.timeout(2):
            while not self.calls:
                await asyncio.sleep(.005)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.apple._session_lock.locked())
        self.assertFalse(self.apple._manual_pending)
        self.assertEqual(self.calls, [('GET', '/session')])
        self.connect.assert_not_awaited()


    async def test_automatic_restore_uses_existing_session_without_any_post(self):
        self.replies = [(200, {'state': 'authenticated'})]
        await self.apple.restore_saved_session()
        self.assertEqual(self.calls, [('GET', '/session')])
        self.connect.assert_awaited_once()
        self.assertEqual(self.connect.await_args.args[0]['stage'], 'connect')

    async def test_pending_challenge_stops_automatic_restore_without_submitting_anything(self):
        self.replies = [(200, {'state': 'challenge_required', 'challenge_id': PRIVATE})]
        await self.apple.restore_saved_session()
        self.assertEqual(self.calls, [('GET', '/session')])
        self.assertEqual(self.diag.latest()['code'], 'verification_required')
        self.assertIsNone(self.apple._restore_retry_handle)
        self.connect.assert_not_awaited()
        self.assertNotIn(PRIVATE, json.dumps(self.history.snapshot()))

    async def test_busy_and_unknown_states_never_send_restore_or_attach(self):
        for data in [{'state': 'logged_out', 'operation_count': 1}, {'state': 'mystery'}, {'state': 'expired', 'operation_count': True},
                     {'state': 'logged_out', 'operations': 1}, {'state': 'expired', 'operations': '0'},
                     {'state': 'authenticated', 'operation_count': 0, 'operations': 2}]:
            with self.subTest(state=data):
                self.calls.clear()
                self.replies = [(200, data)]
                with self.assertRaises(HTTPException):
                    await self.apple.restore_apple()
                self.assertEqual(self.calls, [('GET', '/session')])
                self.connect.assert_not_awaited()

    async def test_unknown_response_after_restore_must_not_be_attached(self):
        self.replies = [(200, {'state': 'logged_out'}), (200, {'state': 'unrecognized'})]
        with self.assertRaises(HTTPException) as raised:
            await self.apple.restore_apple()
        self.assertEqual(raised.exception.detail['code'], 'session_invalid_response')
        self.connect.assert_not_awaited()

    async def test_automatic_transport_recovery_reattaches_instead_of_replaying_post(self):
        self.replies = [(200, {'state': 'logged_out'}), (200, {'state': 'authenticated'}),
                        (200, {'state': 'authenticated'})]
        self.connect.side_effect = [httpx.ConnectError(PRIVATE), {'authenticated': True}]
        await self.apple.restore_saved_session()
        self.assertEqual(self.calls, [('GET', '/session'), ('POST', '/session/restore'), ('GET', '/session')])
        self.assertEqual(self.connect.await_count, 2)
        self.assertEqual(self.diag.latest()['outcome'], 'recovered')

    async def test_duplicate_password_submission_is_rejected_instead_of_queued(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def block(method, path, *args, **kwargs):
            self.calls.append((method, path))
            if method == 'GET':
                return 200, {'state': 'logged_out'}
            entered.set()
            await release.wait()
            raise self.apple.AppleMusicError('session_login_failed', 'fixed')
        user = self.apple.LoginInput(username='test@example.org', password=PRIVATE)
        with patch.object(self.apple, 'wrapper_request', side_effect=block):
            first = asyncio.create_task(self.apple.login_apple(user))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                with self.assertRaises(HTTPException) as error:
                    await asyncio.wait_for(self.apple.login_apple(user), .3)
                self.assertEqual(error.exception.status_code, 409)
            finally:
                release.set()
                await asyncio.gather(first, return_exceptions=True)
        self.assertEqual(self.calls, [('GET', '/session'), ('POST', '/session/login')])

    async def test_attempt_history_keeps_native_fields_and_duration_after_next_login(self):
        self.replies = [(200, {'state': 'logged_out'}), (502, {'error': {'code': 'authentication_failed',
            'message': PRIVATE, 'auth': {'stage': 'native_response', 'response_type': 4, 'hsa2_requested': False,
                                        'dialog_text': PRIVATE, 'account': PRIVATE}}}),
            (200, {'state': 'logged_out'}), (202, {'challenge_id': PRIVATE})]
        request = self.apple.LoginInput(username='test@example.org', password=PRIVATE)
        with self.assertRaises(HTTPException):
            await self.apple.login_apple(request)
        await self.apple.login_apple(request)
        report = self.history.snapshot()
        failed = [row for row in report['events'] if row['event'] == 'session_request_failed'][-1]
        self.assertEqual(failed['native'], {'stage': 'native_response', 'response_type': 4, 'hsa2_requested': False})
        self.assertEqual(failed['request_step'], 'login')
        self.assertGreaterEqual(failed['duration_ms'], 0)
        self.assertNotIn(PRIVATE, json.dumps(report))
        self.assertNotIn('test@example', json.dumps(report))
        self.assertEqual(self.diag.latest()['outcome'], 'challenge')

    async def test_expired_challenge_cancel_is_idempotent_but_code_submission_is_not_retried(self):
        self.replies = [(404, {'error': {'code': 'no_pending_challenge'}})] * 2
        with self.assertRaises(HTTPException) as error:
            await self.apple.challenge_apple(self.apple.ChallengeInput(challenge_id='test', code='123456'))
        self.assertEqual(error.exception.detail['code'], 'invalid_challenge')
        result = await self.apple.challenge_apple(self.apple.ChallengeInput(challenge_id='test', code=''))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.calls, [('POST', '/session/challenge')] * 2)
        self.connect.assert_not_awaited()

    async def test_202_without_a_usable_challenge_id_is_not_success(self):
        for bad in ({}, {'challenge_id': True}, {'challenge_id': ''}):
            self.replies = [(200, {'state': 'logged_out'}), (202, bad)]
            with self.assertRaises(HTTPException) as error:
                await self.apple.login_apple(self.apple.LoginInput(username='test', password=PRIVATE))
            self.assertEqual(error.exception.detail['code'], 'session_invalid_response')
        self.connect.assert_not_awaited()


    async def test_preflight_failure_is_exportable_without_a_second_password_submission(self):
        self.replies = [(200, {'state': 'authenticated'})]
        with self.assertRaises(HTTPException) as caught:
            await self.apple.login_apple(self.apple.LoginInput(username=PRIVATE, password=PRIVATE))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.calls, [('GET', '/session')])
        detail = caught.exception.detail['session_diagnostic']
        self.assertEqual(detail['code'], 'session_already_authenticated')
        self.assertEqual(detail['request_step'], 'session_status')
        self.assertEqual(detail['http_status'], 200)
        self.assertNotIn(PRIVATE, json.dumps(self.history.snapshot()))

    async def test_explicit_logged_out_login_response_is_not_attached(self):
        self.replies = [(200, {'state': 'logged_out'}), (200, {'state': 'logged_out'})]
        with self.assertRaises(HTTPException) as caught:
            await self.apple.login_apple(self.apple.LoginInput(username=PRIVATE, password=PRIVATE))
        self.assertEqual(caught.exception.detail['code'], 'session_invalid_response')
        self.connect.assert_not_awaited()
        self.assertEqual(self.calls.count(('POST', '/session/login')), 1)
