"""Provider routing, settings migration and common serial queue regressions (#101)."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, AsyncMock, patch

from fastapi import HTTPException
import httpx

import apple_integration as apple
import auth
import config_api
import download as d
import search
from streamrip.config import Config


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.saved = dict(auth._apple_settings)
        self.patches = ExitStack()
        self.patches.enter_context(patch.object(auth, '_config', None))
        self.patches.enter_context(patch.object(auth, '_logged_in', False))
        self.patches.enter_context(patch.object(auth, '_QRIP_SETTINGS_PATH', str(Path(self.directory.name) / 'settings.toml')))
        self.patches.enter_context(patch.object(auth, '_QRIP_CONFIG_PATH', str(Path(self.directory.name) / 'credentials.toml')))

    def tearDown(self):
        self.patches.close()
        auth._apple_settings.clear()
        auth._apple_settings.update(self.saved)
        self.directory.cleanup()

    def test_old_qobuz_settings_are_preserved_and_apple_defaults_added(self):
        Path(auth._QRIP_SETTINGS_PATH).write_text('[settings]\nquality = 3\ndownload_folder = "/old/music"\n')
        cfg = auth.get_config()
        self.assertEqual(cfg.session.qobuz.quality, 3)
        self.assertEqual(cfg.session.downloads.folder, '/old/music')
        self.assertEqual(auth.apple_settings()['apple_quality'], 2)
        self.assertFalse(auth.apple_settings()['apple_flac'])
        auth.set_apple_setting('apple_flac', True)
        auth._config = None
        restored = auth.get_config()
        self.assertEqual(restored.session.qobuz.quality, 3)
        self.assertEqual(restored.session.downloads.folder, '/old/music')
        self.assertTrue(auth.apple_settings()['apple_flac'])
        if os.name != 'nt':
            self.assertEqual(Path(auth._QRIP_SETTINGS_PATH).stat().st_mode & 0o777, 0o600)

    def test_bad_settings_degrade_to_defaults(self):
        Path(auth._QRIP_SETTINGS_PATH).write_text('invalid toml!')
        self.assertEqual(auth.apple_settings()['apple_quality'], 2)

    def test_invalid_apple_types_and_caps_do_not_persist(self):
        for key, value in [('apple_quality', -1), ('apple_quality', 4), ('apple_quality', True),
                           ('apple_flac', 'true'), ('apple_flac', 1)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                auth.set_apple_setting(key, value)
        self.assertFalse(Path(auth._QRIP_SETTINGS_PATH).exists())


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_qobuz_and_apple_auth_are_independent(self):
        provider = SimpleNamespace(status=lambda: {'authenticated': True, 'lossless_only': True})
        with patch.object(auth, 'get_config'), patch.object(auth, '_logged_in', False), \
             patch.object(auth, '_DEV_MODE', False), patch.object(apple, 'get_provider', return_value=provider):
            status = await auth.auth_status()
        self.assertTrue(status['authenticated'])
        self.assertFalse(status['providers']['qobuz']['authenticated'])
        self.assertTrue(status['providers']['apple_music']['authenticated'])

    async def test_apple_catalog_routes_do_not_use_qobuz(self):
        provider = SimpleNamespace(search=AsyncMock(return_value={'results': [], 'total': 0}),
            resolve=AsyncMock(return_value={'type': 'track', 'data': {'id': '7'}}),
            tracks=AsyncMock(return_value={'tracks': []}))
        with patch.object(apple, 'get_provider', return_value=provider), \
             patch.object(search, 'qobuz_client', side_effect=AssertionError('wrong provider')):
            await search.search(search.SearchRequest(query='test', source='apple_music'))
            await search.resolve(search.ResolveRequest(url='https://music.apple.com/cn/album/test/1?i=7'))
            await search.get_album_tracks('1', 'album', 'apple_music')
        provider.search.assert_awaited_once_with('test', 'album', 0)
        provider.resolve.assert_awaited_once()
        provider.tracks.assert_awaited_once_with('1', 'album')

    async def test_no_desktop_token_never_auto_restores(self):
        with patch.dict("os.environ", {}, clear=True), \
             patch.object(apple, "_restore_attempted", False), \
             patch.object(apple, "wrapper_request", new=AsyncMock()) as request:
            await apple.restore_saved_session()
            request.assert_not_awaited()

    async def test_invalid_link_is_rejected_before_any_qobuz_login(self):
        for url in ("https//music.apple.com/cn/album/7", "https://evil.invalid/album/7", "file:///album/7"):
            with patch.object(search, "qobuz_client", side_effect=AssertionError("must not log in")):
                with self.assertRaises(HTTPException) as error:
                    await search.resolve(search.ResolveRequest(url=url))
                self.assertEqual(error.exception.status_code, 400)
                self.assertEqual(error.exception.detail["code"], "invalid_url")

    async def test_login_password_is_not_normalized_but_phone_spacing_is(self):
        secret = ' secret \\"unicode 密码 '
        with patch.object(apple, 'ensure_idle'), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {'state': 'logged_out'}), (202, {'challenge_id': 'a', 'kind': 'code'})])) as request:
            response = await apple.login_apple(apple.LoginInput(username='+86 123 456 78901', password=secret))
        self.assertEqual(response.status_code, 202)
        self.assertEqual(request.call_args.args[2], {'username': '+8612345678901', 'password': secret})
        self.assertNotIn(secret, response.body.decode())

    async def test_invalid_code_never_reaches_wrapper(self):
        for code in ('12345', '１２３４５６', '12345a'):
            with patch.object(apple, 'ensure_idle'), patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
                with self.assertRaises(HTTPException):
                    await apple.challenge_apple(apple.ChallengeInput(challenge_id='a', code=code))
                request.assert_not_awaited()

    async def test_active_apple_download_blocks_session_mutation(self):
        with patch.object(d, '_downloading', {'apple:7': {'source': 'apple_music'}}):
            with self.assertRaises(HTTPException) as failure:
                apple.ensure_idle()
            self.assertEqual(failure.exception.status_code, 409)


class PendingChallengeTests(unittest.IsolatedAsyncioTestCase):
    async def recover(self, status, payload, *, submission=None):
        info = {'version': '1.0.1', 'protocol_version': 1, 'architecture': 'x86_64',
            'profile': 'apple-music-1109-x86_64', 'context_supported': True,
            'context_format': 'temari', 'decryption': 'client_side'}
        calls = []
        def request(req):
            calls.append((req.method, req.url.path))
            if req.url.path == '/info' or submission is None:
                self.assertEqual(req.content, b'')
            else:
                self.assertEqual(json.loads(req.content), submission)
            return httpx.Response(200, json=info) if req.url.path == '/info' else httpx.Response(status, json=payload)
        client = httpx.AsyncClient
        with patch('apple_integration.httpx.AsyncClient',
                side_effect=lambda **kwargs: client(transport=httpx.MockTransport(request), **kwargs)):
            if submission is None:
                response = await apple.pending_apple_challenge()
            else:
                from fastapi.responses import JSONResponse
                code, result = await apple.wrapper_request('POST', '/session/challenge', submission)
                response = JSONResponse(status_code=code, content=result)
        self.assertEqual(calls, [('GET', '/info'), ('POST' if submission is not None else 'GET', '/session/challenge')])
        return response

    async def test_recovery_exposes_only_the_pending_challenge(self):
        response = await self.recover(202, {'status': 'challenge', 'kind': 'two_factor',
            'challenge_id': 'synthetic-challenge', 'username': 'private-account', 'token': 'private-session'})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(json.loads(response.body), {'status': 'challenge', 'kind': 'two_factor',
            'challenge_id': 'synthetic-challenge'})

    async def test_no_pending_challenge_is_a_normal_empty_state(self):
        response = await self.recover(404, {'error': {'code': 'no_pending_challenge', 'retryable': False, 'restart_required': False}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.body), {'pending': False})

    async def test_expired_submission_has_a_safe_restart_signin_code(self):
        from apple_music import AppleMusicError
        with self.assertRaises(AppleMusicError) as failure:
            await self.recover(400, {'error': {'code': 'invalid_challenge'}},
                submission={'challenge_id': 'synthetic-challenge', 'code': '000000'})
        self.assertEqual(failure.exception.code, 'invalid_challenge')

    async def test_cancelling_an_expired_challenge_can_clear_the_form(self):
        response = await self.recover(404, {'error': {'code': 'no_pending_challenge'}},
            submission={'challenge_id': 'synthetic-challenge', 'code': ''})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.body), {'state': 'logged_out'})


class StartupRestoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.patches = ExitStack()
        self.settings = {'apple_connected': True}
        self.state = {'authenticated': False}
        self.provider = SimpleNamespace(status=lambda: dict(self.state))
        self.patches.enter_context(patch.dict('os.environ', {'QRIP_API_TOKEN': 'test-desktop-capability'}, clear=True))
        self.patches.enter_context(patch.object(apple, '_restore_attempted', False))
        self.patches.enter_context(patch.object(apple, '_restore_task', None))
        self.patches.enter_context(patch.object(apple, '_restore_disabled', False))
        self.patches.enter_context(patch.object(apple, '_restore_state', {'state': 'not_started'}))
        self.patches.enter_context(patch.object(apple, '_restore_retry_handle', None, create=True))
        self.patches.enter_context(patch.object(apple, '_restore_retry_step', 0, create=True))
        self.patches.enter_context(patch.object(apple.session_diagnostics, '_last', None))
        self.patches.enter_context(patch.object(apple, '_session_lock', asyncio.Lock()))
        self.patches.enter_context(patch.object(apple, 'ensure_idle'))
        self.patches.enter_context(patch.object(apple, 'get_provider', return_value=self.provider))
        self.patches.enter_context(patch.object(auth, 'apple_settings', side_effect=lambda: dict(self.settings)))
        self.patches.enter_context(patch.object(auth, 'get_config', return_value=Config.defaults()))
        self.patches.enter_context(patch.object(auth, '_logged_in', False))
        self.patches.enter_context(patch.object(auth, '_DEV_MODE', False))

    def tearDown(self):
        handle = getattr(apple, '_restore_retry_handle', None)
        if handle is not None:
            handle.cancel()
        self.patches.close()

    async def test_first_auth_poll_and_background_restore_keep_qobuz_independent(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def prepare():
            entered.set(); await release.wait(); return {'state': 'ready'}
        async def connect(diagnostic=None):
            self.state['authenticated'] = True; apple._set_restore('complete'); return dict(self.state)
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=connect)):
            first = await asyncio.wait_for(auth.auth_status(), 0.2)
            self.assertEqual(first['apple_restore'], {'state': 'not_started', 'saved_session': True})
            task = asyncio.create_task(apple.restore_saved_session())
            await entered.wait()
            status = await asyncio.wait_for(auth.auth_status(), 0.2)
            self.assertFalse(status['authenticated'])
            self.assertEqual(status['apple_restore']['state'], 'restoring')
            with patch.object(auth, '_logged_in', True):
                qobuz = await asyncio.wait_for(auth.auth_status(), 0.2)
            self.assertTrue(qobuz['authenticated']); self.assertTrue(qobuz['providers']['qobuz']['authenticated'])
            self.assertEqual(qobuz['apple_restore']['state'], 'restoring')
            release.set(); await task
            self.assertEqual((await auth.auth_status())['apple_restore']['state'], 'complete')
            request.assert_awaited_once_with('GET', '/session', diagnostic=ANY)

    async def test_without_saved_session_or_desktop_token_login_is_available(self):
        self.settings['apple_connected'] = False
        self.assertEqual((await auth.auth_status())['apple_restore'], {'state': 'not_needed', 'saved_session': False})
        self.settings['apple_connected'] = True
        with patch.dict('os.environ', {}, clear=True):
            status = await auth.auth_status()
        self.assertEqual(status['apple_restore']['state'], 'not_needed')

    async def test_missing_apple_package_is_real_restore_failure_not_authenticated(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'needs_package', 'code': 'apple_package_required'}))
        with patch('apple_runtime.get_runtime', return_value=runtime), patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
            await apple.restore_saved_session()
            status = await auth.auth_status()
        self.assertEqual(status['apple_restore'], {'state': 'failed', 'code': 'apple_package_required', 'saved_session': True})
        self.assertFalse(status['authenticated']); request.assert_not_awaited()

    async def test_failure_is_sanitized_and_does_not_automatically_loop(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=RuntimeError('private-token-in-url'))) as request:
            await apple.restore_saved_session(); await apple.restore_saved_session()
            status = await auth.auth_status()
        self.assertEqual(status['apple_restore']['code'], 'session_restore_failed')
        self.assertNotIn('private-token', json.dumps(status)); self.assertEqual(request.await_count, 1)

    async def test_restore_timeout_releases_lock_and_explicit_retry_can_succeed(self):
        async def blocked(): await asyncio.Event().wait()
        runtime = SimpleNamespace(prepare=AsyncMock(side_effect=blocked))
        async def connected(diagnostic=None):
            self.state['authenticated'] = True; apple._set_restore('complete'); return dict(self.state)
        with patch('apple_runtime.get_runtime', return_value=runtime), patch.object(apple, '_RESTORE_PREPARE_TIMEOUT', 0.01):
            await apple.restore_saved_session()
            self.assertEqual(apple.apple_restore_status()['code'], 'runtime_prepare_timeout')
            self.assertFalse(apple._session_lock.locked())
            runtime.prepare = AsyncMock(return_value={'state': 'ready'})
            with patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))), \
                 patch.object(apple, '_connect', new=AsyncMock(side_effect=connected)):
                result = await apple.restore_apple()
        self.assertTrue(result['authenticated'])
        self.assertEqual(apple.apple_restore_status(authenticated=True)['state'], 'complete')

    async def test_cancelled_background_restore_does_not_leave_restoring_or_lock(self):
        entered = asyncio.Event()
        async def blocked(): entered.set(); await asyncio.Event().wait()
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=blocked)):
            task = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertEqual(apple.apple_restore_status()['code'], 'session_restore_cancelled')
        self.assertFalse(apple._session_lock.locked())
        self.assertFalse((await auth.auth_status())['authenticated'])

    async def test_connect_marks_complete_and_logout_disables_automatic_restore(self):
        provider = SimpleNamespace(connect_wrapper=AsyncMock(), status=lambda: {'authenticated': True}, close=AsyncMock())
        def save(key, value): self.settings[key] = value
        with patch.object(apple, 'get_provider', return_value=provider), patch.object(apple, 'wrapper_url', return_value='http://127.0.0.1:18099'), \
             patch.object(auth, 'set_apple_setting', side_effect=save), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {}), (200, {'state': 'logged_out'})])):
            await apple._connect()
            self.assertEqual(apple._restore_state['state'], 'complete')
            await apple.logout_apple()
        self.assertFalse(self.settings['apple_connected'])
        self.assertEqual(apple.apple_restore_status(), {'state': 'not_needed', 'saved_session': False})


class RetryingRestoreTests(StartupRestoreTests):
    def setUp(self):
        super().setUp()
        self.patches.enter_context(patch.object(apple, '_restore_task', None, create=True))
        self.patches.enter_context(patch.object(apple, '_restore_disabled', False, create=True))
        self.patches.enter_context(patch.object(apple, '_RESTORE_DELAYS', (0, 0, 0), create=True))
        self.provider.close = AsyncMock()
        self.provider.connect_wrapper = AsyncMock()

    async def connect(self, diagnostic=None):
        self.state['authenticated'] = True
        apple._set_restore('complete')
        return dict(self.state)

    async def test_exhausted_startup_recovers_after_cooldown_without_manual_action(self):
        recovered = asyncio.Event()
        async def connect(diagnostic=None):
            result = await self.connect(); recovered.set(); return result
        runtime = SimpleNamespace(prepare=AsyncMock(side_effect=[
            *[{'state': 'failed', 'code': 'runtime_health_failed'} for _ in range(4)], {'state': 'ready'}]))
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.03, .06), create=True), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=connect)):
            await apple.restore_saved_session()
            status = apple.apple_restore_status()
            self.assertEqual(runtime.prepare.await_count, 4)
            self.assertTrue(status.get('retry_pending'))
            self.assertEqual(status['state'], 'failed')
            await asyncio.wait_for(recovered.wait(), 1)
            await asyncio.wait_for(asyncio.shield(apple._restore_task), 1)
        self.assertEqual(runtime.prepare.await_count, 5)
        self.assertEqual(request.await_count, 1)
        self.assertEqual(apple.apple_restore_status(authenticated=True)['state'], 'complete')
        self.assertFalse(apple.apple_restore_status(authenticated=True).get('retry_pending', False))
        self.assertEqual(apple.session_diagnostics.latest()['outcome'], 'recovered')

    async def test_background_recovery_uses_one_attempt_and_increasing_cooldown(self):
        failures = asyncio.Queue()
        async def prepare():
            failures.put_nowait(1)
            return {'state': 'failed', 'code': 'runtime_health_failed'}
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.04, .08), create=True), \
             patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)):
            await apple.restore_saved_session()
            for _ in range(4): failures.get_nowait()
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(failures.get(), .01)
            await asyncio.wait_for(failures.get(), 1)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(failures.get(), .02)
        self.assertTrue(apple.apple_restore_status().get('retry_pending'))
        self.assertEqual(apple._restore_retry_step, 2)

    async def test_logout_cancels_scheduled_recovery_even_with_forced_restore(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_health_failed'}))
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.02,), create=True), \
             patch.dict('os.environ', {'QRIP_APPLE_AUTO_RESTORE': '1'}), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(auth, 'set_apple_setting', side_effect=lambda k,v: self.settings.update({k:v})), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {}), (200, {'state': 'logged_out'})])) as request:
            await apple.restore_saved_session()
            await apple.logout_apple()
            await asyncio.sleep(.04)
        self.assertEqual(runtime.prepare.await_count, 4)
        self.assertEqual([c.args for c in request.await_args_list], [('POST', '/session/close'), ('GET', '/session')])
        self.assertFalse(apple.apple_restore_status().get('retry_pending', False))
        self.assertFalse(self.settings['apple_connected'])

    async def test_manual_restore_replaces_pending_timer(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_health_failed'}))
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.02,), create=True), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            await apple.restore_saved_session()
            runtime.prepare.return_value = {'state': 'ready'}
            await apple.restore_apple()
            await asyncio.sleep(.04)
        self.assertEqual(runtime.prepare.await_count, 5)
        request.assert_awaited_once()
        self.assertEqual(request.await_args.args, ('GET', '/session'))
        self.assertFalse(apple.apple_restore_status().get('retry_pending', False))

    async def test_terminal_auth_errors_never_schedule_a_later_restore(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.01,), create=True), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=apple.AppleMusicError('authentication_failed', 'secret'))) as request:
            await apple.restore_saved_session()
            await asyncio.sleep(.03)
        self.assertEqual(request.await_count, 1)
        self.assertIsNone(apple._restore_retry_handle)
        self.assertFalse(apple.apple_restore_status().get('retry_pending', False))
        self.assertNotIn('secret', json.dumps(apple.session_diagnostics.latest()))

    async def test_shutdown_cancels_a_pending_retry(self):
        import server
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_health_failed'}), shutdown=AsyncMock())
        self.provider.close = AsyncMock()
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.04,), create=True), \
             patch('apple_runtime.get_runtime', return_value=runtime), patch.object(d, '_worker_task', None):
            async with server.lifespan(server.app):
                await apple.restore_saved_session()
                self.assertIsNotNone(apple._restore_retry_handle)
            await asyncio.sleep(.06)
        self.assertEqual(runtime.prepare.await_count, 4)
        self.assertIsNone(apple._restore_retry_handle)

    async def test_auto_restore_records_runtime_failure_and_attempt_without_private_text(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_health_failed', 'detail':'private-token'}))
        with patch('apple_runtime.get_runtime', return_value=runtime):
            await apple.restore_saved_session()
        diagnostic = apple.session_diagnostics.latest()
        self.assertIsNotNone(diagnostic)
        self.assertTrue(diagnostic['automatic'])
        self.assertEqual(diagnostic['stage'], 'runtime_prepare')
        self.assertEqual(diagnostic['attempt'], 4)
        self.assertEqual(diagnostic['restore_code'], 'runtime_health_failed')
        self.assertNotIn('private', json.dumps(diagnostic))

    async def test_auto_restore_keeps_wrapper_http_and_validation_failure_details(self):
        async def failed(*args, diagnostic=None, **kwargs):
            if diagnostic is not None:
                diagnostic.update(stage='session_validation', http_status=502,
                    native_code='session_validation_music_token_missing', validation_stage='music_token', validation_reason='token_missing')
            raise apple.AppleMusicError('runtime_unavailable', 'do-not-export')
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=AsyncMock(return_value={'state':'ready'}))), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=failed)):
            await apple.restore_saved_session()
        diagnostic = apple.session_diagnostics.latest()
        self.assertIsNotNone(diagnostic)
        self.assertEqual(diagnostic['http_status'], 502)
        self.assertEqual(diagnostic['validation_stage'], 'music_token')
        self.assertEqual(diagnostic['restore_code'], 'runtime_unavailable')
        self.assertNotIn('do-not-export', json.dumps(diagnostic))

    async def test_retry_callback_rechecks_logout_saved_flag_and_existing_authentication(self):
        for saved, authenticated, disabled in [(False, False, False), (True, True, False), (True, False, True)]:
            with self.subTest(saved=saved, authenticated=authenticated, disabled=disabled):
                self.settings['apple_connected'] = saved
                self.state['authenticated'] = authenticated
                with patch.object(apple, '_restore_disabled', disabled), \
                     patch.object(apple, '_restore_with_retries', new=AsyncMock()) as restore:
                    apple._retry_saved_session()
                    await asyncio.sleep(0)
                restore.assert_not_awaited()
                self.assertIsNone(apple._restore_retry_handle)

    async def test_cooldown_is_capped_and_session_lock_defers_without_starting_a_second_task(self):
        with patch.object(apple, '_restore_retry_step', 100):
            apple._schedule_restore_retry('runtime_unavailable')
            handle = apple._restore_retry_handle
            self.assertAlmostEqual(handle.when() - asyncio.get_running_loop().time(), 300, delta=1)
            apple._cancel_restore_retry()
        apple._set_restore('failed', 'runtime_unavailable')
        async with apple._session_lock:
            with patch.object(apple, '_restore_with_retries', new=AsyncMock()) as restore:
                apple._retry_saved_session()
                await asyncio.sleep(0)
            restore.assert_not_awaited()
            self.assertIsNotNone(apple._restore_retry_handle)

    async def test_logout_cancels_a_background_attempt_not_only_the_first_startup_task(self):
        entered = asyncio.Event()
        async def blocked():
            entered.set(); await asyncio.Event().wait()
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state':'failed','code':'runtime_health_failed'}))
        self.provider.close = AsyncMock()
        with patch.object(apple, '_RESTORE_COOLDOWNS', (.01,), create=True), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(auth, 'set_apple_setting', side_effect=lambda k,v:self.settings.update({k:v})), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {}), (200, {'state': 'logged_out'})])) as request:
            await apple.restore_saved_session()
            runtime.prepare.side_effect = blocked
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.wait_for(apple.logout_apple(), 1)
        self.assertEqual(runtime.prepare.await_count, 5)
        self.assertTrue(apple._restore_task.done())
        self.assertFalse(apple._session_lock.locked())
        self.assertIsNone(apple._restore_retry_handle)
        self.assertEqual([c.args for c in request.await_args_list], [('POST', '/session/close'), ('GET', '/session')])

    async def test_real_wrapper_transport_failures_remain_retryable_with_diagnostics(self):
        original = httpx.AsyncClient
        cases = [(503, 'worker_busy', True, 'runtime_unavailable'),
            (401, 'private-unknown', True, 'authentication_failed'),
            (502, 'worker_unavailable', False, 'session_restore_failed')]
        for status, native, retryable, expected in cases:
            def respond(request):
                return httpx.Response(200, json={}) if request.url.path == '/info' else httpx.Response(status,
                    json={'error':{'code':native,'retryable':retryable,'message':'private-token'}})
            diagnostic = {'operation':'restore','automatic':True,'attempt':1,'stage':'request'}
            with self.subTest(status=status, retryable=retryable), \
                 patch.object(apple, 'wrapper_url', return_value='http://127.0.0.1:1'), \
                 patch('gamdl.api.wrapper.WrapperApi.validate_info'), \
                 patch.object(apple.httpx, 'AsyncClient', side_effect=lambda **kw:original(transport=httpx.MockTransport(respond), **kw)):
                with self.assertRaises(apple.AppleMusicError) as error:
                    await apple.wrapper_request('POST', '/session/restore', diagnostic=diagnostic)
            self.assertEqual(apple._restore_failure_code(error.exception, diagnostic), expected)
            self.assertEqual(diagnostic['http_status'], status)
            self.assertNotIn('private', json.dumps(diagnostic))
        for error, expected in [(httpx.ConnectError('private-host'), 'connection_failed'), (httpx.ReadTimeout('private-host'), 'session_restore_timeout')]:
            with patch.object(apple, 'wrapper_url', return_value='http://127.0.0.1:1'), \
                 patch.object(apple.httpx, 'AsyncClient') as client:
                client.return_value.__aenter__.return_value.get = AsyncMock(side_effect=error)
                diagnostic = {'operation':'restore','automatic':True,'stage':'runtime_identity'}
                with self.assertRaises(apple.AppleMusicError) as raised:
                    await apple.wrapper_request('POST', '/session/restore', diagnostic=diagnostic)
                self.assertEqual(apple._restore_failure_code(raised.exception, diagnostic), expected)

    async def test_transient_runtime_failure_recovers_without_a_second_startup(self):
        runtime = SimpleNamespace(prepare=AsyncMock(side_effect=[
            {'state': 'failed', 'code': 'runtime_health_failed'}, {'state': 'ready'}]))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))), \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            await apple.restore_saved_session()
        self.assertTrue(self.state['authenticated'])
        self.assertEqual(runtime.prepare.await_count, 2)
        self.assertEqual(apple._restore_state['state'], 'complete')

    async def test_transient_network_failure_recovers_and_retry_count_is_bounded(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=apple.AppleMusicError('runtime_unavailable', 'private-url'))) as request:
            await apple.restore_saved_session(); await apple.restore_saved_session()
        self.assertEqual(request.await_count, 4)
        self.assertEqual(apple._restore_state['code'], 'runtime_unavailable')
        self.assertNotIn('private-url', json.dumps(apple.apple_restore_status()))

    async def test_authentication_failure_is_terminal_and_saved_setting_is_retained(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        for code in ['authentication_failed', 'no_saved_session', 'subscription_required']:
            with self.subTest(code=code), patch.object(apple, '_restore_attempted', False), \
                 patch('apple_runtime.get_runtime', return_value=runtime), \
                 patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=apple.AppleMusicError(code, 'secret'))) as request:
                await apple.restore_saved_session()
                self.assertEqual(request.await_count, 1)
                self.assertEqual(apple._restore_state['code'], code)
                self.assertTrue(self.settings['apple_connected'])

    async def test_concurrent_automatic_callers_share_one_restore_and_wait_for_it(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def prepare():
            entered.set(); await release.wait(); return {'state': 'ready'}
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=AsyncMock(side_effect=prepare))) as runtime, \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            first = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            second = asyncio.create_task(apple.restore_saved_session()); await asyncio.sleep(0)
            self.assertFalse(second.done())
            release.set(); await asyncio.gather(first, second)
        self.assertEqual(request.await_count, 1)

    async def test_logout_during_retry_delay_cancels_restore_even_with_auto_restore_env(self):
        entered = asyncio.Event()
        async def prepare():
            entered.set(); return {'state': 'failed', 'code': 'runtime_health_failed'}
        def save(key, value): self.settings[key] = value
        with patch.dict('os.environ', {'QRIP_APPLE_AUTO_RESTORE': '1'}), \
             patch.object(apple, '_RESTORE_DELAYS', (60,)), \
             patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=AsyncMock(side_effect=prepare))) as runtime, \
             patch.object(auth, 'set_apple_setting', side_effect=save), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {}), (200, {'state': 'logged_out'})])) as request:
            task = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            await asyncio.wait_for(apple.logout_apple(), .5)
            await asyncio.gather(task, return_exceptions=True)
            await apple.restore_saved_session()
        self.assertEqual(apple.apple_restore_status()['state'], 'not_needed')
        self.assertFalse(apple.apple_restore_status()['saved_session'])
        self.assertFalse(self.settings['apple_connected'])
        self.assertEqual(runtime.return_value.prepare.await_count, 1)
        self.assertEqual([c.args for c in request.await_args_list], [('POST', '/session/close'), ('GET', '/session')])

    async def test_slow_environment_does_not_spend_the_session_timeout(self):
        async def prepare():
            await asyncio.sleep(.04)
            return {'state': 'ready'}
        with patch.object(apple, '_RESTORE_ATTEMPT_TIMEOUT', .01), \
             patch.object(apple, '_RESTORE_TIMEOUT', .02), \
             patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            await asyncio.wait_for(apple.restore_saved_session(), 1)
        self.assertTrue(self.state['authenticated'])
        self.assertEqual(request.await_count, 1)

    async def test_detailed_runtime_failures_keep_their_code_and_retry_after_cooldown(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_service_start_failed'}))
        with patch('apple_runtime.get_runtime', return_value=runtime):
            await apple.restore_saved_session()
        self.assertEqual(apple.apple_restore_status()['code'], 'runtime_service_start_failed')
        self.assertTrue(apple.apple_restore_status().get('retry_pending'))
        self.assertEqual(apple.session_diagnostics.latest()['restore_code'], 'runtime_service_start_failed')

    async def test_every_new_runtime_code_survives_recovery_and_export_classification(self):
        from macos_runtime_support import RESTORE_TRANSIENT, RESTORE_TERMINAL
        for code in RESTORE_TRANSIENT | RESTORE_TERMINAL:
            with self.subTest(code=code):
                self.assertEqual(apple._restore_failure_code(apple.AppleMusicError(code, 'private-secret')), code)
                safe = apple.session_diagnostics.sanitize({'operation': 'restore', 'stage': 'runtime_prepare',
                    'code': 'session_restore_failed', 'restore_code': code})
                self.assertEqual(safe['restore_code'], code)
                apple._cancel_restore_retry()
                apple._schedule_restore_retry(code)
                self.assertEqual(apple._restore_retry_handle is not None, code in RESTORE_TRANSIENT)
        apple._cancel_restore_retry()

    async def test_manual_restore_keeps_the_runtime_failure_step_and_code(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_guest_not_ready'}))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
             self.assertRaises(HTTPException) as error:
            await apple.restore_apple()
        self.assertEqual(error.exception.detail['code'], 'runtime_guest_not_ready')
        safe = error.exception.detail['session_diagnostic']
        self.assertEqual(safe['stage'], 'runtime_prepare')
        self.assertEqual(safe['restore_code'], 'runtime_guest_not_ready')

    async def test_native_session_timeout_still_retries_after_environment_is_ready(self):
        attempts = 0
        async def request(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                await asyncio.Event().wait()
            return 200, {'state': 'authenticated'}
        with patch.object(apple, '_RESTORE_ATTEMPT_TIMEOUT', .01), \
             patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=request)), \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            await asyncio.wait_for(apple.restore_saved_session(), 1)
        self.assertEqual(attempts, 2)
        self.assertTrue(self.state['authenticated'])

    async def test_ownership_failure_preserves_the_code_and_never_retries(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'failed', 'code': 'runtime_ownership_failed'}))
        with patch('apple_runtime.get_runtime', return_value=runtime):
            await apple.restore_saved_session()
        self.assertEqual(apple.apple_restore_status()['code'], 'runtime_ownership_failed')
        self.assertEqual(runtime.prepare.await_count, 1)
        self.assertIsNone(apple._restore_retry_handle)

    async def test_environment_timeout_can_recover_after_cooldown(self):
        attempts = 0
        recovered = asyncio.Event()
        async def prepare():
            nonlocal attempts
            attempts += 1
            if attempts == 1: await asyncio.Event().wait()
            return {'state': 'ready'}
        async def connect(diagnostic=None):
            result = await self.connect(); recovered.set(); return result
        with patch.object(apple, '_RESTORE_PREPARE_TIMEOUT', .01), \
             patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))), \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=connect)):
            with patch.object(apple, '_RESTORE_COOLDOWNS', (.01,)):
                await asyncio.wait_for(apple.restore_saved_session(), .5)
                await asyncio.wait_for(recovered.wait(), 1)
                await asyncio.wait_for(asyncio.shield(apple._restore_task), 1)
        self.assertEqual(attempts, 2)
        self.assertTrue(self.state['authenticated'])

    async def test_cancelling_shared_waiter_does_not_cancel_the_restore_owner(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def prepare():
            entered.set(); await release.wait(); return {'state': 'ready'}
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))), \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            owner = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            waiter = asyncio.create_task(apple.restore_saved_session()); await asyncio.sleep(0)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError): await waiter
            self.assertFalse(owner.done())
            release.set(); await owner
        self.assertTrue(self.state['authenticated'])

    async def test_manual_restore_interrupts_backoff_without_waiting_for_it(self):
        entered = asyncio.Event()
        async def unavailable():
            entered.set(); return {'state': 'failed', 'code': 'runtime_health_failed'}
        runtime = SimpleNamespace(prepare=AsyncMock(side_effect=unavailable))
        with patch.object(apple, '_RESTORE_DELAYS', (60,)), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            owner = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            runtime.prepare.side_effect = None; runtime.prepare.return_value = {'state': 'ready'}
            result = await asyncio.wait_for(apple.restore_apple(), .5)
            await asyncio.gather(owner, return_exceptions=True)
        self.assertTrue(result['authenticated'])
        self.assertEqual(request.await_count, 1)

    async def test_polls_stay_fast_and_restoring_between_retry_attempts(self):
        entered, release = asyncio.Event(), asyncio.Event()
        attempts = 0
        async def prepare():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                entered.set(); return {'state': 'failed', 'code': 'runtime_start_failed'}
            await release.wait(); return {'state': 'ready'}
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))), \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            owner = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            status = await asyncio.wait_for(auth.auth_status(), .2)
            self.assertEqual(status['apple_restore']['state'], 'restoring')
            with patch.object(auth, '_logged_in', True):
                self.assertTrue((await asyncio.wait_for(auth.auth_status(), .2))['authenticated'])
            release.set(); await owner

    async def test_logged_out_and_pending_native_restore_are_not_treated_as_success(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'logged_out'}))), \
             patch.object(apple, '_connect', new=AsyncMock()) as connect:
            await apple.restore_saved_session()
        self.assertEqual(apple._restore_state['code'], 'no_saved_session'); connect.assert_not_awaited()
        with patch.object(apple, '_restore_attempted', False), \
             patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(202, {'state': 'restoring'}), (200, {'state': 'authenticated'})])), \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)) as connect:
            await apple.restore_saved_session()
        self.assertTrue(self.state['authenticated']); self.assertEqual(connect.await_count, 1)

    async def test_wrapper_restore_keeps_only_stable_auth_and_transient_error_codes(self):
        original_client = httpx.AsyncClient
        cases = [(404, 'no_saved_session', 'no_saved_session'),
            (401, 'upstream_private_secret', 'authentication_failed'),
            (503, 'worker_busy', 'runtime_unavailable')]
        for status, code, expected in cases:
            def respond(request):
                return httpx.Response(200, json={'version': 'irrelevant'}) if request.url.path == '/info' else \
                    httpx.Response(status, json={'error': {'code': code, 'message': 'private-account-token'}})
            with self.subTest(status=status), patch.object(apple, 'wrapper_url', return_value='http://127.0.0.1:18080'), \
                 patch('gamdl.api.wrapper.WrapperApi.validate_info'), \
                 patch.object(apple.httpx, 'AsyncClient', side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs)), \
                 self.assertRaises(apple.AppleMusicError) as error:
                await apple.wrapper_request('POST', '/session/restore')
            self.assertEqual(error.exception.code, expected)
            self.assertNotIn('private-account-token', str(error.exception))

    async def test_logout_cancels_an_inflight_attempt_before_closing_native_session(self):
        entered = asyncio.Event()
        async def prepare():
            entered.set(); await asyncio.Event().wait()
        def save(key, value): self.settings[key] = value
        with patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(auth, 'set_apple_setting', side_effect=save), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {}), (200, {'state': 'logged_out'})])) as request, \
             patch.object(apple, '_connect', new=AsyncMock()) as connect:
            owner = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            await asyncio.wait_for(apple.logout_apple(), .5)
            await asyncio.gather(owner, return_exceptions=True)
        self.assertEqual([c.args for c in request.await_args_list], [('POST', '/session/close'), ('GET', '/session')]); connect.assert_not_awaited()
        self.assertFalse(apple._session_lock.locked())
        self.assertEqual(apple.apple_restore_status()['state'], 'not_needed')

    async def test_total_retry_budget_is_not_reset_after_each_timeout(self):
        # Test budget arithmetic independently of the Windows scheduler's
        # sub-20-ms timer resolution. Real deadline/cancellation tests exercise
        # _restore_step separately; never widen the accepted retry count (#145).
        clock = [0.0]; timeouts = []
        original_step = apple._restore_step
        async def timed_step(operation, timeout):
            if timeout == apple._RESTORE_PREPARE_TIMEOUT:
                return await original_step(operation, timeout)
            operation.close()
            timeouts.append(timeout)
            clock[0] += timeout + .001
            raise asyncio.TimeoutError()
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        with patch('apple_runtime.get_runtime', return_value=runtime), \
             patch.object(apple, 'wrapper_request', new=AsyncMock()) as request, \
             patch.object(apple, '_restore_step', side_effect=timed_step), \
             patch.object(apple, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=apple.time.time)), \
             patch.object(apple, '_RESTORE_TIMEOUT', .025), \
             patch.object(apple, '_RESTORE_ATTEMPT_TIMEOUT', .02):
            await asyncio.wait_for(apple.restore_saved_session(), .5)
        self.assertEqual(runtime.prepare.await_count, 2)
        self.assertEqual(len(timeouts), 2)
        self.assertAlmostEqual(timeouts[0], .02)
        self.assertAlmostEqual(timeouts[1], .004)
        request.assert_not_awaited()
        self.assertEqual(apple._restore_state['code'], 'session_restore_timeout')
        self.assertFalse(apple._session_lock.locked())

    async def test_manual_login_replaces_automatic_restore_without_leaking_credentials(self):
        entered = asyncio.Event()
        async def prepare():
            entered.set(); await asyncio.Event().wait()
        with patch.object(auth, 'set_apple_setting'), patch('apple_runtime.get_runtime', return_value=SimpleNamespace(prepare=prepare)), \
             patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {'state': 'logged_out'}), (200, {'state': 'authenticated'})])) as request, \
             patch.object(apple, '_connect', new=AsyncMock(side_effect=self.connect)):
            owner = asyncio.create_task(apple.restore_saved_session()); await entered.wait()
            await asyncio.wait_for(apple.login_apple(apple.LoginInput(username='+8612345678901', password='synthetic-password')), .5)
            await asyncio.gather(owner, return_exceptions=True)
        self.assertEqual([c.args[:2] for c in request.await_args_list], [('GET', '/session'), ('POST', '/session/login')])
        self.assertEqual(request.call_args.args[:2], ('POST', '/session/login'))
        self.assertNotIn('synthetic-password', json.dumps(apple.apple_restore_status()))
        self.assertTrue(self.state['authenticated'])


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_identity_and_quality_snapshot(self):
        queue = []
        provider = SimpleNamespace(status=lambda: {'authenticated': True})
        with patch.object(d, '_download_queue', queue), patch.object(d, '_downloading', {}), \
             patch.object(d, 'start_worker'), patch.object(d, 'get_config', return_value=Config.defaults()), \
             patch.object(auth, 'apple_settings', return_value={'apple_quality': 1}), \
             patch.object(apple, 'get_provider', return_value=provider):
            await d.add_to_queue(d.DownloadRequest(item_id='7', media_type='track'))
            await d.add_to_queue(d.DownloadRequest(item_id='7', media_type='track', source='apple_music'))
            duplicate = await d.add_to_queue(d.DownloadRequest(item_id='7', media_type='track', source='apple_music'))
        self.assertEqual(len(queue), 2)
        self.assertEqual(queue[0]['item_id'], '7')
        self.assertEqual(queue[1]['item_id'], 'apple_music:track:7')
        self.assertEqual(queue[1]['source_id'], '7')
        self.assertEqual(queue[1]['quality'], 1)
        self.assertEqual(duplicate['status'], 'already_queued')

    async def test_account_change_rejects_new_apple_tasks(self):
        provider = SimpleNamespace(status=lambda: {"authenticated": True})
        lock = asyncio.Lock()
        async with lock:
            with patch.object(apple, "_session_lock", lock), \
                 patch.object(apple, "get_provider", return_value=provider), \
                 patch.object(auth, "apple_settings", return_value={"apple_quality": 2}):
                with self.assertRaises(HTTPException) as failure:
                    await d.add_to_queue(d.DownloadRequest(item_id="7", media_type="track", source="apple_music"))
                self.assertEqual(failure.exception.status_code, 409)
                self.assertEqual(failure.exception.detail["code"], "account_changing")

    async def test_apple_worker_uses_one_serial_queue(self):
        active = 0
        order = []
        async def perform(item, options, paused, cancelled):
            nonlocal active
            self.assertEqual(active, 0)
            active += 1
            self.assertEqual(options['download_folder'], Config.defaults().session.downloads.folder)
            order.append(item['source_id'])
            await asyncio.sleep(0.02)
            item.update(name='track', downloaded=1, written_files=[])
            active -= 1
        provider = SimpleNamespace(download_item=perform)
        rows = [{'item_id': f'apple_music:track:{i}', 'source_id': str(i), 'media_type': 'track',
                 'source': 'apple_music', 'quality': 2, 'status': 'queued'} for i in range(3)]
        complete = []
        with patch.object(d, '_download_queue', rows), patch.object(d, '_downloading', {}), \
             patch.object(d, '_completed', complete), patch.object(d, 'get_config', return_value=Config.defaults()), \
             patch.object(apple, 'get_provider', return_value=provider), \
             patch.object(auth, 'apple_settings', return_value={'apple_flac': False, 'apple_quality': 2}):
            worker = asyncio.create_task(d._download_worker())
            try:
                for _ in range(100):
                    if len(complete) == 3:
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(len(complete), 3)
                self.assertEqual(order, ['0', '1', '2'])
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_retry_retains_provider_and_raw_id(self):
        failure = {'item_id': 'apple_music:track:7', 'source_id': '7', 'source': 'apple_music',
                   'media_type': 'track', 'quality': 0, 'failure_id': 'f'}
        with patch.object(d, '_failed', [failure]), \
             patch.object(d, 'add_to_queue', new=AsyncMock(return_value={'status': 'queued'})) as add:
            await d.retry_download('f')
        req = add.call_args.args[0]
        self.assertEqual((req.source, req.item_id, req.quality), ('apple_music', '7', 0))

    async def test_cancel_does_not_override_finished_publication(self):
        row = {"item_id": "apple_music:track:7", "source": "apple_music", "publication_complete": True}
        event = asyncio.Event()
        with patch.object(d, "_downloading", {row["item_id"]: row}), \
             patch.object(d, "_cancel_events", {row["item_id"]: event}):
            result = await d.cancel_download(row["item_id"])
            self.assertEqual(result["status"], "finishing")
            self.assertFalse(event.is_set())
            self.assertIn(row["item_id"], d._downloading)

    async def test_immediate_requeue_cannot_kill_the_worker(self):
        entered = asyncio.Event()
        async def transfer(*args):
            entered.set()
            await asyncio.sleep(100)
        provider = SimpleNamespace(download_item=transfer)
        row = {"item_id": "apple_music:track:7", "source": "apple_music", "quality": 2}
        events = {row["item_id"]: asyncio.Event()}
        with patch.object(apple, "get_provider", return_value=provider), \
             patch.object(auth, "apple_settings", return_value={}), \
             patch.object(d, "get_config", return_value=Config.defaults()), \
             patch.object(d, "_cancel_events", events), patch.object(d, "_rip_tasks", {}):
            parent = asyncio.create_task(d._download_apple_item(row))
            await entered.wait()
            d._rip_tasks[row["item_id"]].cancel()
            events[row["item_id"]].clear()  # A new run already reset it.
            with self.assertRaises(d._CancelledError):
                await parent

    async def test_clear_completed_never_removes_shared_folder_or_new_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            own, other, newer = (root / name for name in ('own.m4a', 'other.flac', 'newer.m4a'))
            for f in (own, other, newer):
                f.write_bytes(b'original')
            item = {'source': 'apple_music', 'task_folder': str(root),
                    'written_files': [str(f) for f in (own, newer)]}
            d._completed_snapshot(item)
            newer.write_bytes(b'replaced by a later task')
            with patch.object(d, '_completed', [item]), patch.object(d, '_active_item', None):
                await d.clear_completed(d.ClearCompletedRequest(delete_files=True))
            self.assertFalse(own.exists())
            self.assertTrue(other.exists())
            self.assertEqual(newer.read_bytes(), b'replaced by a later task')


class HttpSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_changes_are_blocked_during_an_apple_download(self):
        import server
        import apple_runtime
        runtime = SimpleNamespace(begin_prepare=AsyncMock(), import_package=AsyncMock(), import_runtime=AsyncMock())
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8000') as client, self._token(server):
            with patch.object(d, '_downloading', {'a': {'source': 'apple_music'}}), patch.object(apple_runtime, 'get_runtime', return_value=runtime):
                for route in ('prepare', 'repair', 'import', 'import-package'):
                    response = await client.post('/apple/runtime/' + route, json={'path': 'synthetic-input'} if route.startswith('import') else None,
                        headers={'Authorization': 'Bearer test-capability'})
                    self.assertEqual(response.status_code, 409, route)
        runtime.begin_prepare.assert_not_awaited()
        runtime.import_package.assert_not_awaited()
        runtime.import_runtime.assert_not_awaited()

    async def test_windows_runtime_failure_does_not_stop_qobuz_backend_startup(self):
        import server
        provider = SimpleNamespace(close=AsyncMock())
        with patch.object(server, 'sys', SimpleNamespace(platform='win32')), \
             patch('apple_runtime.get_runtime', side_effect=ValueError('private-error-do-not-log')), \
             patch.object(apple, 'restore_saved_session', new=AsyncMock()), \
             patch.object(apple, 'get_provider', return_value=provider), patch.object(d, '_worker_task', None), \
             self.assertLogs(server.__name__, level='ERROR') as logs:
            async with server.lifespan(server.app):
                self.assertEqual((await server.health())['status'], 'ok')
                await asyncio.sleep(0)
        provider.close.assert_awaited_once()
        self.assertNotIn('private-error-do-not-log', ' '.join(logs.output))

    async def test_token_origin_host_and_secret_validation(self):
        import server
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8000') as client, \
             self._token(server):
            self.assertEqual((await client.get('/health')).status_code, 200)
            self.assertEqual((await client.get('/config/')).status_code, 401)
            headers = {'Authorization': 'Bearer test-capability'}
            wrong_origin = await client.get('/config/', headers={**headers, 'Origin': 'https://evil.invalid'})
            self.assertEqual(wrong_origin.status_code, 403)
            self.assertEqual((await client.get('/config/', headers={**headers, 'Host': 'evil.invalid'})).status_code, 400)
            bad = await client.post('/apple/login', json={'username': '', 'password': 'not-for-output'}, headers=headers)
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn('not-for-output', bad.text)

    async def test_raw_errors_are_consumed_without_logging_secret_text(self):
        import server
        async def failure():
            raise RuntimeError("https://example.invalid/?token=not-for-output")
        server.app.add_api_route("/integration-error-fixture", failure)
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client, self._token(server):
            with self.assertLogs(server.__name__, level="ERROR") as logs:
                response = await client.get("/integration-error-fixture", headers={"Authorization": "Bearer test-capability"})
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.json()["detail"]["code"], "request_failed")
            self.assertNotIn("not-for-output", " ".join(logs.output) + response.text)

    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def _token(self, server):
        with patch.object(server, '_API_TOKEN', 'test-capability'):
            yield


if __name__ == '__main__':
    unittest.main()
