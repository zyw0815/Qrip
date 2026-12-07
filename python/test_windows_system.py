"""System setup boundaries; these tests never enable features or launch UAC."""
import hashlib
import http.client
import io
import json
import ssl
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
            with self.subTest(body=body), patch.object(system.urllib.request, 'urlopen', side_effect=lambda *args, **kwargs: self.response(body)):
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

    def partial_response(self, data, offset, *, content_range=None):
        response = self.response(data)
        response.status = 206
        response.headers = {'Content-Range': content_range or f'bytes {offset}-{len(self.data)-1}/{len(self.data)}'}
        return response

    def test_truncated_body_resumes_exact_range_and_verifies_the_whole_file(self):
        calls = []
        def request(value, **kwargs):
            calls.append(value)
            return self.response(self.data[:9]) if len(calls) == 1 else self.partial_response(self.data[9:], 9)
        progress = []
        with patch.object(system.urllib.request, 'urlopen', side_effect=request), self.assertLogs('windows_system', level='WARNING') as logs:
            system.verified_download(self.spec, self.destination, progress=lambda count, total: progress.append((count, total)))
        self.assertEqual(calls[1].get_header('Range'), f'bytes=9-{len(self.data)-1}')
        self.assertEqual(self.destination.read_bytes(), self.data)
        self.assertEqual(progress[-1], (len(self.data), len(self.data)))
        self.assertEqual(list(self.destination.parent.glob('.download-*')), [])
        self.assertNotIn(self.spec['url'], '\n'.join(logs.output))
        self.assertNotIn(str(self.destination), '\n'.join(logs.output))

    def test_incomplete_read_prefix_is_preserved_without_duplicating_bytes(self):
        response = self.response()
        response.read = lambda size: (_ for _ in ()).throw(http.client.IncompleteRead(self.data[:7], len(self.data)-7))
        with patch.object(system.urllib.request, 'urlopen', side_effect=[response, self.partial_response(self.data[7:], 7)]):
            system.verified_download(self.spec, self.destination)
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_server_ignoring_range_restarts_instead_of_appending(self):
        with patch.object(system.urllib.request, 'urlopen', side_effect=[self.response(self.data[:5]), self.response()]):
            system.verified_download(self.spec, self.destination)
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_wrong_range_and_tampered_resumed_bytes_never_publish(self):
        for response in (self.partial_response(self.data[5:], 5, content_range='bytes 0-5/6'),
                         self.partial_response(b'x' * (len(self.data)-5), 5)):
            with self.subTest(response=response), patch.object(system.urllib.request, 'urlopen', side_effect=[self.response(self.data[:5]), response]):
                with self.assertRaises(system.WindowsSetupError):
                    system.verified_download(self.spec, self.destination)
            self.assertFalse(self.destination.exists())
            self.assertEqual(list(self.destination.parent.glob('.download-*')), [])

    def test_retry_is_bounded_and_keeps_the_existing_cache(self):
        self.destination.write_bytes(b'previous incomplete cache')
        with patch.object(system.urllib.request, 'urlopen', side_effect=lambda *args, **kwargs: self.response(self.data[:3])) as request:
            with self.assertRaisesRegex(system.WindowsSetupError, 'component_checksum_failed'):
                system.verified_download(self.spec, self.destination)
        self.assertEqual(request.call_count, 8)
        self.assertEqual(self.destination.read_bytes(), b'previous incomplete cache')

    def test_cancel_during_partial_transfer_does_not_resume_or_publish(self):
        cancelled = threading.Event()
        with patch.object(system.urllib.request, 'urlopen', return_value=self.response(self.data[:5])) as request:
            with self.assertRaisesRegex(system.WindowsSetupError, 'runtime_cancelled'):
                system.verified_download(self.spec, self.destination, cancelled=cancelled, progress=lambda *_: cancelled.set())
        self.assertEqual(request.call_count, 1)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.destination.parent.glob('.download-*')), [])

    def test_https_downgrade_on_resume_is_rejected(self):
        insecure = self.partial_response(self.data[4:], 4)
        insecure.geturl = lambda: 'http://example.invalid/input'
        with patch.object(system.urllib.request, 'urlopen', side_effect=[self.response(self.data[:4]), insecure]):
            with self.assertRaisesRegex(system.WindowsSetupError, 'component_download_failed'):
                system.verified_download(self.spec, self.destination)
        self.assertFalse(self.destination.exists())

    def test_transport_failure_retries_without_disabling_tls_checks(self):
        with patch.object(system.urllib.request, 'urlopen', side_effect=[system.urllib.error.URLError('offline'), self.response()]) as request:
            system.verified_download(self.spec, self.destination)
        self.assertEqual(self.destination.read_bytes(), self.data)
        for call in request.call_args_list:
            self.assertTrue(call.kwargs['context'].check_hostname)
            self.assertEqual(call.kwargs['context'].verify_mode, ssl.CERT_REQUIRED)

    def test_header_length_allows_pinned_msi_without_a_size_field_to_resume(self):
        spec = {key: value for key, value in self.spec.items() if key != 'size'}
        with patch.object(system.urllib.request, 'urlopen', side_effect=[self.response(self.data[:6]), self.partial_response(self.data[6:], 6)]) as request:
            system.verified_download(spec, self.destination)
        self.assertEqual(request.call_args_list[1].args[0].get_header('Range'), f'bytes=6-{len(self.data)-1}')
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_declared_wrong_size_and_unsolicited_partial_fail_before_publication(self):
        wrong = self.response(); wrong.headers['Content-Length'] = '1'
        for response in (wrong, self.partial_response(self.data, 0)):
            with self.subTest(response=response), patch.object(system.urllib.request, 'urlopen', return_value=response) as request:
                with self.assertRaises(system.WindowsSetupError):
                    system.verified_download(self.spec, self.destination)
                self.assertEqual(request.call_count, 1)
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
                             ({'installed_wsl_version': '3.0.6.0'}, 'wsl_newer_version_repair_required')):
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


