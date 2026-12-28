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
        rt._ensure_creation_inputs = AsyncMock(return_value=(self.rt.bundle_path / 'base.img', '0' * 64))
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

    async def test_persistent_failure_restarts_once_and_needs_confirmation_to_replace(self):
        with patch('asyncio.sleep', new=AsyncMock()) as delay:
            self.assertEqual((await asyncio.wait_for(self.automatic(), 5))['state'], 'failed')
        self.assertEqual(sum(c.args == (5,) for c in delay.call_args_list), 48)
        self.assertEqual(sum(c[0] == 'stop' for c in self.commands), 1)
        self.preserved()
        self.assertFalse(self.rb.automatic)
        self.assertTrue((await self.rt.capabilities())['can_rebuild'])
        await self.confirmed_rebuild()
        self.assertEqual(sum(c[0] == 'stop' for c in self.commands), 2)
        self.assertEqual(self.new_count, 1)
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

    async def confirmed_rebuild(self):
        self.rt._set('failed', 'runtime_guest_not_ready')
        offer = (await self.call('rebuild/check')).json()
        response = await self.call('rebuild/confirm', {'rebuild_id': offer['rebuild_id'], 'confirmed': True})
        self.assertEqual(response.status_code, 200)
        await asyncio.wait_for(self.rt._prepare_task, 3)

    async def test_no_install_if_cleanup_cannot_finish(self):
        with patch('asyncio.sleep', new=AsyncMock()), patch.object(shutil, 'rmtree', side_effect=OSError()) as erase:
            erase.avoids_symlink_attacks = True
            await self.confirmed_rebuild()
            self.assertEqual(self.rt._state['code'], 'runtime_rebuild_cleanup_pending')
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
        self.rt._ensure_creation_inputs.side_effect = lambda: setattr(self, 'healthy', True)
        await self.confirmed_rebuild()
        self.assertEqual(self.rt._state['state'], 'ready')
        self.preserved()

    async def test_poll_preserves_manual_import_confirmation_until_ready(self):
        self.rt._set('stopped', 'macos_component_verified', 100)
        for _ in range(3):
            self.assertEqual((await self.rt.status())['code'], 'macos_component_verified')
        self.healthy = True
        self.assertEqual((await self.rt.status())['code'], 'runtime_ready')
        self.preserved()

    async def test_late_auto_restore_timeout_cannot_cancel_manually_started_transfer(self):
        finish = asyncio.Event()
        async def transfer():
            self.rt._set('preparing', 'macos_downloading_image', 36,
                download={'stage': 'download', 'component': 'debian', 'received': 5})
            self.entered.set()
            await finish.wait()
            return self.rt._set('ready', 'runtime_ready', 100)
        self.rt._prepare_once = transfer
        await self.rt.begin_prepare()
        await asyncio.wait_for(self.entered.wait(), 2)
        manual = self.rt._prepare_task
        with patch.object(apple, '_RESTORE_PREPARE_TIMEOUT', .02):
            await apple._restore_with_retries()
        self.assertEqual(apple._restore_state['code'], 'runtime_prepare_timeout')
        self.assertFalse(manual.done())
        self.assertFalse(self.rt._download_cancelled.is_set())
        self.assertEqual((await self.rt.status())['download']['received'], 5)
        finish.set()
        self.assertEqual((await manual)['state'], 'ready')
        self.preserved()

    async def test_verified_transfer_failure_or_cancel_has_no_login_retry(self):
        for code in ('component_download_failed', 'component_checksum_failed', 'runtime_cancelled'):
            with self.subTest(code=code):
                self.rt._prepare_once = AsyncMock(return_value={'state': 'failed', 'code': code})
                with patch.object(apple, 'wrapper_request', new=AsyncMock()) as request:
                    await apple._restore_with_retries()
                self.assertEqual(apple._restore_state['code'], code)
                self.rt._prepare_once.assert_awaited_once()
                request.assert_not_awaited()
                self.assertIsNone(apple._restore_retry_handle)
        self.preserved()

    async def test_rebuild_transfer_failure_keeps_download_detail_and_clears_prior_cancel(self):
        detail = {'component': 'debian', 'reason': 'timeout', 'stage': 'download'}
        self.rt._download_cancelled.set()
        self.rt._ensure_creation_inputs.side_effect = a.WindowsSetupError('component_download_failed', download=detail)
        await self.confirmed_rebuild()
        self.assertEqual(self.rt._state['download'], detail)
        self.assertFalse(self.rt._download_cancelled.is_set())
        self.assertFalse(any(c[0] in ('stop', 'delete') for c in self.commands))
        self.preserved()

    async def test_repair_of_stopped_offline_guest_skips_assets_and_keeps_identity(self):
        old = self.rt._command
        async def start(*args, **kwargs):
            result = await old(*args, **kwargs)
            if args[0] == 'start':
                self.healthy = True
            return result
        self.rt._command = start
        self.rt._install_bundled = AsyncMock(side_effect=AssertionError("no network"))
        self.rt.env['QRIP_RUNTIME_RESOURCES'] = str(self.root / 'unavailable')
        self.rt.bundle_path.rmdir()
        await self.rt.begin_prepare(repair=True)
        states = await asyncio.gather(*[self.rt.prepare() for _ in range(8)])
        self.assertTrue(all(s['state'] == 'ready' for s in states))
        self.assertEqual((await self.rt.status())['environment_action'], 'resumed')
        self.rt._ensure_creation_inputs.assert_not_awaited()
        self.rt._install_bundled.assert_not_awaited()
        self.assertEqual(sum(q[0] == 'start' for q in self.commands), 1)
        self.preserved()

    async def test_failed_download_before_confirmed_rebuild_keeps_guest_and_account(self):
        self.rt._ensure_creation_inputs.side_effect = OSError('private-path')
        await self.confirmed_rebuild()
        self.assertEqual(self.rt._state['code'], 'runtime_rebuild_inputs_invalid')
        self.assertFalse(any(q[0] in ('stop', 'delete') for q in self.commands))
        self.preserved()

    async def test_interrupted_first_install_restores_exact_owner_stamp_without_rebuild(self):
        self.rt._write_managed({**self.record, 'bootstrap_complete': False})
        stamp = self.vm / '.qrip-managed-owner'
        stamp.unlink()
        generated = self.rt.bundle_path.parent / 'managed-vm.yaml'
        generated.write_bytes(self.yaml.read_bytes())
        self.rt._resume_pending_stamp(self.cfg)
        self.assertEqual(stamp.read_text(), self.record['owner'])
        self.assertFalse(self.rt._managed_record(self.cfg)['bootstrap_complete'])
        self.preserved()

    async def test_same_name_foreign_or_unlisted_guest_is_never_started_or_replaced(self):
        stamp = self.vm / '.qrip-managed-owner'
        stamp.write_text('0' * 64)
        self.assertEqual((await self.rt.prepare())['code'], 'runtime_ownership_failed')
        self.assertEqual([c[0] for c in self.commands], ['list'])
        self.rt._command = AsyncMock(return_value='')
        self.assertEqual((await self.rt.prepare())['code'], 'runtime_ownership_failed')
        self.rt._command.assert_awaited_once_with('list', '--json')
        self.rt._ensure_creation_inputs.assert_not_awaited()
        self.preserved()

    async def test_recovery_republishes_missing_receipt_only_after_healthy_handshake(self):
        receipt = self.rt.bundle_path.parent / 'managed-vm.json'
        receipt.unlink()
        self.assertEqual((await self.rt.prepare())['state'], 'failed')
        self.assertFalse(receipt.exists())
        self.healthy = True
        self.rt._probe = AsyncMock(side_effect=[False, True])
        self.assertEqual((await self.rt.prepare())['environment_action'], 'recovered')
        self.assertEqual(self.rt._managed_record(self.cfg), self.record)
        self.preserved()

    def replica(self, name, owner='b'):
        directory = self.vm.parent / name
        directory.mkdir()
        (directory / '.qrip-managed-owner').write_text(owner * 64)
        (directory / 'lima.yaml').write_text(self.yaml.read_text().replace(self.record['owner'], owner * 64))
        return directory

    async def test_one_unambiguous_historical_slot_is_reused_not_duplicated(self):
        (self.rt.bundle_path.parent / 'managed-vm.json').unlink()
        old = self.vm.with_name('qrip-apple-previous')
        self.vm.rename(old)
        self.rt._command = AsyncMock(side_effect=[json.dumps({'name': old.name, 'status': 'Running'}), '', ''])
        self.rt._probe = AsyncMock(side_effect=[False, True])
        state = await self.rt.prepare()
        self.assertEqual(state['environment_action'], 'recovered')
        self.assertEqual(state['state'], 'ready')
        self.assertEqual(self.rt._managed_record(self.rt._lima())['instance'], old.name)
        self.assertTrue((old / 'disk').is_file())
        self.assertFalse(self.vm.exists())
        self.rt._ensure_creation_inputs.assert_not_awaited()

    async def test_changed_formal_home_never_replaces_original_receipt_or_disk(self):
        other = self.vm.parent.with_name('previous-home')
        self.vm.parent.rename(other)
        self.rt._write_managed({**self.record, 'home': str(other)})
        self.rt._command = AsyncMock(return_value='')
        state = await self.rt.prepare()
        self.assertEqual(state['code'], 'runtime_ownership_failed')
        self.rt._ensure_creation_inputs.assert_not_awaited()
        self.assertTrue((other / self.vm.name / 'disk').exists())
        self.assertFalse(self.vm.exists())

    async def test_ambiguous_historical_slots_do_not_create_another(self):
        (self.rt.bundle_path.parent / 'managed-vm.json').unlink()
        old = self.vm.with_name('qrip-apple-previous')
        other = self.replica('qrip-apple-old')
        self.vm.rename(old)
        self.rt._command = AsyncMock(return_value='\n'.join(json.dumps({'name': d.name, 'status': 'Stopped'})
            for d in (other, old)))
        state = await self.rt.prepare()
        self.assertEqual(state['environment_action'], 'conflict')
        self.rt._command.assert_awaited_once_with('list', '--json')
        self.assertFalse(self.vm.exists())
        self.assertTrue(other.is_dir() and old.is_dir())

    async def test_cleanup_checks_exact_slots_and_never_forces_or_deletes_running_or_foreign_guests(self):
        old = self.replica('qrip-apple-old')
        active = self.replica('qrip-apple-running', 'c')
        foreign = self.replica('qrip-apple-foreign', 'd')
        (foreign / 'lima.yaml').write_text('{}')
        self.healthy = True
        self.rt._set('ready', 'runtime_ready', 100)
        statuses = {self.vm.name: 'Running', old.name: 'Stopped', active.name: 'Running', foreign.name: 'Stopped'}
        async def execute(*args, **kwargs):
            self.commands.append(args)
            if args[0] == 'list':
                return '\n'.join(json.dumps({'name': n, 'status': v}) for n, v in statuses.items())
            if args[0] == 'delete':
                self.assertEqual(args, ('delete', '--tty=false', old.name))
                shutil.rmtree(old)
                del statuses[old.name]
                return ''
            self.fail('unexpected non-read operation')
        self.rt._command = execute
        self.assertTrue((await self.rt.capabilities())['can_cleanup_redundant'])
        offer = (await self.call('redundant/check')).json()
        self.assertEqual(offer['count'], 1)
        self.assertNotIn(old.name, str(offer))
        body = {'cleanup_id': offer['cleanup_id'], 'confirmed': False}
        self.assertEqual((await self.call('redundant/confirm', body)).status_code, 409)
        body['confirmed'] = True
        statuses[old.name] = 'Running'
        self.assertEqual((await self.call('redundant/confirm', body)).status_code, 409)
        self.assertTrue(old.is_dir())
        statuses[old.name] = 'Stopped'
        body['cleanup_id'] = (await self.call('redundant/check')).json()['cleanup_id']
        (old / 'lima.yaml').write_text((old / 'lima.yaml').read_text() + ' ')
        self.assertEqual((await self.call('redundant/confirm', body)).status_code, 409)
        self.assertTrue(old.is_dir())
        body['cleanup_id'] = (await self.call('redundant/check')).json()['cleanup_id']
        self.assertEqual((await self.call('redundant/confirm', body)).json(), {'removed': 1})
        self.assertEqual((await self.call('redundant/confirm', body)).status_code, 409)
        self.assertTrue(active.is_dir() and foreign.is_dir())
        self.preserved()

    async def test_no_replacement_for_an_external_home(self):
        self.rt.env['QRIP_LIMA_HOME'] = self.cfg[1]
        self.rt.env['QRIP_LIMA_INSTANCE'] = self.cfg[2]
        with patch('asyncio.sleep', new=AsyncMock()):
            self.assertEqual((await self.automatic())['state'], 'failed')
        self.assertFalse(self.rb.restarted)
        self.preserved()
