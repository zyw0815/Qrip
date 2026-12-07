"""Interrupted private WSL creation; fixtures only, never real guest commands."""
import hashlib
import json
from pathlib import Path
import subprocess
import shutil
import shlex
from unittest.mock import patch

import unittest
import test_apple_runtime_windows as fixtures
from apple_runtime_windows import ManagedWsl, WslRuntimeError


class PartialCreationTests(unittest.TestCase):
    command = fixtures.WslOwnershipTests.command
    def setUp(self):
        fixtures.WslOwnershipTests.setUp(self)
        self.failure_point = None
        self.fail_once = True
        self.actual_imports = 0
        self.image = Path(self.temporary.name) / 'fixture-image'
        self.image.write_bytes(b'checksum fixture only, never a live Linux image')
        self.sha = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.runtime.runner = self.partial_command

    def partial_command(self, arguments, **kwargs):
        point = 'import' if '--import' in arguments else 'marker' if arguments[-2:] == ['/bin/sh', '-s'] else None
        if point == 'import': self.actual_imports += 1
        if point is not None and point == self.failure_point and self.fail_once:
            self.fail_once = False
            return subprocess.CompletedProcess(arguments, 1, stdout=b'Wsl/Service/ERROR_ACCESS_DENIED private-user-path', stderr=b'private-secret')
        if point == 'marker' and self.marker and self.marker != json.loads(self.runtime.record_path.read_text())['owner']:
            return subprocess.CompletedProcess(arguments, 74, stdout=b'', stderr=b'')
        return self.command(arguments, **kwargs)

    def create(self):
        with patch('apple_runtime_windows.platform.system', return_value='Windows'), patch('apple_runtime_windows.platform.machine', return_value='AMD64'):
            self.runtime.create(self.image, sha256=self.sha)

    def test_failed_import_can_retry_without_removing_the_record_or_foreign_data(self):
        self.failure_point = 'import'
        with self.assertRaisesRegex(WslRuntimeError, '^wsl_command_failed$'): self.create()
        record = json.loads(self.runtime.record_path.read_text()); self.assertEqual(record['phase'], 'importing')
        self.create()
        self.assertEqual(self.runtime._owned_record()['owner'], record['owner'])
        self.assertEqual(self.actual_imports, 2)
        self.assertFalse(any('--unregister' in args or '--shutdown' in args for args, _ in self.calls))

    def test_failed_marker_resumes_registered_import_without_importing_again(self):
        self.failure_point = 'marker'
        with self.assertRaisesRegex(WslRuntimeError, '^wsl_command_failed$'): self.create()
        self.assertEqual(json.loads(self.runtime.record_path.read_text())['phase'], 'imported')
        self.create()
        self.assertEqual(self.runtime._owned_record()['phase'], 'owned')
        self.assertEqual(self.actual_imports, 1)
        self.assertEqual(self.default, 'existing-user-distro')

    def test_registration_committed_before_import_exit_still_resumes_safely(self):
        def interrupted(arguments, **kwargs):
            result = self.command(arguments, **kwargs)
            if '--import' in arguments:
                return subprocess.CompletedProcess(arguments, 1, stdout=b'private', stderr=b'private')
            return result
        self.runtime.runner = interrupted
        with self.assertRaises(WslRuntimeError): self.create()
        self.runtime.runner = self.partial_command
        self.create()
        self.assertEqual(self.actual_imports, 0)
        self.assertEqual(self.runtime._owned_record()['phase'], 'owned')

    def test_marker_written_before_host_record_commit_is_accepted_only_when_matching(self):
        self.create()
        record = json.loads(self.runtime.record_path.read_text()); record['phase'] = 'imported'; self.runtime._write_record(record)
        self.create()
        self.assertEqual(self.actual_imports, 1)
        record['phase'] = 'imported'; self.runtime._write_record(record); self.marker = 'foreign-owner'
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_guest_owner_mismatch'): self.create()
        self.assertEqual(self.marker, 'foreign-owner')

    def test_partial_location_containing_unregistered_files_is_preserved_for_review(self):
        self.failure_point = 'import'
        with self.assertRaises(WslRuntimeError): self.create()
        self.runtime.install_directory.mkdir(); private = self.runtime.install_directory / 'ext4.vhdx'; private.write_bytes(b'private disk')
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_partial_import_needs_review'): self.create()
        self.assertEqual(private.read_bytes(), b'private disk')
        self.assertEqual(self.actual_imports, 1)

    def test_partial_registration_path_version_image_and_guest_marker_are_not_bypassed(self):
        self.failure_point = 'marker'
        with self.assertRaises(WslRuntimeError): self.create()
        record = json.loads(self.runtime.record_path.read_text()); original = dict(record)
        record['image_sha256'] = '0' * 64; self.runtime._write_record(record)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_import_image_mismatch'): self.create()
        self.runtime._write_record(original)
        self.entries[self.runtime.name.casefold()]['version'] = 1
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_owner_mismatch'): self.create()
        self.entries[self.runtime.name.casefold()]['version'] = 2
        self.entries[self.runtime.name.casefold()]['base_path'] = str(self.root / 'foreign')
        before = len(self.calls)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_install_directory_mismatch'): self.create()
        self.assertEqual(len(self.calls), before)

    def test_command_failure_diagnostic_survives_reopen_and_never_exports_raw_output(self):
        self.failure_point = 'import'
        with self.assertRaises(WslRuntimeError): self.create()
        reopened = ManagedWsl(self.root, runner=self.partial_command, registry=lambda: (self.entries, self.default))
        diagnostic = reopened.diagnostics()
        self.assertEqual(diagnostic['record_phase'], 'importing')
        self.assertEqual(diagnostic['failures'][0]['stage'], 'import_distro')
        self.assertEqual(diagnostic['failures'][0]['exit_code'], 1)
        self.assertEqual(diagnostic['failures'][0]['error_id'], 'ERROR_ACCESS_DENIED')
        self.assertNotIn('private', json.dumps(diagnostic)); self.assertNotIn('owner', diagnostic)

    def test_marker_shell_is_idempotent_and_preserves_foreign_markers_and_data(self):
        # Execute the actual generated shell on local temporary fixtures; no WSL.
        self.create()
        shell = shutil.which('sh')
        if shell is None and shutil.which('git'):
            candidate = Path(shutil.which('git')).parents[1] / 'bin/sh.exe'
            if candidate.is_file(): shell = str(candidate)
        self.assertIsNotNone(shell, 'A POSIX shell (Git Bash on Windows) is required for marker-script fixtures')
        script = next(kwargs['input'] for args, kwargs in self.calls if args[-2:] == ['/bin/sh', '-s'])
        guest = Path(self.temporary.name) / 'guest'; (guest / 'etc').mkdir(parents=True)
        for path in ('/etc/qrip-managed-owner', '/var/lib/qrip-wrapper', '/opt/qrip-wrapper', '/etc/systemd/system/qrip-wrapper.service'):
            script = script.replace(path.encode(), shlex.quote((guest / path.lstrip('/')).as_posix()).encode())
        marker = guest / 'etc/qrip-managed-owner'
        result = subprocess.run([shell, '-s'], input=script, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        owner = marker.read_bytes()
        self.assertEqual(subprocess.run([shell, '-s'], input=script, capture_output=True).returncode, 0)
        marker.write_bytes(b'foreign-marker')
        self.assertEqual(subprocess.run([shell, '-s'], input=script, capture_output=True).returncode, 74)
        self.assertEqual(marker.read_bytes(), b'foreign-marker')
        marker.unlink()
        account = guest / 'var/lib/qrip-wrapper'; account.mkdir(parents=True)
        (account / 'session').write_bytes(b'fixture-private-session')
        self.assertEqual(subprocess.run([shell, '-s'], input=script, capture_output=True).returncode, 75)
        self.assertFalse(marker.exists())
        self.assertEqual((account / 'session').read_bytes(), b'fixture-private-session')
        (account / 'session').unlink(); account.rmdir()
        target = guest / 'keep'; target.write_bytes(owner); marker.symlink_to(target)
        self.assertEqual(subprocess.run([shell, '-s'], input=script, capture_output=True).returncode, 74)
        self.assertEqual(target.read_bytes(), owner)

    def test_replaced_state_directory_blocks_new_and_partial_creation(self):
        target = self.root.parent / 'foreign'; target.mkdir()
        self.root.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_state_directory_replaced'): self.create()
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.calls, [])

    def test_timeout_and_missing_executable_are_safe_and_persisted(self):
        self.root.mkdir()
        self.runtime.runner = unittest.mock.Mock(side_effect=subprocess.TimeoutExpired('private-command', 30, output=b'private'))
        with self.assertRaisesRegex(WslRuntimeError, '^wsl_command_timed_out$'):
            self.runtime._command('--import', stage='import_distro')
        error = OSError('private-path'); error.winerror = 5
        self.runtime.runner.side_effect = error
        with self.assertRaisesRegex(WslRuntimeError, '^wsl_command_unavailable$'):
            self.runtime._guest('/bin/sh', stage='initialize_owner')
        facts = self.runtime.diagnostics()['failures']
        self.assertEqual(facts[0], {'stage': 'import_distro', 'state': 'timeout'})
        self.assertEqual(facts[1], {'stage': 'initialize_owner', 'state': 'unavailable', 'winerror': 5})
        self.assertNotIn('private', self.runtime.diagnostic_path.read_text())

    def test_successful_commands_do_not_erase_first_failure_and_history_is_bounded(self):
        self.root.mkdir()
        self.runtime.runner = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 5,
            stdout='Wsl/Service/HCS_E_HYPERV_NOT_INSTALLED 私人路径'.encode('utf-16-le'), stderr=b''))
        for _ in range(8):
            with self.assertRaises(WslRuntimeError): self.runtime._command('--import', stage='import_distro')
        self.runtime.runner.return_value = subprocess.CompletedProcess([], 0, stdout=b'private', stderr=b'')
        self.runtime._command('--version')
        facts = self.runtime.diagnostics()
        self.assertEqual(facts['command']['state'], 'completed')
        self.assertEqual(len(facts['failures']), 4)
        self.assertEqual(facts['failures'][0]['error_id'], 'HCS_E_HYPERV_NOT_INSTALLED')
        self.assertNotIn('private', json.dumps(facts))

    def test_untrusted_persisted_diagnostics_are_sanitized_on_reload(self):
        self.root.mkdir()
        self.runtime.diagnostic_path.write_text(json.dumps({'record_phase': 'private', 'owner': 'secret',
            'command': {'stage': 'private', 'exit_code': True, 'winerror': 999999, 'error_id': 'secret'},
            'failures': [{'stage': 'import_distro', 'state': 'failed', 'stderr': 'secret'}] * 20}))
        reopened = ManagedWsl(self.root, registry=lambda: (self.entries, self.default))
        facts = reopened.diagnostics()
        self.assertEqual(facts['command'], {})
        self.assertEqual(len(facts['failures']), 4)
        self.assertNotIn('secret', json.dumps(facts)); self.assertNotIn('private', json.dumps(facts))

    def test_partial_record_never_permits_normal_guest_commands(self):
        self.failure_point = 'marker'
        with self.assertRaises(WslRuntimeError): self.create()
        before = len(self.calls)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_owner_mismatch'): self.runtime.run('/bin/echo', 'private')
        self.assertEqual(len(self.calls), before)

    def test_first_guest_boot_is_checked_before_marker_initialization(self):
        def failed_boot(args, **kwargs):
            if args[-1:] == ['/bin/true']:
                self.calls.append((args, kwargs))
                return subprocess.CompletedProcess(args, 4294967295, stdout=b'Wsl/Service/CreateInstance/CreateVm/MountVhd/HCS/ERROR_FILE_NOT_FOUND private-path', stderr=b'')
            return self.command(args, **kwargs)
        self.runtime.runner = failed_boot
        with self.assertRaisesRegex(WslRuntimeError, '^wsl_guest_start_failed$'): self.create()
        diagnostic = self.runtime.diagnostics()
        self.assertEqual(diagnostic['record_phase'], 'imported')
        self.assertEqual(diagnostic['command']['stage'], 'start_guest')
        self.assertEqual(diagnostic['command']['error_id'], 'ERROR_FILE_NOT_FOUND')
        self.assertEqual(diagnostic['command']['host_stage'], 'MountVhd')
        self.assertEqual(diagnostic['command']['exit_code'], 4294967295)
        self.assertFalse(any(args[-2:] == ['/bin/sh', '-s'] for args, _ in self.calls))
        self.runtime.runner = self.partial_command
        self.create()
        self.assertEqual(self.runtime._owned_record()['phase'], 'owned')
        self.assertEqual(self.actual_imports, 0)

    def test_only_known_transient_boot_errors_are_retried_without_reimport(self):
        boots = 0
        def transient_boot(args, **kwargs):
            nonlocal boots
            if args[-1:] == ['/bin/true']:
                boots += 1
                if boots < 3:
                    return subprocess.CompletedProcess(args, 4294967295, stdout=b'Wsl/Service/CreateInstance/HCS_E_CONNECTION_TIMEOUT', stderr=b'')
            return self.command(args, **kwargs)
        self.runtime.runner = transient_boot
        with patch('apple_runtime_windows.time.sleep') as sleep:
            self.create()
        self.assertEqual(boots, 3); self.assertEqual(sleep.call_count, 2)
        self.assertEqual(sum('--import' in args for args, _ in self.calls), 1)
        self.assertEqual(self.runtime.diagnostics()['failures'][0]['error_id'], 'HCS_E_CONNECTION_TIMEOUT')

    def test_wsl_guest_commands_always_start_in_linux_root_not_windows_cwd(self):
        self.create()
        for args, _ in self.calls:
            if '--exec' in args:
                self.assertIn('--cd', args)
                self.assertEqual(args[args.index('--cd') + 1], '/')

    def test_failed_first_boot_never_returns_ready_or_modifies_owner_marker(self):
        def boot_error(args, **kwargs):
            if args[-1:] == ['/bin/true']:
                return subprocess.CompletedProcess(args, -1, stdout=b'', stderr=b'')
            return self.command(args, **kwargs)
        self.runtime.runner = boot_error
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_guest_start_failed'): self.create()
        self.assertEqual(self.marker, '')
        self.assertEqual(self.runtime.diagnostics()['command']['output_present'], False)
        self.assertEqual(json.loads(self.runtime.record_path.read_text())['phase'], 'imported')


