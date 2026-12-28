import asyncio
import hashlib
import io
import json
import platform
import tarfile
import tempfile
import threading
import unittest
import httpx
from pathlib import Path
from unittest.mock import AsyncMock, patch

from apple_runtime import AppleRuntime, bundled_archive, guest_bootstrap, import_bundle, loopback_url, verify_apple_package


class RuntimeUrlTests(unittest.TestCase):
    def test_loopback_only_and_explicit_port(self):
        for value in ("http://127.0.0.1:18080", "http://localhost:18080/", "http://[::1]:18080"):
            self.assertEqual(loopback_url(value), value.rstrip("/"))
        for value in ("https://127.0.0.1:18080", "http://remote.invalid:18080", "http://127.0.0.1", "http://127.0.0.1:18080/path", "http://user:password@127.0.0.1:18080", "http://127.0.0.1:18080?token=bad", "http://127.0.0.1:18080#x", "http://127.0.0.1.evil.invalid:18080"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                loopback_url(value)


class RuntimeProbeTests(unittest.IsolatedAsyncioTestCase):
    INFO = {'version': '1.0.0', 'protocol_version': 1, 'architecture': 'arm64-v8a',
        'profile': 'apple-music-1109-arm64-v8a', 'context_supported': True,
        'context_format': 'temari', 'decryption': 'client_side'}

    async def probe(self, payload, *, status=200, info=None, prepare=False):
        calls = []
        def request(req):
            calls.append((req.method, req.url.path))
            self.assertNotIn('authorization', req.headers); self.assertNotIn('cookie', req.headers)
            if req.url.path == '/info': return httpx.Response(200, json=self.INFO if info is None else info)
            self.assertEqual(req.url.path, '/session')
            return httpx.Response(status, json=payload)
        client = httpx.AsyncClient
        with tempfile.TemporaryDirectory() as temporary, patch('apple_runtime.httpx.AsyncClient',
                side_effect=lambda **kwargs: client(transport=httpx.MockTransport(request), **kwargs)):
            runtime = AppleRuntime(env={'QRIP_DATA_DIR': temporary, 'QRIP_WRAPPER_URL': 'http://127.0.0.1:18104'})
            result = await runtime.prepare() if prepare else await runtime._probe()
        return result, calls

    async def test_logged_out_authenticated_and_expired_prove_worker_without_authenticating(self):
        for state in ('logged_out', 'authenticated', 'expired'):
            with self.subTest(state=state):
                result, calls = await self.probe({'state': state, 'storefront': '', 'operations': 0})
                self.assertTrue(result)
                self.assertEqual(calls, [('GET', '/info'), ('GET', '/session')])

    async def test_static_info_with_native_500_never_becomes_ready(self):
        result, calls = await self.probe({'error': {'code': 'worker_spawn_failed'}}, status=500)
        self.assertFalse(result)
        self.assertEqual(calls, [('GET', '/info'), ('GET', '/session')])
        result, _ = await self.probe({'error': {'code': 'worker_spawn_failed'}}, status=500, prepare=True)
        self.assertNotEqual(result['state'], 'ready')

    async def test_unknown_and_malformed_session_schema_are_not_healthy(self):
        for payload in ({'state': 'future_state', 'storefront': ''}, {'state': 'logged_out'},
                        {'state': 'authenticated', 'storefront': {}}, {'state': [], 'storefront': ''},
                        {'state': 'logged_out', 'storefront': '', 'operations': True}, [], None):
            with self.subTest(payload=payload):
                self.assertFalse((await self.probe(payload))[0])

    async def test_unknown_info_is_rejected_before_any_session_request(self):
        result, calls = await self.probe({'state': 'logged_out', 'storefront': ''}, info={'version': 'not-wrapper'})
        self.assertFalse(result)
        self.assertEqual(calls, [('GET', '/info')])

    async def test_busy_preserves_only_an_existing_native_handshake(self):
        statuses = [503, 200, 503, 500, 503]
        def request(req):
            if req.url.path == '/info':
                return httpx.Response(200, json=self.INFO)
            status = statuses.pop(0)
            return httpx.Response(status, json={'state': 'logged_out', 'storefront': '', 'operations': 0}
                if status == 200 else {'error': {'code': 'worker_busy' if status == 503 else 'worker_spawn_failed',
                    'retryable': True, 'restart_required': False}})
        client = httpx.AsyncClient
        with tempfile.TemporaryDirectory() as temporary, patch('apple_runtime.httpx.AsyncClient',
                side_effect=lambda **kwargs: client(transport=httpx.MockTransport(request), **kwargs)):
            runtime = AppleRuntime(env={'QRIP_DATA_DIR': temporary})
            self.assertFalse(await runtime._probe(), 'busy static metadata cannot prove native readiness')
            self.assertTrue(await runtime._probe())
            self.assertTrue(await runtime._probe(), '2FA must not erase a proven native handshake')
            self.assertFalse(await runtime._probe(), 'a native failure must still fail the probe')
            self.assertFalse(await runtime._probe(), 'failure invalidates the earlier native readiness')


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.archive = self.root / "bundle.tar.gz"
        self.destination = self.root / "installed"

    def tearDown(self):
        self.temp.cleanup()

    def bundle(self, *, files=None, manifest=None, extra=None):
        files = {"rootfs/test.dat": b"runtime fixture"} if files is None else files
        manifest = manifest or {"format": "qrip-apple-runtime", "version": 1,
            "platform": f"{platform.system().lower()}-{platform.machine().lower()}",
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}
        with tarfile.open(self.archive, "w:gz") as tar:
            data = json.dumps(manifest).encode()
            info = tarfile.TarInfo("manifest.json"); info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
            for name, data in files.items():
                info = tarfile.TarInfo(name); info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            if extra:
                tar.addfile(extra)

    def test_verified_data_is_installed_without_executable_mode(self):
        self.bundle()
        result = import_bundle(self.archive, self.destination)
        self.assertEqual(result["files"], 1)
        self.assertEqual((self.destination / "rootfs/test.dat").read_bytes(), b"runtime fixture")
        if platform.system() != "Windows":
            self.assertEqual((self.destination / "rootfs/test.dat").stat().st_mode & 0o777, 0o600)

    def test_bad_hash_preserves_previous_install(self):
        self.destination.mkdir()
        (self.destination / "old").write_text("preserve")
        self.bundle(manifest={"format": "qrip-apple-runtime", "version": 1,
            "platform": f"{platform.system().lower()}-{platform.machine().lower()}",
            "files": {"rootfs/test.dat": "0" * 64}})
        with self.assertRaisesRegex(ValueError, "hash_mismatch"):
            import_bundle(self.archive, self.destination)
        self.assertEqual((self.destination / "old").read_text(), "preserve")

    def test_no_traversal_links_devices_or_private_state(self):
        for name in ("../escape", "/absolute", "rootfs/../../escape", "rootfs\\escape", "C:/escape", "rootfs/session/token", ".env", "credentials.toml"):
            with self.subTest(name=name):
                self.bundle(files={name: b"bad"})
                with self.assertRaises(ValueError):
                    import_bundle(self.archive, self.destination)
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind):
                info = tarfile.TarInfo("bad"); info.type = kind; info.linkname = "../../escape"
                self.bundle(extra=info)
                with self.assertRaises(ValueError):
                    import_bundle(self.archive, self.destination)
        self.assertFalse((self.root / "escape").exists())

    def test_manifest_must_cover_exactly_all_files_and_match_platform(self):
        for override in ({"files": {}}, {"files": {"missing": "0" * 64}}, {"platform": "different-platform"}, {"format": "random"}, {"version": 2}):
            manifest = {"format": "qrip-apple-runtime", "version": 1,
                "platform": f"{platform.system().lower()}-{platform.machine().lower()}",
                "files": {"rootfs/test.dat": hashlib.sha256(b"runtime fixture").hexdigest()}}
            manifest.update(override)
            self.bundle(manifest=manifest)
            with self.subTest(override=override), self.assertRaises(ValueError):
                import_bundle(self.archive, self.destination)

    def test_duplicate_names_and_expansion_limits_are_rejected(self):
        self.bundle(extra=tarfile.TarInfo("rootfs/test.dat"))
        with self.assertRaises(ValueError):
            import_bundle(self.archive, self.destination)
        self.bundle()
        with patch("apple_runtime.MAX_IMPORT_BYTES", 32), self.assertRaises(ValueError):
            import_bundle(self.archive, self.destination)
        with patch("apple_runtime.MAX_IMPORT_FILES", 1), self.assertRaises(ValueError):
            import_bundle(self.archive, self.destination)

    def resources(self):
        self.bundle()
        resources = self.root / "resources"
        resources.mkdir(exist_ok=True)
        archive = resources / "runtime.tar.gz"
        archive.write_bytes(self.archive.read_bytes())
        machine = platform.machine().lower()
        metadata = {"schema": 1, "archive": archive.name, "size": archive.stat().st_size,
            "platform": f"{platform.system().lower()}-{'arm64' if machine in ('aarch64', 'arm64') else machine}",
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
        (resources / "manifest.json").write_text(json.dumps(metadata))
        return resources, metadata

    def test_signed_resource_metadata_is_checked_before_guarded_import(self):
        resources, _ = self.resources()
        archive = bundled_archive(resources)
        self.assertEqual(archive.name, 'runtime.tar.gz')
        import_bundle(archive, self.destination)
        self.assertEqual((self.destination / 'rootfs/test.dat').read_bytes(), b'runtime fixture')

    def test_bundled_archive_requires_exact_path_size_hash_platform_and_schema(self):
        resources, metadata = self.resources()
        for override in ({'archive': '../runtime.tar.gz'}, {'schema': True}, {'sha256': '0' * 64},
                         {'size': metadata['size'] + 1}, {'size': True}, {'platform': 'different-platform'}):
            (resources / 'manifest.json').write_text(json.dumps({**metadata, **override}))
            with self.subTest(override=override), self.assertRaises(ValueError):
                bundled_archive(resources)
        self.assertFalse(self.destination.exists())

    def test_bundled_metadata_and_archive_must_not_be_symlinks(self):
        resources, _ = self.resources()
        for name in ('manifest.json', 'runtime.tar.gz'):
            path = resources / name; saved = path.with_suffix('.saved')
            path.replace(saved)
            try:
                path.symlink_to(saved)
            except OSError as error:
                if getattr(error, 'winerror', None) == 1314:
                    self.skipTest('Windows symlink creation requires a privilege unavailable to this user')
                raise
            with self.subTest(name=name), self.assertRaises(ValueError): bundled_archive(resources)
            path.unlink(); saved.replace(path)


class RuntimeLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.binary = self.root / "limactl"
        self.binary.write_text("fixture")
        self.runtime = AppleRuntime(env={"QRIP_DATA_DIR": str(self.root),
            "QRIP_LIMA_BINARY": str(self.binary), "QRIP_LIMA_HOME": str(self.root / "lima")})
        self.runtime._platform_supported = lambda: True

    def tearDown(self):
        self.temp.cleanup()

    async def test_preexisting_healthy_service_is_not_owned_or_stopped(self):
        self.runtime._probe = AsyncMock(return_value=True)
        self.runtime._command = AsyncMock()
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.runtime._command.assert_not_awaited()

    async def test_preexisting_running_service_not_stopped_after_slow_probe(self):
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Running"}', "", ""])
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_count, 3)
        self.assertFalse(self.runtime._owned_vm)
        self.assertFalse(self.runtime._owned_service)

    async def test_new_service_only_is_stopped_without_stopping_user_vm(self):
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Running"}', "", RuntimeError("inactive"), "", ""])
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_args.args[-2:], ("stop", "qrip-wrapper-live.service"))
        self.assertFalse(any(call.args[:1] == ("stop",) for call in self.runtime._command.await_args_list))

    async def test_owned_vm_is_stopped(self):
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Stopped"}', "", "", "", ""])
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_args.args, ("stop", "wrapper"))

    async def test_failed_commands_are_sanitized(self):
        self.runtime._probe = AsyncMock(return_value=False)
        self.runtime._command = AsyncMock(side_effect=RuntimeError("secret-token-do-not-echo"))
        result = await self.runtime.prepare()
        self.assertEqual(result, {"state": "failed", "code": "runtime_vm_inspection_failed", "progress": 0, "retryable": True})
        self.assertNotIn("secret", json.dumps(result))

    async def test_absent_runtime_and_unsupported_system_are_not_ready(self):
        self.runtime.env.pop("QRIP_LIMA_BINARY")
        self.runtime._probe = AsyncMock(return_value=False)
        self.assertEqual((await self.runtime.prepare())["state"], "needs_package")
        self.runtime._platform_supported = lambda: False
        self.assertEqual((await self.runtime.prepare())["state"], "unsupported")

    async def test_import_is_validated_but_never_pretends_to_start_untrusted_code(self):
        result = await self.runtime.import_runtime(str(self.root / "missing.tar"))
        self.assertEqual(result["code"], "invalid_runtime_bundle")
        self.runtime._probe = AsyncMock(return_value=False)
        self.assertEqual((await self.runtime.status())["state"], "failed")

    async def test_auto_imports_bundled_runtime_then_explicitly_requires_apple_package(self):
        fixture = BundleTests(); fixture.setUp()
        try:
            resources, _ = fixture.resources()
            binary = resources / 'lima/bin/limactl'; binary.parent.mkdir(parents=True); binary.write_text('fixture')
            runtime = AppleRuntime(env={'QRIP_DATA_DIR': str(self.root), 'QRIP_RUNTIME_RESOURCES': str(resources)})
            runtime._platform_supported = lambda: True
            runtime._probe = AsyncMock(return_value=False)
            runtime._command = AsyncMock(return_value='')
            with patch('apple_runtime.assemble_boot_assets', side_effect=ValueError('apple_package_required')):
                result = await runtime.prepare()
            self.assertEqual((result['state'], result['code']), ('needs_package', 'apple_package_required'))
            self.assertEqual((runtime.bundle_path / 'rootfs/test.dat').read_bytes(), b'runtime fixture')
            self.assertEqual(runtime._lima()[0], str(binary))
            self.assertEqual((await runtime.status())['code'], 'apple_package_required')
            self.assertFalse(runtime._owned_vm)
        finally:
            fixture.tearDown()

    async def test_healthy_existing_service_does_not_touch_bundled_resources(self):
        self.runtime.env['QRIP_RUNTIME_RESOURCES'] = str(self.root / 'absent')
        self.runtime._probe = AsyncMock(return_value=True)
        with patch('apple_runtime.bundled_archive', side_effect=AssertionError('not needed')):
            self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        self.assertFalse(self.runtime.bundle_path.exists())

    async def test_invalid_bundled_resources_fail_safely_without_starting_vm(self):
        self.runtime.env['QRIP_RUNTIME_RESOURCES'] = str(self.root / 'missing')
        self.runtime._probe = AsyncMock(return_value=False)
        self.runtime._command = AsyncMock(return_value='')
        result = await self.runtime.prepare()
        self.assertEqual(result['code'], 'bundled_runtime_invalid')
        self.runtime._command.assert_awaited_once_with('list', '--json')
        self.assertFalse(self.runtime.bundle_path.exists())

    async def test_http_prepare_is_immediate_deduplicated_and_status_is_pollable(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def probe():
            entered.set(); await release.wait(); return True
        self.runtime._probe = probe
        from apple_runtime import runtime_prepare
        with patch('apple_runtime.get_runtime', return_value=self.runtime):
            first = await asyncio.wait_for(runtime_prepare(), 0.2)
            self.assertEqual(first['state'], 'preparing')
            task = self.runtime._prepare_task
            await entered.wait()
            self.assertEqual((await runtime_prepare())['state'], 'preparing')
            self.assertIs(self.runtime._prepare_task, task)
            self.assertEqual((await asyncio.wait_for(self.runtime.status(), 0.2))['state'], 'preparing')
            joined = asyncio.create_task(self.runtime.prepare())
            await asyncio.sleep(0); self.assertFalse(joined.done())
            release.set()
            self.assertEqual((await joined)['state'], 'ready')
        await self.runtime.shutdown()

    async def test_shutdown_waits_for_cancelled_import_thread_before_releasing_lock(self):
        entered, release = threading.Event(), threading.Event()
        self.runtime.env['QRIP_RUNTIME_RESOURCES'] = str(self.root)
        self.runtime._probe = AsyncMock(return_value=False)
        self.runtime._command = AsyncMock(return_value='')
        def importing(*args):
            entered.set(); release.wait(5)
            self.runtime.bundle_path.mkdir(parents=True)
            (self.runtime.bundle_path / 'verified-fixture').write_text('complete')
        with patch('apple_runtime.bundled_archive', return_value=self.root / 'runtime.tar.gz'), \
             patch('apple_runtime.import_bundle', side_effect=importing):
            await self.runtime.begin_prepare()
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            stopping = asyncio.create_task(self.runtime.shutdown())
            await asyncio.sleep(0.01)
            self.assertFalse(stopping.done()); self.assertTrue(self.runtime._lock.locked())
            release.set(); await asyncio.wait_for(stopping, 3)
        self.assertFalse(self.runtime._lock.locked())
        self.assertEqual(self.runtime._state['code'], 'runtime_cancelled')
        self.assertTrue((self.runtime.bundle_path / 'verified-fixture').exists())

    async def test_cancelled_start_stops_only_the_vm_started_here(self):
        entered = asyncio.Event()
        self.runtime._probe = AsyncMock(return_value=False)
        async def command(*args, **kwargs):
            if args[0] == 'list': return '{"name":"wrapper","status":"Stopped"}'
            if args[0] == 'start':
                entered.set(); await asyncio.Event().wait()
            return ''
        self.runtime._command = AsyncMock(side_effect=command)
        await self.runtime.begin_prepare(); await entered.wait()
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_args.args, ('stop', 'wrapper'))
        self.assertFalse(self.runtime._owned_vm)

    async def test_unsupported_platform_does_not_import_or_start_anything(self):
        self.runtime.env['QRIP_RUNTIME_RESOURCES'] = str(self.root / 'missing')
        self.runtime._platform_supported = lambda: False
        self.runtime._probe = AsyncMock(return_value=False)
        with patch('apple_runtime.bundled_archive', side_effect=AssertionError('unsupported')):
            self.assertEqual((await self.runtime.prepare())['state'], 'unsupported')

    def fake_vm(self, *, fail_bootstrap=False, block_start=False):
        """Only host files/model state; never runs Lima or a real VM."""
        self.runtime.bundle_path.mkdir(parents=True)
        self.runtime._ensure_creation_inputs = AsyncMock(return_value=(self.runtime.bundle_path / 'base.img', '0'*64))
        home = Path(self.runtime.env['QRIP_LIMA_HOME']); vm = home / 'wrapper'
        state = {'running': False, 'installed': False, 'bootstraps': 0, 'entered': asyncio.Event()}
        async def command(*args, **kwargs):
            if args[0] == 'list':
                return json.dumps({'name': 'wrapper', 'status': 'Running' if state['running'] else 'Stopped'}) if vm.exists() else ''
            if args[0] == 'start':
                if any(arg.startswith('--name=') for arg in args):
                    vm.mkdir(parents=True)
                    (vm / 'lima.yaml').write_text(Path(args[-1]).read_text())
                state['running'] = True
                if block_start and not state['entered'].is_set():
                    state['entered'].set(); await asyncio.Event().wait()
            elif args[0] == 'stop':
                state['running'] = False
            elif args[:4] == ('shell', 'wrapper', 'sh', '-s'):
                from macos_runtime_support import GUEST_READY
                if kwargs.get('input') == GUEST_READY:
                    return ''
                state['bootstraps'] += 1
                if fail_bootstrap and state['bootstraps'] == 1:
                    raise RuntimeError('fixture bootstrap failure')
                state['installed'] = True
            return ''
        self.runtime._command = AsyncMock(side_effect=command)
        # This lifecycle fixture does not model guest files or cloud-init.
        # Their real script behavior is covered by #131 recovery regressions.
        self.runtime._wait_guest_boot = AsyncMock()
        self.runtime._check_boot_share = AsyncMock(return_value=True)
        self.runtime._probe = AsyncMock(side_effect=lambda: state['running'] and state['installed'])
        return state, vm

    async def test_cancelled_fresh_start_can_retry_bootstrap_once_then_preserves_history(self):
        state, vm = self.fake_vm(block_start=True)
        with patch('apple_runtime.assemble_boot_assets', return_value={'linux_architecture': 'aarch64', 'architecture': 'arm64-v8a'}) as assemble:
            await self.runtime.begin_prepare(); await state['entered'].wait()
            await self.runtime.shutdown()
            self.assertFalse(state['running'])
            record = self.runtime._managed_record(self.runtime._lima())
            self.assertIsNotNone(record); self.assertFalse(record['bootstrap_complete'])
            await self.runtime.begin_prepare(); await self.runtime._prepare_task
            self.assertEqual(self.runtime._state['state'], 'ready')
            self.assertEqual(state['bootstraps'], 1)
            self.assertTrue(self.runtime._managed_record(self.runtime._lima())['bootstrap_complete'])
            account = vm / 'private-account-fixture'; account.write_text('preserve')
            await self.runtime.shutdown()
            # A later app process may restart its completed VM, but must not
            # reassemble/reinstall over its account or successful guest state.
            assemble.reset_mock()
            historical = AppleRuntime(env=self.runtime.env)
            historical._platform_supported = lambda: True
            historical._probe, historical._command = self.runtime._probe, self.runtime._command
            self.assertEqual((await historical.prepare())['state'], 'ready')
            self.assertEqual(state['bootstraps'], 1); assemble.assert_not_called()
            self.assertEqual(account.read_text(), 'preserve')
            await historical.shutdown()

    async def test_failed_bootstrap_retries_only_our_unfinished_vm(self):
        state, _ = self.fake_vm(fail_bootstrap=True)
        with patch('apple_runtime.assemble_boot_assets', return_value={'linux_architecture': 'aarch64', 'architecture': 'arm64-v8a'}):
            self.assertEqual((await self.runtime.prepare())['state'], 'failed')
            self.assertFalse(self.runtime._managed_record(self.runtime._lima())['bootstrap_complete'])
            self.assertEqual((await self.runtime.prepare())['state'], 'ready')
            self.assertEqual(state['bootstraps'], 2)
            await self.runtime.shutdown()

    async def test_external_same_name_vm_cannot_match_stale_record_or_be_bootstrapped(self):
        context = self.runtime._managed_context(self.runtime._lima())
        record = {'schema': 1, **context, 'owner': 'a' * 64, 'bootstrap_complete': False}
        self.runtime._write_managed(record)
        vm = Path(context['home']) / context['instance']; vm.mkdir(parents=True)
        (vm / 'lima.yaml').write_text('message: unrelated user VM')
        (vm / '.qrip-managed-owner').write_text('a' * 64)
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Running"}', '', ''])
        with patch('apple_runtime.assemble_boot_assets', side_effect=AssertionError('external VM')):
            self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        self.assertIsNone(self.runtime._managed_record(self.runtime._lima()))
        from macos_runtime_support import GUEST_READY
        scripts = [call for call in self.runtime._command.await_args_list if call.args[:4] == ('shell', 'wrapper', 'sh', '-s')]
        self.assertEqual(len(scripts), 1)
        self.assertEqual(scripts[0].kwargs['input'], GUEST_READY, 'external VMs only receive the read-only readiness check')
        await self.runtime.shutdown()

    async def test_managed_record_refuses_changed_home_instance_and_unsafe_home(self):
        context = self.runtime._managed_context(self.runtime._lima())
        record = {'schema': 1, **context, 'owner': 'a' * 64, 'bootstrap_complete': False}
        self.runtime._write_managed(record)
        vm = Path(context['home']) / context['instance']; vm.mkdir(parents=True)
        (vm / 'lima.yaml').write_text('message: Qrip managed runtime ' + record['owner'])
        self.runtime._stamp_new_vm(record)
        self.assertIsNotNone(self.runtime._managed_record(self.runtime._lima()))
        with patch.dict(self.runtime.env, {'QRIP_LIMA_HOME': str(self.root / 'other')}):
            self.assertIsNone(self.runtime._managed_record(self.runtime._lima()))
        with patch.dict(self.runtime.env, {'QRIP_LIMA_INSTANCE': 'other'}):
            self.assertIsNone(self.runtime._managed_record(self.runtime._lima()))
        for home in ('/', '../relative'):
            with patch.dict(self.runtime.env, {'QRIP_LIMA_HOME': home}), self.assertRaises(ValueError):
                self.runtime._new_managed(self.runtime._lima())

    async def test_explicit_repair_replaces_only_public_bundle_not_libraries_or_vm_data(self):
        fixture = BundleTests(); fixture.setUp()
        try:
            resources, _ = fixture.resources()
            self.runtime.env['QRIP_RUNTIME_RESOURCES'] = str(resources)
            self.runtime.bundle_path.mkdir(parents=True)
            (self.runtime.bundle_path / 'damaged-public-file').write_text('replace')
            self.runtime.library_path.mkdir()
            private = self.runtime.library_path / 'private-fixture'; private.write_text('preserve')
            account = self.root / 'lima/wrapper/private-account-fixture'
            account.parent.mkdir(parents=True); account.write_text('preserve')
            self.runtime._command = AsyncMock()
            await self.runtime.begin_prepare(repair=True); result = await self.runtime._prepare_task
            self.assertEqual(result['code'], 'runtime_repaired')
            self.assertFalse((self.runtime.bundle_path / 'damaged-public-file').exists())
            self.assertEqual((self.runtime.bundle_path / 'rootfs/test.dat').read_bytes(), b'runtime fixture')
            self.assertEqual(private.read_text(), 'preserve'); self.assertEqual(account.read_text(), 'preserve')
            self.runtime._command.assert_not_awaited()
        finally:
            fixture.tearDown()

    async def test_ordinary_prepare_never_reinstalls_existing_bundle_during_slow_probe(self):
        self.runtime.bundle_path.mkdir(parents=True)
        self.runtime.env['QRIP_RUNTIME_RESOURCES'] = str(self.root / 'absent')
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Running"}', '', ''])
        with patch('apple_runtime.bundled_archive', side_effect=AssertionError('ordinary prepare')):
            self.assertEqual((await self.runtime.prepare())['state'], 'ready')
        await self.runtime.shutdown()


class ApplePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.apk = self.root / "fixture.apk"
        self.output = self.root / "libraries"
        self.manifest = b"synthetic android manifest, not Apple code"
        self.library = bytearray(64)
        self.library[:4] = b"\x7fELF"
        self.library[18:20] = (183).to_bytes(2, "little")
        self.library = bytes(self.library)
        self.pins = {"apk_split": "split_config.arm64_v8a.apk", "architecture": "arm64-v8a",
            "base_manifest_sha256": hashlib.sha256(self.manifest).hexdigest(),
            "split_manifest_sha256": hashlib.sha256(self.manifest).hexdigest(),
            "apple_libraries": {"fixture.so": hashlib.sha256(self.library).hexdigest()},
            "elf_machine": 183, "profile": "synthetic-test-profile"}

    def tearDown(self):
        self.temp.cleanup()

    def make_apk(self, *, library=None, manifest=None, duplicate=False):
        import zipfile
        with zipfile.ZipFile(self.apk, "w") as archive:
            archive.writestr("AndroidManifest.xml", self.manifest if manifest is None else manifest)
            archive.writestr("lib/arm64-v8a/fixture.so", self.library if library is None else library)
            archive.writestr("lib/arm64-v8a/unlisted.so", b"never imported")
            if duplicate:
                import warnings
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    archive.writestr("lib/arm64-v8a/fixture.so", self.library)

    def test_exact_pinned_libraries_only_are_written(self):
        self.make_apk()
        result = verify_apple_package(self.apk, self.output, abi="arm64-v8a", pins=self.pins)
        self.assertEqual(result["libraries"], 1)
        self.assertEqual((self.output / "fixture.so").read_bytes(), self.library)
        self.assertFalse((self.output / "unlisted.so").exists())
        if platform.system() != "Windows":
            self.assertEqual((self.output / "fixture.so").stat().st_mode & 0o777, 0o600)

    def test_wrong_manifest_library_or_ambiguous_entry_preserves_existing(self):
        self.output.mkdir()
        (self.output / "old").write_text("keep")
        for arguments in ({"manifest": b"wrong"}, {"library": b"wrong"}, {"duplicate": True}):
            self.make_apk(**arguments)
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                verify_apple_package(self.apk, self.output, abi="arm64-v8a", pins=self.pins)
            self.assertEqual((self.output / "old").read_text(), "keep")

    def test_apkm_checks_both_base_and_split_manifests(self):
        import zipfile
        self.make_apk()
        split = self.apk.read_bytes()
        base = io.BytesIO()
        with zipfile.ZipFile(base, "w") as archive:
            archive.writestr("AndroidManifest.xml", self.manifest)
        package = self.root / "fixture.apkm"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("base.apk", base.getvalue())
            archive.writestr(self.pins["apk_split"], split)
        result = verify_apple_package(package, self.output, abi="arm64-v8a", pins=self.pins)
        self.assertEqual(result["libraries"], 1)

    def test_guest_bootstrap_cannot_accept_injected_dns_or_port(self):
        with self.assertRaises(ValueError):
            guest_bootstrap(18081, "192.168.5.2; rm -rf /")
        with self.assertRaises(ValueError):
            guest_bootstrap("18081; bad", "192.168.5.2")
        script = guest_bootstrap(18081, "192.168.5.2").decode()
        self.assertIn("WRAPPER_PORT=18081", script)
        self.assertNotIn("/Users/", script)
        self.assertNotIn("password", script)


if __name__ == "__main__":
    unittest.main()
