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
        self._write_record(self.record)

    def _owned_record(self):
        return dict(self.record)

    def run(self, *args, **kwargs):
        self.calls.append(('run', args, kwargs))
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
        self.runtime._pending_verification = AsyncMock(return_value=False)
        self.patches = [patch.object(windows, 'secure_directory'), patch.object(windows, 'validate_assets', return_value={}),
            patch.object(windows, 'installation_payload', return_value=b'synthetic payload, no Apple code'),
            patch.object(windows, 'verified_download', return_value=self.root / 'verified-image')]
        self.mocks = [p.start() for p in self.patches]
        for p in self.patches: self.addCleanup(p.stop)

    def package(self):
        self.runtime.library_path.mkdir(parents=True)
        (self.runtime.library_path / 'verification.json').write_text('{}')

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

    async def test_http_service_without_native_handshake_never_becomes_ready(self):
        self.package()
        with patch.object(windows.asyncio, 'sleep', new=AsyncMock()):
            result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'runtime_health_failed')
        self.assertNotEqual(result['state'], 'ready')
        self.assertNotIn('bootstrap_complete', self.runtime.wsl.record)

    async def test_external_preconfigured_wrapper_is_not_stopped_or_claimed(self):
        self.runtime._probe = AsyncMock(return_value=True)
        self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        await self.runtime.shutdown()
        self.assertEqual(self.runtime.wsl.calls, [])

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

    async def test_explicit_repair_reapplies_guest_prerequisites_and_keeps_identity(self):
        self.package()
        self.runtime.wsl._write_record({'wsl_configured': True, 'bootstrap_complete': True})
        self.runtime._probe = AsyncMock(return_value=True)
        owner = self.runtime.wsl.record['owner']
        await self.runtime.begin_prepare(repair=True)
        result = await self.runtime._prepare_task
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(self.runtime.wsl.record['owner'], owner)
        self.assertIn(('stop',), self.runtime.wsl.calls)
        configuration = [call for call in self.runtime.wsl.calls if call[0] == 'run' and 'input' in call[2]
            and b'/etc/wsl.conf' in call[2]['input']]
        self.assertEqual(len(configuration), 1)
        self.assertFalse(any(call[0] == 'create' for call in self.runtime.wsl.calls))

    async def test_owned_pending_verification_is_kept_without_fake_ready_or_recycling(self):
        self.runtime.wsl._write_record({'wsl_configured': True, 'bootstrap_complete': True})
        self.runtime._pending_verification = AsyncMock(return_value=True)
        result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'windows_verification_pending')
        self.assertNotEqual(result['state'], 'ready')
        self.assertEqual(self.runtime.wsl.calls, [('keep_alive',)])
        self.mocks[2].assert_not_called()


class PlatformFactoryTests(unittest.TestCase):
    def test_mac_keeps_original_lima_and_windows_has_an_independent_class(self):
        with TemporaryDirectory() as folder, patch.dict('os.environ', {'QRIP_DATA_DIR': str(Path(folder).resolve())}):
            for system, expected in (('Darwin', mac.AppleRuntime), ('Windows', windows.WindowsAppleRuntime), ('Linux', mac.AppleRuntime)):
                with self.subTest(system=system), patch.object(mac, '_runtime', None), patch.object(mac.platform, 'system', return_value=system):
                    self.assertIsInstance(mac.get_runtime(), expected)
        self.assertFalse(issubclass(windows.WindowsAppleRuntime, mac.AppleRuntime))


if __name__ == '__main__':
    unittest.main()
