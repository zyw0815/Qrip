"""Exercise the split public archive and a legacy profile without a VM or network."""
from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import apple_runtime as runtime
from macos_runtime_rebuild import RebuildError


def digest(data):
    return hashlib.sha256(data).hexdigest()


class PublicRepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.resources = self.root / 'resources'
        self.resources.mkdir()
        binary = self.root / 'limactl'
        binary.write_bytes(b'not executed')
        self.rt = rt = runtime.AppleRuntime(env={'QRIP_DATA_DIR': str(self.root),
            'QRIP_RUNTIME_RESOURCES': str(self.resources), 'QRIP_LIMA_BINARY': str(binary)})
        self.public = {'bin/wrapperd': b'wrapper', 'bin/worker-launch': b'launcher',
            'bin/apple-music-worker': b'worker', 'ca-certificates.crt': b'-----BEGIN CERTIFICATE-----\n',
            'android-system/bin/load': b'bin', 'android-system/lib64/libsystem.so': b'lib'}
        stack.enter_context(patch.object(runtime.platform, 'system', return_value='Darwin'))
        stack.enter_context(patch.object(runtime.platform, 'machine', return_value='arm64'))
        stack.enter_context(patch('os.getuid', return_value=self.root.stat().st_uid, create=True))
        stack.enter_context(patch.object(runtime, 'RUNTIME_BINARIES',
            {'arm64-v8a': {k: digest(v) for k, v in self.public.items() if k.startswith('bin/')}}))
        stack.enter_context(patch.object(runtime, 'APPLE_PROFILES', {'arm64-v8a': {'profile': 'fixture',
            'android_system': {'bin/load': digest(b'bin'), 'lib64/libsystem.so': digest(b'lib')},
            'apple_libraries': {'example.so': digest(b'private')}}}))
        stack.enter_context(patch.object(runtime, 'RUNTIME_CA_SHA256', digest(self.public['ca-certificates.crt'])))
        self.network = stack.enter_context(patch.object(runtime, 'verified_download', side_effect=AssertionError('network')))
        self.catalog = stack.enter_context(patch.object(runtime, 'select_component', side_effect=AssertionError('catalog')))
        stack.enter_context(patch('shutil.disk_usage', return_value=SimpleNamespace(free=16 * 1024**3)))
        self.archive(self.public)
        rt.bundle_path.mkdir(parents=True)
        self.image = rt.bundle_path / 'base.img'
        self.image.write_bytes(b'old image')
        rt._image_spec = {**rt._image_spec, 'sha256': digest(b'old image')}
        rt.library_path.mkdir()
        self.private = rt.library_path / 'example.so'
        self.private.write_bytes(b'private')
        rt._platform_supported = lambda: True
        rt._probe = AsyncMock(return_value=False)
        self.cfg = rt._lima()
        self.record = rt._new_managed(self.cfg)
        self.vm = Path(self.cfg[1]) / self.cfg[2]
        self.vm.mkdir(parents=True)
        (self.vm / 'lima.yaml').write_text('Qrip managed runtime ' + self.record['owner'])
        rt._stamp_new_vm(self.record)
        self.account = self.vm / 'account-disk'
        self.account.write_bytes(b'owned')
        rt._command = AsyncMock(return_value=json.dumps({'name': self.cfg[2], 'status': 'Running'}))
        rt._check_boot_share = AsyncMock(return_value=True)
        rt._wait_guest_boot = AsyncMock()
        rt._wait_guest_ready = AsyncMock()

    def tearDown(self):
        self.network.assert_not_called()
        self.catalog.assert_not_called()
        self.assertEqual(self.account.read_bytes(), b'owned')

    def archive(self, files):
        archive = self.resources / 'runtime.tar.gz'
        manifest = {'format': 'qrip-apple-runtime', 'version': 1, 'platform': 'darwin-arm64',
            'files': {k: digest(v) for k, v in files.items()}}
        with tarfile.open(archive, 'w:gz') as tar:
            for name, contents in {**files, 'manifest.json': json.dumps(manifest).encode()}.items():
                info = tarfile.TarInfo(name)
                info.size = len(contents)
                tar.addfile(info, io.BytesIO(contents))
        (self.resources / 'manifest.json').write_text(json.dumps({'schema': 1, 'platform': 'darwin-arm64',
            'archive': archive.name, 'size': archive.stat().st_size, 'sha256': digest(archive.read_bytes())}))

    async def test_interrupted_bootstrap_repairs_only_public_files_and_keeps_verified_image(self):
        self.rt._probe.side_effect = [False, True]
        state = await self.rt.repair()
        self.assertEqual(state['state'], 'ready', state)
        self.assertEqual((self.rt.bundle_path / 'bin/wrapperd').read_bytes(), b'wrapper')
        self.assertEqual(self.image.read_bytes(), b'old image')
        self.assertEqual(self.private.read_bytes(), b'private')
        self.assertTrue(self.rt._managed_record(self.cfg)['bootstrap_complete'])
        self.assertFalse(any(c.args[0] in ('start', 'delete', 'stop') for c in self.rt._command.await_args_list))

    async def test_lost_public_directory_is_recovered_for_existing_unfinished_vm_without_image(self):
        shutil.rmtree(self.rt.bundle_path)
        self.rt._probe.side_effect = [False, True]
        self.assertEqual((await self.rt.prepare())['state'], 'ready')
        self.assertFalse(self.image.exists())

    async def test_stopped_interrupted_guest_gets_its_mount_back_before_start(self):
        shutil.rmtree(self.rt.bundle_path)
        async def command(*args, **kwargs):
            if args[0] == 'list':
                return json.dumps({'name': self.cfg[2], 'status': 'Stopped'})
            if args[0] == 'start':
                self.assertTrue((self.rt.bundle_path.parent / 'boot-assets/wrapperd').is_file())
            return ''
        self.rt._command.side_effect = command
        self.rt._probe.side_effect = [False, True]
        self.assertEqual((await self.rt.prepare())['state'], 'ready')
        self.assertFalse(self.image.exists())

    async def test_rebuild_preflight_repairs_bad_public_ca_but_never_fetches_missing_image(self):
        self.rt._write_managed({**self.record, 'bootstrap_complete': True})
        self.image.unlink()
        for name, content in self.public.items():
            target = self.rt.bundle_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'corrupt' if name == 'ca-certificates.crt' else content)
        self.rt._set('failed', 'runtime_guest_not_ready')
        self.assertIn('rebuild_id', await self.rt._rebuilder.inspect())
        self.assertEqual((self.rt.bundle_path / 'ca-certificates.crt').read_bytes(), self.public['ca-certificates.crt'])
        self.assertEqual(self.rt._state['state'], 'failed')
        self.assertFalse(self.image.exists())

    async def test_missing_private_library_blocks_confirmation_even_without_a_cached_image(self):
        self.rt._write_managed({**self.record, 'bootstrap_complete': True})
        self.image.unlink()
        self.private.unlink()
        self.rt._set('failed', 'runtime_guest_not_ready')
        with self.assertRaisesRegex(RebuildError, 'inputs_invalid'):
            await self.rt._rebuilder.inspect()
        self.rt._command.assert_not_awaited()

    async def test_package_lost_after_offer_prevents_download_and_shutdown(self):
        self.rt._write_managed({**self.record, 'bootstrap_complete': True})
        self.image.unlink()
        self.rt._set('failed', 'runtime_guest_not_ready')
        offer = await self.rt._rebuilder.inspect()
        self.private.unlink()
        await self.rt._rebuilder.begin(offer['rebuild_id'], confirmed=True)
        await self.rt._prepare_task
        self.assertEqual(self.rt._state['code'], 'runtime_rebuild_inputs_invalid')
        self.rt._command.assert_not_awaited()

    async def test_lost_user_package_never_triggers_repair_of_healthy_public_assets(self):
        self.private.unlink()
        runtime.import_bundle(runtime.bundled_archive(self.resources), self.rt.bundle_path)
        with patch.object(runtime, 'bundled_archive', side_effect=AssertionError('unneeded reimport')) as archive:
            state = await self.rt.prepare()
            self.assertEqual(state['code'], 'apple_package_required')
            archive.assert_not_called()

    async def test_bad_publisher_input_does_not_overwrite_old_cache(self):
        self.archive({**self.public, 'bin/wrapperd': b'bad-pinned-worker'})
        state = await self.rt.repair()
        self.assertEqual(state['state'], 'failed')
        self.assertFalse((self.rt.bundle_path / 'bin/wrapperd').exists())
        self.assertEqual(self.image.read_bytes(), b'old image')
        self.assertEqual(self.private.read_bytes(), b'private')
