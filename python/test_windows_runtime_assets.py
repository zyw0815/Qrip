"""Public packaging allowlist and guest install boundaries, using fixtures only."""
import hashlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import windows_runtime_assets as assets

spec = importlib.util.spec_from_file_location('windows_staging', Path(__file__).resolve().parents[1] / 'scripts/stage-windows-apple-runtime.py')
staging = importlib.util.module_from_spec(spec)
spec.loader.exec_module(staging)


class WindowsAssetTests(unittest.TestCase):
    def test_documented_pins_match_the_runtime_and_packaging_contract(self):
        from windows_system import WSL, ROOTFS
        pins = json.loads((Path(__file__).resolve().parents[1] / 'scripts/windows-runtime-pins.json').read_text(encoding='utf-8'))
        self.assertEqual(pins['wrapper']['built_binaries_sha256'], assets.BINARIES)
        self.assertEqual(pins['wrapper']['ca_certificates_sha256'], assets.CA_SHA256)
        for name in ('url', 'sha256', 'version'):
            self.assertEqual(pins['wsl'][name], WSL[name])
        for name in ('url', 'sha256', 'size'):
            self.assertEqual(pins['rootfs'][name], ROOTFS[name])

    def test_stage_rejects_private_or_extra_files_and_preserves_previous_output(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve(); source = root / 'source'; source.mkdir()
            (source / 'fixture').write_bytes(b'public fixture')
            expected = {'fixture': hashlib.sha256(b'public fixture').hexdigest()}
            output = root / 'output'; output.mkdir(); (output / 'keep').write_bytes(b'previous verified stage')
            (source / 'session').write_bytes(b'synthetic secret, not an account')
            with patch.object(staging, 'expected_assets', return_value=expected), patch.object(assets, 'expected_assets', return_value=expected):
                with self.assertRaisesRegex(ValueError, 'exactly the pinned public'):
                    staging.stage(source, output)
                self.assertEqual((output / 'keep').read_bytes(), b'previous verified stage')
                (source / 'session').unlink()
                staging.stage(source, output)
            self.assertEqual({p.name for p in output.iterdir()}, {'fixture', 'manifest.json'})
            self.assertEqual(json.loads((output / 'manifest.json').read_text())['files'], expected)

    def test_tampered_public_binary_is_not_published(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve(); (root / 'tool').write_bytes(b'changed binary')
            with self.assertRaisesRegex(ValueError, 'bundled_runtime_invalid'):
                assets.verified_files(root, {'tool': '0' * 64})

    def test_guest_install_accepts_only_owned_stage_and_preserves_session_tree(self):
        for stage in ('/', '/var/lib/qrip-wrapper', '/opt/qrip-stage.x/../../data', '/opt/qrip-stage.x;echo bad'):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                assets.guest_install_script(stage, 'a' * 64, 18080)
        script = assets.guest_install_script('/opt/qrip-stage.ABC123', 'a' * 64, 18080).decode()
        self.assertIn('qrip-managed-owner', script)
        self.assertIn('WRAPPER_HOST=127.0.0.1', script)
        self.assertIn('StandardOutput=null', script)
        self.assertIn('StandardError=journal', script)  # fixed native auth events; raw worker stderr remains null (#122)
        self.assertNotIn('rm -r /var/lib', script)
        self.assertNotIn('cp -R "$stage/rootfs/data"', script)
        self.assertNotIn('WRAPPER_PASSWORD', script)


if __name__ == '__main__':
    unittest.main()


class ReviewedWorkerTests(unittest.TestCase):
    def test_public_worker_archive_and_corresponding_patch_match_the_runtime_pins(self):
        import tarfile
        root = Path(__file__).resolve().parents[1]
        expected = {name: value for name, value in assets.expected_assets().items() if not name.startswith('android-system/')}
        archive = root / 'vendor/windows-native/wrapper-x86_64-c87379d.tar.xz'
        pins = json.loads((root / 'scripts/windows-runtime-pins.json').read_text())
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), pins['public_inputs']['native']['sha256'])
        self.assertEqual(archive.stat().st_size, pins['public_inputs']['native']['size'])
        with tarfile.open(archive) as source:
            members = source.getmembers()
            self.assertEqual({m.name for m in members}, set(expected))
            self.assertEqual(len(members), len(expected))
            for member in members:
                self.assertTrue(member.isfile())
                data = source.extractfile(member).read()
                self.assertEqual(hashlib.sha256(data).hexdigest(), expected[member.name])
                if member.name == 'bin/apple-music-worker':
                    self.assertEqual(data[:6], b'\x7fELF\x02\x01')
                    self.assertEqual(int.from_bytes(data[18:20], 'little'), 62)
                    self.assertIn(b'session_validation_api_request_failed', data)
                    self.assertIn(b'session_validation_music_json_invalid', data)
                    self.assertNotIn(b'/home/yiweizhang', data)
                elif member.name in ('notices/BUILD_PROVENANCE.json', 'notices/session-validation.patch'):
                    # Windows checkout may use CRLF; the pinned archive is canonical LF.
                    checkout = (root / 'vendor/windows-native' / Path(member.name).name).read_bytes()
                    self.assertEqual(data, checkout.replace(b'\r\n', b'\n'))
