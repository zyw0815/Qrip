"""Issue #102: generated fault-injection media, never genuine service corruption."""
import asyncio
import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from contextlib import contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import download as d
import quality_recovery as recovery
from streamrip.config import Config

HIGH = {'codec': 'flac', 'bit_depth': 24, 'sample_rate': 192000}
MID = {'codec': 'flac', 'bit_depth': 24, 'sample_rate': 96000}
LOW = {'codec': 'flac', 'bit_depth': 16, 'sample_rate': 44100}


def evidence(**changes):
    value = {'attempt_id': 'one', 'variant': HIGH, 'fault_class': 'media_corruption',
        'failure_signature': 'frame_crc16', 'raw_sha256': 'a' * 64, 'raw_fingerprint_complete': True,
        'stage': 'original', 'postprocess_untouched': True, 'tools_healthy': True, 'strict_decode': 'media_invalid',
        'transfer_complete': True, 'source_certain': True, 'plaintext_certain': True,
        'integrity': 'corrupt', 'non_truncation_proven': True, 'http_status': 200, 'content_encoding': 'identity',
        'declared_bytes': 100, 'received_bytes': 100}
    value.update(changes)
    return value


def three(**changes):
    return [evidence(attempt_id=str(index), **changes) for index in range(3)]


class ConservativePolicyTests(unittest.TestCase):
    def test_only_complete_same_nontruncated_corruption_can_auto_once(self):
        self.assertEqual(recovery.assess_recovery(three())['mode'], 'automatic')
        for changes in ({'transfer_complete': None}, {'source_certain': False}, {'plaintext_certain': None},
                        {'non_truncation_proven': False}, {'tools_healthy': False}, {'strict_decode': 'passed'},
                        {'postprocess_untouched': False}, {'stage': 'postprocess'}, {'actual_variant': MID},
                        {'raw_fingerprint_complete': False}):
            with self.subTest(changes=changes):
                self.assertFalse(recovery.assess_recovery(three(**changes))['eligible'])
        self.assertFalse(recovery.assess_recovery(three(), automatic_used=True)['eligible'])
        self.assertFalse(recovery.assess_recovery(three()[:2])['eligible'])
        mixed = three(); mixed[-1]['raw_sha256'] = 'b' * 64
        self.assertFalse(recovery.assess_recovery(mixed)['eligible'])

    def test_operational_failures_never_recover_and_truncation_is_confirmation_only(self):
        for fault in ('network', 'http', 'auth', 'license', 'decryption', 'runtime', 'tool', 'io',
                      'permission', 'unsupported', 'metadata', 'postprocess', 'conversion', 'validator_disagreement', 'cancelled'):
            with self.subTest(fault=fault):
                self.assertFalse(recovery.assess_recovery(three(fault_class=fault))['eligible'])
        result = recovery.assess_recovery(three(fault_class='truncation_unknown', failure_signature='source_truncated',
            transfer_complete=False, non_truncation_proven=False))
        self.assertEqual((result['eligible'], result['mode'], result['reason_code']), (True, 'confirmation', 'repeated_truncation'))

    def test_strict_next_specs_never_resample_or_cross_codec(self):
        self.assertTrue(recovery.strictly_lower(MID, HIGH))
        for value in (HIGH, {'codec': 'aac', 'bit_depth': 16, 'sample_rate': 44100},
                      {'codec': 'flac', 'bit_depth': 32, 'sample_rate': 96000},
                      {'codec': 'flac', 'bit_depth': 16, 'sample_rate': 384000}, {'codec': 'flac', 'bit_depth': True, 'sample_rate': 44100}):
            self.assertFalse(recovery.strictly_lower(value, HIGH))

    def test_public_status_excludes_private_attempts_and_raw_transport_errors(self):
        item = {'item_id': '7', '_recovery_context': {'secret': 'signed URL'},
                'download_errors': {'x': 'private exception URL'}, 'recovery': {'eligible': False, 'reason_code': 'recovery_unavailable'}}
        self.assertEqual(set(d._public_item(item)), {'item_id', 'recovery'})


class CandidateTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_candidate_over_user_cap_is_rejected_even_when_below_original(self):
        for quality, original, candidate in (
            (3, HIGH, {'codec': 'flac', 'bit_depth': 24, 'sample_rate': 176400}),
            (4, {'codec': 'flac', 'bit_depth': 32, 'sample_rate': 384000},
                {'codec': 'flac', 'bit_depth': 32, 'sample_rate': 192000}),
        ):
            with self.subTest(quality=quality, candidate=candidate):
                client = SimpleNamespace(get_downloadable=AsyncMock(return_value=SimpleNamespace(_qrip_variant=candidate)))
                self.assertIsNone(await d._next_qobuz_variant(client, '7', quality, original))
                self.assertEqual(client.get_downloadable.await_count, 1)

    async def test_actual_cap_is_original_user_ceiling_not_candidate_profile_label(self):
        candidate = {'codec': 'flac', 'bit_depth': 24, 'sample_rate': 176400}
        client = SimpleNamespace(get_downloadable=AsyncMock(return_value=SimpleNamespace(_qrip_variant=candidate)))
        self.assertEqual(await d._next_qobuz_variant(client, '7', 4, HIGH), {'to': candidate, '_profile': 3})

    async def test_duplicate_profile_skipped_unknown_stops_and_no_mp3(self):
        variants = {3: {'codec': 'flac', 'bit_depth': 24, 'sample_rate': 44100}, 2: LOW}
        client = SimpleNamespace(get_downloadable=AsyncMock(side_effect=lambda _id, quality: SimpleNamespace(_qrip_variant=variants[quality])))
        result = await d._next_qobuz_variant(client, '7', 4, variants[3])
        self.assertEqual(result, {'to': LOW, '_profile': 2})
        self.assertEqual([call.args[1] for call in client.get_downloadable.await_args_list], [3, 2])
        client.get_downloadable.reset_mock(); variants[3] = None
        self.assertIsNone(await d._next_qobuz_variant(client, '7', 4, HIGH))
        self.assertEqual(client.get_downloadable.await_count, 1)
        client.get_downloadable.reset_mock()
        self.assertIsNone(await d._next_qobuz_variant(client, '7', 2, LOW))
        client.get_downloadable.assert_not_awaited()

    async def test_duplicate_occurrence_override_and_retry_keep_exact_position(self):
        from streamrip.media.playlist import PendingPlaylistTrack
        cfg = Config.defaults(); cfg.session.qobuz.quality = 4
        item = {'_recovery_overrides': {'p:2': {'from': HIGH, 'to': MID, '_profile': 3, 'mode': 'confirmed'}}}
        calls = []
        async def resolve(pending):
            calls.append((pending.position, pending.config.session.qobuz.quality))
            return SimpleNamespace(downloadable=SimpleNamespace(_qrip_variant=MID if pending.config.session.qobuz.quality == 3 else HIGH),
                meta=SimpleNamespace(title=f'Position {pending.position}', tracknumber=pending.position),
                folder='', preprocess=AsyncMock(), download=AsyncMock(), postprocess=AsyncMock())
        one = d._OccurrencePending(PendingPlaylistTrack('7', None, cfg, '/tmp/playlist', 'P', 1, None), 'p:1', item)
        two = d._OccurrencePending(PendingPlaylistTrack('7', None, cfg, '/tmp/playlist', 'P', 2, None), 'p:2', item)
        with patch.object(PendingPlaylistTrack, 'resolve', new=resolve), patch.object(d, '_active_item', item):
            await one.resolve(); await two.resolve()
            title = await d._redownload_track('/tmp/never-written.flac', '7', SimpleNamespace(tracks=[one, two]), None, cfg,
                occurrence_key='p:2')
        self.assertEqual(calls, [(1, 4), (2, 3), (2, 3)])
        self.assertEqual(title, 'Position 2')
        self.assertEqual(cfg.session.qobuz.quality, 4)


class ProposalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = ['ctx']
        self.track = {'key': '7:1', 'id': '7', 'title': 'Fixture', 'from': HIGH, 'to': MID}
        self.item = {'item_id': '7', 'source_id': '7', 'source': 'qobuz', 'media_type': 'track', 'quality': 4,
            'failure_id': 'f', '_generation': 1, '_recovery_source_context': 'ctx',
            'recovery': {'eligible': True, 'reason_code': 'repeated_truncation'},
            '_recovery_context': {'7:1': {'candidate': {'to': MID, '_profile': 3}}}}
        self.failed = [self.item]
        self.candidates = AsyncMock(return_value=[self.track])
        self.enqueue = AsyncMock(return_value={'status': 'queued'})
        self.patches = [patch.object(d, '_failed', self.failed), patch.object(d, '_item_gen', {'7': 1}),
            patch.object(d, '_recovery_offers', {}), patch.object(d, '_recovery_lock', asyncio.Lock()),
            patch.object(d, '_recovery_authenticated', return_value=True),
            patch.object(d, '_recovery_context_signature', side_effect=lambda _: self.context[0]),
            patch.object(d, '_recovery_candidates', self.candidates), patch.object(d, '_add_to_queue', self.enqueue)]
        for value in self.patches: value.start()
    def tearDown(self):
        for value in reversed(self.patches): value.stop()

    async def test_confirm_is_explicit_context_bound_and_idempotent(self):
        offer = await d.recovery_proposal('f')
        self.assertEqual(offer['retry_scope'], 'failed_tracks')
        with self.assertRaises(d.HTTPException) as raised:
            await d.confirm_recovery('f', d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=False))
        self.assertEqual(raised.exception.detail['code'], 'recovery_not_confirmed')
        self.enqueue.assert_not_awaited()
        body = d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True)
        self.assertEqual((await d.confirm_recovery('f', body))['status'], 'queued')
        self.assertEqual((await d.confirm_recovery('f', body))['status'], 'already_queued')
        self.assertEqual(self.enqueue.await_count, 1)
        kwargs = self.enqueue.await_args.kwargs
        self.assertEqual(set(kwargs['recovery_overrides']), {'7:1'})
        self.assertEqual(kwargs['provider_context'], self.item['_recovery_context'])

    async def test_expiry_context_candidate_change_and_account_block(self):
        offer = await d.recovery_proposal('f')
        d._recovery_offers['f']['expires'] = 0
        with self.assertRaises(d.HTTPException) as raised:
            await d.confirm_recovery('f', d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True))
        self.assertEqual(raised.exception.detail['code'], 'recovery_offer_expired')
        offer = await d.recovery_proposal('f'); self.context[0] = 'new'
        with self.assertRaises(d.HTTPException) as raised:
            await d.confirm_recovery('f', d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True))
        self.assertEqual(raised.exception.detail['code'], 'recovery_context_changed')
        self.enqueue.assert_not_awaited()
        self.context[0] = 'ctx'; offer = await d.recovery_proposal('f'); self.candidates.return_value = []
        with self.assertRaises(d.HTTPException):
            await d.confirm_recovery('f', d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True))
        with patch.object(d, '_recovery_authenticated', return_value=False), self.assertRaises(d.HTTPException):
            await d.recovery_proposal('f')

    async def test_context_changes_during_candidate_await_are_rejected(self):
        async def changed(_):
            self.context[0] = 'changed'; return [self.track]
        self.candidates.side_effect = changed
        with self.assertRaises(d.HTTPException):
            await d.recovery_proposal('f')
        self.assertFalse(d._recovery_offers)

    async def test_same_public_specs_with_changed_private_profile_are_stale(self):
        offer = await d.recovery_proposal('f')
        async def changed(_):
            self.item['_recovery_context']['7:1']['candidate']['_profile'] = 2
            return [self.track]
        self.candidates.side_effect = changed
        with self.assertRaises(d.HTTPException) as raised:
            await d.confirm_recovery('f', d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True))
        self.assertEqual(raised.exception.detail['code'], 'recovery_context_changed')
        self.enqueue.assert_not_awaited()

    async def test_confirmation_does_not_coerce_strings_or_numbers(self):
        from pydantic import ValidationError
        for value in ('true', 1, 'yes'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                d.RecoveryConfirmRequest(proposal_id='p', confirmed=value)


class SessionEpochTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_credentials_after_logout_relogin_invalidate_existing_proposal(self):
        old = Config.defaults(); new = copy.deepcopy(old)
        config = [old]
        item = {'item_id': '7', 'source_id': '7', 'source': 'qobuz', 'media_type': 'track',
            'quality': 4, 'failure_id': 'f', '_generation': 1,
            'recovery': {'eligible': True, 'reason_code': 'repeated_truncation'},
            '_recovery_context': {'7:1': {'candidate': {'to': MID, '_profile': 3}}}}
        track = {'key': '7:1', 'id': '7', 'title': 'Fixture', 'from': HIGH, 'to': MID}
        with ExitStack() as stack:
            enqueue = stack.enter_context(patch.object(d, '_add_to_queue', new=AsyncMock()))
            for mocked in (patch.object(d, 'get_config', side_effect=lambda: config[0]),
                patch.object(d, '_qobuz_context_config', None), patch.object(d, '_qobuz_context_epoch', 0),
                patch('auth.apple_settings', return_value={}), patch.object(d, '_recovery_authenticated', return_value=True),
                patch.object(d, '_recovery_candidates', new=AsyncMock(return_value=[track])),
                patch.object(d, '_failed', [item]), patch.object(d, '_item_gen', {'7': 1}),
                patch.object(d, '_recovery_offers', {}), patch.object(d, '_recovery_lock', asyncio.Lock())):
                stack.enter_context(mocked)
            signature = d._recovery_context_signature('qobuz')
            item['_recovery_source_context'] = signature
            offer = await d.recovery_proposal('f')
            self.assertEqual(d._recovery_context_signature('qobuz'), signature)
            self.assertEqual(d._qobuz_context_epoch, 1)
            # auth.logout drops _config; identical re-login creates a new
            # singleton, even if account/token/settings have the same values.
            config[0] = new
            self.assertNotEqual(d._recovery_context_signature('qobuz'), signature)
            self.assertEqual(d._qobuz_context_epoch, 2)
            with self.assertRaises(d.HTTPException) as raised:
                await d.confirm_recovery('f', d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True))
            self.assertEqual(raised.exception.detail['code'], 'recovery_context_changed')
            enqueue.assert_not_awaited()


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_hash_thread_finishes_before_caller_unwinds(self):
        entered, release = threading.Event(), threading.Event()
        def read():
            entered.set(); release.wait(5); return 'hash'
        task = asyncio.create_task(recovery._read_task(read))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            task.cancel(); await asyncio.sleep(0)
            self.assertFalse(task.done())
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_tool_timeout_is_not_media_corruption_and_cancel_reaps_child(self):
        class Process:
            returncode = None
            calls = 0
            killed = False
            async def communicate(self):
                self.calls += 1
                if self.calls == 1:
                    await asyncio.sleep(30)
                return b'', b''
            def kill(self):
                self.killed = True; self.returncode = -9
        process = Process()
        with patch.object(recovery, 'tool_path', return_value='/fixture/tool'), patch.object(asyncio, 'create_subprocess_exec', new=AsyncMock(return_value=process)):
            result = await recovery.run_tool('ffmpeg', timeout=0.01)
        self.assertEqual(result['status'], 'tool_error'); self.assertTrue(process.killed)
        self.assertEqual(process.calls, 2)
        process = Process()
        with patch.object(recovery, 'tool_path', return_value='/fixture/tool'), patch.object(asyncio, 'create_subprocess_exec', new=AsyncMock(return_value=process)):
            task = asyncio.create_task(recovery.run_tool('ffmpeg'))
            while process.calls == 0: await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertTrue(process.killed); self.assertEqual(process.calls, 2)

    async def test_old_blocked_request_cannot_truncate_requeued_file_or_create_snapshot(self):
        entered, release = threading.Event(), threading.Event()
        class Response:
            status_code = 200
            headers = {'Content-Type': 'audio/flac', 'Content-Length': '4'}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def iter_content(self, **kwargs): yield b'old!'
        def request(*args, **kwargs):
            entered.set(); release.wait(5); return Response()
        with tempfile.TemporaryDirectory() as temporary:
            path = str(Path(temporary) / 'same.flac')
            item = {'item_id': '7', '_generation': 1, 'download_root': temporary}
            generations = {'7': 1}; event = asyncio.Event()
            with patch('requests.get', side_effect=request), patch.object(d, '_item_gen', generations), patch.object(d, '_cancel_events', {'7': event}), patch.object(d, '_active_item', item):
                task = asyncio.create_task(asyncio.to_thread(asyncio.run, d._observed_original_transfer(path, 'http://fixture.invalid', {}, lambda _: None, item)))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                    event.set(); generations['7'] = 2; event.clear()
                    Path(path).write_bytes(b'new task output')
                finally:
                    release.set()
                with self.assertRaises(d._CancelledError): await task
            self.assertEqual(Path(path).read_bytes(), b'new task output')
            self.assertFalse(item.get('_raw_directory'))
            self.assertEqual(list(Path(temporary).glob('.qrip-raw-*')), [])

    async def test_confirmed_queue_context_change_fails_before_adapter_or_network(self):
        item = {'item_id': '7', 'source_id': '7', 'source': 'qobuz', 'media_type': 'track',
            'quality': 4, 'status': 'queued', '_generation': 1, '_recovery_expected_context': 'old'}
        failed = []
        with ExitStack() as stack:
            client = stack.enter_context(patch.object(d, 'QobuzClient'))
            for mocked in (patch.object(d, '_download_queue', [item]), patch.object(d, '_failed', failed),
                patch.object(d, '_downloading', {}), patch.object(d, '_queue_lock', asyncio.Lock()),
                patch.object(d, '_recovery_context_signature', return_value='new'),
                patch.object(d, 'remove_artwork_tempdirs'), patch.object(d, '_active_item', None)):
                stack.enter_context(mocked)
            worker = asyncio.create_task(d._download_worker())
            try:
                async def wait():
                    while not failed: await asyncio.sleep(0.01)
                await asyncio.wait_for(wait(), 3)
                self.assertEqual(failed[0]['error_code'], 'recovery_context_changed')
                self.assertFalse(failed[0].get('recovery', {}).get('eligible', False))
                client.assert_not_called()
            finally:
                worker.cancel(); await asyncio.gather(worker, return_exceptions=True)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'audio tools required for fault-injection fixtures')
class ProbeFixtureTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(); cls.root = Path(cls.temp.name)
        cls.good = cls.root / 'good.flac'
        subprocess.run([shutil.which('ffmpeg'), '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'anoisesrc=sample_rate=192000:duration=1:seed=37', '-c:a', 'flac', '-sample_fmt', 's32', str(cls.good)], check=True, capture_output=True)
        raw = cls.good.read_bytes(); corrupt = bytearray(raw); corrupt[len(raw)//2] ^= 64
        cls.bad = cls.root / 'bad.flac'; cls.bad.write_bytes(corrupt)
        cls.short = cls.root / 'short.flac'; cls.short.write_bytes(raw[:len(raw)//2])
    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()

    async def test_same_crc16_error_can_mean_middle_corruption_or_unknown_truncation(self):
        from verify import verify_flac
        bad_reason, short_reason = verify_flac(str(self.bad)), verify_flac(str(self.short))
        self.assertIn('CRC-16', bad_reason); self.assertIn('CRC-16', short_reason)
        bad = await recovery.probe_media(self.bad, variant=HIGH, integrity_result=bad_reason)
        short = await recovery.probe_media(self.short, variant=HIGH, integrity_result=short_reason)
        self.assertTrue(bad['non_truncation_proven'])
        self.assertFalse(short['non_truncation_proven'])
        self.assertFalse(short['fingerprint_complete'])
        self.assertEqual((bad['strict_decode'], short['strict_decode']), ('media_invalid', 'media_invalid'))
        good = await recovery.probe_media(self.good, variant=HIGH)
        self.assertTrue(good['fingerprint_complete']); self.assertEqual(good['strict_decode'], 'passed')

    async def test_missing_tool_is_not_source_damage(self):
        with patch.object(recovery, 'tool_path', return_value=None):
            result = await recovery.probe_media(self.bad, variant=HIGH)
        self.assertFalse(result['tools_healthy']); self.assertEqual(result['strict_decode'], 'tool_error')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'fault-injection audio tools required')
class QobuzWorkerFixtureTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        ProbeFixtureTests.setUpClass.__func__(cls)
        cls.mid = cls.root / 'mid.flac'
        subprocess.run([shutil.which('ffmpeg'), '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'anoisesrc=sample_rate=96000:duration=1:seed=37', '-c:a', 'flac', '-sample_fmt', 's32', str(cls.mid)], check=True, capture_output=True)
    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()

    async def run_case(self, original, *, confirm=False, http_status=200, target=None, compressed=False, collection=False, declared=True, mime='audio/flac', short_response=None):
        from streamrip.client.qobuz import QobuzClient
        from streamrip.media.track import Track
        from streamrip.media.playlist import Playlist, PendingPlaylistTrack
        from streamrip.metadata.album import AlbumMetadata
        from streamrip.metadata.track import TrackMetadata
        from test_metadata import ALBUM, TRACK
        from contextvars import ContextVar
        position_context = ContextVar('fixture_position', default=2 if collection else 1)
        payloads = {4: original.read_bytes(), 3: (target or self.mid).read_bytes(), 2: self.mid.read_bytes()}
        hits, resolutions = [], []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                profile, position = map(int, self.path.strip('/').split('/'))
                hits.append((profile, position) if collection else profile)
                body = self_good if collection and position == 1 and profile == 4 else payloads[profile]
                if compressed:
                    import gzip
                    body = gzip.compress(body)
                code = http_status if profile == 4 else 200
                self.send_response(code); self.send_header('Content-Type', mime)
                if declared: self.send_header('Content-Length', str(len(body)))
                if compressed: self.send_header('Content-Encoding', 'gzip')
                self.end_headers()
                if short_response is not None and profile == 4 and not (collection and position == 1):
                    body = short_response
                    self.close_connection = True
                try: self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError): pass
            def log_message(self, *args): pass
        self_good = self.good.read_bytes()
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary); cfg = Config.defaults(); cfg.session.qobuz.quality = 4
            cfg.session.downloads.folder = str(output)
            cfg.session.filepaths.track_format = '{tracknumber}_{title}' if collection else '{title}'
            cfg.session.metadata.renumber_playlist_tracks = True
            class Client:
                def __init__(self, *args): pass
                logged_in = True; secret = 'synthetic'; session = SimpleNamespace(headers={})
                async def login(self): pass
                async def _request_file_url(self, track_id, quality, secret):
                    resolutions.append(quality)
                    rate = 192 if quality == 4 else 96
                    return 200, {'url': f'http://127.0.0.1:{server.server_port}/{quality}/{position_context.get()}', 'bit_depth': 24, 'sampling_rate': rate}
                async def get_downloadable(self, track_id, quality):
                    result = await QobuzClient.get_downloadable(self, track_id, quality)
                    result._size = len(payloads[quality]); return result
            async def resolve_track(client, snapshot, database, position=1):
                token = position_context.set(position)
                try:
                    album = copy.deepcopy(ALBUM); album.update(title='Fixture album', tracks_count=2 if collection else 1)
                    source_track = copy.deepcopy(TRACK); source_track.update(id=7, title='Fixture', duration=1, track_number=position, media_number=1)
                    meta = TrackMetadata.from_qobuz(AlbumMetadata.from_qobuz(album), source_track)
                    downloadable = await client.get_downloadable('7', snapshot.session.qobuz.quality)
                    return Track(meta, downloadable, snapshot, str(output), None, database, is_single=not collection)
                finally:
                    position_context.reset(token)
            def pending(_id, client, snapshot, database):
                async def resolve(): return await resolve_track(client, snapshot, database)
                return SimpleNamespace(resolve=resolve)
            def playlist(_id, client, snapshot, database):
                async def resolve():
                    return Playlist('Generated duplicate playlist', snapshot, client, [
                        PendingPlaylistTrack('7', client, snapshot, str(output), 'Generated duplicate playlist', position, database)
                        for position in (1, 2)])
                return SimpleNamespace(resolve=resolve)
            async def pending_track(value):
                return await resolve_track(value.client, value.config, value.db, value.position)
            item = {'item_id': '7', 'source_id': '7', 'source': 'qobuz', 'media_type': 'track',
                'quality': 4, 'status': 'queued', 'total': 0, '_generation': 1}
            if collection:
                item.update(media_type='playlist', catalog_occurrence_ids=['7', '7'])
            queue, completed, failed = [item], [], []
            patches = [
                patch.object(d, 'get_config', return_value=cfg), patch.object(d, 'QobuzClient', Client),
                 patch.object(d, 'PendingSingle', side_effect=pending), patch.object(d, 'PendingPlaylist', side_effect=playlist),
                 patch.object(PendingPlaylistTrack, 'resolve', new=pending_track), patch.object(d, '_estimate_size', new=AsyncMock(return_value=0)),
                 patch.object(d, '_fetch_expected_durations', new=AsyncMock(return_value={'7': 1.})),
                 patch.object(d, 'close_client', new=AsyncMock()), patch.object(d, 'remove_artwork_tempdirs'),
                 patch('streamrip.media.track.add_title'), patch('streamrip.media.track.remove_title'),
                 patch.object(d, '_download_queue', queue), patch.object(d, '_completed', completed), patch.object(d, '_failed', failed),
                 patch.object(d, '_downloading', {}), patch.object(d, '_item_gen', {'7': 1}), patch.object(d, '_pause_events', {}),
                 patch.object(d, '_cancel_events', {}), patch.object(d, '_queue_lock', asyncio.Lock()), patch.object(d, 'start_worker'),
                 patch.object(d, '_recovery_offers', {}), patch.object(d, '_recovery_lock', asyncio.Lock()),
                 patch.object(d, '_recovery_authenticated', return_value=True),
                 patch('auth.apple_settings', return_value={'apple_flac': False, 'apple_quality': 2})
            ]
            with ExitStack() as stack:
                for mocked in patches:
                    stack.enter_context(mocked)
                worker = asyncio.create_task(d._download_worker())
                try:
                    async def wait():
                        # A failure is recorded before the old worker finishes
                        # raw-snapshot cleanup; confirmation needs its queue slot.
                        while (not completed and not failed) or d._downloading:
                            await asyncio.sleep(0.02)
                    await asyncio.wait_for(wait(), 20)
                    result = {'hits': list(hits), 'resolutions': list(resolutions), 'item': item,
                        'completed': bool(completed), 'failed': bool(failed), 'quality_setting': cfg.session.qobuz.quality}
                    if confirm:
                        self.assertTrue(failed); failure = failed[0]
                        retained_before = {path: (d._file_signature(path), recovery._file_hash(path))
                            for path, checked in failure.get('verification_results', {}).items() if checked.get('verified')}
                        # The ordinary proposal endpoints recheck actual source metadata.
                        fake_client = Client(); d._observe_qobuz_variants(fake_client)
                        from contextlib import asynccontextmanager
                        @asynccontextmanager
                        async def context(): yield fake_client
                        async def catalog(*args, **kwargs): return {}, [{'id': '7'}, {'id': '7'}]
                        with patch('auth.qobuz_client', context), patch('search_quality.complete_collection', side_effect=catalog):
                            offer = await d.recovery_proposal(failure['failure_id'])
                            self.assertTrue(offer['eligible'])
                            body = d.RecoveryConfirmRequest(proposal_id=offer['proposal_id'], confirmed=True)
                            self.assertEqual((await d.confirm_recovery(failure['failure_id'], body))['status'], 'queued')
                            self.assertEqual((await d.confirm_recovery(failure['failure_id'], body))['status'], 'already_queued')
                        await asyncio.wait_for(wait(), 20)
                        self.assertTrue(completed)
                        result.update(final=completed[0], hits=list(hits), resolutions=list(resolutions), quality_setting=cfg.session.qobuz.quality)
                        result['retained_unchanged'] = all((d._file_signature(path), recovery._file_hash(path)) == saved
                            for path, saved in retained_before.items())
                    return result
                finally:
                    worker.cancel(); await asyncio.gather(worker, return_exceptions=True)
                    directory = item.get('_raw_directory')
                    if directory: shutil.rmtree(directory, ignore_errors=True)
                    server.shutdown(); server.server_close(); thread.join()

    async def test_complete_repeated_midbody_corruption_automatically_tries_real_next_once(self):
        result = await self.run_case(self.bad)
        self.assertTrue(result['completed']); self.assertFalse(result['failed'])
        self.assertEqual(result['hits'], [4, 4, 4, 3])
        self.assertEqual(result['item']['files'][0]['sample_rate'], 96000)
        self.assertEqual(result['item']['quality_recoveries'][0]['mode'], 'automatic')
        self.assertEqual(result['quality_setting'], 4)

    async def test_one_byte_early_eof_offers_next_source_only_after_confirmation(self):
        result = await self.run_case(self.good, confirm=True, short_response=b'f')
        self.assertEqual(result['hits'], [4] * 6 + [3])
        self.assertEqual(result['final']['files'][0]['sample_rate'], 96000)
        self.assertEqual(result['final']['quality_recoveries'][0]['mode'], 'confirmed')
        self.assertEqual(result['quality_setting'], 4)

    async def test_empty_early_eof_offers_confirmation_without_decode_evidence(self):
        result = await self.run_case(self.good, confirm=True, short_response=b'')
        self.assertEqual(result['hits'], [4] * 6 + [3])
        self.assertEqual(result['final']['quality_recoveries'][0]['reason_code'], 'repeated_short_response')

    async def test_short_response_never_downloads_a_lower_source_without_confirmation(self):
        result = await self.run_case(self.good, short_response=b'f')
        self.assertTrue(result['failed'])
        self.assertTrue(result['item']['recovery']['eligible'])
        self.assertEqual(set(result['hits']), {4})

    async def test_one_byte_response_confirms_only_failed_occurrence_and_preserves_good_file(self):
        result = await self.run_case(self.good, confirm=True, short_response=b'f', collection=True)
        self.assertEqual(result['hits'], [(4, 1)] + [(4, 2)] * 6 + [(3, 2)])
        self.assertTrue(result['retained_unchanged'])
        self.assertEqual(len(result['final']['files']), 2)
        self.assertTrue(all(row['verified'] for row in result['final']['files']))
        self.assertEqual(result['quality_setting'], 4)

    async def test_truncated_body_with_matching_http_length_requires_explicit_confirmation(self):
        result = await self.run_case(self.short, confirm=True)
        self.assertEqual(result['hits'], [4, 4, 4, 3])
        self.assertEqual(result['final']['files'][0]['sample_rate'], 96000)
        self.assertEqual(result['final']['quality_recoveries'][0]['mode'], 'confirmed')
        self.assertEqual(result['quality_setting'], 4)

    async def test_http_5xx_never_resolves_or_downloads_a_lower_variant(self):
        result = await self.run_case(self.bad, http_status=503)
        self.assertTrue(result['failed']); self.assertFalse(result['completed'])
        self.assertTrue(result['hits']); self.assertEqual(set(result['hits']), {4})
        self.assertEqual(set(result['resolutions']), {4})
        self.assertFalse(result['item'].get('recovery', {}).get('eligible', False))

    async def test_broken_lower_does_not_cascade_to_floor_or_publish_recovery(self):
        result = await self.run_case(self.bad, target=self.short)
        self.assertTrue(result['failed']); self.assertFalse(result['completed'])
        self.assertEqual(result['hits'], [4, 4, 4, 3])
        self.assertNotIn(2, result['resolutions'])
        self.assertFalse(result['item'].get('quality_recoveries'))


    async def test_healthy_gzip_original_succeeds_without_auto_eligibility(self):
        result = await self.run_case(self.good, compressed=True)
        self.assertTrue(result['completed']); self.assertFalse(result['failed'])
        self.assertEqual(result['hits'], [4])
        self.assertEqual(result['item']['files'][0]['sample_rate'], 192000)
        self.assertFalse(result['item']['_raw_attempts'][result['item']['files'][0]['path']][0]['transfer_complete'])

    async def test_confirmed_duplicate_playlist_only_lowers_failed_occurrence_and_keeps_numbering(self):
        result = await self.run_case(self.short, confirm=True, collection=True)
        self.assertTrue(result['completed'] or result.get('final'))
        self.assertEqual(result['hits'], [(4, 1), (4, 2), (4, 2), (4, 2), (3, 2)])
        self.assertTrue(result['retained_unchanged'])
        files = result['final']['files']
        self.assertEqual([(file['track_number'], file['sample_rate']) for file in files], [(1, 192000), (2, 96000)])
        self.assertEqual(len(result['final']['quality_recoveries']), 1)
        self.assertEqual(Path(result['final']['quality_recoveries'][0]['path']).name, '02_Fixture.flac')
        self.assertEqual(result['quality_setting'], 4)

    async def test_healthy_unknown_length_original_succeeds_without_complete_transfer_proof(self):
        result = await self.run_case(self.good, declared=False)
        self.assertTrue(result['completed']); self.assertFalse(result['failed'])
        self.assertEqual(result['hits'], [4])
        receipt = result['item']['_raw_attempts'][result['item']['files'][0]['path']][0]
        self.assertIsNone(receipt['declared_bytes']); self.assertFalse(receipt['transfer_complete'])

    async def test_html_200_never_resolves_or_downloads_a_lower_variant(self):
        result = await self.run_case(self.bad, mime='text/html')
        self.assertTrue(result['failed']); self.assertEqual(set(result['hits']), {4})
        self.assertEqual(set(result['resolutions']), {4})
        self.assertFalse(result['item'].get('recovery', {}).get('eligible', False))
