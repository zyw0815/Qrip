"""System setup boundaries; these tests never enable features or launch UAC."""
import hashlib
import io
import json
from pathlib import Path
import threading
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import windows_system as system


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.destination = Path(self.temp.name) / 'image'
        self.data = b'verification fixture, not a Linux image'
        self.spec = {'url': 'https://example.invalid/pinned-image', 'sha256': hashlib.sha256(self.data).hexdigest(), 'size': len(self.data)}

    def response(self, data=None, url='https://example.invalid/pinned-image'):
        stream = io.BytesIO(self.data if data is None else data)
        stream.headers = {'Content-Length': str(len(self.data))}
        stream.geturl = lambda: url
        return stream

    def test_verified_cache_works_offline_without_a_new_request(self):
        self.destination.write_bytes(self.data)
        with patch.object(system.urllib.request, 'urlopen', side_effect=AssertionError('offline')):
            self.assertEqual(system.verified_download(self.spec, self.destination), self.destination)

    def test_full_hash_and_size_are_required_before_atomic_publication(self):
        self.destination.write_bytes(b'previous incomplete cache')
        for body in (b'wrong', self.data[:-1], self.data + b'extra'):
            with self.subTest(body=body), patch.object(system.urllib.request, 'urlopen', return_value=self.response(body)):
                with self.assertRaisesRegex(system.WindowsSetupError, 'component_checksum_failed'):
                    system.verified_download(self.spec, self.destination)
            self.assertEqual(self.destination.read_bytes(), b'previous incomplete cache')
            self.assertEqual(list(self.destination.parent.glob('.download-*')), [])
        with patch.object(system.urllib.request, 'urlopen', return_value=self.response()):
            system.verified_download(self.spec, self.destination)
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_cancellation_and_insecure_redirect_never_publish(self):
        cancelled = threading.Event(); cancelled.set()
        with self.assertRaisesRegex(system.WindowsSetupError, 'runtime_cancelled'):
            system.verified_download(self.spec, self.destination, cancelled=cancelled)
        with patch.object(system.urllib.request, 'urlopen', return_value=self.response(url='http://example.invalid/image')):
            with self.assertRaisesRegex(system.WindowsSetupError, 'component_download_failed'):
                system.verified_download(self.spec, self.destination)
        self.assertFalse(self.destination.exists())


class PrerequisiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.system = system.WindowsSystem(self.root)
        self.info = {'supported': True, 'virtualization_available': True, 'wsl_ready': False,
            'boot': 'boot-before-restart', 'architecture': 'AMD64', 'build': 26300}

    def test_unsupported_and_newer_wsl_are_never_downgraded(self):
        for update, code in (({'supported': False}, 'windows_x64_required'),
                             ({'virtualization_available': False}, 'windows_virtualization_required'),
                             ({'installed_wsl_version': '2.6.0.0'}, 'wsl_newer_version_repair_required')):
            with self.subTest(update=update), patch.object(system, 'verified_download') as download:
                with self.assertRaisesRegex(system.WindowsSetupError, code):
                    self.system.repair({**self.info, **update})
                download.assert_not_called()

    def test_signature_failure_never_requests_uac(self):
        with patch.object(system, 'verified_download', return_value=self.root / 'wsl.msi'), \
             patch.object(system, 'powershell', return_value={'valid': False}) as shell:
            with self.assertRaisesRegex(system.WindowsSetupError, 'component_signature_failed'):
                self.system.repair(self.info)
        self.assertEqual(shell.call_count, 1)
        self.assertFalse(self.system.pending.exists())

    def test_uac_denial_has_a_safe_retryable_code_and_no_reboot(self):
        with patch.object(system, 'verified_download', return_value=self.root / "source'file.msi"), \
             patch.object(system, 'powershell', side_effect=[{'valid': True}, {'launched': False, 'denied': True}]) as shell:
            with self.assertRaisesRegex(system.WindowsSetupError, 'uac_denied'):
                self.system.repair(self.info)
        scripts = [call.args[0] for call in shell.call_args_list]
        self.assertIn("source''file.msi", scripts[0])
        self.assertIn('-Verb RunAs -WindowStyle Hidden', scripts[1])
        self.assertNotIn('Restart-Computer', ''.join(scripts))
        self.assertNotIn('shutdown.exe', ''.join(scripts))

    def test_success_persists_a_reboot_result_and_stays_within_system_prerequisites(self):
        scripts = []
        def shell(script, **kwargs):
            scripts.append(script)
            if 'Get-AuthenticodeSignature' in script:
                return {'valid': True}
            pending = json.loads(self.system.pending.read_text())
            (self.root / pending['result']).write_text(json.dumps({'nonce': pending['nonce'], 'success': True, 'reboot_required': True}))
            return {'launched': True}
        with patch.object(system, 'verified_download', return_value=self.root / 'wsl.msi'), patch.object(system, 'powershell', side_effect=shell):
            result = self.system.repair(self.info)
        self.assertTrue(result['reboot_required'])
        import base64,re
        encoded = re.search(r"'-EncodedCommand','([A-Za-z0-9+/=]+)'", scripts[1]).group(1)
        elevated = base64.b64decode(encoded).decode('utf-16-le')
        for required in ('Get-FileHash', system.WSL['sha256'], 'Get-AuthenticodeSignature', 'Microsoft Corporation',
                         'VirtualMachinePlatform', '/norestart', '/NoRestart'):
            self.assertIn(required, elevated)
        for forbidden in ('--unregister', '--shutdown', '--set-default', 'bcdedit', 'Restart-Computer', 'shutdown.exe'):
            self.assertNotIn(forbidden, elevated)
        with patch.object(system, 'powershell', return_value={**self.info, 'hypervisor': True, 'virtualization': False, 'feature': 2, 'service': 'Missing'}):
            self.assertTrue(self.system.inspect()['reboot_required'])
        with patch.object(system, 'powershell', return_value={**self.info, 'boot': 'boot-after-restart', 'hypervisor': True, 'feature': 2, 'service': 'Missing'}):
            self.assertFalse(self.system.inspect()['reboot_required'])


if __name__ == '__main__':
    unittest.main()