class DiagnosticTests(unittest.TestCase):
    def test_inspection_and_result_export_are_fixed_schema_only(self):
        secret = 'private-user-account-path-token'
        value = system.safe_system_diagnostics({'supported': True, 'virtualization_available': True,
            'build': 26300, 'feature': 2, 'service': 'Stopped', 'wsl_ready': False,
            'wsl_version': '2.5.10.0', 'wsl_version_exit': -1, 'wsl_version_check': 'failed',
            'boot': secret, 'path': secret, 'hostname': secret},
            {'result_state': 'available', 'stage': 'msi', 'feature_exit': 0, 'msi_exit': 1603,
             'success': False, 'reboot_required': True, 'nonce': secret, 'stderr': secret})
        self.assertEqual(value['checks']['service'], 'Stopped')
        self.assertEqual(value['repair']['msi_exit'], 1603)
        self.assertTrue(value['repair']['reboot_required'])
        self.assertNotIn(secret, json.dumps(value))
        rejected = system.safe_system_diagnostics({'service': secret, 'build': True, 'feature': 99,
            'wsl_version': secret, 'wsl_version_exit': 2**80},
            {'stage': secret, 'success': 'true', 'msi_exit': True})
        self.assertEqual(rejected, {'checks': {}, 'repair': {}})

    def test_persisted_result_survives_restart_but_missing_and_invalid_are_distinct(self):
        with TemporaryDirectory() as folder:
            root = Path(folder); worker = system.WindowsSystem(root)
            self.assertEqual(worker.diagnostics({})['repair']['result_state'], 'missing')
            nonce = 'a' * 48; result = 'system-result-' + nonce + '.json'
            worker.pending.write_text(json.dumps({'nonce': nonce, 'boot': 'private boot time', 'result': result}))
            self.assertEqual(worker.diagnostics({})['repair']['result_state'], 'pending')
            (root / result).write_text(json.dumps({'nonce': nonce, 'success': False, 'stage': 'feature',
                'feature_exit': -2146498529, 'reboot_required': False, 'private': 'secret'}))
            reopened = system.WindowsSystem(root)
            report = reopened.diagnostics({'feature': 2, 'service': 'Missing'})
            self.assertEqual(report['repair']['feature_exit'], -2146498529)
            self.assertEqual(report['repair']['result_state'], 'available')
            self.assertNotIn('secret', json.dumps(report))
            self.assertNotIn(nonce, json.dumps(report))
            for data in ({'nonce': 'b' * 48}, ['invalid'], {'nonce': nonce, 'private': 'x' * 9000}):
                (root / result).write_text(json.dumps(data))
                self.assertEqual(reopened.diagnostics({})['repair']['result_state'], 'invalid')
            worker.pending.write_text(json.dumps({'nonce': nonce, 'result': '../private.json'}))
            self.assertEqual(reopened.diagnostics({})['repair']['result_state'], 'invalid')

    def test_wsl_version_exit_and_command_failure_are_recorded_without_raw_output(self):
        from types import SimpleNamespace
        import subprocess
        inspection = {'architecture': 'AMD64', 'build': 26300, 'hypervisor': True,
            'feature': 1, 'service': 'Running', 'boot': 'private boot time'}
        with TemporaryDirectory() as folder, patch.object(system, 'powershell', side_effect=lambda *args, **kwargs: dict(inspection)):
            worker = system.WindowsSystem(folder)
            for response, state, code in ((SimpleNamespace(returncode=42, stdout=b'private failure', stderr=b''), 'failed', 42),
                    (subprocess.TimeoutExpired('private command', 20), 'timeout', None),
                    (OSError('private path'), 'unavailable', None),
                    (SimpleNamespace(returncode=0, stdout=b'WSL 2.5.10.0'), 'completed', 0)):
                with self.subTest(state=state), patch.object(system.subprocess, 'run',
                        side_effect=response if isinstance(response, Exception) else None,
                        return_value=response):
                    report = worker.diagnostics(worker.inspect())
                    self.assertEqual(report['checks']['wsl_version_check'], state)
                    self.assertEqual(report['checks'].get('wsl_version_exit'), code)
                    self.assertNotIn('private', json.dumps(report))


