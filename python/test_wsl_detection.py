"""Readiness, repair-loop and slow-status regressions; no real Windows changes."""
import asyncio
import json
import importlib.util
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import windows_system as system
import apple_runtime_windows_app as app


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.worker = system.WindowsSystem(self.root)
        self.info = {'architecture': 'AMD64', 'build': 26200, 'hypervisor': True,
            'virtualization': True, 'feature': 1, 'service': 'Running',
            'installed_wsl_version': '3.0.5.0', 'boot': 'fixture-boot'}

    def inspect(self, version, control):
        replies = [version, control]
        def run(args, **kwargs):
            reply = replies.pop(0)
            if isinstance(reply, Exception): raise reply
            return reply
        with patch.object(system, 'powershell', side_effect=lambda *a, **k: dict(self.info)), \
                patch.object(system.subprocess, 'run', side_effect=run) as command:
            value = self.worker.inspect()
        self.assertEqual([call.args[0][1:] for call in command.call_args_list],
            [['--version'], ['--list', '--quiet']])
        return value

    def test_pinned_installer_is_official_305_with_a_fixed_digest(self):
        self.assertEqual(system.WSL['version'], '3.0.5.0')
        self.assertEqual(system.WSL['url'], 'https://github.com/microsoft/WSL/releases/download/3.0.5/wsl.3.0.5.0.x64.msi')
        self.assertEqual(system.WSL['sha256'], '2313efc5873e3f8552f42e77f950fabd913c0289078fa89d2100f3421a525eaa')

    def test_fixed_windows_powershell_does_not_inherit_core_only_modules(self):
        run = Mock(return_value=SimpleNamespace(returncode=0, stdout=b'{"valid":true}'))
        with patch.dict(os.environ, {'PSModulePath': 'private-parent/PowerShell/7/Modules'}):
            self.assertTrue(system.powershell('fixture only', runner=run)['valid'])
            child = run.call_args.kwargs['env']['PSModulePath']
            self.assertIn('WindowsPowerShell', child)
            self.assertNotIn('private-parent', child)
            self.assertEqual(os.environ['PSModulePath'], 'private-parent/PowerShell/7/Modules')

    def test_slow_version_does_not_block_a_working_known_installed_wsl(self):
        value = self.inspect(subprocess.TimeoutExpired('private version command', 20),
            SimpleNamespace(returncode=0, stdout=b'private distro', stderr=b''))
        self.assertTrue(value['wsl_ready'])
        self.assertEqual(value['wsl_version_check'], 'timeout')
        self.assertEqual(value['wsl_control_check'], 'completed')
        self.assertNotIn('private', json.dumps(self.worker.diagnostics(value)))

    def test_both_commands_hanging_report_timeout_not_installation_missing(self):
        value = self.inspect(subprocess.TimeoutExpired('private version', 20),
            subprocess.TimeoutExpired('private control', 30))
        self.assertFalse(value['wsl_ready'])
        self.assertEqual(value['wsl_check_code'], 'wsl_service_start_timeout')
        report = self.worker.diagnostics(value)['checks']
        self.assertEqual(report['wsl_version_check'], 'timeout')
        self.assertEqual(report['wsl_control_check'], 'timeout')

    def test_successful_version_does_not_prove_the_control_plane_works(self):
        value = self.inspect(SimpleNamespace(returncode=0, stdout=b'WSL 3.0.5.0'),
            SimpleNamespace(returncode=5, stdout=b'', stderr=b'Wsl/Service/ERROR_ACCESS_DENIED private'))
        self.assertFalse(value['wsl_ready'])
        self.assertEqual(value['wsl_check_code'], 'wsl_service_access_denied')

    def test_control_success_without_any_verified_version_never_claims_ready(self):
        self.info['installed_wsl_version'] = ''
        value = self.inspect(subprocess.TimeoutExpired('version', 20),
            SimpleNamespace(returncode=0, stdout=b'', stderr=b''))
        self.assertFalse(value['wsl_ready'])
        self.assertEqual(value['wsl_check_code'], 'wsl_version_unverified')

    def test_working_older_supported_wsl_does_not_require_an_upgrade(self):
        self.info['installed_wsl_version'] = '2.5.10.0'
        value = self.inspect(SimpleNamespace(returncode=0, stdout=b'WSL 2.5.10.0'),
            SimpleNamespace(returncode=0, stdout=b'', stderr=b''))
        self.assertTrue(value['wsl_ready'])

    def test_failed_postcheck_blocks_repeat_install_until_boot_changes(self):
        nonce = 'a' * 48
        self.worker.pending.write_text(json.dumps({'nonce': nonce, 'boot': 'fixture-boot',
            'result': 'system-result-' + nonce + '.json'}))
        target = self.root / ('system-result-' + nonce + '.json')
        target.write_text(json.dumps({'nonce': nonce, 'success': True, 'stage': 'complete',
            'installer_version': '3.0.5.0', 'msi_exit': 0}))
        self.worker.record_postcheck({**self.info, 'wsl_ready': False})
        self.assertTrue(self.worker.repair_blocked(self.info))
        self.assertFalse(self.worker.repair_blocked({**self.info, 'boot': 'new-boot'}))
        with patch.object(system, 'verified_download') as download:
            with self.assertRaisesRegex(system.WindowsSetupError, 'wsl_repair_restart_required'):
                self.worker.repair({**self.info, 'supported': True, 'virtualization_available': True})
            download.assert_not_called()
        self.worker.record_postcheck({**self.info, 'wsl_ready': True})
        self.assertFalse(self.worker.repair_blocked(self.info))
        self.assertEqual(self.worker.diagnostics({})['repair']['postcheck'], 'passed')

    def test_failed_old_installer_postcheck_does_not_block_the_new_305_repair(self):
        nonce = 'b' * 48
        self.worker.pending.write_text(json.dumps({'nonce': nonce, 'boot': 'fixture-boot',
            'result': 'system-result-' + nonce + '.json'}))
        (self.root / ('system-result-' + nonce + '.json')).write_text(json.dumps({
            'nonce': nonce, 'success': True, 'installer_version': '2.5.10.0', 'postcheck': 'failed'}))
        self.assertFalse(self.worker.repair_blocked(self.info))

    def test_newer_than_pinned_wsl_is_not_downgraded(self):
        with patch.object(system, 'verified_download') as download:
            with self.assertRaisesRegex(system.WindowsSetupError, 'wsl_newer_version_repair_required'):
                self.worker.repair({**self.info, 'supported': True, 'virtualization_available': True,
                    'installed_wsl_version': '3.0.6.0'})
            download.assert_not_called()

    def test_unknown_existing_or_newer_package_version_cannot_be_overwritten(self):
        for extra, code in [({'installed_wsl_version': ''}, 'wsl_version_unverified'),
                ({'wsl_version': '2.5.10.0', 'installed_wsl_version': '3.0.6.0'}, 'wsl_newer_version_repair_required')]:
            with self.subTest(extra=extra), patch.object(system, 'verified_download') as download:
                with self.assertRaisesRegex(system.WindowsSetupError, code):
                    self.worker.repair({**self.info, 'supported': True, 'virtualization_available': True, **extra})
                download.assert_not_called()


    def test_native_msi_audit_checks_signature_and_actual_product_identity(self):
        spec = importlib.util.spec_from_file_location('wsl_installer_audit',
            Path(__file__).resolve().parents[1] / 'scripts/verify-wsl-installer.py')
        audit = importlib.util.module_from_spec(spec); spec.loader.exec_module(audit)
        source = self.root / 'fixture.msi'; source.write_bytes(b'not a real MSI; audit fixture')
        identity = {'signature_valid': True, 'version': '3.0.5.0',
            'product': '{8ACC61B3-7BB9-4E69-9382-B0F4AA8F2677}', 'manufacturer': 'Microsoft Corporation'}
        with patch.object(audit.platform, 'system', return_value='Windows'), \
                patch.object(audit, 'verified_download', return_value=source), \
                patch.object(audit, 'powershell', return_value=identity) as shell:
            self.assertTrue(audit.verify(self.root)['read_only_audit'])
            self.assertIn('OpenDatabase($file,0)', shell.call_args.args[0])
            self.assertIn('[void]$view.Execute()', shell.call_args.args[0])
            self.assertIn('[void]$view.Close()', shell.call_args.args[0])
            with patch.object(audit, 'verified_download', return_value=Path('relative-fixture.msi')), \
                    patch.object(audit, 'sha256', return_value='fixture digest'):
                audit.verify(Path('relative-folder'))
                self.assertIn(str(Path('relative-fixture.msi').resolve()), shell.call_args.args[0])
            for field, value in [('signature_valid', False), ('version', '2.5.10.0'),
                    ('product', '{foreign}'), ('manufacturer', 'foreign')]:
                shell.return_value = {**identity, field: value}
                with self.assertRaisesRegex(RuntimeError, 'wsl_installer_identity_invalid'):
                    audit.verify(self.root)


class SlowStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.runtime = app.WindowsAppleRuntime(env={'QRIP_DATA_DIR': str(self.root)})
        self.runtime._probe = AsyncMock(return_value=False)
        self.info = {'supported': True, 'virtualization_available': True, 'wsl_ready': True,
            'feature': 1, 'service': 'Running', 'boot': 'fixture-boot', 'installed_wsl_version': '3.0.5.0'}

    async def asyncTearDown(self):
        await self.runtime.shutdown()

    async def test_slow_inspection_returns_checking_and_diagnostics_without_waiting(self):
        started = threading.Event(); release = threading.Event()
        def inspect():
            started.set(); release.wait(2); return dict(self.info)
        self.runtime.system.inspect = Mock(side_effect=inspect)
        with patch.object(app.platform, 'system', return_value='Windows'):
            try:
                state = await asyncio.wait_for(self.runtime.status(), .2)
                self.assertEqual((state['state'], state['code']), ('checking', 'windows_checking'))
                report = await asyncio.wait_for(self.runtime.diagnostics(), .2)
                self.assertEqual(report['windows_setup']['checks']['inspection_state'], 'running')
                self.assertEqual(self.runtime.system.inspect.call_count, 1)
            finally:
                release.set()
                await self.runtime._inspect()

    async def test_many_polls_and_explicit_prepare_share_one_inspection(self):
        release = threading.Event()
        self.runtime.system.inspect = Mock(side_effect=lambda: (release.wait(2), dict(self.info))[1])
        with patch.object(app.platform, 'system', return_value='Windows'):
            try:
                states = await asyncio.wait_for(asyncio.gather(*[self.runtime.status() for _ in range(8)]), .3)
                self.assertTrue(all(s['state'] == 'checking' for s in states))
                self.assertEqual(self.runtime.system.inspect.call_count, 1)
            finally:
                release.set()
                await self.runtime._inspect(refresh=True)
            self.assertEqual(self.runtime.system.inspect.call_count, 1)

    async def test_real_status_and_diagnostic_routes_return_during_slow_inspection(self):
        import httpx
        from fastapi import FastAPI
        import apple_runtime
        release = threading.Event()
        self.runtime.system.inspect = Mock(side_effect=lambda: (release.wait(2), dict(self.info))[1])
        api = FastAPI(); api.include_router(apple_runtime.router, prefix='/apple/runtime')
        with patch.object(app.platform, 'system', return_value='Windows'), \
                patch.object(apple_runtime, 'get_runtime', return_value=self.runtime):
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://fixture') as client:
                    status, diagnostic = await asyncio.wait_for(asyncio.gather(
                        client.get('/apple/runtime/status'), client.get('/apple/runtime/diagnostics')), .3)
                self.assertEqual(status.status_code, 200)
                self.assertEqual(status.json()['state'], 'checking')
                self.assertEqual(diagnostic.status_code, 200)
                self.assertEqual(diagnostic.json()['windows_setup']['checks']['inspection_state'], 'running')
            finally:
                release.set(); await self.runtime._inspect()

    async def test_failed_inspection_is_cached_and_can_be_explicitly_retried(self):
        self.runtime.system.inspect = Mock(side_effect=system.WindowsSetupError('windows_command_failed'))
        with patch.object(app.platform, 'system', return_value='Windows'):
            await self.runtime._inspect()
            for _ in range(4):
                self.assertEqual((await self.runtime.status())['code'], 'windows_detection_failed')
            self.assertEqual(self.runtime.system.inspect.call_count, 1)
            self.runtime.system.inspect.side_effect = None
            self.runtime.system.inspect.return_value = dict(self.info)
            await self.runtime._inspect(refresh=True)
            self.assertEqual((await self.runtime.status())['state'], 'stopped')

    async def test_control_timeout_keeps_explicit_repair_and_recheck_separate(self):
        self.runtime._inspect = AsyncMock(return_value={**self.info, 'wsl_ready': False,
            'wsl_check_code': 'wsl_service_start_timeout'})
        state = await self.runtime.status()
        self.assertEqual((state['state'], state['code']), ('failed', 'wsl_service_start_timeout'))
        self.assertTrue(state['can_system_prepare'])
        self.assertTrue(state['can_prepare'])

    async def test_failed_repair_postcheck_stops_uac_loop_but_keeps_recheck(self):
        self.runtime._inspect = AsyncMock(return_value={**self.info, 'wsl_ready': False,
            'wsl_check_code': 'wsl_service_start_timeout'})
        self.runtime.system.repair = Mock(return_value={'success': True})
        self.runtime.system.repair_blocked = Mock(return_value=False)
        def record(info): self.runtime.system.repair_blocked.return_value = not info['wsl_ready']
        self.runtime.system.record_postcheck = Mock(side_effect=record)
        with patch.object(app, 'secure_directory'):
            await self.runtime.begin_prepare(system=True)
            state = await self.runtime._prepare_task
            self.assertEqual(state['code'], 'wsl_repair_restart_required')
            state = await self.runtime.status()
            self.assertFalse(state['can_system_prepare'])
            self.assertTrue(state['can_prepare'])
            await self.runtime.begin_prepare(system=True)
            self.assertEqual((await self.runtime._prepare_task)['code'], 'wsl_repair_restart_required')
            self.runtime.system.repair.assert_called_once()

