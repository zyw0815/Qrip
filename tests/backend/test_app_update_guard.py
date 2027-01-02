"""A restart lease is fail-closed and atomic with respect to queue admission."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import httpx
import apple_integration as apple
import apple_runtime
import download
import server


class AppUpdateGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runtime = SimpleNamespace(_lock=asyncio.Lock(), _prepare_task=None, _system_active=False)
        for owner, name, value in [
            (server, '_API_TOKEN', 'renderer'), (server, '_UPDATE_TOKEN', 'desktop'),
            (server, '_update_deadline', 0), (server, '_mutations', 0),
            (apple_runtime, 'get_runtime', lambda: self.runtime),
            (download, '_download_queue', []), (download, '_downloading', {}),
            (download, '_active_item', None), (apple, '_session_lock', asyncio.Lock()),
            (apple, '_manual_pending', False), (apple, '_pending_account', None), (apple, '_restore_task', None),
        ]:
            change = patch.object(owner, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://testserver',
                                        headers={'Authorization': 'Bearer renderer'})
        self.addAsyncCleanup(self.client.aclose)

    async def idle(self, reserve=False):
        response = await self.client.post('/internal/update', headers={
            'X-Qrip-Update': 'desktop', 'X-Qrip-Reserve': '1' if reserve else '0'})
        self.assertEqual(response.status_code, 200)
        return response.json()['idle']

    async def test_only_the_desktop_can_reserve_and_lease_expires(self):
        self.assertEqual((await self.client.post('/internal/update')).status_code, 403)
        self.assertEqual((await self.client.post('/internal/update', headers={
            'Authorization': 'Bearer wrong', 'X-Qrip-Update': 'desktop'})).status_code, 401)
        self.assertTrue(await self.idle())
        self.assertTrue(await self.idle(True))
        self.assertFalse(await self.idle(True))
        self.assertEqual((await self.client.post('/download/add', json={})).status_code, 409)
        self.assertEqual((await self.client.get('/download/status')).status_code, 200)
        server._update_deadline -= 16
        self.assertEqual((await self.client.post('/download/add', json={})).status_code, 422)
        self.assertTrue(await self.idle())

    async def test_busy_queued_paused_verifying_or_cancelling(self):
        for status in ('queued', 'paused', 'downloading'):
            row = {'item_id': 'local', 'status': status, 'paused': True, 'phase': 'verifying'}
            if status == 'queued':
                download._download_queue.append(row)
            else:
                download._downloading['local'] = row
            self.assertFalse(await self.idle(True))
            self.assertEqual(server._update_deadline, 0)
            download._download_queue.clear()
            download._downloading.clear()
        download._active_item = {'status': 'cancelled'}
        self.assertFalse(await self.idle(True))

    async def test_setup_restore_and_inflight_requests_win_the_race(self):
        self.assertTrue(await self.idle())
        for owner, name, value in [
            (apple, '_pending_account', ('challenge', 'name')), (apple, '_manual_pending', True),
            (self.runtime, '_system_active', True), (server, '_mutations', 1),
            (self.runtime, '_prepare_task', asyncio.current_task()), (apple, '_restore_task', asyncio.current_task()),
        ]:
            with patch.object(owner, name, value):
                self.assertFalse(await self.idle(True))
        async with self.runtime._lock:
            self.assertFalse(await self.idle(True))
        async with download._retry_lock:
            self.assertFalse(await self.idle(True))
        async with apple._session_lock:
            self.assertFalse(await self.idle(True))
        self.assertTrue(await self.idle(True))
