"""Slow initial boot, stable shared roots and owned-only remount recovery (#131)."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import apple_runtime as a


def sha(value): return hashlib.sha256(value).hexdigest()


class BootAssetsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve(); self.bundle = self.root/'bundle'; self.libs = self.root/'libraries'; self.output = self.root/'boot-assets'
        self.inputs = {'bin/wrapperd': b'fixture-daemon', 'bin/worker-launch': b'fixture-launcher',
            'bin/apple-music-worker': b'fixture-worker', 'base.img': b'fixture-base',
            'android-system/bin/linker64': b'fixture-linker', 'android-system/lib64/libc.so': b'fixture-libc',
            'ca-certificates.crt': b'-----BEGIN CERTIFICATE-----\nsynthetic\n'}
        for name, value in self.inputs.items():
            p = self.bundle/name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(value)
        self.libs.mkdir(); (self.libs/'libfixture.so').write_bytes(b'fixture-library')
        self.profile = {'profile': 'synthetic-profile', 'android_system': {n.removeprefix('android-system/'):sha(v) for n,v in self.inputs.items() if n.startswith('android-system/')},
            'apple_libraries': {'libfixture.so': sha(b'fixture-library')}}
        for name, value in [('APPLE_PROFILES', {'arm64-v8a': self.profile}), ('RUNTIME_BINARIES', {'arm64-v8a': {n:sha(v) for n,v in self.inputs.items() if n.startswith('bin/')}}),
                ('BASE_IMAGES', {'arm64-v8a':sha(self.inputs['base.img'])}), ('RUNTIME_CA_SHA256', sha(self.inputs['ca-certificates.crt']))]:
            p = patch.object(a, name, value); p.start(); self.addCleanup(p.stop)
        p = patch.object(a.platform, 'machine', return_value='arm64'); p.start(); self.addCleanup(p.stop)

    def assemble(self): return a.assemble_boot_assets(self.bundle, self.libs, self.output)

    def test_retry_keeps_the_shared_root_and_nested_directory_identity(self):
        self.assemble()
        names = ['.', 'rootfs', 'rootfs/system', 'rootfs/system/lib64']
        before = {n:(self.output/n).stat().st_ino for n in names}
        self.assemble()
        self.assertEqual(before, {n:(self.output/n).stat().st_ino for n in names})
        self.assertEqual((self.output/'wrapperd').read_bytes(), self.inputs['bin/wrapperd'])

    def test_replacing_a_damaged_public_file_does_not_replace_the_shared_root(self):
        self.assemble(); identity = self.output.stat().st_ino
        (self.output/'wrapperd').write_bytes(b'damaged')
        self.assemble()
        self.assertEqual(self.output.stat().st_ino, identity)
        self.assertEqual((self.output/'wrapperd').read_bytes(), self.inputs['bin/wrapperd'])

    def test_unknown_files_are_not_deleted_by_retry(self):
        self.assemble(); unknown = self.output/'unknown.keep'; unknown.write_text('preserve')
        with self.assertRaises(ValueError): self.assemble()
        self.assertEqual(unknown.read_text(), 'preserve')

    def test_roots_or_nested_entries_flagged_as_links_are_rejected_before_publish(self):
        self.assemble()
        original = Path.is_symlink
        for name in ('.', 'rootfs', 'wrapperd'):
            with self.subTest(name=name):
                target = self.output/name
                with patch.object(Path, 'is_symlink', lambda path: path == target or original(path)):
                    with self.assertRaisesRegex(ValueError, 'runtime_boot_assets_invalid'): self.assemble()
                self.assertEqual((self.output/'wrapperd').read_bytes(), self.inputs['bin/wrapperd'])

    def test_share_checker_reads_real_files_and_detects_missing_or_damaged_content(self):
        import contextlib
        import io
        from macos_runtime_support import share_script
        self.assemble()
        script = share_script(self.output).decode().replace("Path('/mnt/qrip-runtime')", 'Path(' + repr(str(self.output)) + ')')
        def check():
            out = io.StringIO()
            with contextlib.redirect_stdout(out): exec(compile(script, '<guest-share-check>', 'exec'), {})
            return out.getvalue().strip()
        self.assertEqual(check(), 'matched')
        (self.output/'wrapperd').write_bytes(b'damaged')
        self.assertEqual(check(), 'mismatch')
        (self.output/'wrapperd').unlink()
        self.assertEqual(check(), 'missing')


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve(); binary = self.root/'limactl'; binary.write_text('fixture')
        self.runtime = a.AppleRuntime(env={'QRIP_DATA_DIR': str(self.root), 'QRIP_LIMA_BINARY': str(binary), 'QRIP_LIMA_HOME': str(self.root/'lima')})
        self.runtime._platform_supported = lambda: True
        self.runtime.bundle_path.mkdir(parents=True)
        config = self.runtime._lima(); self.record = self.runtime._new_managed(config)
        self.vm = Path(config[1])/config[2]; self.vm.mkdir(parents=True)
        (self.vm/'lima.yaml').write_text(json.dumps({'message':'Qrip managed runtime '+self.record['owner']}))
        self.runtime._stamp_new_vm(self.record)
        self.installed = False; self.events = []
        async def command(*args, **kwargs):
            self.events.append(args)
            if args[0]=='list': return json.dumps({'name':'wrapper','status':'Running'})
            if kwargs.get('stage')=='share_check': return 'missing' if self.events.count(('stop','wrapper')) == 0 else 'matched'
            if args[:4]==('shell','wrapper','sh','-s') and kwargs.get('input') != __import__('macos_runtime_support').BOOT_WAIT: self.installed=True
            return ''
        self.runtime._command=AsyncMock(side_effect=command)
        self.runtime._probe=AsyncMock(side_effect=lambda:self.installed)

    def assembler(self, *_):
        assets = self.runtime.bundle_path.parent/'boot-assets'; assets.mkdir(exist_ok=True)
        for name in ['wrapperd', 'worker-launch']: (assets/name).write_bytes(b'fixture')
        return {'architecture':'arm64-v8a','linux_architecture':'aarch64'}

    async def test_unfinished_owned_vm_recovers_stale_share_once_and_preserves_account(self):
        account=self.vm/'account.keep'; account.write_text('preserve')
        with patch.object(a,'assemble_boot_assets',side_effect=self.assembler):
            result=await self.runtime.prepare()
        self.assertEqual(result['state'],'ready')
        self.assertEqual(self.events.count(('stop','wrapper')),1)
        self.assertEqual(account.read_text(),'preserve')
        self.assertTrue(self.runtime._managed_record(self.runtime._lima())['bootstrap_complete'])
        starts = [call for call in self.runtime._command.call_args_list if call.args[0] == 'start']
        self.assertEqual(len(starts), 1)
        self.assertIn('--timeout=20m', starts[0].args)
        self.assertEqual(starts[0].kwargs['timeout'], 1230)

    async def test_external_same_name_vm_is_never_restarted_or_bootstrapped(self):
        (self.vm/'.qrip-managed-owner').write_text('b'*64)
        self.runtime._probe=AsyncMock(side_effect=[False,True])
        with patch.object(a,'assemble_boot_assets',side_effect=AssertionError('foreign environment')):
            await self.runtime.prepare()
        self.assertFalse(any(args[0] in ('stop','start') for args in self.events))
        self.assertFalse(self.installed)


    async def test_valid_share_needs_no_vm_restart(self):
        self.runtime._check_boot_share = AsyncMock(return_value=True)
        with patch.object(a, 'assemble_boot_assets', side_effect=self.assembler):
            self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        self.assertFalse(any(args[0] in ('stop', 'start') for args in self.events))

    async def test_failed_second_share_check_stops_after_one_recovery(self):
        self.runtime._check_boot_share = AsyncMock(return_value=False)
        with patch.object(a, 'assemble_boot_assets', side_effect=self.assembler):
            self.assertEqual((await self.runtime.prepare())['code'], 'runtime_shared_assets_failed')
        self.assertEqual(self.events.count(('stop', 'wrapper')), 1)
        self.assertFalse(self.installed)
        self.assertFalse(self.runtime._managed_record(self.runtime._lima())['bootstrap_complete'])

    async def test_changed_owner_before_recovery_never_stops_the_guest(self):
        async def changed(_instance):
            (self.vm/'.qrip-managed-owner').write_text('c'*64)
            return False
        self.runtime._check_boot_share = changed
        with patch.object(a, 'assemble_boot_assets', side_effect=self.assembler):
            self.assertEqual((await self.runtime.prepare())['state'], 'failed')
        self.assertFalse(any(args[0] in ('stop', 'start') for args in self.events))
        self.assertFalse(self.installed)

    async def test_slow_guest_initialization_is_bounded_and_never_restarts_for_a_timeout(self):
        self.runtime._wait_guest_boot = AsyncMock(side_effect=asyncio.TimeoutError())
        with patch.object(a, 'assemble_boot_assets', side_effect=self.assembler):
            # Set the same stage the real waiting method sets before its command.
            async def waiting(_):
                self.runtime._macos_setup['stage'] = 'guest_boot'
                raise asyncio.TimeoutError()
            self.runtime._wait_guest_boot.side_effect = waiting
            self.assertEqual((await self.runtime.prepare())['code'], 'runtime_guest_boot_incomplete')
        self.assertFalse(any(args[0] in ('stop', 'start') for args in self.events))
        self.assertFalse(self.installed)

    async def test_cancelled_guest_wait_does_not_bootstrap_or_mark_completion(self):
        self.runtime._wait_guest_boot = AsyncMock(side_effect=asyncio.CancelledError())
        with patch.object(a, 'assemble_boot_assets', side_effect=self.assembler):
            with self.assertRaises(asyncio.CancelledError): await self.runtime.prepare()
        self.assertFalse(self.installed)
        self.assertFalse(self.runtime._managed_record(self.runtime._lima())['bootstrap_complete'])
        self.assertFalse(any(args[0] in ('stop', 'start') for args in self.events))

    async def test_owner_change_after_stop_never_starts_or_installs(self):
        previous = self.runtime._command.side_effect
        async def command(*args, **kwargs):
            result = await previous(*args, **kwargs)
            if args[0] == 'stop': (self.vm/'.qrip-managed-owner').write_text('d'*64)
            return result
        self.runtime._command.side_effect = command
        with patch.object(a, 'assemble_boot_assets', side_effect=self.assembler):
            self.assertEqual((await self.runtime.prepare())['code'], 'runtime_ownership_failed')
        self.assertEqual(self.events.count(('stop', 'wrapper')), 1)
        self.assertFalse(any(args[0] == 'start' for args in self.events))
        self.assertFalse(self.installed)

    async def test_process_timeout_kills_child_and_records_only_fixed_fields(self):
        from unittest.mock import Mock
        process = Mock(returncode=None)
        process.communicate = AsyncMock(side_effect=asyncio.TimeoutError())
        process.wait = AsyncMock(return_value=-9)
        # This test exercises child cleanup, not macOS socket-home shortening.
        with patch.object(a.platform, 'system', return_value='Linux'), patch.object(asyncio, 'create_subprocess_exec', AsyncMock(return_value=process)):
            with self.assertRaises(asyncio.TimeoutError):
                await a.AppleRuntime._command(self.runtime, 'shell', 'wrapper', stage='guest_boot')
        process.kill.assert_called_once(); process.wait.assert_awaited_once()
        self.assertEqual(self.runtime._macos_setup['command'], {'stage':'guest_boot', 'state':'timeout'})


class DiagnosticTests(unittest.TestCase):
    def test_diagnostics_filter_raw_output_and_untrusted_types(self):
        from macos_runtime_support import sanitize, failure_reason
        raw = {'stage':'share_check', 'share':'missing', 'recovery':'restarted', 'path':'private-secret',
            'command':{'stage':'guest_install','state':'failed','exit_code':1,'reason':'permission','stderr':'private-secret'},
            'failures':[{'stage':'vm_start','state':'timeout','token':'private-secret'}]*8}
        result = sanitize(raw)
        self.assertEqual(result['share'], 'missing'); self.assertEqual(len(result['failures']),4)
        self.assertNotIn('private-secret', json.dumps(result))
        self.assertEqual(sanitize({'stage':{},'share':[], 'command':{'stage':True,'state':[]}}), {})
        self.assertEqual(failure_reason(b'Permission denied: private-secret'), 'permission')
        self.assertEqual(failure_reason(b'Unknown private-secret'), 'other')
