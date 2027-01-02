"""Offline replay of #123: native login exists, client attachment failed."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import apple_integration as apple
import apple_session_diagnostics as diag
from apple_music import AppleMusicBackend, AppleMusicError

INFO = {'version': '1.0.1', 'protocol_version': 1, 'architecture': 'x86_64',
        'profile': 'apple-music-1109-x86_64', 'context_supported': True,
        'context_format': 'temari', 'decryption': 'client_side'}


class ConnectDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_connect_request_has_a_fixed_stage_and_status_without_credentials(self):
        from gamdl.api.constants import APPLE_MUSIC_ACCOUNT_URL
        from gamdl.api.exceptions import GamdlApiResponseError
        cases = [('/info', 'wrapper_identity', 'wrapper'), ('/session', 'wrapper_session', 'wrapper'),
                 ('/session/credentials', 'credentials', 'wrapper'),
                 (httpx.URL(APPLE_MUSIC_ACCOUNT_URL).path, 'account_validation', 'apple_music')]
        original = httpx.AsyncClient
        for failed_path, step, service in cases:
            calls, clients = [], []
            def respond(request):
                calls.append((request.method, request.url.path))
                if request.url.path == failed_path:
                    return httpx.Response(502, json={'error': {'code': 'internal_error', 'message': 'private-secret'}})
                if request.url.path == '/info': return httpx.Response(200, json=INFO)
                if request.url.path == '/session': return httpx.Response(200, json={'state': 'authenticated'})
                if request.url.path == '/session/credentials': return httpx.Response(200, json={'dev_token': 'private-dev', 'music_user_token': 'private-music'})
                return httpx.Response(200, json={'meta': {'subscription': {'active': True, 'storefront': 'cn'}}})
            def client(**kwargs):
                value = original(transport=httpx.MockTransport(respond), **kwargs); clients.append(value); return value
            backend = AppleMusicBackend(Path('unused'))
            previous = SimpleNamespace(storefront='cn', aclose=AsyncMock())
            backend.api, backend.mode = previous, 'native'
            value = {**diag.begin('login'), 'stage': 'connect', 'http_status': 200}
            with self.subTest(step=step), patch('httpx.AsyncClient', side_effect=client), \
                    patch('gamdl.transport.private.Retry.asleep', new=AsyncMock()):
                with self.assertRaises(GamdlApiResponseError) as caught:
                    await backend.connect_wrapper('http://127.0.0.1:18080', diagnostic=value)
            diag.capture(caught.exception, value)
            safe = diag.latest()
            self.assertEqual(safe['connect_step'], step)
            self.assertEqual(safe['connect_service'], service)
            self.assertEqual(safe['connect_http_status'], 502)
            self.assertEqual(safe['http_status'], 200)
            self.assertNotIn('private', json.dumps(safe))
            self.assertTrue(clients and all(c.is_closed for c in clients))
            self.assertIs(backend.api, previous)
            previous.aclose.assert_not_awaited()
            self.assertFalse(any(method == 'POST' for method, path in calls))
        diag.clear()

    def test_already_authenticated_is_not_reported_as_worker_busy(self):
        value = diag.begin('login')
        self.assertEqual(diag.response_failure(409, {'error': {'code': 'already_authenticated'}}, value), 'session_already_authenticated')
        self.assertEqual(diag.response_failure(409, {'error': {'code': 'worker_busy'}}, value), 'session_busy')

    async def test_explicit_restore_reuses_authenticated_session_without_restore_or_login_post(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        with patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                patch('apple_runtime.get_runtime', return_value=runtime), \
                patch.object(diag, 'prepare_native_log', new=AsyncMock()), \
                patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': 'authenticated'}))) as request, \
                patch.object(apple, '_connect', new=AsyncMock(return_value={'authenticated': True})) as connect:
            result = await apple.restore_apple()
        self.assertTrue(result['authenticated'])
        self.assertEqual(request.await_count, 1)
        self.assertEqual(request.call_args.args[:2], ('GET', '/session'))
        connect.assert_awaited_once()

    def test_new_connect_fields_are_whitelisted_and_bounded(self):
        safe = diag.sanitize({'operation': 'restore', 'stage': 'connect', 'code': 'session_connect_failed',
            'connect_step': 'private-secret', 'connect_service': 'private-secret', 'connect_http_status': True})
        self.assertNotIn('connect_step', safe)
        self.assertNotIn('connect_http_status', safe)
        self.assertNotIn('private', json.dumps(safe))

    async def test_pending_verification_is_never_replaced_by_restore(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        for state in ['challenge', 'authenticating', 'restoring', 'busy']:
            with self.subTest(state=state), patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                    patch('apple_runtime.get_runtime', return_value=runtime), patch.object(diag, 'collect_native_log', new=AsyncMock()), \
                    patch.object(apple, 'wrapper_request', new=AsyncMock(return_value=(200, {'state': state}))) as request, \
                    patch.object(apple, '_connect', new=AsyncMock()) as connect:
                with self.assertRaises(apple.HTTPException) as error:
                    await apple.restore_apple()
                self.assertEqual(error.exception.detail['code'], 'session_busy')
                self.assertEqual(request.await_count, 1)
                connect.assert_not_awaited()
        diag.clear()

    async def test_logged_out_restore_uses_only_restore_post_and_checks_its_result(self):
        runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}))
        for result, expected in [('authenticated', None), ('logged_out', 'not_authenticated'), ('restoring', 'session_busy')]:
            with self.subTest(result=result), patch.object(apple, 'ensure_idle'), patch.object(apple, '_stop_auto_restore', new=AsyncMock()), \
                    patch('apple_runtime.get_runtime', return_value=runtime), patch.object(diag, 'collect_native_log', new=AsyncMock()), \
                    patch.object(apple, 'wrapper_request', new=AsyncMock(side_effect=[(200, {'state': 'logged_out'}), (200, {'state': result})])) as request, \
                    patch.object(apple, '_connect', new=AsyncMock(return_value={'authenticated': True})) as connect:
                if expected:
                    with self.assertRaises(apple.HTTPException) as error: await apple.restore_apple()
                    self.assertEqual(error.exception.detail['code'], expected);connect.assert_not_awaited()
                else:
                    self.assertTrue((await apple.restore_apple())['authenticated'])
                self.assertEqual([call.args[:2] for call in request.call_args_list], [('GET', '/session'), ('POST', '/session/restore')])
        diag.clear()

    async def test_read_only_attach_stops_implicit_restore_when_session_changes(self):
        requests = []
        def respond(request):
            requests.append((request.method, request.url.path))
            if request.url.path == '/info':
                return httpx.Response(200, json=INFO)
            return httpx.Response(200, json={'state': 'logged_out'})
        original = httpx.AsyncClient
        def client(**kwargs):
            return original(transport=httpx.MockTransport(respond), **kwargs)
        backend = AppleMusicBackend(Path('unused'))
        data = {**diag.begin('restore'), 'stage': 'connect', '_attach_only': True}
        with patch('httpx.AsyncClient', side_effect=client), self.assertRaises(Exception):
            await backend.connect_wrapper('http://127.0.0.1:18080', diagnostic=data)
        self.assertEqual(requests, [('GET', '/info'), ('GET', '/session')])
        self.assertFalse(backend.status()['authenticated'])


    async def test_successful_connect_clients_live_until_close_and_keep_no_diagnostic_hooks(self):
        from gamdl.api.constants import APPLE_MUSIC_ACCOUNT_URL
        clients=[];original=httpx.AsyncClient
        def respond(request):
            if request.url.path == '/info':return httpx.Response(200,json=INFO)
            if request.url.path == '/session':return httpx.Response(200,json={'state':'authenticated'})
            if request.url.path == '/session/credentials':return httpx.Response(200,json={'dev_token':'private-dev','music_user_token':'private-music'})
            return httpx.Response(200,json={'meta':{'subscription':{'active':True,'storefront':'cn'}}})
        def client(**kwargs):
            value=original(transport=httpx.MockTransport(respond),**kwargs);clients.append(value);return value
        backend=AppleMusicBackend(Path('unused'));value={**diag.begin('login'),'stage':'connect','http_status':200}
        with patch('httpx.AsyncClient',side_effect=client):
            result=await backend.connect_wrapper('http://127.0.0.1:18080',diagnostic=value)
        self.assertTrue(result['authenticated']);self.assertEqual(result['storefront'],'cn')
        self.assertTrue(all(not c.is_closed for c in clients))
        self.assertEqual(len(clients[1].event_hooks['response']),1)  # License status hook survives.
        self.assertTrue(all(not c.event_hooks['request'] for c in clients))
        await backend.close();self.assertTrue(all(c.is_closed for c in clients));self.assertFalse(backend.status()['authenticated'])

    async def test_cancellation_closes_candidate_clients_and_preserves_the_previous_account(self):
        import asyncio
        clients=[];original=httpx.AsyncClient
        async def respond(request):raise asyncio.CancelledError()
        def client(**kwargs):
            value=original(transport=httpx.MockTransport(respond),**kwargs);clients.append(value);return value
        backend=AppleMusicBackend(Path('unused'));previous=SimpleNamespace(storefront='cn',aclose=AsyncMock());backend.api=previous
        with patch('httpx.AsyncClient',side_effect=client),self.assertRaises(asyncio.CancelledError):
            await backend.connect_wrapper('http://127.0.0.1:18080',diagnostic=diag.begin('restore'))
        self.assertTrue(all(c.is_closed for c in clients));self.assertIs(backend.api,previous);previous.aclose.assert_not_awaited()

    async def test_authentication_failure_is_not_downgraded_to_generic_connect_failure(self):
        from gamdl.api.exceptions import GamdlAuthenticationError
        error=GamdlAuthenticationError('private-secret',service='apple_music',status_code=403)
        value={**diag.begin('login'),'stage':'connect','http_status':200,'connect_step':'account_validation','connect_service':'apple_music','connect_http_status':403}
        diag.capture(error,value)
        safe=apple.safe_http_error(error).detail
        self.assertEqual(safe['code'],'authentication_failed');self.assertNotIn('private',json.dumps(safe))
        diag.clear()

    async def test_http_api_login_failure_then_explicit_restore_reconnects_without_another_login(self):
        import server
        import auth
        from gamdl.api.constants import APPLE_MUSIC_ACCOUNT_URL
        original=httpx.AsyncClient;calls=[];unavailable=True
        def respond(request):
            calls.append((request.method,request.url.path))
            if request.url.path=='/info':return httpx.Response(200,json=INFO)
            if request.url.path == '/session' and ('POST', '/session/login') not in calls:
                return httpx.Response(200, json={'state':'logged_out'})
            if request.url.path in ('/session/login','/session'):return httpx.Response(200,json={'state':'authenticated'})
            if request.url.path=='/session/credentials':return httpx.Response(200,json={'dev_token':'private-dev','music_user_token':'private-music'})
            if unavailable:return httpx.Response(502,json={'message':'private-secret'})
            return httpx.Response(200,json={'meta':{'subscription':{'active':True,'storefront':'cn'}}})
        def client(**kwargs):return original(transport=httpx.MockTransport(respond),**kwargs)
        backend=AppleMusicBackend(Path('unused'));runtime=SimpleNamespace(prepare=AsyncMock(return_value={'state':'ready'}))
        async with original(transport=httpx.ASGITransport(app=server.app),base_url='http://127.0.0.1',headers={'Authorization':'Bearer synthetic-capability'}) as http:
            with patch.object(server,'_API_TOKEN','synthetic-capability'),patch.object(apple,'ensure_idle'), \
                    patch.object(apple,'_stop_auto_restore',new=AsyncMock()),patch.object(apple,'get_provider',return_value=backend), \
                    patch('apple_runtime.get_runtime',return_value=runtime),patch.object(apple,'wrapper_url',return_value='http://127.0.0.1:18080'), \
                    patch.object(diag,'prepare_native_log',new=AsyncMock()),patch.object(diag,'collect_native_log',new=AsyncMock()), \
                    patch.object(auth,'set_apple_setting'),patch('httpx.AsyncClient',side_effect=client),patch('gamdl.transport.private.Retry.asleep',new=AsyncMock()):
                failed=await http.post('/apple/login',json={'username':'synthetic','password':'private-password'})
                self.assertEqual(failed.status_code,502)
                detail=failed.json()['detail'];self.assertEqual(detail['code'],'session_connect_failed')
                report=detail['session_diagnostic'];self.assertEqual(report['http_status'],200)
                self.assertEqual((report['connect_step'],report['connect_service'],report['connect_http_status']),('account_validation','apple_music',502))
                self.assertNotIn('private',json.dumps(detail))
                unavailable=False
                restored=await http.post('/apple/restore')
                self.assertEqual(restored.status_code,200);self.assertTrue(restored.json()['authenticated'])
                self.assertIsNone(diag.latest())
        await backend.close()
        self.assertEqual([p for m,p in calls if m=='POST'],['/session/login'])

    async def test_authenticated_counter_at_http_boundary_still_requires_subscription(self):
        import auth
        from fastapi import FastAPI
        import apple_session_lifecycle as lifecycle
        from contextlib import ExitStack
        import asyncio
        app = FastAPI()
        app.include_router(apple.router, prefix='/apple')
        original = httpx.AsyncClient
        for active in (False, True):
            with self.subTest(active=active), ExitStack() as scope:
                backend = AppleMusicBackend(Path('unused'))
                self.addAsyncCleanup(backend.close)
                recorder = lifecycle.Recorder()
                runtime = SimpleNamespace(prepare=AsyncMock(return_value={'state': 'ready'}), url='http://127.0.0.1:18080')
                calls = []
                def respond(request):
                    calls.append((request.method, request.url.path))
                    if request.url.path == '/info':
                        return httpx.Response(200, json=INFO)
                    if request.url.path == '/session':
                        return httpx.Response(200, json={'state': 'authenticated', 'operations': 1, 'name': 'PRIVATE'})
                    if request.url.path == '/session/credentials':
                        return httpx.Response(200, json={'dev_token': 'PRIVATE', 'music_user_token': 'PRIVATE'})
                    return httpx.Response(200, json={'meta': {'subscription': {'active': active, 'storefront': 'cn'}}})
                scope.enter_context(patch.multiple(apple, _RECHECK_DELAYS=(0, 0), _pending_account=None,
                    _session_lock=asyncio.Lock(), _restore_state={'state':'not_started'}, _restore_disabled=False,
                    _stop_auto_restore=AsyncMock(), _logout_pending=lambda: False, get_provider=lambda: backend))
                scope.enter_context(patch('apple_runtime.get_runtime', return_value=runtime))
                scope.enter_context(patch.object(lifecycle, 'get_recorder', return_value=recorder))
                scope.enter_context(patch.object(lifecycle, 'observe', new=AsyncMock()))
                scope.enter_context(patch.multiple(diag, _last=None, prepare_native_log=AsyncMock(), collect_native_log=AsyncMock()))
                save = scope.enter_context(patch.object(auth, 'set_apple_setting'))
                scope.enter_context(patch('httpx.AsyncClient', side_effect=lambda **kw: original(transport=httpx.MockTransport(respond), **kw)))
                async with original(transport=httpx.ASGITransport(app=app), base_url='http://local') as http:
                    conflict = await http.post('/apple/login', json={'username':'PRIVATE', 'password':'PRIVATE'})
                    self.assertEqual(conflict.status_code, 409)
                    self.assertEqual(conflict.json()['detail']['code'], 'session_already_authenticated')
                    response = await http.post('/apple/restore')
                    self.assertEqual(response.status_code, 200 if active else 403)
                    self.assertEqual(backend.status()['authenticated'], active)
                    if active:
                        save.assert_called_once_with('apple_connected', True)
                    else:
                        save.assert_not_called()
                    self.assertTrue(all(method == 'GET' for method, _ in calls))
                    self.assertEqual(sum(path == '/session' for _, path in calls), 5)
                    history = recorder.snapshot()
                    self.assertEqual(sum(e['event'] == 'session_rechecked' for e in history['events']), 2)
                    self.assertNotIn('PRIVATE', str(history) + response.text + conflict.text)
                await backend.close()
