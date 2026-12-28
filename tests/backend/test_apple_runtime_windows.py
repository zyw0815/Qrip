"""Ownership and process-boundary tests, not evidence of a live WSL worker."""
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from apple_runtime_windows import ManagedWsl, WslRuntimeError, decode_wsl_output


class WslOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # macOS /var aliases /private/var; normalize our fixture, not the guard (#106).
        self.root = Path(self.temporary.name).resolve() / "qrip"
        self.entries = {}
        self.default = "existing-user-distro"
        self.marker = ""
        self.calls = []
        self.runtime = ManagedWsl(self.root, runner=self.command,
            registry=lambda: (self.entries, self.default))

    def command(self, arguments, **kwargs):
        self.calls.append((arguments, kwargs))
        output = b""
        if "--import" in arguments:
            self.runtime.install_directory.mkdir()
            self.entries[self.runtime.name.casefold()] = {
                "base_path": str(self.runtime.install_directory), "version": 2,
            }
        elif arguments[-2:] == ["/bin/sh", "-s"]:
            record = json.loads(self.runtime.record_path.read_text())
            self.marker = record["owner"]
        elif arguments[-2:] == ["/bin/cat", self.runtime.MARKER]:
            output = self.marker.encode()
        return subprocess.CompletedProcess(arguments, 0, stdout=output, stderr=b"")

    def create(self):
        image = Path(self.temporary.name) / "fixture-image"
        image.write_bytes(b"checksum fixture only, never a live Linux image")
        with patch("apple_runtime_windows.platform.system", return_value="Windows"), patch(
                "apple_runtime_windows.platform.machine", return_value="AMD64"):
            self.runtime.create(image, sha256=hashlib.sha256(image.read_bytes()).hexdigest())

    def test_import_is_explicit_wsl2_and_never_changes_existing_default(self):
        self.create()
        imports = [args for args, _ in self.calls if "--import" in args]
        self.assertEqual(imports[0][-2:], ["--version", "2"])
        self.assertTrue(all("--set-default" not in args and "--shutdown" not in args for args, _ in self.calls))
        self.assertEqual(self.default, "existing-user-distro")
        self.runtime.stop()
        self.assertEqual(self.calls[-1][0][-2:], ["--terminate", self.runtime.name])

    def test_existing_same_named_distro_is_not_claimed(self):
        self.entries[self.runtime.name.casefold()] = {"version": 2, "base_path": "foreign"}
        with self.assertRaisesRegex(WslRuntimeError, "wsl_owner_conflict"):
            self.create()
        self.assertEqual(self.calls, [])

    def test_overlapping_second_registration_blocks_guest_access_before_image_selection(self):
        self.create()
        self.entries['foreign'] = {'version': 2, 'base_path': str(self.runtime.install_directory)}
        self.calls.clear()
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_owner_conflict'):
            self.runtime.creation_needs_image(sha256='a' * 64)
        self.assertEqual(self.calls, [])

    def test_changed_guest_owner_blocks_commands(self):
        self.create()
        self.marker = "different-owner"
        before = len(self.calls)
        with self.assertRaisesRegex(WslRuntimeError, "wsl_guest_owner_mismatch"):
            self.runtime.run("/bin/echo", "must-not-run")
        self.assertEqual(len(self.calls), before + 1)
        self.assertNotIn("must-not-run", self.calls[-1][0])

    def test_changed_registration_blocks_guest_access(self):
        self.create()
        self.entries[self.runtime.name.casefold()]["base_path"] = str(Path(self.temporary.name) / "foreign")
        before = len(self.calls)
        with self.assertRaisesRegex(WslRuntimeError, "wsl_install_directory_mismatch"):
            self.runtime.run("/bin/true")
        self.assertEqual(len(self.calls), before)

    def test_wrong_checksum_never_imports(self):
        image = Path(self.temporary.name) / "corrupt-image"
        image.write_bytes(b"changed bytes")
        with patch("apple_runtime_windows.platform.system", return_value="Windows"), patch(
                "apple_runtime_windows.platform.machine", return_value="AMD64"):
            with self.assertRaisesRegex(WslRuntimeError, "wsl_image_checksum_mismatch"):
                self.runtime.create(image, sha256="0" * 64)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.runtime.record_path.exists())

    def test_command_failure_does_not_expose_guest_output_or_secrets(self):
        self.runtime.runner = Mock(return_value=subprocess.CompletedProcess([], 1,
            stdout=b"private-session-material", stderr=b"private-error"))
        with patch.dict("os.environ", {"QRIP_API_TOKEN": "private-api-token"}):
            with self.assertRaisesRegex(WslRuntimeError, "^wsl_command_failed$"):
                self.runtime._command("--status")
        self.assertNotIn("QRIP_API_TOKEN", self.runtime.runner.call_args.kwargs["env"])

    def test_unrelated_distro_names_are_refused(self):
        for name in ("Ubuntu", "Debian", "Qrip-Apple-x;echo bad", "../Qrip-Apple-x"):
            with self.assertRaises(ValueError):
                ManagedWsl(self.root, name=name)

    def test_windows_and_linux_output_encodings(self):
        self.assertEqual(decode_wsl_output("默认版本: 2\r\n".encode("utf-16-le")), "默认版本: 2")
        self.assertEqual(decode_wsl_output(b"x86_64\n"), "x86_64")

    def test_keepalive_is_owned_unprivileged_and_bound_to_application_pipe(self):
        self.create()
        child = Mock()
        child.poll.return_value = None
        self.runtime.launcher = Mock(return_value=child)
        with patch.dict('os.environ', {'QRIP_API_TOKEN': 'private-token'}):
            self.runtime.keep_alive()
            self.runtime.keep_alive()
        self.runtime.launcher.assert_called_once()
        args, kwargs = self.runtime.launcher.call_args
        self.assertEqual(args[0][-7:], [self.runtime.name, '--user', 'qrip', '--cd', '/', '--exec', '/bin/cat'])
        self.assertEqual(kwargs['stdin'], subprocess.PIPE)
        self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
        self.assertNotIn('QRIP_API_TOKEN', kwargs['env'])
        self.runtime.release()
        child.stdin.close.assert_called_once()
        child.wait.assert_called_once_with(timeout=5)
        self.assertIsNone(self.runtime._keepalive)

    def test_changed_owner_refuses_keepalive_without_launching(self):
        self.create()
        self.marker = 'foreign-owner'
        self.runtime.launcher = Mock()
        with self.assertRaisesRegex(WslRuntimeError, 'wsl_guest_owner_mismatch'):
            self.runtime.keep_alive()
        self.runtime.launcher.assert_not_called()


if __name__ == "__main__":
    unittest.main()
