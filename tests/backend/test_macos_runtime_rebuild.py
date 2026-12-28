"""Confirmed-only replacement, normal startup and restart safety (#145)."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException
import httpx
import apple_runtime as a
import apple_integration as apple
from macos_runtime_rebuild import RebuildError
from macos_runtime_support import sanitize


class RebuildTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.stack.enter_context(patch('os.getuid', return_value=self.root.stat().st_uid, create=True))
        self.stack.enter_context(patch.object(a.platform, 'system', return_value='Darwin'))
        self.stack.enter_context(patch.object(shutil.rmtree, 'avoids_symlink_attacks', True))
        binary = self.root / 'limactl'; binary.write_text('fixture')
        self.rt = a.AppleRuntime(env={'QRIP_DATA_DIR': str(self.root / 'profile'),
            'QRIP_LIMA_BINARY': str(binary), 'QRIP_LIMA_HOME': str(self.root / 'lima')})
        self.rt._platform_supported = lambda: True
        self.rt.bundle_path.mkdir(parents=True)
        self.config = self.rt._lima()
        self.record = self.rt._new_managed(self.config)
        self.record['bootstrap_complete'] = True; self.rt._write_managed(self.record)
        self.vm = Path(self.record['home']) / self.record['instance']; self.vm.mkdir(parents=True)
        (self.vm / 'lima.yaml').write_text(json.dumps({'message': 'Qrip managed runtime ' + self.record['owner']}))
        self.rt._stamp_new_vm(self.record)
        (self.vm / 'account-disk').write_bytes(b'old-account-fixture')
        self.other = self.vm.parent / 'not-qrip'; self.other.mkdir(); (self.other / 'keep').write_bytes(b'foreign-disk')
        self.settings = self.rt.bundle_path.parent.parent / 'settings.toml'; self.settings.write_text('qobuz=keep\nquality=2\n')
        self.rt._set('failed', 'runtime_guest_not_ready')
        self.rt._probe = AsyncMock(return_value=False)
        self.status = 'Running'; self.commands = []
        async def command(*args, **kwargs):
            self.commands.append(args)
            if args[0] == 'stop': self.status = 'Stopped'
            if args[0] == 'list': return json.dumps({'name': self.record['instance'], 'status': self.status})
            return ''
        self.rt._command = AsyncMock(side_effect=command)
        self.rt.prepare = AsyncMock(return_value={'state': 'ready'})
        self.rebuild = self.rt._rebuilder
        self.rebuild._validate_inputs = Mock()
        self.rt._ensure_creation_inputs = AsyncMock(return_value=(self.rt.bundle_path / 'base.img', '0' * 64))
        self.callback = AsyncMock()

    async def asyncTearDown(self):
        if self.rt._prepare_task and not self.rt._prepare_task.done():
            self.rt._prepare_task.cancel(); await asyncio.gather(self.rt._prepare_task, return_exceptions=True)
        # Remove fixture-only quarantine remnants; no native VM exists here.
        for p in self.root.glob('.qrip-rebuild-*'):
            shutil.rmtree(p)
        self.assertEqual((self.other / 'keep').read_bytes(), b'foreign-disk')
        self.assertEqual(self.settings.read_text(), 'qobuz=keep\nquality=2\n')

    async def offer(self):
        return (await self.rebuild.inspect())['rebuild_id']

    async def run_rebuild(self, **kwargs):
        token = await self.offer()
        result = await self.rebuild.begin(token, confirmed=True, on_removed=self.callback, **kwargs)
        self.assertEqual(result['state'], 'preparing')
        await self.rt._prepare_task

    def preserved(self):
        self.assertEqual((self.vm / 'account-disk').read_bytes(), b'old-account-fixture')
        self.callback.assert_not_awaited()

    async def test_normal_ready_startup_never_inspects_or_replaces(self):
        self.rt._set('stopped', 'runtime_stopped'); self.rt._probe.return_value = True
        with patch.object(self.rebuild, 'inspect', new=AsyncMock()) as preview:
            state = await a.AppleRuntime.prepare(self.rt)
        self.assertEqual(state['state'], 'ready'); preview.assert_not_awaited()
        self.rt._command.assert_not_awaited(); self.preserved()

    async def test_normal_existing_environment_prepares_without_deletion(self):
        self.rt._probe.side_effect = [False, True]
        self.rt._wait_guest_ready = AsyncMock()
        state = await a.AppleRuntime.prepare(self.rt)
        self.assertEqual(state['state'], 'ready'); self.preserved()
        self.assertFalse(any(c[0] in ('stop', 'delete') for c in self.commands))

    async def test_success_removes_only_owned_guest_and_consumes_confirmation(self):
        token = await self.offer()
        await self.rebuild.begin(token, confirmed=True, on_removed=self.callback)
        await self.rt._prepare_task
        self.assertFalse(self.vm.exists()); self.callback.assert_awaited_once()
        self.assertTrue(self.rebuild.login_required)
        self.assertEqual(self.rt._state['code'], 'runtime_rebuilt')
        self.assertFalse(self.rebuild.receipt.exists())
        self.assertEqual(len([c for c in self.commands if c[0] == 'stop']), 1)
        with self.assertRaises(RebuildError): await self.rebuild.begin(token, confirmed=True)

    async def test_check_and_false_confirmation_never_stop_the_guest(self):
        token = await self.offer()
        with self.assertRaisesRegex(RebuildError, 'confirmation_required'):
            await self.rebuild.begin(token, confirmed=False)
        self.assertEqual(self.commands, []); self.preserved()

    async def test_expired_or_wrong_confirmation_has_no_side_effect(self):
        token = await self.offer()
        for bad in ('f' * 64, token):
            self.rebuild.offer['expires'] = time.monotonic() - 1
            with self.assertRaisesRegex(RebuildError, 'expired'):
                await self.rebuild.begin(bad, confirmed=True)
        self.assertEqual(self.commands, []); self.preserved()

    async def test_second_check_invalidates_the_first_confirmation(self):
        token = await self.offer(); await self.offer()
        with self.assertRaisesRegex(RebuildError, 'expired'): await self.rebuild.begin(token, confirmed=True)
        self.preserved()

    async def test_healthy_probe_refuses_a_stale_failed_state(self):
        self.rt._probe.return_value = True
        with self.assertRaisesRegex(RebuildError, 'healthy'): await self.offer()
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_becoming_healthy_after_check_refuses_confirmation(self):
        token = await self.offer(); self.rt._probe.return_value = True
        with self.assertRaisesRegex(RebuildError, 'healthy'): await self.rebuild.begin(token, confirmed=True)
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_becoming_healthy_before_background_stop_preserves_data(self):
        token = await self.offer(); self.rt._probe.side_effect = [False, True]
        await self.rebuild.begin(token, confirmed=True, on_removed=self.callback)
        await self.rt._prepare_task
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_changed_directory_identity_refuses_confirmation(self):
        token = await self.offer()
        moved = self.vm.with_name('old-fixture'); self.vm.rename(moved)
        shutil.copytree(moved, self.vm)
        with self.assertRaises(RebuildError): await self.rebuild.begin(token, confirmed=True)
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_changed_owner_refuses_confirmation(self):
        token = await self.offer(); (self.vm / '.qrip-managed-owner').write_text('b' * 64)
        with self.assertRaises(RebuildError): await self.rebuild.begin(token, confirmed=True)
        self.preserved()

    async def test_foreign_or_unfinished_guest_is_never_offered(self):
        for field in ('owner', 'bootstrap_complete'):
            saved = dict(self.record)
            if field == 'owner': self.record[field] = 'b' * 64
            else: self.record[field] = False
            self.rt._write_managed(self.record)
            with self.assertRaises(RebuildError): await self.offer()
            self.record = saved; self.rt._write_managed(saved)
        self.preserved()

    async def test_prepare_and_lock_busy_are_not_cancelled_by_preview(self):
        async with self.rt._lock:
            with self.assertRaisesRegex(RebuildError, 'busy'): await self.offer()
        self.rt._prepare_task = asyncio.create_task(asyncio.Event().wait())
        with self.assertRaisesRegex(RebuildError, 'busy'): await self.offer()
        self.assertFalse(self.rt._prepare_task.done()); self.preserved()

    async def test_missing_install_inputs_preserve_old_guest(self):
        self.rebuild._validate_inputs.side_effect = ValueError('private-library-path')
        with self.assertRaisesRegex(RebuildError, 'inputs_invalid'): await self.offer()
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_inputs_are_rechecked_before_stop(self):
        token = await self.offer(); self.rebuild._validate_inputs.side_effect = OSError('private-path')
        await self.rebuild.begin(token, confirmed=True, on_removed=self.callback)
        await self.rt._prepare_task
        self.assertEqual(self.rt._state['code'], 'runtime_rebuild_inputs_invalid')
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_stop_failure_is_bounded_and_no_data_is_deleted(self):
        async def command(*args, **kwargs):
            self.commands.append(args)
            if args[0] == 'stop': return ''
            return json.dumps({'name': self.record['instance'], 'status': 'Running'})
        self.rt._command.side_effect = command
        await self.run_rebuild()
        self.assertEqual(self.rt._state['code'], 'runtime_rebuild_stop_failed'); self.preserved()
        self.assertEqual(len([c for c in self.commands if c[0] == 'stop']), 2)

    async def test_status_failure_after_stop_never_deletes(self):
        async def command(*args, **kwargs):
            if args[0] == 'list': raise RuntimeError('synthetic failure')
        self.rt._command.side_effect = command
        await self.run_rebuild(); self.preserved()
        self.assertEqual(self.rt._state['state'], 'failed')

    async def test_ownership_is_rechecked_after_stopping(self):
        original = self.rt._command.side_effect
        async def command(*args, **kwargs):
            value = await original(*args, **kwargs)
            if args[0] == 'stop': (self.vm / '.qrip-managed-owner').write_text('b' * 64)
            return value
        self.rt._command.side_effect = command
        await self.run_rebuild(); self.preserved()

    async def test_cancel_before_removal_keeps_old_account(self):
        entered = asyncio.Event()
        async def stop(*args, **kwargs): entered.set(); await asyncio.Event().wait()
        self.rt._command.side_effect = stop
        token = await self.offer(); await self.rebuild.begin(token, confirmed=True, on_removed=self.callback)
        await entered.wait(); await self.rt.cancel()
        self.preserved(); self.assertEqual(self.rebuild.phase, 'cancelled')

    async def test_cancel_during_committed_removal_joins_disk_and_flag_updates(self):
        import threading
        entered = threading.Event(); erase = shutil.rmtree
        def delayed(path, *args, **kwargs):
            if Path(path).name.startswith('.qrip-rebuild-'):
                entered.set(); time.sleep(.03)
            return erase(path, *args, **kwargs)
        with patch('macos_runtime_rebuild.shutil.rmtree', side_effect=delayed) as removal:
            removal.avoids_symlink_attacks = True
            token = await self.offer(); await self.rebuild.begin(token, confirmed=True, on_removed=self.callback)
            await asyncio.wait_for(asyncio.to_thread(entered.wait), 2)
            await self.rt.cancel()
        self.assertFalse(self.vm.exists()); self.callback.assert_awaited_once()
        self.assertEqual(self.rebuild.phase, 'cancelled'); self.assertFalse(self.rebuild.receipt.exists())

    async def test_failure_after_removal_clears_login_but_does_not_repeat_rebuild(self):
        self.rt.prepare.return_value = {'state': 'failed', 'code': 'runtime_guest_not_ready'}
        await self.run_rebuild()
        self.callback.assert_awaited_once(); self.assertFalse(self.rebuild.eligible())
        self.assertFalse(self.vm.exists())

    async def test_removal_failure_keeps_a_resumable_owned_receipt(self):
        erase = shutil.rmtree
        with patch('macos_runtime_rebuild.shutil.rmtree', side_effect=PermissionError('private-path')) as removal:
            removal.avoids_symlink_attacks = True
            await self.run_rebuild()
        self.assertTrue(self.rebuild.receipt.exists()); self.callback.assert_awaited_once()
        self.assertEqual(self.rt._state['code'], 'runtime_rebuild_cleanup_pending')
        self.rebuild.resume(self.config)
        self.assertFalse(self.rebuild.receipt.exists())
        self.assertFalse(list(self.root.glob('.qrip-rebuild-*')))

    async def test_receipt_cannot_target_an_active_or_foreign_directory(self):
        value = {'schema': 1, **self.rebuild._snapshot(), 'quarantine': str(self.other)}
        self.rebuild._write_receipt(value)
        with self.assertRaisesRegex(RebuildError, 'cleanup_pending'): self.rebuild.resume(self.config)
        self.preserved()

    async def test_a_pre_rename_crash_receipt_preserves_the_active_guest(self):
        value = {'schema': 1, **self.rebuild._snapshot(), 'quarantine': str(self.root / ('.qrip-rebuild-' + 'e' * 32))}
        self.rebuild._write_receipt(value); self.rebuild.resume(self.config)
        self.assertFalse(self.rebuild.receipt.exists()); self.preserved()
        self.assertFalse(self.rebuild.login_required)

    async def test_resume_never_follows_a_quarantine_symlink(self):
        snapshot = self.rebuild._snapshot(); link = self.root / ('.qrip-rebuild-' + 'd' * 32)
        with patch.object(Path, 'is_symlink', lambda p: p == link):
            self.rebuild._write_receipt({'schema': 1, **snapshot, 'quarantine': str(link)})
            with self.assertRaises(RebuildError): self.rebuild.resume(self.config)
        self.preserved()

    async def test_rename_race_restores_the_foreign_directory_without_erasing_it(self):
        snapshot = self.rebuild._snapshot()
        rename = Path.rename
        displaced = self.vm.with_name('displaced-fixture')
        def race(path, target):
            if path == self.vm:
                rename(path, displaced)
                shutil.copytree(displaced, path)
            return rename(path, target)
        with patch.object(Path, 'rename', race):
            with self.assertRaisesRegex(RebuildError, 'changed'):
                self.rebuild._remove(snapshot)
        self.preserved()
        self.assertFalse(self.rebuild.removed)
        self.assertFalse(self.rebuild.receipt.exists())
        self.assertFalse(list(self.root.glob('.qrip-rebuild-*')))

    async def test_disk_space_preflight_never_stops_or_erases_a_guest(self):
        from macos_runtime_rebuild import ManagedRebuild
        with patch.object(a, 'assemble_boot_assets'), patch('shutil.disk_usage', return_value=SimpleNamespace(free=0)):
            self.rebuild._validate_inputs = lambda: ManagedRebuild._validate_inputs(self.rebuild)
            with self.assertRaisesRegex(RebuildError, 'disk_space'): await self.offer()
        self.preserved(); self.assertEqual(self.commands, [])

    async def test_successful_removal_persists_sign_in_requirement_until_a_new_login(self):
        from macos_runtime_rebuild import ManagedRebuild
        await self.run_rebuild()
        restored = ManagedRebuild(self.rt)
        self.assertTrue(restored.login_required)
        self.assertTrue(restored.attempted)
        restored.complete_login()
        self.assertFalse(ManagedRebuild(self.rt).login_required)

    async def test_second_cancellation_still_waits_for_committed_removal(self):
        # cancel() can be clicked twice while a filesystem operation unwinds.
        import threading
        entered = threading.Event(); release = threading.Event(); erase = shutil.rmtree
        def delayed(path, *args, **kwargs):
            if Path(path).name.startswith('.qrip-rebuild-'):
                entered.set(); release.wait(2)
            return erase(path, *args, **kwargs)
        with patch('macos_runtime_rebuild.shutil.rmtree', side_effect=delayed) as removal:
            removal.avoids_symlink_attacks = True
            token = await self.offer(); await self.rebuild.begin(token, confirmed=True, on_removed=self.callback)
            await asyncio.wait_for(asyncio.to_thread(entered.wait), 2)
            first = asyncio.create_task(self.rt.cancel())
            await asyncio.sleep(.01)
            second = asyncio.create_task(self.rt.cancel())
            await asyncio.sleep(.01)
            self.assertFalse(first.done()); self.assertFalse(second.done())
            release.set(); await asyncio.gather(first, second)
        self.assertFalse(self.rebuild.receipt.exists())
        self.callback.assert_awaited_once()

    async def test_safe_export_keeps_only_fixed_rebuild_fields(self):
        value = sanitize({'stage': 'rebuild_stop', 'rebuild': {'phase': 'removing', 'removed': True,
            'cleanup_pending': False, 'owner': 'secret', 'path': '/private-account'}})
        self.assertEqual(value['rebuild'], {'phase': 'removing', 'removed': True, 'cleanup_pending': False})
        self.assertNotIn('secret', json.dumps(value))
        self.assertNotIn('private-account', json.dumps(value))


class RebuildRouteTests(RebuildTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.provider = SimpleNamespace(status=lambda: {'authenticated': False}, close=AsyncMock())
        self.stack.enter_context(patch.object(a, '_runtime', self.rt))
        self.stack.enter_context(patch.object(apple, '_session_lock', asyncio.Lock()))
        self.stack.enter_context(patch.object(apple, 'get_provider', return_value=self.provider))
        self.stop_restore = self.stack.enter_context(patch.object(apple, '_stop_auto_restore', new=AsyncMock()))
        self.setter = self.stack.enter_context(patch('auth.set_apple_setting'))
        self.stack.enter_context(patch.object(apple, '_set_restore'))
        import download
        self.stack.enter_context(patch.object(download, '_downloading', {}))
        self.stack.enter_context(patch.object(download, '_download_queue', []))
        self.app = FastAPI(); self.app.include_router(a.router, prefix='/apple/runtime')

    async def call(self, path, body=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://test') as client:
            return await client.post('/apple/runtime/' + path, json=body)

    async def test_actual_route_requires_two_explicit_steps(self):
        check = await self.call('rebuild/check'); self.assertEqual(check.status_code, 200)
        self.preserved(); self.setter.assert_not_called(); self.stop_restore.assert_not_awaited()
        response = await self.call('rebuild/confirm', {'rebuild_id': check.json()['rebuild_id'], 'confirmed': True})
        self.assertEqual(response.status_code, 200); await self.rt._prepare_task
        self.setter.assert_called_once_with('apple_connected', False)
        self.provider.close.assert_awaited_once(); self.assertFalse(self.vm.exists())

    async def test_authenticated_users_cannot_enter_the_rebuild_flow(self):
        self.provider.status = lambda: {'authenticated': True}
        response = await self.call('rebuild/check')
        self.assertEqual(response.status_code, 409); self.assertEqual(response.json()['detail']['code'], 'runtime_rebuild_healthy')
        self.preserved(); self.stop_restore.assert_not_awaited(); self.setter.assert_not_called()

    async def test_active_downloads_or_account_requests_block_preview(self):
        import download
        with patch.object(download, '_downloading', {'x': {'source': 'apple_music'}}):
            self.assertEqual((await self.call('rebuild/check')).status_code, 409)
        async with apple._session_lock:
            self.assertEqual((await self.call('rebuild/check')).status_code, 409)
        self.preserved()

    async def test_confirmation_schema_is_strict(self):
        for body in ({}, {'rebuild_id': 'a' * 64, 'confirmed': 'yes'}, {'rebuild_id': '../bad', 'confirmed': True},
                     {'rebuild_id': 'a' * 64, 'confirmed': True, 'path': str(self.other)}):
            self.assertEqual((await self.call('rebuild/confirm', body)).status_code, 422)
        self.preserved(); self.stop_restore.assert_not_awaited()

    async def test_windows_route_is_never_destructive(self):
        with patch.object(a.platform, 'system', return_value='Windows'):
            self.assertEqual((await self.call('rebuild/check')).status_code, 400)
        self.preserved()
