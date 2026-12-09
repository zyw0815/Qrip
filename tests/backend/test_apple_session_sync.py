"""Replay Wrapper authentication loss without real accounts, audio or VMs (#129)."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from contextlib import ExitStack
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import apple_integration as apple
import apple_session_diagnostics as diagnostics
import auth
from apple_provider import AppleMusicProvider
from apple_music import AppleMusicError
from apple_download_diagnostics import observe_download_requests
from gamdl.api.http import ApiHttpClient
from test_apple_provider import SONG, ALBUM


class SessionSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patches = ExitStack()
        from apple_session_lifecycle import Recorder
        self.patches.enter_context(patch('apple_session_lifecycle.get_recorder', return_value=Recorder()))
        for name, value in [('_restore_state', {}), ('_restore_disabled', False), ('_restore_retry_handle', None), ('_restore_retry_step', 0)]:
            self.patches.enter_context(patch.object(apple, name, value))
        self.provider = AppleMusicProvider()
        self.provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        self.provider.mode = 'wrapper'
        self.clients = []
        diagnostics.clear()

    async def asyncTearDown(self):
        await self.provider.close()
        for client in self.clients: await client.aclose()
        diagnostics.clear()
        self.patches.close()

    async def fail_download(self, *, service='wrapper', status=403, code='authentication_required', operation='wrapper_context', album=False):
        calls = []
        def respond(request):
            calls.append((request.method, request.url.path))
            return httpx.Response(status, json={'error': {'code': code, 'message': 'private-secret', 'retryable': False}})
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond));self.clients.append(client)
        http = ApiHttpClient(service, client=client, retries=0)
        observe_download_requests(http)
        async def transfer(*args):
            await http.request_json('POST', 'http://127.0.0.1:18080/context', operation=operation)
        records = [SONG, {**SONG, 'id': '3'}, {**SONG, 'id': '4'}] if album else [SONG]
        item = {'item_id': 'apple_music:album:2' if album else 'apple_music:track:1', 'source_id': '2' if album else '1', 'media_type': 'album' if album else 'track', 'quality': 2}
        with tempfile.TemporaryDirectory() as td, patch.object(self.provider, '_track_records', new=AsyncMock(return_value=(ALBUM if album else SONG, records))), \
                patch.object(self.provider, '_download_song', side_effect=transfer), \
                patch.object(self.provider, '_recovery_candidates_unlocked', new=AsyncMock(return_value=[])):
            with self.assertRaises(AppleMusicError):
                await self.provider.download_item(item, {'download_folder': td}, asyncio.Event(), asyncio.Event())
            self.assertFalse(list(Path(td).rglob('*.m4a')))
        return item, calls

    async def test_context_authentication_required_changes_account_status_without_closing_saved_session(self):
        previous = self.provider.api
        item, calls = await self.fail_download(album=True)
        status = self.provider.status()
        self.assertFalse(status['authenticated'])
        self.assertTrue(status['session_recovery_required'])
        self.assertEqual(len(calls), 1, 'Later tracks must not keep contacting an unauthenticated Wrapper')
        self.assertIs(self.provider.api, previous)
        previous.aclose.assert_not_awaited()
        self.assertEqual(item['failed_tracks'][0]['diagnostic']['exceptions'][0]['bridge_code'], 'authentication_required')
        self.assertNotIn('private', json.dumps(status))
        self.assertEqual(diagnostics.latest()['operation'], 'download')
        self.assertEqual(diagnostics.latest()['native_code'], 'authentication_required')

    async def test_catalog_forbidden_and_unclassified_local_403_do_not_invalidate_global_login(self):
        for service, code, operation, status in [('apple_music','authentication_required','get_song',403),
                ('wrapper','playback_unavailable','wrapper_context',403),
                ('wrapper','worker_busy','wrapper_context',503),
                ('wrapper','authentication_required','wrapper_context',502)]:
            with self.subTest(service=service, code=code):
                await self.fail_download(service=service, code=code, operation=operation, status=status)
                self.assertTrue(self.provider.status()['authenticated'])
                self.assertIsNone(diagnostics.latest())

    async def test_expired_session_is_exported_and_qobuz_remains_independent(self):
        await self.fail_download(code='session_expired')
        with patch.object(auth,'get_config'), patch.object(auth,'_logged_in',True), patch.object(auth,'_DEV_MODE',False), \
                patch.object(auth,'apple_settings',return_value={'apple_connected':True}),patch.dict('os.environ',{'QRIP_API_TOKEN':'synthetic'}), \
                patch.object(apple,'get_provider',return_value=self.provider):
            status=await auth.auth_status()
        self.assertTrue(status['authenticated']);self.assertTrue(status['providers']['qobuz']['authenticated'])
        self.assertFalse(status['providers']['apple_music']['authenticated'])
        self.assertEqual(status['apple_restore']['code'],'session_restore_required')
        self.assertTrue(status['apple_restore']['saved_session'])
        self.assertNotIn('private',json.dumps(diagnostics.latest()))

    async def test_manual_restore_reconnects_without_logout_or_clearing_saved_account(self):
        await self.fail_download()
        old=self.provider.api
        candidate=SimpleNamespace(storefront='cn',active_subscription=True,aclose=AsyncMock(),http=SimpleNamespace(client=SimpleNamespace(event_hooks={'response':[]})))
        wrapper=SimpleNamespace(http=SimpleNamespace(),aclose=AsyncMock())
        runtime=SimpleNamespace(url='http://127.0.0.1:18080',prepare=AsyncMock(return_value={'state':'ready'}))
        with patch.object(apple,'get_provider',return_value=self.provider),patch.object(apple,'ensure_idle'), \
                patch.object(apple,'_stop_auto_restore',new=AsyncMock()),patch('apple_runtime.get_runtime',return_value=runtime), \
                patch.object(apple,'wrapper_request',new=AsyncMock(side_effect=[(200,{'state':'expired'}),(200,{'state':'authenticated'})])) as requests, \
                patch('gamdl.api.wrapper.WrapperApi.create',new=AsyncMock(return_value=wrapper)), \
                patch('gamdl.api.AppleMusicApi.from_wrapper',new=AsyncMock(return_value=candidate)), \
                patch.object(auth,'set_apple_setting') as save:
            self.assertTrue((await apple.restore_apple())['authenticated'])
        self.assertFalse(self.provider.status().get('session_recovery_required',False))
        self.assertEqual([call.args[:2] for call in requests.call_args_list],[('GET','/session'),('POST','/session/restore')])
        save.assert_called_once_with('apple_connected',True);old.aclose.assert_awaited_once()
        self.assertIsNone(diagnostics.latest())

    async def test_restore_failure_keeps_recovery_state_and_saved_configuration(self):
        await self.fail_download()
        original=self.provider.api
        with patch.object(apple,'get_provider',return_value=self.provider),patch.object(apple,'ensure_idle'), \
                patch.object(apple,'_stop_auto_restore',new=AsyncMock()), \
                patch('apple_runtime.get_runtime',return_value=SimpleNamespace(prepare=AsyncMock(return_value={'state':'ready'}))), \
                patch.object(apple,'wrapper_request',new=AsyncMock(side_effect=AppleMusicError('runtime_unavailable','fixed message'))), \
                patch.object(auth,'set_apple_setting') as save:
            with self.assertRaises(apple.HTTPException):await apple.restore_apple()
        self.assertTrue(self.provider.status()['session_recovery_required'])
        self.assertIs(self.provider.api,original);original.aclose.assert_not_awaited();save.assert_not_called()

    async def test_cancellation_and_unexpected_network_error_do_not_mark_the_account_expired(self):
        self.assertFalse(self.provider._note_session_failure(TimeoutError('private-secret')))
        self.assertFalse(self.provider._note_session_failure(asyncio.CancelledError()))
        self.assertTrue(self.provider.status()['authenticated'])
        self.assertIsNone(diagnostics.latest())

    async def test_api_status_and_diagnostic_endpoints_follow_download_failure_then_manual_recovery(self):
        import server
        def response(request):return httpx.Response(403,json={'error':{'code':'authentication_required','private':'private-secret'}})
        transport_client=httpx.AsyncClient(transport=httpx.MockTransport(response));self.clients.append(transport_client)
        wrapper_http=ApiHttpClient('wrapper',client=transport_client,retries=0);observe_download_requests(wrapper_http)
        async def transfer(*args):await wrapper_http.request_json('POST','http://127.0.0.1:18080/context',operation='wrapper_context')
        candidate=SimpleNamespace(storefront='cn',active_subscription=True,aclose=AsyncMock(),http=SimpleNamespace(client=SimpleNamespace(event_hooks={'response':[]})))
        wrapper=SimpleNamespace(http=SimpleNamespace(),aclose=AsyncMock())
        runtime=SimpleNamespace(url='http://127.0.0.1:18080',prepare=AsyncMock(return_value={'state':'ready'}))
        with patch.object(server,'_API_TOKEN','synthetic-capability'),patch.object(apple,'get_provider',return_value=self.provider), \
                patch.object(auth,'get_config'),patch.object(auth,'_logged_in',False),patch.object(auth,'_DEV_MODE',False), \
                patch.object(auth,'apple_settings',return_value={'apple_connected':True}),patch.dict('os.environ',{'QRIP_API_TOKEN':'synthetic'}):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),base_url='http://127.0.0.1',headers={'Authorization':'Bearer synthetic-capability'}) as client:
                self.assertTrue((await client.get('/auth/status')).json()['providers']['apple_music']['authenticated'])
                with tempfile.TemporaryDirectory() as td,patch.object(self.provider,'_track_records',new=AsyncMock(return_value=(SONG,[SONG]))), \
                        patch.object(self.provider,'_download_song',side_effect=transfer),patch.object(self.provider,'_recovery_candidates_unlocked',new=AsyncMock(return_value=[])):
                    item={'item_id':'apple_music:track:1','media_type':'track','quality':2}
                    with self.assertRaises(AppleMusicError):await self.provider.download_item(item,{'download_folder':td},asyncio.Event(),asyncio.Event())
                status=(await client.get('/auth/status')).json();report=(await client.get('/apple/session-diagnostics')).json()
                self.assertFalse(status['authenticated']);self.assertTrue(status['providers']['apple_music']['session_recovery_required'])
                self.assertEqual(report['apple_session']['code'],'session_restore_required')
                self.assertNotIn('private',json.dumps(report))
                with patch.object(apple,'ensure_idle'),patch.object(apple,'_stop_auto_restore',new=AsyncMock()), \
                        patch('apple_runtime.get_runtime',return_value=runtime),patch.object(apple,'wrapper_request',new=AsyncMock(side_effect=[(200,{'state':'logged_out'}),(200,{'state':'authenticated'})])) as request, \
                        patch('gamdl.api.wrapper.WrapperApi.create',new=AsyncMock(return_value=wrapper)), \
                        patch('gamdl.api.AppleMusicApi.from_wrapper',new=AsyncMock(return_value=candidate)),patch.object(auth,'set_apple_setting'):
                    recovered=await client.post('/apple/restore')
                self.assertEqual(recovered.status_code,200)
                self.assertTrue((await client.get('/auth/status')).json()['providers']['apple_music']['authenticated'])
                self.assertIsNone((await client.get('/apple/session-diagnostics')).json()['apple_session'])
                events=(await client.get('/apple/session-diagnostics')).json()['apple_session_lifecycle']['events']
                self.assertTrue(any(row['event']=='authentication_lost' for row in events))
                self.assertTrue(any(row['event']=='session_connected' for row in events))
                self.assertNotIn('private',json.dumps(events))
                self.assertEqual([c.args[:2] for c in request.call_args_list],[('GET','/session'),('POST','/session/restore')])

    async def test_missing_optional_provider_dependencies_leave_qobuz_auth_status_usable(self):
        with patch.object(auth,'get_config'),patch.object(auth,'_logged_in',True),patch.object(auth,'_DEV_MODE',False), \
                patch.object(apple,'get_provider',side_effect=ImportError('synthetic missing dependency')), \
                patch.object(auth,'apple_settings',return_value={}):
            result=await auth.auth_status()
        self.assertTrue(result['providers']['qobuz']['authenticated'])
        self.assertFalse(result['providers']['apple_music']['authenticated'])
        self.assertEqual(result['providers']['apple_music']['code'],'dependencies_missing')
