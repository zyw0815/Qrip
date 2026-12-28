"""Offline Mac build-input integrity gates; do not launch a VM or read accounts."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inputs = load('test_mac_public_inputs', 'fetch-macos-apple-runtime.py')
bundler = load('test_mac_public_bundler', 'apple-runtime-bundle.py')
staging = load('test_mac_public_staging', 'stage-apple-runtime.py')


class Reply(io.BytesIO):
    def geturl(self):
        return 'https://example.invalid/component'


class MacPublicInputsTests(unittest.TestCase):
    def spec(self, content=b'public'):
        return {'url': 'https://example.invalid/component', 'size': len(content),
                'sha256': hashlib.sha256(content).hexdigest()}

    def test_download_validates_before_publishing_and_reuses_verified_cache(self):
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve() / 'download'
            with patch.object(inputs.urllib.request, 'urlopen', return_value=Reply(b'public')) as network:
                inputs.download(self.spec(), path)
                inputs.download(self.spec(), path)
            self.assertEqual(network.call_count, 1)
            self.assertEqual(path.read_bytes(), b'public')

    def test_bad_cache_is_not_replaced_or_used(self):
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve() / 'download'
            path.write_bytes(b'tamper')
            with patch.object(inputs.urllib.request, 'urlopen') as network:
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    inputs.download(self.spec(), path)
            network.assert_not_called()
            self.assertEqual(path.read_bytes(), b'tamper')

    def test_http_unpinned_and_invalid_size_inputs_are_rejected(self):
        for change in ({'url': 'http://example.invalid'}, {'sha256': 'unknown'}, {'size': -1}, {'size': True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                inputs.download({**self.spec(), **change}, Path('must-not-be-created'))

    def test_completed_hash_mismatch_is_not_retried_or_published(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(inputs.urllib.request, 'urlopen', return_value=Reply(b'broken')) as network:
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    inputs.download(self.spec(), root / 'out')
            self.assertEqual(network.call_count, 1)
            self.assertEqual(list(root.iterdir()), [])

    def test_truncated_transport_retries_with_a_fresh_file_then_verifies(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(inputs.urllib.request, 'urlopen', side_effect=[Reply(b'pub'), Reply(b'public')]) as network, \
                 patch.object(inputs.time, 'sleep'):
                inputs.download(self.spec(), root / 'out')
            self.assertEqual(network.call_count, 2)
            self.assertEqual((root / 'out').read_bytes(), b'public')
            self.assertEqual([p.name for p in root.iterdir()], ['out'])

    def test_retries_are_bounded_and_partial_files_are_removed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(inputs.urllib.request, 'urlopen', side_effect=[Reply(b'p') for _ in range(3)]) as network, \
                 patch.object(inputs.time, 'sleep'):
                with self.assertRaises(inputs.urllib.error.URLError):
                    inputs.download(self.spec(), root / 'out')
            self.assertEqual(network.call_count, 3)
            self.assertEqual(list(root.iterdir()), [])

    def test_oversized_or_insecure_redirect_inputs_do_not_publish(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            reply = Reply(b'public-extra')
            with patch.object(inputs.urllib.request, 'urlopen', return_value=reply):
                with self.assertRaisesRegex(ValueError, 'Oversized'):
                    inputs.download(self.spec(), root / 'out')
            reply = Reply(b'public')
            reply.geturl = lambda: 'http://example.invalid/insecure'
            with patch.object(inputs.urllib.request, 'urlopen', return_value=reply):
                with self.assertRaisesRegex(ValueError, 'Insecure'):
                    inputs.download(self.spec(), root / 'out')
            self.assertFalse((root / 'out').exists())

    def archive(self, root, rows):
        path = root / 'input.tar'
        with tarfile.open(path, 'w') as output:
            for name, data, kind in rows:
                member = tarfile.TarInfo(name)
                if kind == 'link':
                    member.type = tarfile.SYMTYPE
                    member.linkname = '/private/account'
                    output.addfile(member)
                else:
                    member.size = len(data)
                    output.addfile(member, io.BytesIO(data))
        return path

    def test_archive_only_publishes_pinned_regular_members(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = self.archive(root, [('upstream/ca', b'public', 'file'), ('upstream/not-selected', b'ignored', 'file')])
            inputs.extract_selected(archive, root / 'out', {'upstream/ca': 'ca'}, {'ca': self.spec()['sha256']})
            self.assertEqual([p.name for p in (root / 'out').iterdir()], ['ca'])

    def test_native_extra_missing_duplicate_symlink_and_tampered_members_are_rejected(self):
        for rows in ([('ca', b'public', 'file'), ('accounts/session', b'private', 'file')], [],
                     [('ca', b'public', 'file'), ('ca', b'public', 'file')], [('ca', b'', 'link')], [('ca', b'tamper', 'file')]):
            with self.subTest(rows=rows), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                archive = self.archive(root, rows)
                with self.assertRaises(ValueError):
                    inputs.extract_selected(archive, root / 'out', {'ca': 'ca'}, {'ca': self.spec()['sha256']}, exact=True)

    def test_wrong_native_architecture_is_rejected_even_with_a_matching_hash(self):
        for machine in (62, 183):
            with TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                data = b'\x7fELF\x02\x01' + b'\0' * 12 + struct.pack('<H', machine)
                archive = self.archive(root, [('bin/worker', data, 'file')])
                if machine == 183:
                    inputs.extract_selected(archive, root / 'out', {'bin/worker': 'bin/worker'}, {'bin/worker': hashlib.sha256(data).hexdigest()}, exact=True)
                else:
                    with self.assertRaisesRegex(ValueError, 'ARM64'):
                        inputs.extract_selected(archive, root / 'out', {'bin/worker': 'bin/worker'}, {'bin/worker': hashlib.sha256(data).hexdigest()}, exact=True)

    def test_pinned_sha512_is_independently_checked(self):
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve() / 'file'
            path.write_bytes(b'public')
            with self.assertRaisesRegex(ValueError, 'SHA512'):
                inputs.checked_file(path, {**self.spec(), 'sha512': '0' * 128})

    def test_bundle_is_byte_reproducible_independent_of_mtime_and_output_name(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            files = {'bin/worker': b'binary', 'base.img': b'pristine', 'android-system/lib.so': b'system',
                     'ca-certificates.crt': b'public', 'THIRD_PARTY_NOTICES.md': b'license', 'android-system/NOTICE.txt': b'notice'}
            for name, data in files.items():
                path = root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
            digest = lambda name: hashlib.sha256(files[name]).hexdigest()
            with patch.object(bundler, 'RUNTIME_BINARIES', {'arm64-v8a': {'bin/worker': digest('bin/worker')}}), \
                 patch.object(bundler, 'BASE_IMAGES', {'arm64-v8a': digest('base.img')}), \
                 patch.object(bundler, 'APPLE_PROFILES', {'arm64-v8a': {'android_system': {'lib.so': digest('android-system/lib.so')}}}):
                bundler.bundle(root, root / 'one.tar.gz')
                for name in files:
                    os.utime(root / name, (100, 100))
                bundler.bundle(root, root / 'two.tar.gz')
            with tarfile.open(root / 'one.tar.gz') as archive:
                self.assertNotIn('base.img', archive.getnames())
                self.assertNotIn('base.img', json.load(archive.extractfile('manifest.json'))['files'])
            self.assertEqual((root / 'one.tar.gz').read_bytes(), (root / 'two.tar.gz').read_bytes())

    def test_ci_keeps_strict_mac_staging_and_audio_fixture_gate(self):
        workflow = (ROOT / '.github/workflows/build.yml').read_text()
        mac = workflow.split('  build-macos:')[1].split('  build-windows:')[0]
        self.assertIn('python scripts/stage-apple-runtime.py', mac)
        self.assertIn('Required audio fixtures must use the pinned tools', mac)
        self.assertNotIn('continue-on-error', mac)

    def test_partial_runtime_override_fails_instead_of_ignoring_bad_configuration(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith('QRIP_')}
        env['QRIP_APPLE_RUNTIME_BUNDLE_URL'] = 'https://example.invalid/runtime'
        with patch.dict(os.environ, env, clear=True), patch.object(staging.platform, 'system', return_value='Darwin'), \
             patch.object(staging.platform, 'machine', return_value='arm64'), patch.object(staging.sys, 'argv', ['stage']), \
             patch.object(staging, 'download') as download, self.assertRaises(SystemExit) as error:
            staging.main()
        self.assertEqual(error.exception.code, 2)
        download.assert_not_called()

    def test_default_stage_assembles_public_inputs_without_repository_variables(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith('QRIP_')}
        assembler = SimpleNamespace(fetch_and_bundle=unittest.mock.Mock())
        with patch.dict(os.environ, env, clear=True), patch.object(staging.platform, 'system', return_value='Darwin'), \
             patch.object(staging.platform, 'machine', return_value='arm64'), patch.object(staging.sys, 'argv', ['stage']), \
             patch.object(staging.importlib.util, 'module_from_spec', return_value=assembler), \
             patch.object(staging.importlib.util, 'spec_from_file_location', return_value=SimpleNamespace(loader=SimpleNamespace(exec_module=lambda module: None))), \
             patch.object(staging, 'download') as download, patch.object(staging, 'stage', return_value={}) as stage:
            self.assertEqual(staging.main(), 0)
        assembler.fetch_and_bundle.assert_called_once()
        download.assert_called_once()
        self.assertEqual(download.call_args.args[0], staging.LIMA_URL)
        stage.assert_called_once()

    def test_bad_public_input_preserves_previous_complete_bundle(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            output = root / 'runtime.tar.gz'
            output.write_bytes(b'previous-complete-bundle')
            with patch.object(inputs, 'checked_file', side_effect=ValueError('checksum mismatch')):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    inputs.fetch_and_bundle(root / 'cache', output)
            self.assertEqual(output.read_bytes(), b'previous-complete-bundle')


if __name__ == '__main__':
    unittest.main()
