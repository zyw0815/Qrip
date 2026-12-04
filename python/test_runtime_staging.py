"""Offline tests for the app's public-resource build stage (issue #104)."""
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import struct
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('runtime_staging', Path(__file__).resolve().parents[1] / 'scripts/stage-apple-runtime.py')
staging = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(staging)


class StagingTests(unittest.TestCase):
    def make_tar(self, root, members):
        archive = root / 'lima.tar.gz'
        with tarfile.open(archive, 'w:gz') as file:
            for name, kind in members:
                member = tarfile.TarInfo(name)
                if kind == 'link':
                    member.type = tarfile.SYMTYPE
                    member.linkname = '/etc/passwd'
                    file.addfile(member)
                else:
                    member.size = 5
                    file.addfile(member, io.BytesIO(b'valid'))
        return archive

    def test_only_selected_official_assets_are_extracted(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = self.make_tar(root, [(name, 'file') for name in staging.LIMA_FILES] + [('accounts/password', 'file')])
            with patch.object(staging, 'LIMA_SHA256', staging.sha256(archive)):
                staging.extract_lima(archive, root / 'out')
            self.assertEqual({p.relative_to(root / 'out').as_posix() for p in (root / 'out').rglob('*') if p.is_file()}, staging.LIMA_FILES)
            if os.name != 'nt':
                self.assertTrue((root / 'out/bin/limactl').stat().st_mode & 0o111)

    def test_lima_tampering_missing_assets_and_links_are_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = self.make_tar(root, [('bin/limactl', 'file')])
            with self.assertRaisesRegex(ValueError, 'pinned official'):
                staging.extract_lima(archive, root / 'out')
            with patch.object(staging, 'LIMA_SHA256', staging.sha256(archive)):
                with self.assertRaisesRegex(ValueError, 'missing'):
                    staging.extract_lima(archive, root / 'out')
            archive = self.make_tar(root, [('bin/limactl', 'link')])
            with patch.object(staging, 'LIMA_SHA256', staging.sha256(archive)):
                with self.assertRaisesRegex(ValueError, 'Invalid Lima'):
                    staging.extract_lima(archive, root / 'links')

    def test_private_or_unpinned_runtime_members_are_rejected_before_publication(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            def fake_import(_archive, installed):
                installed.mkdir()
                (installed / 'manifest.json').write_text(json.dumps({'files': {'accounts/session': '0' * 64}}))
            with patch.object(staging, 'import_bundle', fake_import):
                with self.assertRaisesRegex(ValueError, 'exactly the pinned'):
                    staging.validate_runtime(root / 'bundle.tar.gz', root)

    def test_failed_stage_preserves_previous_good_resources(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / 'out'
            destination.mkdir()
            (destination / 'keep').write_bytes(b'previous good stage')
            with patch.object(staging, 'validate_runtime', side_effect=ValueError('broken')):
                with self.assertRaises(ValueError):
                    staging.stage(root / 'bundle.tar.gz', root / 'lima.tar.gz', destination)
            self.assertEqual((destination / 'keep').read_bytes(), b'previous good stage')

    def test_successful_stage_writes_the_runtime_contract_and_bundled_launcher(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = root / 'runtime.tar.gz'
            bundle.write_bytes(b'validated public fixture')
            destination = root / 'out'
            destination.mkdir()
            (destination / 'old').write_text('previous stage')
            def fake_lima(_archive, target):
                (target / 'bin').mkdir(parents=True)
                (target / 'bin/limactl').write_bytes(b'pinned Lima fixture')
            with patch.object(staging, 'validate_runtime', return_value={'source_revision': 'pinned'}), \
                 patch.object(staging, 'extract_lima', side_effect=fake_lima), \
                 patch.object(staging, 'build_lima', return_value='13.0'):
                metadata = staging.stage(bundle, root / 'lima.tar.gz', destination)
            self.assertEqual(metadata['schema'], 1)
            self.assertEqual(metadata['platform'], 'darwin-arm64')
            self.assertEqual(metadata['sha256'], hashlib.sha256(bundle.read_bytes()).hexdigest())
            self.assertEqual(metadata['size'], bundle.stat().st_size)
            self.assertEqual(json.loads((destination / 'manifest.json').read_text()), metadata)
            self.assertTrue((destination / 'lima/bin/limactl').is_file())
            self.assertTrue((destination / 'WRAPPER-LICENSE.txt').is_file())
            for name in ('BUILD_PROVENANCE.json', 'auth-diagnostic.patch',
                         'NATIVE_THIRD_PARTY_LICENSES.txt', 'NATIVE_LICENSE_INVENTORY.json',
                     'CA_CERTIFICATES_COPYRIGHT.txt'):
                self.assertEqual((destination / name).read_bytes(),
                    (staging.ROOT / 'vendor/macos-native' / name).read_bytes())
            self.assertFalse((destination / 'old').exists())
            self.assertFalse(destination.with_name('out.previous').exists())

    def test_launcher_checks_real_macho_architecture_and_minimum_os(self):
        with TemporaryDirectory() as directory:
            binary = Path(directory) / 'limactl'
            header = struct.pack('<IIIIIIII', 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
            binary.write_bytes(header + struct.pack('<IIIIII', 0x32, 24, 1, 13 << 16, 27 << 16, 0))
            self.assertEqual(staging.verify_macos_launcher(binary), '13.0')
            binary.write_bytes(header + struct.pack('<IIIIII', 0x32, 24, 1, 26 << 16, 27 << 16, 0))
            with self.assertRaisesRegex(ValueError, 'newer macOS'):
                staging.verify_macos_launcher(binary)
            binary.write_bytes(b'not a native executable')
            with self.assertRaisesRegex(ValueError, 'ARM64 Mach-O'):
                staging.verify_macos_launcher(binary)

    def test_virtualization_and_network_entitlements_are_required(self):
        valid = {name: True for name in ('com.apple.security.network.client', 'com.apple.security.network.server', 'com.apple.security.virtualization')}
        staging.verify_lima_entitlements(plistlib.dumps(valid))
        with self.assertRaisesRegex(ValueError, 'entitlements'):
            staging.verify_lima_entitlements(plistlib.dumps({**valid, 'com.apple.security.virtualization': False}))

    def test_extra_runtime_metadata_cannot_carry_private_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            expected = {**staging.RUNTIME_BINARIES['arm64-v8a'], 'base.img': staging.BASE_IMAGES['arm64-v8a'],
                **{f'android-system/{name}': digest for name, digest in staging.APPLE_PROFILES['arm64-v8a']['android_system'].items()},
                'ca-certificates.crt': staging.RUNTIME_CA_SHA256, **staging.NOTICE_HASHES}
            def fake_import(_archive, installed):
                installed.mkdir()
                (installed / 'manifest.json').write_text(json.dumps({'format': 'qrip-apple-runtime', 'version': 1,
                    'platform': 'darwin-arm64', 'architecture': 'arm64-v8a',
                    'source_revision': 'c87379dc611e48d92d7dbd55d70ec337b0b12dab', 'files': expected,
                    'account': 'must-not-be-published'}))
            with patch.object(staging, 'import_bundle', fake_import):
                with self.assertRaisesRegex(ValueError, 'exactly the pinned'):
                    staging.validate_runtime(root / 'bundle.tar.gz', root)

    def test_downloads_require_https_and_pinned_hash(self):
        for url, sha in [('http://example.invalid/file', 'a' * 64), ('https://example.invalid/file', 'not-a-hash')]:
            with self.assertRaises(ValueError):
                staging.download(url, Path('not-written'), sha)

    def test_unsafe_script_is_not_a_runtime_bundle_input(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'private.tar.gz'
            with tarfile.open(archive, 'w:gz') as file:
                blob = b'#!/bin/sh\necho unsafe'
                member = tarfile.TarInfo('../../execute.sh')
                member.size = len(blob)
                file.addfile(member, io.BytesIO(blob))
            with self.assertRaises((ValueError, KeyError)):
                staging.validate_runtime(archive, root)


if __name__ == '__main__':
    unittest.main()
