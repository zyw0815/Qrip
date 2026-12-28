"""WSL desktop lifecycle simulations, separate from recorded native live tests."""
import asyncio
import json
from pathlib import Path
import threading
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

import apple_runtime as mac
import apple_runtime_windows_app as windows
from windows_system import WindowsSetupError


class FakeWsl:
    def __init__(self, directory):
        self.record_path = directory / 'managed-distro.json'
        self.calls = []
        self.record = {'owner': 'a' * 64, 'phase': 'owned'}

    def _write_record(self, record):
        self.record.update(record)
        self.record_path.parent.mkdir(parents=True, exist_ok=True)
        self.record_path.write_text(json.dumps(self.record))

    def create(self, image, **kwargs):
        self.calls.append(('create', str(image), kwargs))
        self.record['phase'] = 'owned'
        self._write_record(self.record)

    def _host_record(self, **kwargs):
        return dict(self.record)

    def creation_needs_image(self, **kwargs):
        return not self.record_path.exists()

    def diagnostics(self):
        return {'record_phase': self.record['phase'] if self.record_path.exists() else 'missing'}

    def _owned_record(self):
        return dict(self.record)

    def run(self, *args, **kwargs):
        self.calls.append(('run', args, kwargs))
        if args[:3] == ('/bin/sh', '-c', 'if test -f /var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker; then sha256sum /var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker; else printf missing; fi'):
            return self.record.get('worker_sha256', windows.BINARIES['apple-music-worker']) + '  /var/lib/qrip-wrapper/rootfs/system/bin/apple-music-worker'
        if args[:2] == ('/bin/uname', '-m'):
            return 'x86_64'
        if args[0] == '/usr/bin/mktemp':
            return '/opt/qrip-stage.TEST1234'
        return ''

    def keep_alive(self): self.calls.append(('keep_alive',))
    def stop(self): self.calls.append(('stop',))
    def release(self): self.calls.append(('release',))


class WindowsLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.env = {'QRIP_DATA_DIR': str(self.root), 'QRIP_RUNTIME_RESOURCES': str(self.root / 'public'),
            'QRIP_WRAPPER_URL': 'http://127.0.0.1:18187'}
        self.runtime = windows.WindowsAppleRuntime(env=self.env)
        self.runtime.wsl = FakeWsl(self.runtime.directory / 'wsl')
        self.info = {'supported': True, 'virtualization_available': True, 'wsl_ready': True, 'boot': 'boot-one'}
        self.runtime._inspect = AsyncMock(side_effect=lambda **kwargs: dict(self.info))
        self.runtime._probe = AsyncMock(return_value=False)
        self.runtime.system.ensure_available = Mock()
        self.runtime.system.record_postcheck = Mock()
        self.runtime._pending_verification = AsyncMock(return_value=False)
        self.patches = [patch.object(windows, 'secure_directory'), patch.object(windows, 'validate_assets', return_value={}),
            patch.object(windows, 'installation_payload', return_value=b'synthetic payload, no Apple code'),
            patch.object(windows, 'verified_download', return_value=self.root / 'verified-image'),
            patch('runtime_catalog.select_component', side_effect=lambda kind, fallback, *a, **kw: {
                'url': 'https://test.invalid/fixture.wsl', **fallback})]
        self.mocks = [p.start() for p in self.patches]
        for p in self.patches: self.addCleanup(p.stop)

    def package(self):
        self.runtime.library_path.mkdir(parents=True)
        (self.runtime.library_path / 'verification.json').write_text('{}')

    async def test_real_creation_state_machine_resumes_after_imported_marker_failure(self):
        import hashlib
        import subprocess
        import test_apple_runtime_windows as fixtures
        self.package()
        fixture = fixtures.WslOwnershipTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.runtime = windows.ManagedWsl(self.runtime.directory / 'wsl',
            registry=lambda: (fixture.entries, fixture.default))
        self.runtime.wsl = fixture.runtime
        image = self.root / 'image'; image.write_bytes(b'fixture rootfs')
        self.mocks[3].return_value = image
        fail = True
        native_started = False
        def runner(args, **kwargs):
            nonlocal fail, native_started
            if args[-2:] == ['/bin/sh', '-s'] and b'/etc/qrip-managed-owner' in kwargs.get('input', b'') and fail:
                fail = False
                return subprocess.CompletedProcess(args, 1, stdout=b'Wsl/Service/ERROR_ACCESS_DENIED', stderr=b'private')
            if args[-2:] == ['/bin/uname', '-m']:
                return subprocess.CompletedProcess(args, 0, stdout=b'x86_64', stderr=b'')
            if '/usr/bin/mktemp' in args:
                return subprocess.CompletedProcess(args, 0, stdout=b'/opt/qrip-stage.TEST1234', stderr=b'')
            if args[-3:] == ['/usr/bin/systemctl', 'start', 'qrip-wrapper.service']:
                native_started = True
            return fixture.command(args, **kwargs)
        fixture.runtime.runner = runner
        fixture.runtime.keep_alive = Mock()
        self.runtime._probe = AsyncMock(side_effect=lambda: native_started)
        with patch.object(windows, 'ROOTFS', {'sha256': hashlib.sha256(image.read_bytes()).hexdigest()}), \
             patch('apple_runtime_windows.platform.system', return_value='Windows'), \
             patch('apple_runtime_windows.platform.machine', return_value='AMD64'):
            failed = await self.runtime.prepare()
            self.assertEqual(failed['code'], 'wsl_command_failed')
            self.assertEqual(json.loads(fixture.runtime.record_path.read_text())['phase'], 'imported')
            self.assertEqual((await self.runtime.status())['code'], 'wsl_command_failed')
            self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        self.assertEqual(sum('--import' in args for args, _ in fixture.calls), 1)
        self.mocks[3].assert_called_once()
        facts = (await self.runtime.diagnostics())['windows_setup']['distribution']
        self.assertEqual(facts['record_phase'], 'owned')
        self.assertEqual(facts['failures'][0]['stage'], 'initialize_owner')
        self.assertEqual(facts['failures'][0]['error_id'], 'ERROR_ACCESS_DENIED')
        self.assertEqual(fixture.default, 'existing-user-distro')
        self.assertFalse(any('--unregister' in args or '--shutdown' in args for args, _ in fixture.calls))

    async def test_imported_package_fact_survives_failed_start_and_status_refresh(self):
        self.assertFalse((await self.runtime.capabilities())['apple_package_present'])
        self.package()
        self.assertTrue((await self.runtime.capabilities())['apple_package_present'])
        self.runtime._set('failed', 'wsl_guest_start_failed')
        status = await self.runtime.status()
        self.assertEqual(status['code'], 'wsl_guest_start_failed')
        self.assertTrue(status['apple_package_present'])

    async def test_missing_imported_or_owned_environment_rebuilds_without_reimporting_package(self):
        import hashlib
        import subprocess
        import test_apple_runtime_windows as fixtures
        import windows_system
        # A timed-out version command must still reach the actual rebuild when
        # installed metadata is compatible and read-only enumeration succeeds.
        with patch.object(windows_system, 'powershell', return_value={'architecture': 'AMD64',
                'build': 26200, 'hypervisor': True, 'feature': 1, 'service': 'Running',
                'installed_wsl_version': '3.0.5.0', 'boot': 'fixture-boot'}), \
                patch.object(windows_system.subprocess, 'run', side_effect=[
                    subprocess.TimeoutExpired('version fixture', 20),
                    subprocess.CompletedProcess([], 0, stdout=b'', stderr=b'')]):
            self.info.update(windows_system.WindowsSystem(self.root / 'inspection').inspect())
        self.assertTrue(self.info['wsl_ready'])
        self.assertEqual(self.info['wsl_version_check'], 'timeout')
        self.package()
        library_stamp = (self.runtime.library_path / 'verification.json').read_bytes()
        settings = self.root / 'settings.toml'; settings.write_bytes(b'fixture settings preserved')
        fixture = fixtures.WslOwnershipTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.runtime = windows.ManagedWsl(self.runtime.directory / 'wsl', registry=lambda: (fixture.entries, fixture.default))
        self.runtime.wsl = fixture.runtime
        image = self.root / 'image'; image.write_bytes(b'fixture rootfs')
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        self.mocks[3].return_value = image
        native_started = False
        def runner(args, **kwargs):
            nonlocal native_started
            if args[-2:] == ['/bin/uname', '-m']:
                return subprocess.CompletedProcess(args, 0, stdout=b'x86_64', stderr=b'')
            if '/usr/bin/mktemp' in args:
                return subprocess.CompletedProcess(args, 0, stdout=b'/opt/qrip-stage.TEST1234', stderr=b'')
            if args[-3:] == ['/usr/bin/systemctl', 'start', 'qrip-wrapper.service']:
                native_started = True
            return fixture.command(args, **kwargs)
        fixture.runtime.runner = runner; fixture.runtime.keep_alive = Mock()
        self.runtime._probe = AsyncMock(side_effect=lambda: native_started)
        with patch.object(windows, 'ROOTFS', {'sha256': digest}), \
             patch('apple_runtime_windows.platform.system', return_value='Windows'), \
             patch('apple_runtime_windows.platform.machine', return_value='AMD64'):
            for phase in ('imported', 'owned'):
                # Actual host record; both disk and registration were lost.
                fixture.runtime.directory.mkdir(parents=True, exist_ok=True)
                fixture.runtime._write_record({'schema': 1, 'name': fixture.runtime.name, 'owner': 'a' * 64,
                    'install_directory': str(fixture.runtime.install_directory), 'image_sha256': digest,
                    'phase': phase, 'bootstrap_complete': True, 'wsl_configured': True})
                native_started = False
                fixture.marker = ''; fixture.entries.clear()
                if fixture.runtime.install_directory.exists(): fixture.runtime.install_directory.rmdir()
                self.runtime._native_verified = False
                self.assertEqual((await self.runtime.prepare())['state'], 'ready')
                record = fixture.runtime._owned_record()
                self.assertTrue(record['wsl_configured']); self.assertTrue(record['bootstrap_complete'])
                self.assertNotEqual(record['owner'], 'a' * 64)
                self.assertEqual((self.runtime.library_path / 'verification.json').read_bytes(), library_stamp)
                self.assertEqual(settings.read_bytes(), b'fixture settings preserved')
        self.assertEqual(sum('--import' in args for args, _ in fixture.calls), 2)
        self.assertEqual(self.mocks[3].call_count, 2)
        report = await self.runtime.diagnostics()
        self.assertEqual(report['windows_setup']['distribution']['recovery'], 'reimported')
        self.assertTrue(report['apple_package'])
        self.assertEqual(fixture.default, 'existing-user-distro')
        self.assertFalse(any('--unregister' in args or '--shutdown' in args for args, _ in fixture.calls))

    async def test_stopped_current_guest_reuses_without_network_package_or_wsl_restart(self):
        self.runtime.wsl._write_record({'bootstrap_complete': True, 'wsl_configured': True, 'image_sha256': 'a' * 64})
        self.runtime._set('failed', 'runtime_health_failed')
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        states = await asyncio.gather(*(self.runtime.prepare() for _ in range(8)))
        self.assertTrue(all(s['environment_action'] == 'resumed' and s['state'] == 'ready' for s in states))
        self.assertEqual(sum(c[0] == 'run' and c[1][:2] == ('/usr/bin/systemctl', 'start')
            for c in self.runtime.wsl.calls), 1)
        self.assertFalse(any(c[0] in ('create', 'stop') for c in self.runtime.wsl.calls))
        for mock in self.mocks[2:]:
            mock.assert_not_called()

    async def test_slow_service_retry_is_not_permission_to_reinstall(self):
        self.package()
        self.runtime.wsl._write_record({'bootstrap_complete': True, 'wsl_configured': True})
        with patch.object(windows.asyncio, 'sleep', new=AsyncMock()):
            for _ in range(2):
                self.assertEqual((await self.runtime.prepare())['code'], 'runtime_health_failed')
        self.assertFalse(any(c[0] in ('create', 'stop') for c in self.runtime.wsl.calls))
        for mock in self.mocks[2:]:
            mock.assert_not_called()

    async def test_existing_import_keeps_its_verified_digest_across_catalogue_change(self):
        self.package()
        self.runtime.wsl._write_record({'phase': 'imported', 'image_sha256': 'f' * 64})
        self.runtime._probe = AsyncMock(return_value=True)
        self.runtime.wsl.creation_needs_image = Mock(return_value=False)
        state = await self.runtime.prepare()
        self.assertEqual(state['environment_action'], 'continued')
        self.runtime.wsl.creation_needs_image.assert_called_once_with(sha256='f' * 64)
        self.assertIn(('create', 'None', {'sha256': 'f' * 64}), self.runtime.wsl.calls)
        self.mocks[3].assert_not_called()
        self.mocks[4].assert_not_called()

    async def test_manual_ubuntu_input_uses_reviewed_version_that_failed(self):
        self.package()
        self.info['build'] = 22631
        selected = {**windows.ROOTFS, 'sha256': 'f' * 64, 'url': 'https://example.invalid/new.wsl'}
        self.mocks[4].side_effect = None
        self.mocks[4].return_value = selected
        self.mocks[3].side_effect = WindowsSetupError('component_download_failed',
            download={'component': 'ubuntu', 'reason': 'timeout'})
        self.assertEqual((await self.runtime.prepare())['code'], 'component_download_failed')
        self.assertEqual(self.mocks[4].call_args.kwargs['build'], 22631)
        with patch.object(windows, 'import_component') as importer:
            await self.runtime.import_component(self.root / 'input')
        self.assertEqual(importer.call_args.args[0], selected)
        self.assertEqual(importer.call_args.args[2].name, 'new.wsl')
        self.assertFalse(any(c[0] == 'create' for c in self.runtime.wsl.calls))

    async def test_owned_pending_challenge_also_blocks_explicit_repair(self):
        self.package()
        self.runtime.wsl._write_record({'wsl_configured': True, 'bootstrap_complete': True})
        self.runtime._pending_verification = AsyncMock(return_value=True)
        await self.runtime.begin_prepare(repair=True)
        state = await self.runtime._prepare_task
        self.assertEqual(state['code'], 'windows_verification_pending')
        self.assertFalse(any(c[0] in ('create', 'stop') for c in self.runtime.wsl.calls))
        for mock in self.mocks[2:]:
            mock.assert_not_called()

    async def test_windows_system_download_can_cancel_without_interrupting_uac(self):
        self.info['wsl_ready'] = False
        entered = threading.Event()
        def repair(*args, cancelled):
            self.runtime.system.notify({'stage': 'download', 'component': 'wsl', 'received': 1})
            entered.set()
            if not cancelled.wait(timeout=2):
                self.fail('download did not receive cancellation')
            raise WindowsSetupError('runtime_cancelled')
        self.runtime.system.repair = repair
        await self.runtime.begin_prepare(system=True)
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        status = await self.runtime.status()
        self.assertTrue(status['can_cancel'])
        self.assertEqual(status['download']['component'], 'wsl')
        self.assertEqual((await self.runtime.cancel())['code'], 'runtime_cancelled')
        self.assertFalse(self.runtime._system_active)
        self.assertIsNone(self.runtime.system.notify)

    async def test_concurrent_import_does_not_await_a_missing_or_completed_task(self):
        async with self.runtime._lock:
            self.runtime._set('preparing', 'checking_apple_package', 20)
            self.assertEqual((await self.runtime.prepare())['code'], 'checking_apple_package')
        self.assertEqual(self.runtime.wsl.calls, [])

    async def test_same_name_without_receipt_stops_before_any_catalog_or_download(self):
        wsl = windows.ManagedWsl(self.runtime.directory / 'wsl', runner=Mock())
        wsl.registry = lambda: ({wsl.name.casefold(): {'version': 2, 'base_path': str(wsl.install_directory)}}, None)
        self.runtime.wsl = wsl
        self.package()
        status = await self.runtime.prepare()
        self.assertEqual(status['code'], 'wsl_owner_conflict')
        self.assertEqual(status['environment_action'], 'conflict')
        for mock in self.mocks[2:]:
            mock.assert_not_called()
        wsl.runner.assert_not_called()

    async def test_wrong_host_and_missing_system_components_gate_apple_inputs(self):
        self.info['supported'] = False
        self.assertFalse((await self.runtime.capabilities())['can_acquire_installer'])
        self.assertEqual((await self.runtime.prepare())['state'], 'unsupported')
        self.assertEqual(self.runtime.wsl.calls, [])
        self.info.update(supported=True, wsl_ready=False)
        result = await self.runtime.prepare()
        self.assertEqual(result['state'], 'needs_admin')
        self.assertFalse(result['can_import_package'])
        self.assertTrue(self.runtime.intent_path.exists())
        self.assertEqual(self.runtime.wsl.calls, [])

    async def test_missing_package_requests_import_before_creating_a_distro(self):
        result = await self.runtime.prepare()
        self.assertEqual((result['state'], result['code']), ('needs_package', 'apple_package_required'))
        self.assertTrue(result['can_acquire_installer'])
        self.mocks[3].assert_not_called()
        self.assertEqual(self.runtime.wsl.calls, [])

    async def test_system_failure_invalidates_an_earlier_native_handshake(self):
        self.runtime._native_verified = True
        self.info['wsl_ready'] = False
        self.assertEqual((await self.runtime.status())['state'], 'needs_admin')
        self.assertFalse(self.runtime._native_verified)
        self.runtime._probe.assert_not_awaited()

    async def test_native_handshake_is_required_after_configure_and_start(self):
        self.package()
        self.runtime._probe = AsyncMock(side_effect=[False, False, True])
        with patch.object(windows.asyncio, 'sleep', new=AsyncMock()):
            result = await self.runtime.prepare()
        self.assertEqual(result['state'], 'ready')
        self.assertTrue(self.runtime.wsl.record['bootstrap_complete'])
        self.assertTrue(self.runtime.wsl.record['wsl_configured'])
        self.assertFalse(self.runtime.intent_path.exists())
        calls = self.runtime.wsl.calls
        self.assertEqual(sum(call[0] == 'create' for call in calls), 1)
        self.assertIn(('keep_alive',), calls)
        transferred = [call for call in calls if call[0] == 'run' and call[1][0] == '/bin/tar']
        self.assertEqual(len(transferred), 1)
        self.assertEqual(transferred[0][2]['input'], b'synthetic payload, no Apple code')

    async def test_upgraded_app_updates_old_owned_worker_without_reimport_or_wsl_restart(self):
        self.package()
        self.runtime.wsl._write_record({'bootstrap_complete': True, 'wsl_configured': True, 'worker_sha256': '0' * 64})
        self.runtime._probe = AsyncMock(return_value=True)  # Even a healthy OLD worker must be replaced.
        result = await self.runtime.prepare()
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(self.runtime.wsl.record['worker_sha256'], windows.BINARIES['apple-music-worker'])
        calls = self.runtime.wsl.calls
        self.assertFalse(any(c[0] in ('create', 'stop') for c in calls))
        self.assertTrue(any(c[0] == 'run' and c[1][0] == '/bin/tar' for c in calls))
        self.assertTrue(any(c[0] == 'run' and b'systemctl stop qrip-wrapper.service' in c[2].get('input', b'') for c in calls))
        self.assertFalse(any('rm -r /var/lib' in str(c) or '--unregister' in str(c) for c in calls))

    async def test_invalid_upgrade_payload_never_stops_a_working_service(self):
        self.package()
        self.runtime.wsl._write_record({'bootstrap_complete': True, 'wsl_configured': True, 'worker_sha256': '0' * 64})
        self.mocks[1].side_effect = ValueError('bundled_runtime_invalid')
        self.assertEqual((await self.runtime.prepare())['code'], 'bundled_runtime_invalid')
        self.assertFalse(any(c[0] in ('stop', 'create') or (c[0] == 'run' and
            (c[1][0] == '/bin/tar' or b'systemctl stop' in c[2].get('input', b''))) for c in self.runtime.wsl.calls))

    async def test_worker_update_waits_for_an_existing_verification_challenge(self):
        self.runtime.wsl._write_record({'bootstrap_complete': True, 'wsl_configured': True, 'worker_sha256': '0' * 64})
        self.runtime._pending_verification = AsyncMock(return_value=True)
        result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'windows_verification_pending')
        self.assertFalse(any(c[0] == 'run' and c[1][0] in ('/bin/tar', '/usr/bin/systemctl') for c in self.runtime.wsl.calls))

    async def test_current_owned_worker_does_not_reinstall_on_normal_prepare(self):
        self.runtime.wsl._write_record({'bootstrap_complete': True, 'wsl_configured': True})
        self.runtime._probe = AsyncMock(return_value=True)
        self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        self.assertFalse(any(c[0] == 'run' and c[1][0] == '/bin/tar' for c in self.runtime.wsl.calls))

    async def test_http_service_without_native_handshake_never_becomes_ready(self):
        self.package()
        with patch.object(windows.asyncio, 'sleep', new=AsyncMock()):
            result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'runtime_health_failed')
        self.assertNotEqual(result['state'], 'ready')
        self.assertNotIn('bootstrap_complete', self.runtime.wsl.record)
        self.assertIsNone(self.runtime._session_restore_task)

    async def test_external_preconfigured_wrapper_is_not_stopped_or_claimed(self):
        self.runtime._probe = AsyncMock(return_value=True)
        self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        await self.runtime.shutdown()
        self.assertEqual(self.runtime.wsl.calls, [])
        self.assertIsNone(self.runtime._session_restore_task)

    async def test_reboot_intent_survives_quit_but_never_auto_requests_uac(self):
        self.info['wsl_ready'] = False
        self.runtime.system.repair = Mock(return_value={'success': True, 'reboot_required': True})
        await self.runtime.begin_prepare(system=True)
        await self.runtime._prepare_task
        self.assertEqual(self.runtime._state['state'], 'needs_reboot')
        await self.runtime.shutdown()
        self.assertTrue(self.runtime.intent_path.exists())
        reopened = windows.WindowsAppleRuntime(env=self.env)
        reopened.begin_prepare = AsyncMock()
        await reopened.startup()
        reopened.begin_prepare.assert_awaited_once_with()

    async def test_cancel_waits_for_downloader_and_allows_a_clean_retry(self):
        self.package()
        entered = threading.Event()
        def download(*args, cancelled, **kwargs):
            entered.set()
            while not cancelled.is_set(): time.sleep(.005)
            raise WindowsSetupError('runtime_cancelled')
        self.mocks[3].side_effect = download
        await self.runtime.begin_prepare()
        for _ in range(100):
            if entered.is_set(): break
            await asyncio.sleep(.01)
        self.assertTrue(entered.is_set())
        await self.runtime.cancel()
        self.assertFalse(self.runtime.intent_path.exists())
        self.assertEqual(self.runtime.wsl.calls, [])
        self.mocks[3].side_effect = None
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.assertEqual((await self.runtime.prepare())['state'], 'ready')

    async def test_cancelled_partial_distro_does_not_auto_resume_on_next_launch(self):
        self.runtime.wsl._write_record({'bootstrap_complete': False})
        self.runtime.begin_prepare = AsyncMock()
        await self.runtime.startup()
        self.runtime.begin_prepare.assert_not_awaited()

    async def test_bad_public_assets_block_private_payload_and_guest_commands(self):
        self.package()
        self.mocks[1].side_effect = ValueError('bundled_runtime_invalid')
        result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'bundled_runtime_invalid')
        self.mocks[2].assert_not_called()
        self.assertEqual(self.runtime.wsl.calls, [])

    async def test_foreign_distro_marker_is_not_repaired_or_replaced(self):
        self.package()
        self.runtime.wsl._write_record({})
        self.runtime.wsl._owned_record = Mock(side_effect=windows.WslRuntimeError('wsl_owner_mismatch'))
        self.assertEqual((await self.runtime.prepare())['code'], 'wsl_owner_mismatch')
        self.assertEqual(self.runtime.wsl.calls, [])

    async def test_explicit_repair_reuses_healthy_guest_and_keeps_identity(self):
        self.package()
        self.runtime.wsl._write_record({'wsl_configured': True, 'bootstrap_complete': True})
        self.runtime._probe = AsyncMock(return_value=True)
        owner = self.runtime.wsl.record['owner']
        await self.runtime.begin_prepare(repair=True)
        result = await self.runtime._prepare_task
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(self.runtime.wsl.record['owner'], owner)
        self.assertNotIn(('stop',), self.runtime.wsl.calls)
        configuration = [call for call in self.runtime.wsl.calls if call[0] == 'run' and 'input' in call[2]
            and b'/etc/wsl.conf' in call[2]['input']]
        self.assertEqual(configuration, [])
        self.assertFalse(any(call[0] == 'create' for call in self.runtime.wsl.calls))
        for mock in self.mocks[2:]:
            mock.assert_not_called()

    async def test_owned_pending_verification_is_kept_without_fake_ready_or_recycling(self):
        self.runtime.wsl._write_record({'wsl_configured': True, 'bootstrap_complete': True})
        self.runtime._pending_verification = AsyncMock(return_value=True)
        result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'windows_verification_pending')
        self.assertNotEqual(result['state'], 'ready')
        self.assertEqual(self.runtime.wsl.calls[-1:], [('keep_alive',)])
        self.assertEqual(len(self.runtime.wsl.calls), 2)  # read-only worker digest, then keepalive
        self.mocks[2].assert_not_called()

    async def test_repair_restores_saved_session_after_native_restart_without_lock_cycle(self):
        self.package()
        self.runtime.env['QRIP_API_TOKEN'] = 'local-test-capability'
        self.runtime.wsl._write_record({'wsl_configured': True, 'bootstrap_complete': True})
        self.runtime._probe = AsyncMock(side_effect=[False, True, True])
        session_lock = asyncio.Lock()
        async def restore():
            async with session_lock:
                self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        with patch('auth.apple_settings', return_value={'apple_connected': True}), \
                patch('apple_integration.restore_apple', new=AsyncMock(side_effect=restore)) as restored:
            # Reproduce a startup session restore holding the session lock
            # while it waits for the Windows preparation task.
            async with session_lock:
                await self.runtime.begin_prepare(repair=True)
                self.assertEqual((await asyncio.wait_for(self.runtime._prepare_task, 2))['state'], 'ready')
            await asyncio.wait_for(self.runtime._session_restore_task, 2)
            restored.assert_awaited_once()
        self.assertEqual(self.runtime._native_generation, 1)
        self.assertEqual(sum(c[0] == 'run' and c[1][:2] == ('/usr/bin/systemctl', 'start') for c in self.runtime.wsl.calls), 1)

    async def test_new_or_signed_out_account_is_never_restored(self):
        with patch('auth.apple_settings', return_value={'apple_connected': False}), \
                patch('apple_integration.restore_apple', new=AsyncMock()) as restored:
            self.runtime.env['QRIP_API_TOKEN'] = 'local-test-capability'
            await self.runtime._restore_saved_session()
            restored.assert_not_awaited()
        self.runtime.env.pop('QRIP_API_TOKEN')
        with patch('auth.apple_settings') as settings:
            await self.runtime._restore_saved_session()
            settings.assert_not_called()

    async def test_startup_restore_awaiting_prepare_is_not_posted_a_second_time(self):
        self.runtime.env['QRIP_API_TOKEN'] = 'local-test-capability'
        with patch('auth.apple_settings', return_value={'apple_connected': True}), \
                patch('apple_integration.apple_restore_status', return_value={'state': 'restoring'}), \
                patch('apple_integration.restore_apple', new=AsyncMock()) as restored:
            await self.runtime._restore_saved_session()
            restored.assert_not_awaited()

    async def test_failed_restore_clears_cached_authentication_without_discarding_saved_session(self):
        from fastapi import HTTPException
        self.runtime.env['QRIP_API_TOKEN'] = 'local-test-capability'
        saved = {'apple_connected': True}
        provider = Mock(close=AsyncMock())
        with patch('auth.apple_settings', return_value=saved), \
                patch('apple_integration.get_provider', return_value=provider), \
                patch('apple_integration.restore_apple', new=AsyncMock(side_effect=HTTPException(502, 'safe-code'))):
            await self.runtime._restore_saved_session()
            provider.close.assert_awaited_once()
            self.assertTrue(saved['apple_connected'])
        provider.close.reset_mock()
        with patch('auth.apple_settings', return_value=saved), \
                patch('apple_integration.get_provider', return_value=provider), \
                patch('apple_integration.restore_apple', new=AsyncMock(side_effect=HTTPException(409, 'downloads_active'))):
            await self.runtime._restore_saved_session()
            provider.close.assert_not_awaited()

    async def test_shutdown_cancels_pending_session_restore(self):
        self.runtime._session_restore_task = asyncio.create_task(asyncio.Event().wait())
        await self.runtime.shutdown()
        self.assertTrue(self.runtime._session_restore_task.cancelled())


    async def test_known_newer_wsl_can_check_catalog_only_after_explicit_action(self):
        self.info.update(wsl_ready=False, installed_wsl_version='3.0.6.0',
                         wsl_check_code='wsl_version_timeout')
        with patch('runtime_catalog._read_index', side_effect=AssertionError('unexpected network')):
            self.assertTrue((await self.runtime.capabilities())['can_system_prepare'])
            self.info['installed_wsl_version'] = '4.1.0.0'
            self.assertFalse((await self.runtime.capabilities())['can_system_prepare'])

    async def test_system_errors_survive_status_polls_and_diagnostic_export(self):
        self.info['wsl_ready'] = False
        for code in ('uac_denied', 'windows_prerequisites_failed', 'wsl_newer_version_repair_required'):
            with self.subTest(code=code):
                self.runtime.system.repair = Mock(side_effect=WindowsSetupError(code))
                await self.runtime.begin_prepare(system=True)
                self.assertEqual((await self.runtime._prepare_task)['code'], code)
                for _ in range(3):
                    status = await self.runtime.status()
                    self.assertEqual((status['state'], status['code']), ('failed', code))
                    self.assertTrue(status['can_system_prepare'])
                self.assertEqual((await self.runtime.diagnostics())['runtime']['code'], code)
                self.runtime.system.repair.assert_called_once()

    async def test_failed_postcheck_can_be_explicitly_retried_and_recover(self):
        self.info['wsl_ready'] = False
        self.runtime.system.repair = Mock(return_value={'success': True})
        await self.runtime.begin_prepare(system=True)
        self.assertEqual((await self.runtime._prepare_task)['code'], 'wsl_repair_restart_required')
        self.assertEqual((await self.runtime.status())['code'], 'wsl_repair_restart_required')
        def repaired(*args, **kwargs):
            self.info['wsl_ready'] = True
            return {'success': True}
        self.runtime.system.repair.side_effect = repaired
        await self.runtime.begin_prepare(system=True)
        self.assertEqual((await self.runtime._prepare_task)['state'], 'needs_package')
        self.assertEqual(self.runtime.system.repair.call_count, 2)
        self.assertFalse((await self.runtime.status())['can_system_prepare'])

    async def test_reboot_and_success_can_replace_a_previous_failure(self):
        self.runtime._set('failed', 'windows_prerequisites_failed')
        self.info.update(wsl_ready=False, reboot_required=True)
        self.assertEqual((await self.runtime.status())['state'], 'needs_reboot')
        self.assertFalse((await self.runtime.capabilities())['can_system_prepare'])
        self.info.update(wsl_ready=True, reboot_required=False)
        self.runtime._probe = AsyncMock(return_value=True)
        self.assertEqual((await self.runtime.status())['state'], 'ready')

    async def test_diagnostic_export_remains_available_if_system_inspection_fails(self):
        self.runtime._inspect.side_effect = WindowsSetupError('windows_command_failed')
        report = await self.runtime.diagnostics()
        self.assertEqual(report['runtime']['code'], 'windows_detection_failed')
        self.assertEqual(report['windows_setup']['checks'], {'detection_failed': True, 'wsl_control_check': 'not_run'})
        self.assertEqual(report['windows_setup']['repair']['result_state'], 'missing')

    async def test_installed_but_stopped_service_uses_activation_not_msi(self):
        self.info.update(service='Stopped', wsl_ready=True, installed_wsl_version='2.5.10.0')
        self.runtime.system.repair = Mock(side_effect=AssertionError('must not reinstall WSL'))
        result = await self.runtime.prepare()
        self.assertEqual(result['state'], 'needs_package')
        self.runtime.system.ensure_available.assert_called_once()
        self.runtime.system.repair.assert_not_called()
        self.mocks[3].assert_not_called()
        self.assertEqual(self.runtime.wsl.calls, [])

    async def test_service_activation_failure_survives_poll_and_never_calls_installer(self):
        self.info.update(service='Stopped', wsl_ready=True)
        self.runtime.system.ensure_available.side_effect = WindowsSetupError('wsl_service_start_failed')
        self.runtime.system.repair = Mock(side_effect=AssertionError('must not reinstall WSL'))
        await self.runtime.begin_prepare(system=True)
        self.assertEqual((await self.runtime._prepare_task)['code'], 'wsl_service_start_failed')
        for _ in range(3):
            result = await self.runtime.status()
            self.assertEqual((result['state'], result['code']), ('failed', 'wsl_service_start_failed'))
            self.assertFalse(result['can_system_prepare'])
            self.assertFalse(result['can_acquire_installer'])
        self.runtime.system.repair.assert_not_called()
        self.runtime.system.ensure_available.assert_called_once()


class PlatformFactoryTests(unittest.TestCase):
    def test_mac_keeps_original_lima_and_windows_has_an_independent_class(self):
        with TemporaryDirectory() as folder, patch.dict('os.environ', {'QRIP_DATA_DIR': str(Path(folder).resolve())}):
            for system, expected in (('Darwin', mac.AppleRuntime), ('Windows', windows.WindowsAppleRuntime), ('Linux', mac.AppleRuntime)):
                with self.subTest(system=system), patch.object(mac, '_runtime', None), patch.object(mac.platform, 'system', return_value=system):
                    self.assertIsInstance(mac.get_runtime(), expected)
        self.assertFalse(issubclass(windows.WindowsAppleRuntime, mac.AppleRuntime))


if __name__ == '__main__':
    unittest.main()
