import asyncio
import hashlib
import io
import json
import platform
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from apple_runtime import AppleRuntime, guest_bootstrap, import_bundle, loopback_url, verify_apple_package


class RuntimeUrlTests(unittest.TestCase):
    def test_loopback_only_and_explicit_port(self):
        for value in ("http://127.0.0.1:18080", "http://localhost:18080/", "http://[::1]:18080"):
            self.assertEqual(loopback_url(value), value.rstrip("/"))
        for value in ("https://127.0.0.1:18080", "http://remote.invalid:18080", "http://127.0.0.1", "http://127.0.0.1:18080/path", "http://user:password@127.0.0.1:18080", "http://127.0.0.1:18080?token=bad", "http://127.0.0.1:18080#x", "http://127.0.0.1.evil.invalid:18080"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                loopback_url(value)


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
        for override in ({"files": {}}, {"files": {"missing": "0" * 64}}, {"platform": "windows-amd64"}, {"format": "random"}, {"version": 2}):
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
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Running"}', ""])
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_count, 2)
        self.assertFalse(self.runtime._owned_vm)
        self.assertFalse(self.runtime._owned_service)

    async def test_new_service_only_is_stopped_without_stopping_user_vm(self):
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Running"}', RuntimeError("inactive"), "", ""])
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_args.args[-2:], ("stop", "qrip-wrapper-live.service"))
        self.assertFalse(any(call.args[:1] == ("stop",) for call in self.runtime._command.await_args_list))

    async def test_owned_vm_is_stopped(self):
        self.runtime._probe = AsyncMock(side_effect=[False, True])
        self.runtime._command = AsyncMock(side_effect=['{"name":"wrapper","status":"Stopped"}', "", "", ""])
        self.assertEqual((await self.runtime.prepare())["state"], "ready")
        await self.runtime.shutdown()
        self.assertEqual(self.runtime._command.await_args.args, ("stop", "wrapper"))

    async def test_failed_commands_are_sanitized(self):
        self.runtime._probe = AsyncMock(return_value=False)
        self.runtime._command = AsyncMock(side_effect=RuntimeError("secret-token-do-not-echo"))
        result = await self.runtime.prepare()
        self.assertEqual(result, {"state": "failed", "code": "runtime_start_failed", "progress": 0})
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
