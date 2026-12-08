"""Loss of a private WSL registration and disk; never real WSL commands."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_wsl_partial_creation as fixtures
from apple_runtime_windows import WslRuntimeError


class LostEnvironmentTests(unittest.TestCase):
    setUp = fixtures.PartialCreationTests.setUp
    command = fixtures.PartialCreationTests.command
    partial_command = fixtures.PartialCreationTests.partial_command
    create = fixtures.PartialCreationTests.create

    def lose(self, phase='imported', *, empty_directory=False):
        self.create()
        record = json.loads(self.runtime.record_path.read_text())
        record.update(phase=phase, wsl_configured=True, bootstrap_complete=True)
        self.runtime._write_record(record)
        self.entries.clear()
        self.marker = ''
        if not empty_directory:
            self.runtime.install_directory.rmdir()
        self.old_record = self.runtime.record_path.read_bytes()
        return record

    def backups(self):
        return list(self.root.glob('managed-distro-before-rebuild-*.json'))

    def test_imported_record_with_missing_disk_and_registration_can_rebuild(self):
        old = self.lose()
        self.assertTrue(self.runtime.creation_needs_image(sha256=self.sha))
        self.create()
        record = self.runtime._owned_record()
        self.assertNotEqual(record['owner'], old['owner'])
        self.assertNotIn('wsl_configured', record)
        self.assertNotIn('bootstrap_complete', record)
        self.assertEqual(self.actual_imports, 2)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.backups()[0].read_bytes(), self.old_record)
        self.assertEqual(self.default, 'existing-user-distro')
        self.assertFalse(any('--unregister' in args or '--shutdown' in args for args, _ in self.calls))

    def test_previously_owned_environment_can_rebuild_only_when_disk_and_registration_are_missing(self):
        self.lose('owned')
        self.assertTrue(self.runtime.creation_needs_image(sha256=self.sha))
        self.create()
        self.assertEqual(self.runtime._owned_record()['phase'], 'owned')
        self.assertNotIn('bootstrap_complete', self.runtime._owned_record())
        self.assertEqual(len(self.backups()), 1)

    def test_empty_old_install_directory_is_not_mistaken_for_a_disk(self):
        self.lose(empty_directory=True)
        # Model WSL's supported import into an existing empty directory.
        original = self.runtime.runner
        def runner(args, **kwargs):
            if '--import' in args:
                self.actual_imports += 1
                self.entries[self.runtime.name.casefold()] = {'base_path': str(self.runtime.install_directory), 'version': 2}
                return subprocess.CompletedProcess(args, 0, stdout=b'', stderr=b'')
            return original(args, **kwargs)
        self.runtime.runner = runner
        self.create()
        self.assertEqual(self.runtime._owned_record()['phase'], 'owned')
        self.assertEqual(len(self.backups()), 1)

    def test_existing_unregistered_disk_is_preserved_without_archiving_or_import(self):
        self.lose(empty_directory=True)
        disk = self.runtime.install_directory / 'ext4.vhdx'; disk.write_bytes(b'private-session-disk')
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_partial_import_needs_review'):
            self.create()
        self.assertEqual(disk.read_bytes(), b'private-session-disk')
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.actual_imports, 1)
        self.assertEqual(self.backups(), [])

    def test_non_disk_files_or_subdirectories_also_prevent_rebuilding(self):
        self.lose(empty_directory=True)
        for name, directory in [('.keep', False), ('account', True)]:
            p = self.runtime.install_directory / name
            p.mkdir() if directory else p.write_bytes(b'private')
            with self.assertRaisesRegex(WslRuntimeError, 'wsl_partial_import_needs_review'):
                self.create()
            p.rmdir() if directory else p.unlink()
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.actual_imports, 1)

    def test_unreadable_install_directory_is_not_treated_as_missing(self):
        self.lose(empty_directory=True)
        original = Path.iterdir
        def unreadable(path):
            if path == self.runtime.install_directory: raise PermissionError('private-path')
            return original(path)
        with patch.object(Path, 'iterdir', unreadable):
            with self.assertRaisesRegex(WslRuntimeError, 'wsl_storage_inspection_failed'):
                self.create()
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.actual_imports, 1)

    def test_foreign_registration_claiming_the_target_or_parent_blocks_rebuild(self):
        self.lose()
        for base in (self.runtime.install_directory, self.root, self.runtime.install_directory / 'child'):
            self.entries['foreign-user-distro'] = {'base_path': str(base), 'version': 2}
            with self.assertRaisesRegex(WslRuntimeError, 'wsl_owner_conflict'):
                self.create()
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.actual_imports, 1)

    def test_changed_image_and_host_identity_cannot_trigger_rebuild(self):
        self.lose()
        record = json.loads(self.old_record)
        record['image_sha256'] = '0' * 64; self.runtime._write_record(record)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_import_image_mismatch'):
            self.create()
        record['image_sha256'] = self.sha; record['name'] = 'Qrip-Apple-foreign'; self.runtime._write_record(record)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_owner_mismatch'):
            self.create()
        self.assertEqual(self.actual_imports, 1)
        self.assertEqual(self.backups(), [])

    def test_failed_reimport_keeps_a_new_import_intent_and_can_retry(self):
        self.lose()
        self.failure_point = 'import'; self.fail_once = True
        with self.assertRaisesRegex(WslRuntimeError, '^wsl_command_failed$'):
            self.create()
        intent = json.loads(self.runtime.record_path.read_text())
        self.assertEqual(intent['phase'], 'importing')
        self.assertNotIn('bootstrap_complete', intent)
        self.assertEqual(len(self.backups()), 1)
        self.create()
        self.assertEqual(self.runtime._owned_record()['owner'], intent['owner'])
        self.assertEqual(len(self.backups()), 1)

    def test_backup_failure_never_overwrites_the_old_record_or_imports(self):
        self.lose()
        original = Path.open
        def denied(path, *args, **kwargs):
            if path.name.startswith('managed-distro-before-rebuild-'): raise PermissionError('private-path')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'open', denied):
            with self.assertRaises(OSError): self.create()
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.actual_imports, 1)

    def test_no_manifest_still_refuses_to_claim_an_existing_directory(self):
        self.root.mkdir(); self.runtime.install_directory.mkdir()
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_owner_conflict'):
            self.create()
        self.assertEqual(self.actual_imports, 0)

    def test_lost_environment_diagnostics_report_location_without_paths_or_owner(self):
        self.lose()
        report = self.runtime.diagnostics()
        self.assertEqual(report['storage'], 'missing')
        self.assertEqual(report['registration'], 'missing')
        self.assertEqual(report['record_phase'], 'imported')
        self.create()
        report = self.runtime.diagnostics()
        self.assertEqual(report['recovery'], 'reimported')
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertNotIn('owner', report)

    def test_registered_environment_is_never_reimported_even_if_disk_directory_is_missing(self):
        record = self.lose()
        self.entries[self.runtime.name.casefold()] = {'base_path': str(self.runtime.install_directory), 'version': 2}
        self.assertFalse(self.runtime.creation_needs_image(sha256=self.sha))
        self.assertEqual(self.actual_imports, 1)
        self.assertEqual(self.backups(), [])
        self.assertEqual(json.loads(self.runtime.record_path.read_text()), record)

    def test_invalid_replacement_image_cannot_archive_or_reset_an_old_record(self):
        self.lose()
        self.image.write_bytes(b'corrupted replacement image')
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_image_checksum_mismatch'):
            self.create()
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.actual_imports, 1)

    def test_old_marker_cannot_be_used_after_rebuild_and_new_recovery_fact_survives_reopen(self):
        from apple_runtime_windows import ManagedWsl
        old = self.lose()
        self.create()
        self.marker = old['owner']
        before = len(self.calls)
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_guest_owner_mismatch'):
            self.runtime.run('/bin/echo', 'must-not-run')
        self.assertEqual(len(self.calls), before + 1)
        self.assertNotIn('must-not-run', self.calls[-1][0])
        reopened = ManagedWsl(self.root, registry=lambda: (self.entries, self.default))
        self.assertEqual(reopened.diagnostics()['recovery'], 'reimported')

    def test_registry_read_failure_is_not_treated_as_no_registrations(self):
        self.lose()
        def denied(): raise PermissionError('private registry context')
        self.runtime.registry = denied
        with self.assertRaises(PermissionError): self.create()
        self.assertEqual(self.runtime.record_path.read_bytes(), self.old_record)
        self.assertEqual(self.actual_imports, 1)
        self.assertEqual(self.backups(), [])
