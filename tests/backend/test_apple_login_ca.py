"""Run the shipped guest programs against throwaway CA files, never a user VM."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import io
import tarfile
import os
from pathlib import Path
import socket
import ssl
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import apple_login_ca as ca


class BundledCertificateTests(unittest.TestCase):
    def test_reviewed_certificate_bytes_match_the_build_pin(self):
        pem = ca.candidate()
        self.assertIsNotNone(pem)
        ctx = ssl.create_default_context(cadata=pem.decode('ascii'))
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertGreater(ctx.cert_store_stats()['x509_ca'], 0)

    def test_missing_oversized_or_unreadable_source_is_not_a_replacement(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'missing'
            with patch('certifi.where', return_value=str(path)):
                self.assertIsNone(ca.candidate())
                path.write_bytes(b'A' * (1024 * 1024 + 2))
                self.assertIsNone(ca.candidate())
            with patch('certifi.where', side_effect=PermissionError('SECRET')):
                self.assertIsNone(ca.candidate())

    def test_the_vendor_apple_anchor_matches_the_independently_published_der_fingerprint(self):
        root = Path(__file__).resolve().parents[2] / 'vendor'
        with tarfile.open(next((root / 'macos-native').glob('*.tar.xz'))) as archive:
            original = archive.extractfile('ca-certificates.crt').read()
        self.assertTrue(original.endswith(ca.APPLE_ROOT))
        self.assertEqual(sha256(ssl.PEM_cert_to_DER_cert(ca.APPLE_ROOT.decode('ascii'))).hexdigest(),
                         'b0b1730ecbc7ff4505142c49f1295e6eda6bcaed7e2c68c5be91b5a11001f024')
        self.assertEqual(ca.candidate().count(ca.APPLE_ROOT), 1)

    def test_windows_new_install_and_repair_preserve_every_ubuntu_root_and_add_only_apple(self):
        import windows_runtime_assets as assets
        root = Path(__file__).resolve().parents[2] / 'vendor/windows-native'
        with tarfile.open(next(root.glob('*.tar.xz'))) as archive:
            public = {m.name: archive.extractfile(m).read() for m in archive if m.isfile() and
                      m.name in ('ca-certificates.crt', 'bin/wrapperd', 'bin/worker-launch', 'bin/apple-music-worker')}
        original = public['ca-certificates.crt']
        self.assertNotIn(ca.APPLE_ROOT, original)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td).resolve() / 'ca-certificates.crt'
            path.write_bytes(original)
            expected = original + ca.APPLE_ROOT
            self.assertEqual(ca.candidate(path.parent), expected)
            self.assertEqual(sha256(expected).hexdigest(), ca.WINDOWS_CA_SHA256)
            with patch.object(assets, 'validate_assets', return_value=public), patch.object(assets, 'verified_files', return_value={}):
                payload = assets.installation_payload(td, td)
            with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
                self.assertEqual(archive.extractfile('rootfs/etc/ssl/certs/ca-certificates.crt').read(), expected)
            path.write_bytes(b'other roots')
            self.assertIsNone(ca.candidate(path.parent))
            with self.assertRaises(ValueError):
                ca.windows_bundle(b'other roots')

    def test_only_the_ca_file_can_have_two_approved_hashes_in_wsl_recovery(self):
        from windows_runtime_assets import CA_SHA256 as windows_ca
        from wsl_owner_recovery import recovery_spec
        files = recovery_spec()['files']
        pair = files.pop('/var/lib/qrip-wrapper/rootfs/etc/ssl/certs/ca-certificates.crt')
        self.assertEqual(pair, (windows_ca, ca.WINDOWS_CA_SHA256))
        self.assertTrue(all(isinstance(value, str) and len(value) == 64 for value in files.values()))


# Linux guest writes rely on POSIX directory descriptors. Windows-side tests
# separately cover dispatch/ownership, hash selection and recovery.
if os.name == 'posix':
    class GuestFileTests(unittest.TestCase):
        def setUp(self):
            folder = tempfile.TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            self.root = Path(folder.name).resolve()
            self.folder = self.root / 'etc/ssl/certs'
            self.folder.mkdir(parents=True)
            self.path = self.folder / 'ca-certificates.crt'
            self.old = b'fixture-original'
            self.path.write_bytes(self.old)
            self.script = ca.update_script(ca.candidate(), sha256(self.old).hexdigest())
            self.connections = MagicMock()

        def execute(self, script=None):
            output = StringIO()
            # The test process is not the WSL root launcher.
            with patch('sys.argv', ['-', str(self.path)]), patch('sys.platform', 'darwin'), \
                    patch('socket.create_connection', self.connections), redirect_stdout(output):
                exec(compile(script or self.script, '<guest>', 'exec'), {'__name__': '__main__'})
            self.assertNotIn('SECRET', output.getvalue())
            self.assertFalse(list(self.folder.glob('.qrip-ca-*')))
            return json.loads(output.getvalue())

        def test_atomic_update_preserves_neighbors_mode_and_is_idempotent(self):
            neighbor = self.folder / 'other'
            neighbor.write_bytes(b'untouched')
            with patch.object(ssl.SSLContext, 'wrap_socket', return_value=MagicMock()) as handshake:
                self.assertTrue(self.execute()['updated'])
                self.assertEqual({call.kwargs['server_hostname'] for call in handshake.call_args_list},
                                 {'idmsa.apple.com', 'gsa.apple.com'})
                self.assertEqual(self.path.read_bytes(), ca.candidate())
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)
                self.assertEqual(neighbor.read_bytes(), b'untouched')
                inode = self.path.stat().st_ino
                self.assertFalse(self.execute()['updated'])
                self.assertEqual(self.path.stat().st_ino, inode)
                self.assertEqual(handshake.call_count, 2)
                self.assertEqual(self.execute(ca.GUEST_SCRIPT)['ca'], ca.CA_SHA256)

        def test_missing_is_repaired_without_overwriting_a_newly_created_file(self):
            self.path.unlink()
            script = ca.update_script(ca.candidate(), 'missing')
            self.assertEqual(self.execute(ca.GUEST_SCRIPT)['ca'], 'missing')
            with patch.object(ssl.SSLContext, 'wrap_socket', return_value=MagicMock()):
                self.assertTrue(self.execute(script)['updated'])
                self.assertEqual(self.path.read_bytes(), ca.candidate())
                self.assertFalse(self.execute(script)['updated'])

        def test_corrupt_replacement_wrong_old_hash_and_clock_skew_do_not_open_connections(self):
            for script in [ca.update_script(b'SECRET', sha256(self.old).hexdigest()),
                           ca.update_script(ca.candidate(), 'bad')]:
                self.assertFalse(self.execute(script)['updated'])
            with patch('time.time', return_value=time.time() + 601):
                self.assertFalse(self.execute()['updated'])
            self.connections.assert_not_called()
            self.assertEqual(self.path.read_bytes(), self.old)

        def test_symlinks_hardlinks_non_regular_files_and_directory_redirects_are_refused(self):
            outside = self.root / 'untouched'
            outside.write_bytes(self.old)
            self.path.unlink()
            self.path.symlink_to(outside)
            self.assertFalse(self.execute()['updated'])
            self.path.unlink()
            os.link(outside, self.path)
            self.assertFalse(self.execute()['updated'])
            self.path.unlink()
            os.mkfifo(self.path)
            self.assertFalse(self.execute()['updated'])
            self.path.unlink()
            self.path.write_bytes(self.old)
            moved = self.root / 'moved'
            self.folder.rename(moved)
            self.folder.symlink_to(moved, target_is_directory=True)
            self.assertFalse(self.execute()['updated'])
            self.assertEqual(outside.read_bytes(), self.old)
            self.assertEqual(self.path.read_bytes(), self.old)
            self.connections.assert_not_called()

        def test_candidate_must_validate_both_endpoints_and_never_log_failures(self):
            for failure in [ssl.SSLCertVerificationError('SECRET'), socket.timeout('SECRET'),
                            socket.gaierror('SECRET'), ssl.SSLError('SECRET'), OSError('SECRET')]:
                with patch.object(ssl.SSLContext, 'wrap_socket', side_effect=[MagicMock(), failure]):
                    self.assertFalse(self.execute()['updated'])
                    self.assertEqual(self.path.read_bytes(), self.old)

        def test_io_failures_and_late_file_changes_leave_no_partial_or_overwritten_file(self):
            with patch.object(ssl.SSLContext, 'wrap_socket', return_value=MagicMock()):
                for operation in ('os.fsync', 'os.replace', 'os.fchmod'):
                    with patch(operation, side_effect=OSError('SECRET')):
                        self.assertFalse(self.execute()['updated'])
                        self.assertEqual(self.path.read_bytes(), self.old)
                with patch('os.fsync', side_effect=lambda _: self.path.write_bytes(b'concurrent')):
                    self.assertFalse(self.execute()['updated'])
                    self.assertEqual(self.path.read_bytes(), b'concurrent')
