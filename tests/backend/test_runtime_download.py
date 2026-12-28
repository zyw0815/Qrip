"""Offline fixtures for the unified Windows/macOS bootstrap path (#163)."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import AsyncMock, patch
import urllib.error

import apple_runtime as mac
import runtime_catalog as catalog
import windows_system as ws

ROOT = Path(__file__).resolve().parents[2]
INDEX = json.loads((ROOT / 'config/runtime-catalog-v1.json').read_text())['components']


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name)
        self.enterContext(patch.dict(os.environ, QRIP_RUNTIME_CATALOG_ONLINE='1'))

    def choose(self, *rows, **options):
        with patch.object(catalog, '_read_index', return_value=rows):
            return catalog.select_component('wsl', ws.WSL, self.cache, build=19045, **options)

    def test_release_manifest_and_built_in_profile_are_identical(self):
        for spec in (ws.WSL, ws.ROOTFS, catalog.DEBIAN):
            name = spec['component']
            row = next(x for x in INDEX if x['component'] == name)
            self.assertEqual(catalog._reviewed(name, row, 22000), spec)
            self.assertEqual(len(set(catalog.sources(spec))), 2)
        base = json.loads((ROOT / 'scripts/macos-runtime-pins.json').read_text())['base']
        for key in ('size', 'sha256', 'url'):
            self.assertEqual(base[key], catalog.DEBIAN[key])
        self.assertEqual(mac.BASE_IMAGES['arm64-v8a'], base['sha256'])

    def test_numeric_stable_compatible_selection_and_no_arbitrary_urls(self):
        row = dict(INDEX[0], version='3.0.11.0', sha256='d'*64, url='https://untrusted.invalid')
        spec = self.choose(row, dict(row, version='3.0.9.0'), dict(row, version='3.0.13.0', min_build=22000))
        self.assertEqual(spec['version'], '3.0.11.0')
        self.assertEqual(spec['url'], 'https://github.com/microsoft/WSL/releases/download/3.0.11/wsl.3.0.11.0.x64.msi')
        for overrides in [dict(platform='darwin'), dict(arch='arm64'), dict(product="';anything"),
                          dict(min_protocol=2), dict(max_protocol=0), dict(channel='preview'), dict(size=True),
                          dict(sha256='X'*64), dict(version='3.0.8.0-beta'), dict(asset_id=-1)]:
            self.assertEqual(self.choose(dict(row, **overrides)), ws.WSL)
        self.assertEqual(self.choose(row, dict(row, sha256='a'*64)), ws.WSL)

    def test_receipt_cannot_be_silently_migrated_to_another_image(self):
        old = dict(INDEX[0], version='3.0.6.0', sha256='b'*64)
        new = dict(old, version='3.0.7.0', sha256='c'*64)
        self.assertEqual(self.choose(old, new, required_sha='b'*64)['version'], old['version'])
        with self.assertRaisesRegex(ws.WindowsSetupError, 'component_checksum_failed'):
            self.choose(new, required_sha='b'*64)

    def test_manifest_transport_fallback_is_bounded_and_cancellable(self):
        details = []
        with patch.object(catalog, '_read_index', side_effect=TimeoutError('private')) as request:
            self.assertEqual(catalog.select_component('wsl', ws.WSL, self.cache, notify=details.append), ws.WSL)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(details[-1]['reason'], 'timeout')
            self.assertNotIn('private', repr(details))
            event = threading.Event()
            event.set()
            with self.assertRaisesRegex(ws.WindowsSetupError, 'runtime_cancelled'):
                catalog.select_component('ubuntu', ws.ROOTFS, self.cache, cancelled=event)
            self.assertEqual(request.call_count, 2)

    def test_newer_download_survives_restart_offline_and_tampered_receipts_are_ignored(self):
        self.cache = self.cache / 'downloads'
        data = b'checked installer'
        row = dict(INDEX[0], version='3.0.11.0', size=len(data),
                   sha256=hashlib.sha256(data).hexdigest(), extra='do-not-store')
        spec = self.choose(row)
        self.cache.mkdir(exist_ok=True)
        target = self.cache / spec['url'].rsplit('/', 1)[1]
        target.write_bytes(data)
        with patch.object(catalog, '_read_index', side_effect=AssertionError('network')):
            self.assertEqual(catalog.select_component('wsl', ws.WSL, self.cache, build=19045), spec)
        receipt = self.cache.parent / '.catalog-wsl.pin'
        self.assertNotIn('do-not-store', receipt.read_text())
        self.assertNotIn('https:', receipt.read_text())
        receipt.write_text(receipt.read_text().replace('3.0.11.0', '3.0.12.0'))
        self.assertEqual(self.choose(), ws.WSL)

    def test_newer_download_receipt_does_not_override_host_or_installation_constraints(self):
        self.cache = self.cache / 'downloads'
        spec = self.choose(dict(INDEX[0], version='3.0.11.0', min_build=19045))
        self.cache.mkdir(exist_ok=True)
        target = self.cache / spec['url'].rsplit('/', 1)[1]
        ws._partial(spec, target).write_bytes(b'partial')
        with patch.object(catalog, '_read_index', return_value=[]):
            self.assertEqual(catalog.select_component('wsl', ws.WSL, self.cache, build=19044), ws.WSL)
        self.assertEqual(self.choose(), spec)
        with self.assertRaisesRegex(ws.WindowsSetupError, 'component_checksum_failed'):
            self.choose(required_sha='e'*64)
        self.assertEqual(self.choose(minimum_version=(3, 0, 12, 0)), ws.WSL)
        ws._partial(spec, target).unlink()
        target.write_bytes(b'corrupt cache')
        self.assertEqual(self.choose(), ws.WSL)

    def test_cached_builtin_msi_must_not_hide_a_compatible_repair_for_newer_wsl(self):
        with patch.object(catalog, '_cached', return_value=True):
            chosen = self.choose(dict(INDEX[0], version='3.0.11.0'), minimum_version=(3, 0, 9, 0))
        self.assertEqual(chosen['version'], '3.0.11.0')

    def test_no_redirect_or_oversized_index_is_trusted(self):
        for url, raw in [('https://invalid.test/', b'{}'), (catalog.INDEXES[0], b' '*65537),
                         (catalog.INDEXES[0], b'{"schema":true,"components":[]}')]:
            reply = io.BytesIO(raw)
            reply.geturl = lambda: url
            reply.status = 200
            with patch('urllib.request.urlopen', return_value=reply), self.assertRaises(ValueError):
                catalog._read_index(catalog.INDEXES[0])


class TransferTests(unittest.TestCase):
    data = b'abcd1234' * 8
    spec = dict(catalog.DEBIAN, sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.target = self.folder/'debian.qcow2'
        self.part = ws._partial(self.spec, self.target)

    def response(self, data=None, offset=None):
        reply = io.BytesIO(self.data if data is None else data)
        reply.status = 206 if offset is not None else 200
        reply.geturl = lambda: self.spec['url']
        size = len(self.data)
        reply.headers = {'Content-Length': str(size-(offset or 0))}
        if offset is not None:
            reply.headers['Content-Range'] = f'bytes {offset}-{size-1}/{size}'
        return reply

    def test_cancellation_preserves_only_exact_hash_prefixed_progress_and_next_run_resumes(self):
        event = threading.Event()
        with patch('urllib.request.urlopen', return_value=self.response(self.data[:7])):
            with self.assertRaisesRegex(ws.WindowsSetupError, 'runtime_cancelled'):
                ws.verified_download(self.spec, self.target, cancelled=event, progress=lambda *_:event.set())
        self.assertFalse(self.target.exists())
        self.assertEqual(self.part.read_bytes(), self.data[:7])
        self.assertNotEqual(ws._partial(dict(self.spec, sha256='b'*64), self.target), self.part)
        with patch('urllib.request.urlopen', return_value=self.response(self.data[7:], 7)) as request:
            ws.verified_download(self.spec, self.target)
            self.assertEqual(request.call_args.args[0].get_header('Range'), 'bytes=7-63')
        self.assertFalse(self.part.exists())
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_mirror_rate_limit_backoff_and_diagnostics(self):
        events = []
        error = urllib.error.HTTPError('private-url', 429, 'secret', {'Retry-After':'2'}, None)
        with patch('urllib.request.urlopen', side_effect=[error, TimeoutError('secret'), self.response()]) as request, \
                patch.object(threading.Event, 'wait', return_value=False) as delay:
            ws.verified_download(self.spec, self.target, notify=events.append)
        self.assertEqual([c.args[0].full_url for c in request.call_args_list][:2], list(catalog.sources(self.spec)))
        self.assertEqual(delay.call_args_list[0].args[0], 2)
        self.assertTrue(any(e['stage'] == 'retrying' for e in events))
        self.assertEqual(events[-1]['stage'], 'verifying')
        self.assertNotIn('secret', repr(events))
        self.assertNotIn('https://', repr(events))

    def test_corrupt_resumed_file_is_discarded_before_fresh_transfer(self):
        self.part.write_bytes(b'BAD')
        with patch('urllib.request.urlopen', side_effect=[self.response(self.data[3:],3),self.response()]) as request, \
                patch.object(threading.Event, 'wait', return_value=False):
            ws.verified_download(self.spec, self.target)
            self.assertIsNone(request.call_args.args[0].get_header('Range'))
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_space_permission_busy_and_link_escape_are_distinct(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('unnecessary request')) as network:
            with patch.object(shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
                self.check_failure('space')
            with patch.object(ws, '_check_cache_directory', side_effect=PermissionError('private')):
                self.check_failure('permission')
            with ws._cache_lock(self.spec,self.target):
                self.check_failure('busy')
            victim = self.folder/'user-file'
            victim.write_bytes(self.data[:3])
            os.link(victim,self.part)
            self.check_failure('io')
            self.assertEqual(victim.read_bytes(), self.data[:3])
            network.assert_not_called()

    def check_failure(self, reason):
        with self.assertRaises(ws.WindowsSetupError) as error:
            ws.verified_download(self.spec, self.target, notify=lambda _:None)
        self.assertEqual(error.exception.download['reason'], reason)
        self.assertNotIn('private', repr(error.exception.download))

    def test_interruption_after_final_byte_is_published_offline(self):
        self.part.write_bytes(self.data)
        with patch('urllib.request.urlopen') as request:
            self.assertEqual(ws.verified_download(self.spec, self.target), self.target)
            request.assert_not_called()

    def test_bad_mirror_never_overwrites_old_cache(self):
        self.target.write_bytes(b'old')
        with patch('urllib.request.urlopen', side_effect=lambda *a,**kw:self.response(b'x'*64)), \
                patch.object(threading.Event, 'wait', return_value=False):
            with self.assertRaises(ws.WindowsSetupError) as error:
                ws.verified_download(self.spec, self.target, notify=lambda _:None)
        self.assertEqual(error.exception.download['attempt'], 8)
        self.assertEqual(error.exception.download['reason'], 'checksum')
        self.assertEqual(self.target.read_bytes(), b'old')
        self.assertFalse(self.part.exists())


class MacImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.rt = mac.AppleRuntime(env={'QRIP_DATA_DIR': str(self.root)})
        self.rt.bundle_path.mkdir(parents=True)
        self.rt._image_spec = TransferTests.spec
        self.rt._image_pinned = True

    async def test_newer_installed_image_survives_a_cold_restart_without_network(self):
        row = dict(next(r for r in INDEX if r['component'] == 'debian'), version='20261210-3000',
                   size=TransferTests.spec['size'], sha256=TransferTests.spec['sha256'])
        cache = self.rt.bundle_path.parent / 'downloads'
        with patch.dict(os.environ, QRIP_RUNTIME_CATALOG_ONLINE='1'), \
                patch.object(catalog, '_read_index', return_value=[row]):
            spec = catalog.select_component('debian', catalog.DEBIAN, cache, build=15)
        base = self.rt.bundle_path / 'base.img'
        base.write_bytes(TransferTests.data)
        fresh = mac.AppleRuntime(env={'QRIP_DATA_DIR': str(self.root)})
        with patch('platform.mac_ver', return_value=('15.0', (), 'arm64')), \
                patch('urllib.request.urlopen', side_effect=AssertionError('unexpected request')), \
                patch.object(mac, 'verified_download', side_effect=AssertionError('unexpected transfer')):
            self.assertEqual(await fresh._ensure_creation_inputs(), (base, spec['sha256']))
        self.assertEqual(fresh._image_spec, spec)

    async def test_manual_import_is_verified_and_reused_in_legacy_location(self):
        self.rt._set('failed','component_download_failed',download={'component':'debian','reason':'timeout'})
        source = self.root/'chosen.qcow2'
        source.write_bytes(b'not valid')
        self.assertEqual((await self.rt.import_component(str(source)))['download']['reason'], 'checksum')
        source.write_bytes(TransferTests.data)
        self.assertEqual((await self.rt.import_component(str(source)))['code'],'macos_component_verified')
        with patch('urllib.request.urlopen') as request:
            first = await self.rt._ensure_creation_inputs()
            self.assertEqual(await self.rt._ensure_creation_inputs(), first)
            self.assertEqual(first[0], self.rt.bundle_path/'base.img')
            self.assertEqual(first[0].read_bytes(), TransferTests.data)
            request.assert_not_called()

    async def test_unrelated_import_is_ignored_and_healthy_reuse_needs_no_source(self):
        self.rt._set('failed','runtime_vm_inspection_failed')
        with patch.object(mac,'import_component') as imp:
            await self.rt.import_component(str(self.root/'missing.qcow2'))
            imp.assert_not_called()
        self.rt._probe = AsyncMock(return_value=True)
        with patch.object(self.rt,'_ensure_creation_inputs',side_effect=AssertionError('unexpected image')):
            self.assertEqual((await self.rt.prepare())['state'], 'ready')
