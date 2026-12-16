"""Exercise the real automatic restore and the API on a disposable Lima model (#145)."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx

import apple_integration as apple
import apple_runtime as a
from macos_runtime_rebuild import ManagedRebuild, RebuildError


class SingleSlotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch('os.getuid', return_value=self.root.stat().st_uid, create=True))
        stack.enter_context(patch.object(shutil.rmtree, 'avoids_symlink_attacks', True))
        stack.enter_context(patch.object(a.platform, 'system', return_value='Darwin'))
        stack.enter_context(patch.dict(os.environ, QRIP_API_TOKEN='fixture', QRIP_APPLE_AUTO_RESTORE='0'))
        binary = self.root / 'limactl'
        binary.write_text('never executed')
        rt = self.rt = a.AppleRuntime(env={'QRIP_DATA_DIR': str(self.root), 'QRIP_LIMA_BINARY': str(binary)})
        rt._platform_supported = lambda: True
        rt.bundle_path.mkdir(parents=True)
        self.cfg = rt._lima()
        self.record = rt._new_managed(self.cfg)
        self.record['bootstrap_complete'] = True
        rt._write_managed(self.record)
        self.vm = Path(self.cfg[1]) / self.cfg[2]
        self.vm.mkdir(parents=True)
        self.yaml = self.vm / 'lima.yaml'
        self.yaml.write_text(json.dumps({'message': 'Qrip managed runtime ' + self.record['owner'],
            'images': [{'location': str(rt.bundle_path / 'base.img')}],
            'mounts': [{'location': str(rt.bundle_path.parent / 'boot-assets'),
                'mountPoint': '/mnt/qrip-runtime', 'writable': False}]}))
        rt._stamp_new_vm(self.record)
        (self.vm / 'disk').write_text('original')
        self.rb = rt._rebuilder
        self.rb._validate_inputs = lambda: None
        self.auth = {'apple_connected': True}
        self.provider = SimpleNamespace(status=lambda: {'authenticated': False}, close=AsyncMock())
        import download
        for module, name, value in [(a, '_runtime', rt), (apple, '_session_lock', asyncio.Lock()),
                (apple, 'get_provider', lambda: self.provider), (apple, '_restore_task', None),
                (apple, '_restore_attempted', False), (apple, '_restore_disabled', False),
                (apple, '_restore_state', {}), (apple, '_restore_retry_handle', None),
                (download, '_downloading', {}), (download, '_download_queue', [])]:
            stack.enter_context(patch.object(module, name, value))
        stack.enter_context(patch('auth.apple_settings', return_value=self.auth))
        stack.enter_context(patch('auth.set_apple_setting', side_effect=self.auth.__setitem__))
        self.app = FastAPI()
        self.app.include_router(a.router, prefix='/apple/runtime')
        self.commands = []
        self.status = 'Stopped'
        self.entered = asyncio.Event()
        self.hang = False
        self.healthy = False
        self.reason = 'connection_reset'
        self.new_count = 0
        rt._probe = AsyncMock(side_effect=lambda: self.healthy)
        rt._command = self.command
        rt._check_boot_share = AsyncMock(return_value=True)
        stack.enter_context(patch.object(a, 'assemble_boot_assets',
            return_value={'architecture': 'arm64-v8a', 'linux_architecture': 'aarch64'}))

    async def asyncTearDown(self):
        apple._cancel_restore_retry()
        for task in (apple._restore_task, self.rt._prepare_task):
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.rt._lock.locked())
        self.assertFalse(apple._session_lock.locked())

    async def command(self, *args, **kwargs):
        self.commands.append(args)
        if args[0] == 'list':
            return json.dumps({'name': self.cfg[2], 'status': self.status}) if self.vm.exists() else ''
        if args[0] == 'stop':
            self.status = 'Stopped'
        if args[0] == 'start':
            if self.hang:
                self.entered.set()
                await asyncio.Event().wait()
            if any(part.startswith('--name=') for part in args):
                self.assertFalse(self.vm.exists())
                self.assertFalse(self.rb.receipt.exists())
                self.assertFalse(list(self.vm.parent.parent.glob('.qrip-rebuild-*')))
                self.vm.mkdir()
                shutil.copyfile(args[-1], self.yaml)
                self.new_count += 1
                self.healthy = True
            self.status = 'Running'
        if kwargs.get('stage') == 'guest_ready' and not self.healthy:
            self.rt._remember_command({'stage': 'guest_ready', 'state': 'failed',
                'exit_code': 255, 'reason': self.reason})
            raise RuntimeError('runtime_command_failed')
        return ''

    async def call(self, path, body=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://test') as c:
            return await c.post('/apple/runtime/' + path, json=body)

    def preserved(self):
        self.assertEqual((self.vm / 'disk').read_text(), 'original')
        self.assertTrue(self.auth['apple_connected'])
        self.assertEqual(self.new_count, 0)
        self.provider.close.assert_not_awaited()

    async def automatic(self):
        async with apple._session_lock:
            return await self.rt.prepare(automatic=True)

    async def test_hanging_restore_cancel_then_manual_rebuild_via_actual_routes(self):
        self.hang = True
        owner = asyncio.create_task(apple.restore_saved_session())
        await asyncio.wait_for(self.entered.wait(), 2)
        self.assertTrue((await a.runtime_status())['can_cancel'])
        joined = asyncio.create_task(self.rt.prepare())
        await asyncio.sleep(0)
        joined.cancel()
        await asyncio.gather(joined, return_exceptions=True)
        self.assertFalse(self.rt._prepare_task.done())
        self.assertEqual((await self.call('rebuild/check')).status_code, 409)
        result = (await asyncio.wait_for(self.call('cancel'), 2)).json()
        await asyncio.gather(owner, return_exceptions=True)
        self.assertTrue(result['can_rebuild'])
        self.assertFalse(result['can_cancel'])
        self.assertEqual(result['code'], 'runtime_prepare_interrupted')
        self.assertFalse(apple._session_lock.locked())
        self.assertIsNone(apple._restore_retry_handle)
        self.preserved()
        offer = (await self.call('rebuild/check')).json()
        self.hang = False
        response = await self.call('rebuild/confirm', {'rebuild_id': offer['rebuild_id'], 'confirmed': True})
        self.assertEqual(response.status_code, 200)
        await asyncio.wait_for(self.rt._prepare_task, 2)
        self.assertEqual(self.rt._state['code'], 'runtime_rebuilt')
        self.assertEqual(self.new_count, 1)
        self.assertFalse(self.auth['apple_connected'])

    async def test_full_reset_sequence_restarts_once_then_replaces_in_same_slot(self):
        with patch('asyncio.sleep', new=AsyncMock()) as delay:
            await asyncio.wait_for(apple._restore_once(), 5)
        self.assertEqual(sum(c.args == (5,) for c in delay.call_args_list), 48)
        self.assertEqual(sum(c[0] == 'stop' for c in self.commands), 2)
        self.assertEqual(self.new_count, 1)
        self.assertTrue(self.rb.automatic)
        self.assertFalse(self.auth['apple_connected'])
        self.assertTrue(self.rb.login_required)
        self.assertFalse(self.rb.pending_install())
        self.assertNotEqual(self.rt._managed_record(self.cfg)['owner'], self.record['owner'])
        self.assertEqual((await self.rt.prepare())['state'], 'ready')
        self.assertEqual(self.new_count, 1)
        reopened = ManagedRebuild(self.rt)
        self.assertTrue(reopened.attempted)
        self.assertFalse(reopened.eligible())
        reopened.complete_login()
        self.assertFalse(reopened.attempted)
        self.assertFalse(reopened.auto_marker.exists())

    async def test_health_recovers_during_grace_period(self):
        async def delay(seconds):
            if seconds == 5:
                self.healthy = True
        with patch('asyncio.sleep', side_effect=delay):
            self.assertEqual((await self.automatic())['state'], 'ready')
        self.assertEqual(sum(c[0] == 'stop' for c in self.commands), 1)
        self.preserved()

    async def test_timeouts_permission_and_unknown_errors_do_not_reset(self):
        with patch('asyncio.sleep', new=AsyncMock()):
            for self.reason in ('connection_timeout', 'permission', 'connection_refused', 'busy', 'other', 'disk_full'):
                self.assertEqual((await self.automatic())['state'], 'failed')
                self.preserved()
        self.assertFalse(any(c[0] == 'stop' for c in self.commands))

    async def test_manual_prepare_never_automatically_deletes(self):
        with patch('asyncio.sleep', new=AsyncMock()):
            self.assertEqual((await self.rt.prepare())['state'], 'failed')
        self.assertFalse(self.rb.restarted)
        self.preserved()

    async def test_active_download_at_last_check_blocks_removal(self):
        import download
        async def delay(seconds):
            if seconds == 5:
                download._downloading['item'] = {'source': 'apple_music'}
        with patch('asyncio.sleep', side_effect=delay):
            self.assertEqual((await self.automatic())['state'], 'failed')
        self.preserved()

    async def test_restart_after_pending_removal_finishes_even_without_saved_login(self):
        self.rb._remove(self.rb._snapshot())
        self.auth['apple_connected'] = False
        self.rt._rebuilder = self.rb = ManagedRebuild(self.rt)
        self.assertTrue(self.rb.pending_install())
        await asyncio.wait_for(apple.restore_saved_session(), 3)
        self.assertEqual(self.new_count, 1)
        self.assertFalse(self.rb.pending_install())
        self.assertEqual(self.rt._state['code'], 'runtime_rebuilt')

    async def test_cancel_during_grace_does_not_commit_removal(self):
        async def delay(seconds):
            if seconds == 5:
                self.entered.set()
                await asyncio.Event().wait()
        with patch('asyncio.sleep', side_effect=delay):
            task = asyncio.create_task(self.automatic())
            await asyncio.wait_for(self.entered.wait(), 2)
            await self.rt.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.rb.active)
        self.assertFalse(self.rb.auto_marker.exists())
        self.preserved()

    async def test_missing_record_allows_only_manual_check_with_exact_stamp_and_mount(self):
        (self.rt.bundle_path.parent / 'managed-vm.json').unlink()
        with patch('asyncio.sleep', new=AsyncMock()):
            self.assertEqual((await self.automatic())['state'], 'failed')
        self.assertFalse(self.rb.restarted)
        self.assertIn('rebuild_id', await self.rb.inspect())
        config = json.loads(self.yaml.read_text())
        config['mounts'][0]['location'] = str(self.root / 'unrelated')
        self.yaml.write_text(json.dumps(config))
        with self.assertRaisesRegex(RebuildError, 'unowned'):
            await self.rb.inspect()
        self.preserved()

    async def test_no_install_if_cleanup_cannot_finish(self):
        with patch('asyncio.sleep', new=AsyncMock()), patch.object(shutil, 'rmtree', side_effect=OSError()) as erase:
            erase.avoids_symlink_attacks = True
            self.assertEqual((await self.automatic())['code'], 'runtime_rebuild_cleanup_pending')
        self.assertEqual(self.new_count, 0)
        self.assertTrue(self.rb.receipt.exists())
        self.assertTrue(self.rb.pending_install())
        await self.rb.finish_install()
        self.assertFalse(self.rb.receipt.exists())
        self.assertEqual(self.new_count, 1)

    async def test_persistent_auto_reservation_blocks_repeat_across_restart(self):
        self.rb.auto_marker.touch()
        self.rt._rebuilder = self.rb = ManagedRebuild(self.rt)
        with patch('asyncio.sleep', new=AsyncMock()):
            self.assertEqual((await self.automatic())['state'], 'failed')
        self.assertFalse(self.rb.restarted)
        self.preserved()

    async def test_boot_timeout_does_not_authorize_replacement(self):
        old = self.rt._command
        async def timeout(*args, **kwargs):
            if args[0] == 'start':
                raise asyncio.TimeoutError()
            return await old(*args, **kwargs)
        self.rt._command = timeout
        self.assertEqual((await self.automatic())['code'], 'runtime_vm_start_failed')
        self.assertFalse(self.rb.restarted)
        self.preserved()

    async def test_killed_between_new_vm_creation_and_stamp_resumes_only_exact_yaml(self):
        self.rb._mark_removed()
        self.rt._write_managed({**self.record, 'bootstrap_complete': False})
        stamp = self.vm / '.qrip-managed-owner'
        stamp.unlink()
        generated = self.rt.bundle_path.parent / 'managed-vm.yaml'
        generated.write_bytes(self.yaml.read_bytes())
        self.yaml.write_text('unrelated')
        self.assertEqual((await self.rt.prepare())['code'], 'runtime_ownership_failed')
        self.assertFalse(stamp.exists())
        self.yaml.write_bytes(generated.read_bytes())
        self.rt._resume_pending_stamp(self.cfg)
        self.assertEqual(stamp.read_text(), self.record['owner'])
        self.assertFalse(self.rt._managed_record(self.cfg)['bootstrap_complete'])

    async def test_recovery_during_last_input_validation_never_erases(self):
        def validate():
            self.healthy = True
        self.rb._validate_inputs = validate
        with patch('asyncio.sleep', new=AsyncMock()):
            self.assertEqual((await self.automatic())['state'], 'ready')
        self.preserved()

    async def test_no_replacement_for_an_external_home(self):
        self.rt.env['QRIP_LIMA_HOME'] = self.cfg[1]
        self.rt.env['QRIP_LIMA_INSTANCE'] = self.cfg[2]
        with patch('asyncio.sleep', new=AsyncMock()):
            self.assertEqual((await self.automatic())['state'], 'failed')
        self.assertFalse(self.rb.restarted)
        self.preserved()