class ServiceReadinessTests(unittest.TestCase):
    def test_stopped_installed_service_does_not_skip_version_or_force_reinstall(self):
        from types import SimpleNamespace
        info = {'architecture': 'AMD64', 'build': 26200, 'hypervisor': True, 'virtualization': True,
            'feature': 1, 'service': 'Stopped', 'installed_wsl_version': '2.5.10.0', 'pinned_msi_installed': True}
        with TemporaryDirectory() as folder, patch.object(system, 'powershell', return_value=info), \
                patch.object(system.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='WSL 2.5.10.0'.encode('utf-16-le'))) as run:
            value = system.WindowsSystem(folder).inspect()
            self.assertTrue(value['wsl_ready'])
            self.assertEqual(value['service'], 'Stopped')
            self.assertEqual(value['wsl_version_check'], 'completed')
            self.assertEqual([call.args[0][1:] for call in run.call_args_list], [['--version'], ['--list', '--quiet']])

    def test_control_probe_accepts_no_distributions_without_launching_or_changing_any(self):
        from types import SimpleNamespace
        with TemporaryDirectory() as folder, patch.object(system.subprocess, 'run',
                return_value=SimpleNamespace(returncode=0, stdout=b'', stderr=b'')) as run:
            worker = system.WindowsSystem(folder)
            worker.ensure_available()
            report = worker.diagnostics({})
            self.assertEqual(run.call_args.args[0][1:], ['--list', '--quiet'])
            self.assertEqual(report['checks']['wsl_control_check'], 'completed')
            self.assertEqual(report['checks']['wsl_control_exit'], 0)
            self.assertEqual(report['repair']['result_state'], 'missing')

    def test_control_probe_errors_keep_only_fixed_symbols_and_exit_codes(self):
        from types import SimpleNamespace
        import subprocess
        secret = 'https://private.invalid/account?token=secret'
        failures = ((SimpleNamespace(returncode=-1, stdout=b'Private Distro', stderr=(secret+' Wsl/Service/ERROR_SERVICE_DISABLED').encode()),
                'wsl_service_disabled', 'failed', 'ERROR_SERVICE_DISABLED'),
            (SimpleNamespace(returncode=5, stdout=b'', stderr=b'Wsl/Service/ERROR_ACCESS_DENIED'),
                'wsl_service_access_denied', 'failed', 'ERROR_ACCESS_DENIED'),
            (SimpleNamespace(returncode=42, stdout=secret.encode(), stderr=b'private error'),
                'wsl_service_start_failed', 'failed', None),
            (subprocess.TimeoutExpired('private command', 30), 'wsl_service_start_timeout', 'timeout', None),
            (OSError('private path'), 'wsl_service_command_unavailable', 'unavailable', None))
        with TemporaryDirectory() as folder:
            worker = system.WindowsSystem(folder)
            for reply, code, state, symbol in failures:
                with self.subTest(code=code), patch.object(system.subprocess, 'run',
                        side_effect=reply if isinstance(reply, Exception) else None, return_value=reply):
                    with self.assertRaisesRegex(system.WindowsSetupError, code):
                        worker.ensure_available()
                    report = worker.diagnostics({})['checks']
                    self.assertEqual(report['wsl_control_check'], state)
                    self.assertEqual(report.get('wsl_control_error'), symbol)
                    self.assertNotIn('private', json.dumps(report).lower())
                    self.assertNotIn('secret', json.dumps(report))
            with patch.object(system.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=b'Private Distro', stderr=b'')):
                worker.ensure_available()
                self.assertEqual(worker.diagnostics({})['checks'], {'wsl_control_check': 'completed', 'wsl_control_exit': 0})
                self.assertEqual(worker.diagnostics([])['checks']['wsl_control_check'], 'completed')
            self.assertEqual(system.safe_system_diagnostics({'wsl_control_error': []}, {})['checks'], {})

    def test_missing_feature_or_service_still_blocks_prerequisites_without_activation(self):
        from types import SimpleNamespace
        base = {'architecture': 'AMD64', 'build': 26200, 'hypervisor': True, 'virtualization': True,
            'feature': 1, 'service': 'Stopped', 'installed_wsl_version': '2.5.10.0'}
        with TemporaryDirectory() as folder:
            for change in ({'feature': 2}, {'service': 'Missing'}, {'hypervisor': False, 'virtualization': False}):
                with self.subTest(change=change), patch.object(system, 'powershell', return_value={**base, **change}), \
                        patch.object(system.subprocess, 'run') as command:
                    self.assertFalse(system.WindowsSystem(folder).inspect()['wsl_ready'])
                    command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
