"""Replay single-worker contention without an Apple account or a VM (#134)."""
import asyncio
from contextlib import ExitStack, asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from apple_music import AppleMusicBackend
from apple_runtime_probe import probe_native
import apple_worker as worker


URL = 'http://127.0.0.1:18134'
INFO = {'version': '1.0.0', 'protocol_version': 1, 'architecture': 'arm64-v8a',
    'profile': 'apple-music-1109-arm64-v8a', 'context_supported': True,
    'context_format': 'temari', 'decryption': 'client_side'}
CONTEXT = {'profile': INFO['profile'], 'ctx': 'fixture-context', 'state': 'fixture-state'}
BUSY = {'error': {'code': 'worker_busy', 'retryable': True, 'restart_required': False}}


@asynccontextmanager
async def native_http_fixture():
    """A real loopback HTTP boundary, not an Apple/native DRM implementation."""
    state = SimpleNamespace(busy_left=2, calls=[], hold_session=False, release_on_busy=False,
        holding=threading.Event(), release=threading.Event())
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args): pass
        def do_GET(self):
            path = self.path.split('?', 1)[0]
            state.calls.append(path)
            status, body = 200, CONTEXT
            release_after_reply = False
            if path == '/info': body = INFO
            elif path == '/session':
                if state.hold_session:
                    state.holding.set(); state.release.wait(2)
                body = {'state': 'authenticated', 'storefront': 'cn'}
            elif path == '/key' and state.holding.is_set() and not state.release.is_set():
                status, body = 503, BUSY
                release_after_reply = state.release_on_busy
            elif path == '/key' and state.busy_left:
                state.busy_left -= 1; status, body = 503, BUSY
            data = json.dumps(body).encode()
            self.send_response(status); self.send_header('Content-Length', str(len(data)))
            self.send_header('Content-Type', 'application/json'); self.end_headers()
            try: self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError): pass
            if release_after_reply: state.release.set()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', state
    finally:
        state.release.set()
        await asyncio.to_thread(server.shutdown)
        thread.join(); server.server_close()


class WorkerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.backend = AppleMusicBackend(Path(self.temporary))
        self.clients = []
        self.calls = []
        self.holding = asyncio.Event()
        self.release = asyncio.Event()
        self.hold_session = False
        self.busy_left = 0
        original = httpx.AsyncClient

        def client(**kwargs):
            value = original(transport=httpx.MockTransport(self.respond), **kwargs)
            self.clients.append(value)
            return value

        self.stack.enter_context(patch('httpx.AsyncClient', side_effect=client))
        candidate = SimpleNamespace(storefront='cn', active_subscription=True, aclose=AsyncMock(),
            http=SimpleNamespace(client=SimpleNamespace(event_hooks={'response': []})))
        self.stack.enter_context(patch('gamdl.api.AppleMusicApi.from_wrapper', new=AsyncMock(return_value=candidate)))
        await self.backend.connect_wrapper(URL)
        # Disable Gamdl's generic retries: the worker-specific policy must work
        # independently instead of restarting an entire song until it gets lucky.
        self.backend.wrapper.http.retry.total = 0

    async def asyncTearDown(self):
        self.release.set()
        await self.backend.close()
        for client in self.clients:
            await client.aclose()
        self.stack.close()

    async def respond(self, request):
        self.calls.append((request.method, request.url.path))
        if request.url.path == '/info':
            return httpx.Response(200, json=INFO)
        if request.url.path == '/session':
            if self.hold_session:
                self.holding.set()
                await self.release.wait()
            return httpx.Response(200, json={'state': 'authenticated', 'storefront': 'cn', 'operations': 1})
        if request.url.path == '/key':
            if self.holding.is_set() and not self.release.is_set():
                return httpx.Response(503, json=BUSY)
            if self.busy_left:
                self.busy_left -= 1
                return httpx.Response(503, json=BUSY)
            return httpx.Response(200, json=CONTEXT)
        raise AssertionError(request.url.path)

    async def test_health_request_and_context_use_one_worker_queue(self):
        self.hold_session = True
        health = asyncio.create_task(probe_native(URL, previously_verified=True))
        await asyncio.wait_for(self.holding.wait(), 1)
        context = asyncio.create_task(self.backend.wrapper.get_context('1', 'skd://fixture-secret'))
        await asyncio.sleep(.02)
        self.release.set()
        self.assertTrue(await health)
        self.assertEqual(await context, CONTEXT)

    async def test_busy_context_recovers_inside_one_request(self):
        self.busy_left = 2
        self.assertEqual(await self.backend.wrapper.get_context('1', 'skd://fixture-secret'), CONTEXT)
        self.assertEqual(self.calls.count(('GET', '/key')), 3)


class WorkerQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        # Socket fixtures need room for host scheduling and connection setup.
        # Only the two deadline tests below intentionally shrink this budget.
        self.stack.enter_context(patch.multiple(worker, WAIT_SECONDS=5, RETRY_DELAY=.005, MAX_RETRY_DELAY=.01))
        from apple_session_lifecycle import Recorder
        self.recorder = Recorder()
        self.stack.enter_context(patch('apple_session_lifecycle.get_recorder', return_value=self.recorder))
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()
        self.stack.close()

    def client(self, respond, *, base=URL):
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        self.clients.append(client)
        worker.install_client(client, base)
        return client

    async def test_two_clients_share_queue_and_preserve_request_data(self):
        active = maximum = 0
        async def respond(request):
            nonlocal active, maximum
            active += 1; maximum = max(maximum, active)
            self.assertEqual(request.url.params['uri'], 'skd://private-secret')
            await asyncio.sleep(.01)
            active -= 1
            return httpx.Response(200, json=CONTEXT)
        one, two = self.client(respond), self.client(respond)
        await asyncio.gather(*(client.get(URL+'/key', params={'uri': 'skd://private-secret'}) for client in [one, two]*3))
        self.assertEqual(maximum, 1)
        recent = worker.snapshot(URL)['recent']
        self.assertEqual(len(recent), 6)
        self.assertTrue(any(row.get('blocking_operation') == 'context' for row in recent))
        self.assertNotIn('private', json.dumps(worker.snapshot(URL)))

    async def test_distinct_services_and_upstream_requests_are_not_serialized_together(self):
        active = maximum = 0
        entered = asyncio.Event()
        async def respond(request):
            nonlocal active, maximum
            active += 1; maximum = max(maximum, active)
            if active == 3: entered.set()
            await asyncio.wait_for(entered.wait(), 1)
            active -= 1
            return httpx.Response(200, json={})
        one = self.client(respond)
        two = self.client(respond, base='http://127.0.0.1:18135')
        await asyncio.gather(one.get(URL+'/key'), two.get('http://127.0.0.1:18135/key'),
            one.get('https://catalog.invalid/key'))
        self.assertEqual(maximum, 3)

    async def test_only_explicit_safe_busy_get_is_retried(self):
        for status, body in [(502, BUSY), (401, BUSY), (403, BUSY),
                (503, {'error': {'code': 'worker_busy', 'retryable': False, 'restart_required': False}}),
                (503, {'error': {'code': 'worker_busy', 'retryable': True, 'restart_required': True}}),
                (503, {'error': {'code': 'worker_busy', 'retryable': 1, 'restart_required': 0}}),
                (503, {'error': {'code': 'worker_busy'}}),
                (503, {'error': {'code': 'worker_unavailable', 'retryable': True, 'restart_required': False}}),
                (503, []), (503, None), (503, {'error': 'private-secret'}),
                (503, {**BUSY, 'raw': 'x'*16384})]:
            calls = []
            def respond(request):
                calls.append(request)
                return httpx.Response(status, json=body)
            with self.subTest(status=status, body=type(body).__name__):
                result = await self.client(respond).get(URL+'/key')
                self.assertEqual(result.status_code, status)
                self.assertEqual(len(calls), 1)

    async def test_password_code_restore_and_close_posts_are_never_replayed(self):
        for path in ['/session/login', '/session/challenge', '/session/restore', '/session/close']:
            calls = []
            def respond(request):
                calls.append(request)
                return httpx.Response(503, json=BUSY)
            with self.subTest(path=path):
                result = await self.client(respond).post(URL+path, json={'password': 'private-secret'})
                self.assertEqual(result.status_code, 503)
                self.assertEqual(len(calls), 1)
        self.assertNotIn('private', json.dumps(worker.snapshot(URL)))

    async def test_healthy_and_unverified_probes_skip_busy_native_worker_but_check_identity(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def respond(request):
            calls.append(request.url.path)
            if request.url.path == '/info':
                return httpx.Response(200, json=INFO)
            if request.url.path == '/key':
                entered.set(); await release.wait()
                return httpx.Response(200, json=CONTEXT)
            raise AssertionError('health must not enter /session while native audio is running')
        client = self.client(respond)
        context = asyncio.create_task(client.get(URL+'/key'))
        await entered.wait()
        original = httpx.AsyncClient
        try:
            with patch('apple_runtime_probe.httpx.AsyncClient', side_effect=lambda **kwargs:
                    original(transport=httpx.MockTransport(respond), **kwargs)):
                self.assertTrue(await probe_native(URL, previously_verified=True))
                self.assertFalse(await probe_native(URL, previously_verified=False))
            self.assertEqual(calls, ['/key', '/info', '/info'])
        finally:
            release.set(); await context

    async def test_busy_backoff_does_not_block_verification_code_or_pending_challenge(self):
        busy_seen = asyncio.Event()
        complete = False
        async def respond(request):
            nonlocal complete
            if request.url.path == '/key' and not complete:
                busy_seen.set()
                return httpx.Response(503, json=BUSY)
            if request.url.path == '/session/challenge' and request.method == 'POST':
                complete = True
            return httpx.Response(200, json=CONTEXT)
        client = self.client(respond)
        context = asyncio.create_task(client.get(URL+'/key'))
        await busy_seen.wait()
        await client.get(URL+'/session/challenge')
        await client.post(URL+'/session/challenge', json={'code': '123456'})
        self.assertEqual((await context).status_code, 200)
        self.assertGreater(worker.snapshot(URL)['recent'][-1]['busy_retries'], 0)

    async def test_cancelling_waiter_does_not_release_another_request_or_poison_next_request(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def respond(request):
            calls.append(request.url.path)
            if request.url.path == '/playback':
                entered.set(); await release.wait()
            return httpx.Response(200, json={})
        client = self.client(respond)
        first = asyncio.create_task(client.get(URL+'/playback'))
        await entered.wait()
        second = asyncio.create_task(client.get(URL+'/key'))
        await asyncio.sleep(.01)
        self.assertEqual(worker.snapshot(URL)['pending'][-1]['blocking_operation'], 'playback')
        second.cancel()
        with self.assertRaises(asyncio.CancelledError): await second
        self.assertEqual(worker.snapshot(URL)['active']['operation'], 'playback')
        self.assertGreaterEqual(worker.snapshot(URL)['active']['elapsed_ms'], 0)
        self.assertEqual(calls, ['/playback'])
        release.set(); await first
        self.assertEqual((await client.get(URL+'/key')).status_code, 200)

    async def test_busy_backoff_cancels_promptly_and_later_request_can_recover(self):
        self.stack.enter_context(patch.object(worker, 'WAIT_SECONDS', 2))
        entered = asyncio.Event()
        busy = True
        def respond(request):
            entered.set()
            return httpx.Response(503, json=BUSY) if busy else httpx.Response(200, json=CONTEXT)
        client = self.client(respond)
        task = asyncio.create_task(client.get(URL+'/key'))
        await entered.wait(); await asyncio.sleep(.001)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertFalse(worker.has_work(URL))
        self.assertEqual(worker.snapshot(URL)['recent'][-1]['state'], 'cancelled')
        busy = False
        self.assertEqual((await client.get(URL+'/key')).status_code, 200)

    async def test_local_queue_timeout_does_not_invent_http_status_or_unlock_active_command(self):
        self.stack.enter_context(patch.object(worker, 'WAIT_SECONDS', .12))
        entered, release = asyncio.Event(), asyncio.Event()
        async def respond(request):
            entered.set(); await release.wait()
            return httpx.Response(200, json={})
        client = self.client(respond)
        first = asyncio.create_task(client.get(URL+'/playback'))
        await entered.wait()
        try:
            with self.assertRaises(worker.WorkerBusyTimeout) as error:
                await client.get(URL+'/key')
            self.assertIsNone(error.exception.status_code)
            self.assertNotIn('bridge_code', error.exception._qrip_request_diagnostic)
            self.assertEqual(worker.snapshot(URL)['active']['operation'], 'playback')
            self.assertEqual(worker.snapshot(URL)['recent'][-1]['state'], 'wait_timeout')
            self.assertGreaterEqual(worker.snapshot(URL)['recent'][-1]['wait_ms'], 100)
        finally:
            release.set(); await first

    async def test_cancel_at_lock_handoff_is_not_swallowed_and_releases_the_acquired_lock(self):
        for queued in (False, True):
            gate = worker.Gate()
            entered = asyncio.Event()
            task = None
            class Lock(asyncio.Lock):
                async def acquire(self):
                    entered.set()
                    result = await super().acquire()
                    task.cancel()
                    return result
            gate.lock = Lock()
            if queued: await asyncio.Lock.acquire(gate.lock)
            send = AsyncMock(return_value=httpx.Response(200, json=CONTEXT))
            with self.subTest(queued=queued):
                task = asyncio.create_task(gate.request(send, 'context', 'wrapper_context', retry_busy=True))
                await entered.wait()
                if queued: gate.lock.release()
                with self.assertRaises(asyncio.CancelledError): await task
                self.assertFalse(gate.lock.locked())
                self.assertFalse(gate.pending)
                send.assert_not_awaited()

    async def test_busy_deadline_is_not_multiplied_by_gamdl_retries_and_keeps_safe_error(self):
        self.stack.enter_context(patch.object(worker, 'WAIT_SECONDS', .12))
        from gamdl.transport import ApiHttpClient
        from apple_download_diagnostics import observe_download_requests, download_diagnostic
        from apple_music import public_error
        calls = []
        def respond(request):
            calls.append(request)
            return httpx.Response(503, json={**BUSY, 'secret': 'private-secret'})
        http = ApiHttpClient('wrapper', client=self.client(respond), retries=3)
        observe_download_requests(http)
        start = asyncio.get_running_loop().time()
        with self.assertRaises(worker.WorkerBusyTimeout) as error:
            await http.request_json('GET', URL+'/key', params={'uri': 'skd://private-secret'}, operation='wrapper_context')
        self.assertLess(asyncio.get_running_loop().time()-start, .5)
        self.assertGreater(len(calls), 1)
        self.assertLess(len(calls), 25)
        self.assertEqual(public_error(error.exception)['code'], 'runtime_busy')
        failure = download_diagnostic(error.exception, stage='transfer')
        self.assertEqual(failure['reason'], 'timeout')
        self.assertEqual(failure['exceptions'][0]['bridge_code'], 'worker_busy')
        self.assertEqual(failure['exceptions'][0]['http_status'], 503)
        self.assertNotIn('private', json.dumps([failure, worker.snapshot(URL)]))

    async def test_network_errors_are_not_replayed_by_worker_policy(self):
        calls = []
        def respond(request):
            calls.append(request)
            raise httpx.ReadTimeout('private-secret')
        with self.assertRaises(httpx.ReadTimeout): await self.client(respond).get(URL+'/key')
        self.assertEqual(len(calls), 1)
        self.assertNotIn('private', json.dumps(worker.snapshot(URL)))

    async def test_session_endpoint_exports_worker_snapshot_after_recovery(self):
        import apple_integration as apple
        from apple_session_lifecycle import Recorder
        client = self.client(lambda request: httpx.Response(200, json=CONTEXT))
        await client.get(URL+'/key', params={'uri': 'skd://private-secret'})
        with patch.object(apple, 'wrapper_url', return_value=URL), \
                patch('apple_session_lifecycle.get_recorder', return_value=Recorder()):
            report = await apple.apple_session_diagnostics()
        self.assertEqual(report['apple_worker']['recent'][-1]['state'], 'completed')
        self.assertNotIn('private', json.dumps(report))

    async def test_busy_recovery_evidence_survives_a_fresh_recorder(self):
        from apple_session_lifecycle import Recorder
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'lifecycle.json'
            recorder = Recorder(path)
            replies = [httpx.Response(503, json=BUSY), httpx.Response(200, json=CONTEXT)]
            client = self.client(lambda request: replies.pop(0))
            with patch('apple_session_lifecycle.get_recorder', return_value=recorder):
                await client.get(URL+'/key', params={'uri': 'skd://private-secret'})
            restored = Recorder(path).snapshot()
            event = next(row for row in restored['events'] if row['event'] == 'worker_request')
            self.assertEqual(event['worker_operation'], 'context')
            self.assertEqual(event['worker_state'], 'completed')
            self.assertEqual(event['worker_busy_retries'], 1)
            self.assertEqual(event['http_status'], 200)
            self.assertNotIn('private', json.dumps(restored))

    async def test_real_loopback_http_context_waits_then_recovers(self):
        from gamdl.api.wrapper import WrapperApi
        async with native_http_fixture() as (url, state), httpx.AsyncClient(trust_env=False) as client:
            worker.install_client(client, url)
            wrapper = await WrapperApi.create(base_url=url, client=client)
            try:
                self.assertEqual(await wrapper.get_context('1', 'skd://private-secret'), CONTEXT)
                self.assertEqual(state.calls.count('/key'), 3)
                self.assertEqual(worker.snapshot(url)['recent'][-1]['busy_retries'], 2)
            finally:
                await wrapper.aclose()

    async def test_cancelled_http_probe_can_leave_native_work_but_next_context_waits_for_it(self):
        from gamdl.api.wrapper import WrapperApi
        async with native_http_fixture() as (url, state), httpx.AsyncClient(trust_env=False) as client:
            worker.install_client(client, url)
            wrapper = await WrapperApi.create(base_url=url, client=client)
            state.hold_session = True; state.busy_left = 0
            probe = asyncio.create_task(client.get(url+'/session'))
            await asyncio.to_thread(state.holding.wait, 1)
            probe.cancel()
            with self.assertRaises(asyncio.CancelledError): await probe
            self.assertFalse(worker.has_work(url))
            # The remote IPC operation survives the disconnected HTTP caller.
            # Wait for its release rather than repeating the entire download.
            state.release_on_busy = True
            try:
                self.assertEqual(await wrapper.get_context('1', 'skd://fixture-key'), CONTEXT)
                self.assertGreater(worker.snapshot(url)['recent'][-1]['busy_retries'], 0)
            finally:
                await wrapper.aclose()

    async def test_exhausted_busy_is_not_retried_as_three_whole_downloads(self):
        from apple_provider import AppleMusicProvider
        from apple_music import AppleMusicError, public_error
        from gamdl.transport import ApiHttpClient
        from test_apple_provider import SONG
        provider = AppleMusicProvider()
        provider.api = SimpleNamespace(storefront='cn', aclose=AsyncMock())
        http = ApiHttpClient('wrapper', client=self.client(lambda request: httpx.Response(503, json=BUSY)), retries=0)
        async def transfer(*args):
            try:
                await http.request_json('GET', URL+'/key', operation='wrapper_context')
            except worker.WorkerBusyTimeout as error:
                raise RuntimeError('private-secret') from error
        item = {'item_id': 'apple_music:track:1', 'source_id': '1', 'media_type': 'track', 'quality': 2}
        try:
            with tempfile.TemporaryDirectory() as directory, \
                    patch.object(provider, '_track_records', new=AsyncMock(return_value=(SONG, [SONG]))), \
                    patch.object(provider, '_download_song', side_effect=transfer) as download, \
                    patch.object(provider, '_recovery_candidates_unlocked', new=AsyncMock(return_value=[])), \
                    patch('apple_session_lifecycle.observe', new=AsyncMock()):
                with self.assertRaises(AppleMusicError) as error:
                    await provider.download_item(item, {'download_folder': directory}, asyncio.Event(), asyncio.Event())
                self.assertEqual(download.await_count, 1)
                self.assertEqual(item['failed_tracks'][0]['code'], 'runtime_busy')
                self.assertFalse(list(Path(directory).rglob('*.m4a')))
                self.assertTrue(provider.status()['authenticated'])
        finally:
            await provider.close()


class WorkerSchemaTests(unittest.TestCase):
    def test_bounded_allowlist_omits_secrets_unknown_operations_and_malformed_types(self):
        value = {'schema_version': 1, 'active': {'operation': 'context', 'state': 'busy',
            'blocking_operation': 'playback', 'uri': 'private-secret', 'elapsed_ms': 2, 'http_status': 503},
            'pending': [{'operation': 'private-secret'}, {'operation': []}, None],
            'recent': [{'operation': 'login', 'state': ['private-secret'], 'wait_ms': True,
                'busy_retries': -1, 'http_status': 999, 'raw': 'private-secret'}]*40}
        result = worker.sanitize(value)
        self.assertEqual(len(result['recent']), 32)
        self.assertEqual(result['pending'], [])
        self.assertEqual(result['recent'][-1], {'operation': 'login'})
        self.assertEqual(result['active']['blocking_operation'], 'playback')
        self.assertNotIn('private', json.dumps(result))
        for value in [None, [], {'schema_version': True}, {'schema_version': 2}]:
            self.assertIsNone(worker.sanitize(value))
        # Windows' loop clock can stay on one tick across a short sleep. Check
        # the duration calculation with a fixed clock, not a millisecond floor.
        gate = worker.Gate()
        gate.active = {'operation': 'context', 'state': 'running', '_started': 4.0}
        gate.pending = [gate.active]
        with patch.object(worker, '_gate', return_value=gate), \
                patch('apple_worker.asyncio.get_running_loop', return_value=SimpleNamespace(time=lambda: 4.321)):
            self.assertEqual(worker.snapshot(URL)['active']['elapsed_ms'], 321)