class WslFailureParserTests(unittest.TestCase):
    def test_mixed_host_encoding_and_guest_utf8_yield_only_fixed_facts(self):
        from wsl_diagnostics import extract_failure
        value = extract_failure('错误代码: Wsl/Service/CreateInstance/0x80070002 私人账号'.encode('utf-16-le'),
            b'WSL ERROR: getpwuid(0) failed 2 private-user')
        self.assertEqual(value, {'host_stage': 'CreateInstance', 'hresult': 2147942402,
            'guest_error': 'root_user_missing', 'linux_errno': 2, 'output_present': True})
        self.assertNotIn('private', json.dumps(value))

    def test_guest_shell_failures_are_distinct_from_host_start_failures(self):
        from wsl_diagnostics import extract_failure
        value = extract_failure(b'', b'<3>WSL (7) ERROR: CreateProcessEntryCommon:505: execvpe /bin/sh failed 2')
        self.assertEqual(value['guest_error'], 'shell_exec_failed')
        self.assertEqual(value['linux_errno'], 2)
        self.assertNotIn('host_stage', value)

    def test_unrecognized_paths_and_tokens_are_never_copied(self):
        from wsl_diagnostics import extract_failure, sanitize
        raw = b'Wsl/private-account/secret-session/PRIVATE_TOKEN http://secret.invalid signed-url 0x12345678'
        value = extract_failure(raw, b'')
        self.assertEqual(value, {'output_present': True})
        self.assertEqual(sanitize({'command': {'host_stage': 'private', 'guest_error': 'secret', 'hresult': True,
            'linux_errno': 65535, 'output_present': 'yes'}}), {'command': {}})
