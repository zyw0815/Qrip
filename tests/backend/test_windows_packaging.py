"""Fail-closed public input, staging and installed layout checks; no accounts."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import windows_runtime_assets as assets

ROOT = Path(__file__).resolve().parents[2]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch = load('public_windows_fetch', 'fetch-windows-apple-runtime.py')
audit = load('windows_package_audit', 'verify-windows-package.py')
stage = load('public_windows_stage', 'stage-windows-apple-runtime.py')


class WindowsPackagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / 'source'
        self.source.mkdir()
        data = bytearray(64)
        data[:6] = b'\x7fELF\x02\x01'
        data[18:20] = (62).to_bytes(2, 'little')
        self.binary = bytes(data)
        (self.source / 'bin').mkdir()
        (self.source / 'bin/wrapperd').write_bytes(self.binary)
        self.expected = {'bin/wrapperd': hashlib.sha256(self.binary).hexdigest()}
        for module in (assets, audit, fetch, stage):
            self.enterContext(patch.object(module, 'expected_assets', side_effect=lambda: dict(self.expected)))

    def test_missing_resource_fails_without_replacing_existing_stage(self):
        output = self.root / 'output'
        output.mkdir()
        (output / 'keep').write_bytes(b'prior public stage')
        (self.source / 'bin/wrapperd').unlink()
        with self.assertRaises(ValueError):
            stage.stage(self.source, output)
        self.assertEqual((output / 'keep').read_bytes(), b'prior public stage')

    def test_bad_file_checksum_fails(self):
        (self.source / 'bin/wrapperd').write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'bundled_runtime_invalid'):
            stage.stage(self.source, self.root / 'output')

    def test_wrong_architecture_fails_even_when_hash_is_updated(self):
        data = bytearray(self.binary)
        data[18:20] = (183).to_bytes(2, 'little')  # AArch64
        (self.source / 'bin/wrapperd').write_bytes(data)
        self.expected['bin/wrapperd'] = hashlib.sha256(data).hexdigest()
        with self.assertRaisesRegex(ValueError, 'architecture_invalid'):
            stage.stage(self.source, self.root / 'output')

    def test_extra_private_file_or_empty_directory_fails(self):
        for name in ('account.session', 'AppleMusic.apkm', 'used.vhdx'):
            with self.subTest(name=name):
                target = self.source / name
                target.write_bytes(b'synthetic private fixture')
                with self.assertRaises(ValueError):
                    stage.stage(self.source, self.root / 'output')
                target.unlink()
        (self.source / 'sessions').mkdir()
        with self.assertRaisesRegex(ValueError, 'extra_files'):
            assets.validate_assets(self.source)

    def test_manifest_is_required_and_must_match_exactly(self):
        with self.assertRaisesRegex(ValueError, 'manifest is missing'):
            audit.verify_runtime(self.source)
        output = stage.stage(self.source, self.root / 'output')
        audit.verify_runtime(output)
        manifest = json.loads((output / 'manifest.json').read_text())
        manifest['platform'] = 'linux-arm64'
        (output / 'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'manifest_invalid'):
            audit.verify_runtime(output)

    def test_post_package_layout_rechecks_files_and_backend_architecture(self):
        layout = self.root / 'app'
        stage.stage(self.source, layout / 'resources/runtime')
        backend = layout / 'resources/backend/qrip-server/qrip-server.exe'
        backend.parent.mkdir(parents=True)
        data = bytearray(128)
        data[:2] = b'MZ'; data[60:64] = (64).to_bytes(4, 'little')
        data[64:70] = b'PE\x00\x00\x64\x86'
        backend.write_bytes(data)
        (layout / 'resources/app.asar').write_bytes(b'fixture renderer')
        self.enterContext(patch.object(audit, 'validate_audio', return_value={'standalone_probe': True}))
        audit.verify_layout(layout)
        private = layout / 'resources/runtime/session'
        private.write_bytes(b'synthetic')
        with self.assertRaises(ValueError):
            audit.verify_layout(layout)
        private.unlink()
        data[68:70] = b'\x64\xaa'
        backend.write_bytes(data)
        with self.assertRaisesRegex(ValueError, 'Windows x64 PE'):
            audit.verify_layout(layout)

    def test_corrupt_download_and_cache_fail_and_partial_is_removed(self):
        class Response(io.BytesIO):
            def geturl(self):
                return 'https://example.invalid/pinned'
        spec = {'url': 'https://example.invalid/pinned', 'size': 5, 'sha256': '0' * 64}
        target = self.root / 'input.tar'
        with patch.object(fetch.urllib.request, 'urlopen', return_value=Response(b'wrong')):
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                fetch.download(spec, target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix('.tar.partial').exists())
        target.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'Cached public input'):
            fetch.download(spec, target)

    def test_native_archive_rejects_extra_private_member(self):
        archive = self.root / 'input.tar'
        with tarfile.open(archive, 'w') as stream:
            for name, data in (('bin/wrapperd', self.binary), ('session', b'synthetic')):
                member = tarfile.TarInfo(name); member.size = len(data)
                stream.addfile(member, io.BytesIO(data))
        with self.assertRaisesRegex(ValueError, 'Unexpected public native'):
            fetch.extract_selected(archive, self.root / 'output', {'bin/wrapperd': 'bin/wrapperd'}, exact=True)

    def test_installer_traversal_duplicate_and_link_fail_before_extraction(self):
        for listing in ('Path = ../session', 'Path = C:/session',
                        'Path = resources\nSymbolic Link = /private',
                        'Path = resources\n\nPath = Resources'):
            with self.subTest(listing=listing), patch.object(audit, 'sevenzip', return_value='\nType = 7z\n----------\n' + listing) as command:
                with self.assertRaisesRegex(ValueError, 'Unsafe NSIS'):
                    audit.verify_installer(self.root / 'fixture.exe', '7za')
                command.assert_called_once()


if __name__ == '__main__':
    unittest.main()
