"""Replay Windows setup failures without enabling features or touching a real guest."""
import base64
import hashlib
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

import windows_system as ws
import apple_runtime_windows_app as app

SYMBOL = 'WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED'
REQUIRED = 'wsl_optional_component_required'


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.system = ws.WindowsSystem(self.root)
        self.info = dict(build=19045, architecture='AMD64', os_product_type=1, hypervisor=True, feature=1,
                         service='Running', installed_wsl_version='3.0.5.0', boot='test')

    def inspect(self, output, exit_code=-1):
        with patch.object(ws, 'powershell', return_value=dict(self.info)), patch.object(subprocess, 'run',
                side_effect=[subprocess.CompletedProcess([], 0, b'3.0.5.0', b''),
                             subprocess.CompletedProcess([], exit_code, b'', output.encode('utf-16-le'))]):
            return self.system.inspect()

    def test_exact_component_error_from_win10_and_healthy_control(self):
        info = self.inspect('Wsl/' + SYMBOL + '\nprivate')
        self.assertEqual(info['wsl_check_code'], REQUIRED)
        checks = self.system.diagnostics(info)['checks']
        self.assertEqual(checks['wsl_control_error'], SYMBOL)
        self.assertNotIn('private', str(checks))
        self.assertEqual(self.inspect(SYMBOL + '_OTHER')['wsl_check_code'], 'wsl_service_start_failed')
        self.assertTrue(self.inspect(SYMBOL, 0)['wsl_ready'])

    def test_optional_repair_never_installs_an_msi_or_starts_a_guest(self):
        info = dict(self.inspect('Wsl/' + SYMBOL), installed_wsl_version='4.0.0.0')
        def launch(script, **kwargs):
            self.assertIn('-Verb RunAs', script)
            encoded = re.search(r"'-EncodedCommand','([A-Za-z0-9+/=]+)'", script)[1]
            body = base64.b64decode(encoded).decode('utf-16-le')
            for expected in ('Microsoft-Windows-Subsystem-Linux', '/NoRestart', '3010'):
                self.assertIn(expected, body)
            for forbidden in ('msiexec', 'VirtualMachinePlatform', 'Restart-Computer', 'shutdown', '--install'):
                self.assertNotIn(forbidden, body)
            pending = json.loads(self.system.pending.read_text())
            (self.root / pending['result']).write_text(json.dumps(dict(nonce=pending['nonce'], success=True,
                stage='wsl_feature', reboot_required=True)))
            return {'launched': True}
        with patch.object(ws, 'verified_download') as download, patch.object(ws, 'powershell', side_effect=launch):
            self.assertTrue(self.system.repair(info)['reboot_required'])
            download.assert_not_called()
        self.assertTrue(self.inspect(SYMBOL)['reboot_required'])
        self.assertEqual(self.system.diagnostics(info)['repair']['stage'], 'wsl_feature')

    def test_unknown_dism_feature_and_denied_consent_are_not_download_errors(self):
        info = self.inspect('Wsl/' + SYMBOL)
        def launch(script, **kwargs):
            pending = json.loads(self.system.pending.read_text())
            (self.root / pending['result']).write_text(json.dumps(dict(nonce=pending['nonce'], success=False,
                stage='wsl_feature', feature_exit=0x800F080C - 2**32)))
            return {'launched': True}
        with patch.object(ws, 'verified_download') as download, patch.object(ws, 'powershell',
                return_value={'launched': False, 'denied': True}) as shell:
            with self.assertRaisesRegex(ws.WindowsSetupError, 'uac_denied'):
                self.system.repair(info)
            shell.side_effect = launch
            with self.assertRaisesRegex(ws.WindowsSetupError, 'windows_feature_unavailable'):
                self.system.repair(info)
            download.assert_not_called()

    def test_msi_postcheck_may_reveal_a_different_missing_feature(self):
        with patch.object(self.system, '_completed_result', return_value=({'boot': 'test'}, {
                'success': True, 'installer_version': ws.WSL['version'], 'postcheck': 'failed', 'stage': 'complete'})):
            self.assertTrue(self.system.repair_blocked(self.info))
            self.assertFalse(self.system.repair_blocked(dict(self.info, wsl_check_code=REQUIRED)))

    def test_only_sanitized_transport_diagnostics_survive_retries(self):
        for error, reason in [(socket.gaierror('private'), 'dns'), (TimeoutError('secret'), 'timeout'),
                (ssl.SSLError('private'), 'tls'), (ConnectionResetError('private'), 'connection'),
                (urllib.error.HTTPError('secret', 503, 'private', {}, None), 'http')]:
            wrapped = error if reason == 'http' else urllib.error.URLError(error)
            with self.subTest(reason=reason), patch('urllib.request.urlopen', side_effect=wrapped), \
                    patch.object(threading.Event, 'wait', return_value=False):
                with self.assertRaises(ws.WindowsSetupError) as caught:
                    ws.verified_download(ws.WSL, self.root / 'target')
                self.assertEqual(caught.exception.download, dict(component='wsl', reason=reason,
                                 **({'http_status': 503} if reason == 'http' else {})))
                self.assertFalse((self.root / 'target').exists())

    def test_invalid_or_cancelled_manual_import_preserves_existing_cache(self):
        dest, source = self.root / 'cached.msi', self.root / 'chosen.msi'
        dest.write_bytes(b'old')
        source.write_bytes(b'not pinned')
        with self.assertRaisesRegex(ws.WindowsSetupError, 'component_checksum_failed'):
            ws.import_component(ws.WSL, source, dest)
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaisesRegex(ws.WindowsSetupError, 'runtime_cancelled'):
            ws.import_component(ws.WSL, source, dest, cancelled=cancelled)
        self.assertEqual(dest.read_bytes(), b'old')
        self.assertEqual(set(self.root.iterdir()), {source, dest})


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.runtime = app.WindowsAppleRuntime(env={'QRIP_DATA_DIR': str(self.root)})
        self.info = dict(supported=True, virtualization_available=True, wsl_ready=False,
                         wsl_check_code=REQUIRED, installed_wsl_version='4.1.0.0')
        self.enterContext(patch.object(self.runtime, '_inspect', return_value=self.info))
        self.enterContext(patch.object(app, 'secure_directory'))

    async def test_recheck_does_not_elevate_but_explicit_consent_repairs(self):
        with patch.object(self.runtime.system, 'repair', return_value={'reboot_required': True}) as repair:
            state = await self.runtime._background(repair=False, system=False)
            self.assertTrue(state['can_system_prepare'])
            self.assertEqual(state['code'], REQUIRED)
            repair.assert_not_called()
            self.assertEqual((await self.runtime._background(repair=True, system=True))['state'], 'needs_reboot')
            repair.assert_called_once()

    async def test_ready_guest_supersedes_an_old_download_error_on_export(self):
        self.info.pop('wsl_check_code', None)
        self.info.update(wsl_ready=True, installed_wsl_version='3.0.5.0')
        self.runtime._set('failed', 'component_download_failed',
                          download={'component': 'ubuntu', 'reason': 'timeout'})
        with patch.object(app, 'probe_native', return_value=True) as probe:
            report = await self.runtime.diagnostics()
        probe.assert_awaited_once()
        self.assertEqual(report['runtime']['state'], 'ready')
        self.assertNotIn('download', report['windows_setup'])

    async def test_manual_files_go_only_to_the_expected_verified_cache_without_uac(self):
        # A production Lima guest can own the default loopback port during
        # this Windows fixture. This case models a not-yet-installed guest.
        self.enterContext(patch.object(app, 'probe_native', return_value=False))
        for component, spec, suffix in [('wsl', ws.WSL, '.msi'), ('ubuntu', ws.ROOTFS, '.wsl')]:
            self.info.pop('wsl_check_code', None)
            self.info.update(wsl_ready=component == 'ubuntu', installed_wsl_version='3.0.5.0')
            src = self.root / ('file' + suffix)
            src.write_bytes(b'known')
            error = ws.WindowsSetupError('component_download_failed', download={'component': component, 'reason': 'timeout'})
            with patch.object(self.runtime, '_prepare', side_effect=error):
                result = await self.runtime._background(repair=False, system=False)
            self.assertEqual(result['download'], error.download)
            self.assertEqual((await self.runtime.diagnostics())['windows_setup']['download'], error.download)
            with patch.dict(spec, sha256=hashlib.sha256(b'known').hexdigest(), size=5), \
                    patch.object(self.runtime.system, 'repair') as repair:
                result = await self.runtime.import_component(str(src))
                self.assertEqual(result['code'], 'windows_component_verified')
                folder = self.runtime.system.directory if component == 'wsl' else self.runtime.directory
                dest = folder / 'downloads' / spec['url'].split('/')[-1]
                self.assertEqual(dest.read_bytes(), b'known')
                with patch('urllib.request.urlopen') as fetch:
                    self.assertEqual(ws.verified_download(spec, dest), dest)
                    fetch.assert_not_called()
                repair.assert_not_called()
                self.assertNotIn('download', result)

    async def test_consent_to_enable_optional_feature_cannot_start_an_msi_after_status_changes(self):
        await self.runtime.capabilities()
        self.info.pop('wsl_check_code')
        self.info.update(installed_wsl_version='3.0.5.0', service='Missing')
        with patch.object(self.runtime.system, 'repair') as repair:
            self.assertEqual((await self.runtime._background(repair=False, system=True))['state'], 'needs_admin')
            repair.assert_not_called()

    async def test_import_without_a_failed_transfer_or_during_setup_does_not_touch_files(self):
        with patch.object(app, 'import_component') as copy:
            await self.runtime.import_component('ignored')
            async with self.runtime._lock:
                self.runtime._set('failed', 'component_download_failed', download={'component': 'wsl', 'reason': 'dns'})
                await self.runtime.import_component('ignored')
            copy.assert_not_called()

    async def test_optional_component_recheck_after_success_does_not_loop(self):
        await self.runtime.capabilities()
        with patch.object(self.runtime.system, 'repair', return_value={'stage': 'wsl_feature'}), \
                patch.object(self.runtime.system, 'record_postcheck') as postcheck:
            result = await self.runtime._background(repair=True, system=True)
            self.assertEqual(result['code'], 'wsl_repair_restart_required')
            postcheck.assert_called_once()

    async def test_wrong_manual_image_and_correct_size_tampering_never_replace_a_cache(self):
        self.info.update(wsl_ready=True)
        dest = self.runtime.directory / 'downloads' / ws.ROOTFS['url'].rsplit('/', 1)[-1]
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b'cached')
        with patch.dict(ws.ROOTFS, size=5, sha256=hashlib.sha256(b'valid').hexdigest()):
            for filename in ('bad.wsl', 'wrong.msi'):
                src = self.root / filename
                src.write_bytes(b'other' if filename.endswith('wsl') else b'valid')
                self.runtime._set('failed', 'component_download_failed', download={'component': 'ubuntu', 'reason': 'timeout'})
                state = await self.runtime.import_component(str(src))
                self.assertEqual(state['download'], {'component': 'ubuntu', 'reason': 'checksum',
                    'version': ws.ROOTFS['version'], 'stage': 'importing', 'source': 'manual'})
                self.assertNotIn(str(src), json.dumps(state))
                self.assertEqual(dest.read_bytes(), b'cached')
