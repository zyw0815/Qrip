"""The sign-in connectivity test is opt-in, read-only and independent of account state."""
import asyncio
import json
import os
import socket
import ssl
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

import apple_integration
import server


class ConnectivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import apple_login_check as check
        self.check = check
        self.previous = check.latest()
        check._last = None
        self.addCleanup(setattr, check, '_last', self.previous)
        self.runtime = SimpleNamespace(_state={'state': 'ready'},
            _lima=lambda: ('bin', 'home', 'demo', 'unit'), _managed_record=lambda config: {'bootstrap_complete': True},
            _command=AsyncMock(return_value='{"idmsa":"ok","gsa":"certificate","token":"NOT-SAFE","clock":1200}'))
        self.runtime.prepare = AsyncMock(side_effect=AssertionError('never prepare for a diagnostic'))
        self.runtime.stop = AsyncMock(side_effect=AssertionError('never stop for a diagnostic'))
        self.host = AsyncMock(return_value='ok')
        for ctx in [patch('apple_runtime.get_runtime', return_value=self.runtime),
                    patch.object(check, '_host', self.host), patch.object(server, '_API_TOKEN', 'fixture'),
                    patch.object(apple_integration, 'wrapper_request', new=AsyncMock(side_effect=AssertionError('no login')))]:
            ctx.start()
            self.addCleanup(ctx.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),
            base_url='http://testserver', headers={'Authorization': 'Bearer fixture'})
        self.addAsyncCleanup(self.client.aclose)

    async def test_only_an_explicit_authorized_action_opens_fixed_tls_connections(self):
        api = '/apple/login-connection-check'
        self.assertIsNone((await self.client.get('/apple/session-diagnostics')).json().get('apple_login_check'))
        self.assertEqual((await self.client.get(api)).status_code, 405)
        self.assertEqual((await self.client.post(api, headers={'Authorization': 'Bearer unknown'})).status_code, 401)
        self.host.assert_not_awaited()
        result = (await self.client.post(api, json={'host': 'NOT-SAFE', 'account': 'NOT-SAFE'})).json()
        self.assertEqual(result['desktop'], {'idmsa': 'ok', 'gsa': 'ok'})
        self.assertEqual(result['guest'], {'idmsa': 'ok', 'gsa': 'certificate'})
        self.assertEqual(result['guest_kind'], 'lima')
        self.assertTrue(result['clock_differs'])
        self.assertEqual({call.args[0] for call in self.host.await_args_list}, {'idmsa.apple.com', 'gsa.apple.com'})
        self.assertEqual(self.host.await_count, 2)
        self.assertNotIn('NOT-SAFE', json.dumps(result))
        call = self.runtime._command.await_args
        self.assertEqual(call.args[:2], ('shell', 'demo'))
        self.assertIn('/var/lib/qrip-wrapper/etc/ssl/certs/ca-certificates.crt', call.args)
        self.assertNotIn('NOT-SAFE', repr(call))
        report = (await self.client.get('/apple/session-diagnostics')).json()
        self.assertEqual(report['apple_login_check'], result)
        self.assertEqual(self.host.await_count, 2)

    async def test_external_or_stopped_guest_is_not_started(self):
        for state, config in [('stopped', ('bin', 'home', 'demo', 'unit')), ('ready', None)]:
            self.runtime._state = {'state': state}
            self.runtime._lima = lambda: config
            result = await self.check.run(self.runtime)
            self.assertEqual(result['guest']['gsa'], 'unavailable')
        self.runtime._command.assert_not_awaited()
        self.runtime.prepare.assert_not_awaited()
        self.runtime.stop.assert_not_awaited()

    async def test_wsl_requires_owned_running_keepalive_and_uses_its_own_ca_path(self):
        self.runtime.wsl = SimpleNamespace(_keepalive=MagicMock(), run=MagicMock())
        self.runtime._file = AsyncMock(return_value='{"idmsa": "ok", "gsa": "timeout"}')
        self.runtime._owned_running = False
        self.runtime.wsl._keepalive.poll.return_value = None
        await self.check.run(self.runtime)
        self.runtime._owned_running = True
        self.runtime.wsl._keepalive.poll.return_value = 1
        await self.check.run(self.runtime)
        self.runtime._file.assert_not_awaited()
        self.runtime.wsl._keepalive.poll.return_value = None
        result = await self.check.run(self.runtime)
        self.assertEqual(result['guest_kind'], 'wsl2')
        self.assertEqual(result['guest']['gsa'], 'timeout')
        self.assertIn('/var/lib/qrip-wrapper/rootfs/etc/ssl/certs/ca-certificates.crt', self.runtime._file.await_args.args)
        self.runtime._file.assert_awaited_once()

    async def test_bad_guest_results_and_timeout_never_escape_into_report(self):
        for value in ['NOT-SAFE', '[]', '{"idmsa":[],"gsa":"NOT-SAFE"}', 'a' * 8200, TimeoutError('NOT-SAFE')]:
            if isinstance(value, Exception):
                self.runtime._command.side_effect = value
            else:
                self.runtime._command.return_value = value
            result = await self.check.run(self.runtime)
            self.assertEqual(result['guest'], {'idmsa': 'unavailable', 'gsa': 'unavailable'})
            self.assertNotIn('NOT-SAFE', json.dumps(self.check.latest()))

    async def test_overlapping_checks_share_a_bounded_flight(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def check(_):
            entered.set()
            await release.wait()
            return 'dns'
        self.host.side_effect = check
        first = asyncio.create_task(self.check.run(self.runtime))
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(self.check.run(self.runtime))
        await asyncio.sleep(0)
        release.set()
        self.assertEqual(await first, await second)
        self.assertEqual(self.host.await_count, 2)
        self.runtime._command.assert_awaited_once()


class TlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_verifies_the_hostname_sends_no_application_bytes_and_closes(self):
        import apple_login_check as check
        writer = MagicMock()
        with patch('asyncio.open_connection', new=AsyncMock(return_value=(None, writer))) as connect:
            self.assertEqual(await check._host('idmsa.apple.com'), 'ok')
        kwargs = connect.await_args.kwargs
        self.assertEqual(kwargs['server_hostname'], 'idmsa.apple.com')
        self.assertTrue(kwargs['ssl'].check_hostname)
        self.assertEqual(kwargs['ssl'].verify_mode, ssl.CERT_REQUIRED)
        writer.write.assert_not_called()
        writer.close.assert_called_once()

    async def test_host_failures_are_classified_without_emitting_error_text(self):
        import apple_login_check as check
        for cls, expected in [(socket.gaierror, 'dns'), (TimeoutError, 'timeout'), (OSError, 'connection'),
                (ssl.SSLCertVerificationError, 'certificate'), (ssl.SSLError, 'tls')]:
            with self.subTest(error=cls), patch('asyncio.open_connection', new=AsyncMock(side_effect=cls('NOT-SAFE'))):
                self.assertEqual(await check._host('gsa.apple.com'), expected)

    def test_actual_guest_script_checks_the_selected_bundle_without_sending_user_data(self):
        import apple_login_check as check
        from contextlib import redirect_stdout
        from io import StringIO
        stream = StringIO()
        from pathlib import Path
        import certifi
        ca = Path(certifi.where()).resolve()
        with patch('sys.argv', ['-', str(ca)]), patch('sys.platform', 'darwin'), patch('ssl.create_default_context') as context, \
                patch('socket.create_connection', side_effect=[socket.gaierror('NOT-SAFE'), ssl.SSLCertVerificationError('NOT-SAFE')]) as connect, \
                redirect_stdout(stream):
            exec(compile(check.GUEST_SCRIPT, '<guest-check>', 'exec'), {'__name__': '__main__'})
        context.assert_called_once_with(cadata=ca.read_text('ascii'))
        self.assertEqual({args.args[0][0] for args in connect.call_args_list}, {'idmsa.apple.com', 'gsa.apple.com'})
        self.assertNotIn('NOT-SAFE', stream.getvalue())
        data = json.loads(stream.getvalue())
        self.assertEqual({data['idmsa'], data['gsa']}, {'dns', 'certificate'})


class CertificateCheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import apple_login_check as check
        from apple_runtime import RUNTIME_CA_SHA256
        self.check = check
        self.old = RUNTIME_CA_SHA256
        self.real_host = check._host
        self.runtime = SimpleNamespace(_state={'state': 'ready'}, _lock=asyncio.Lock(),
            _lima=lambda: ('binary', 'home', 'demo', 'unit'),
            _managed_record=lambda config: {'bootstrap_complete': True}, _command=AsyncMock())
        self.host = AsyncMock(return_value='ok')
        self.path = '/apple/login-certificate-update'
        for ctx in [patch.object(check, '_last', None), patch.object(check, '_host', self.host),
                    patch('apple_runtime.get_runtime', return_value=self.runtime),
                    patch.object(server, '_API_TOKEN', 'fixture'), patch.object(apple_integration, '_pending_account', None),
                    patch.object(apple_integration, '_logout_pending', return_value=False),
                    patch.object(apple_integration, '_session_lock', asyncio.Lock()),
                    patch.object(apple_integration, 'wrapper_request', side_effect=AssertionError('no login'))]:
            ctx.start()
            self.addCleanup(ctx.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),
            base_url='http://testserver', headers={'Authorization': 'Bearer fixture'})
        self.addAsyncCleanup(self.client.aclose)

    def raw(self, **updates):
        import time
        return json.dumps(dict({'idmsa': 'ok', 'gsa': 'certificate', 'errors': {'gsa': 20},
            'clock': int(time.time()), 'ca': self.old}, **updates))

    async def test_certificate_codes_are_classified_by_endpoint_and_not_by_server_text(self):
        for code, reason in [(2, 'issuer'), (20, 'issuer'), (21, 'issuer'), (18, 'self_signed'),
                (19, 'untrusted_root'), (9, 'not_yet_valid'), (10, 'expired'), (23, 'revoked'),
                (62, 'hostname'), (64, 'hostname'), (99999, 'other'), (True, 'other'), ('secret', 'other')]:
            with self.subTest(code=code):
                self.runtime._command.return_value = self.raw(errors={'gsa': code, 'idmsa': 20, 'token': 'secret'})
                result = await self.check.run(self.runtime)
                self.assertEqual(result['certificate_errors']['guest'], {'gsa': reason})
                self.assertEqual(result['ca_status'], 'factory')
                self.assertEqual(result.get('ca_update') == 'available', reason in ('issuer', 'untrusted_root'))
                self.assertNotIn('secret', json.dumps(result))
                self.assertNotIn(self.old, json.dumps(result))

    async def test_no_repair_for_unknown_bundle_mixed_network_or_unsynchronized_clocks(self):
        for data in [self.raw(idmsa='timeout'), self.raw(ca='SECRET'), self.raw(ca=[]),
                     self.raw(ca=self.check.CA_SHA256), self.raw(clock=1), self.raw(clock=None),
                     self.raw(errors=['secret']), self.raw(gsa='ok')]:
            self.runtime._command.return_value = data
            result = await self.check.run(self.runtime)
            self.assertNotEqual(result.get('ca_update'), 'available')
            self.assertNotIn('SECRET', json.dumps(result))
        self.host.return_value = ('certificate', 62)
        self.runtime._command.return_value = self.raw()
        result = await self.check.run(self.runtime)
        self.assertEqual(result['certificate_errors']['desktop'], {'idmsa': 'hostname', 'gsa': 'hostname'})
        self.assertNotEqual(result.get('ca_update'), 'available')

    async def test_update_is_explicit_authorized_and_rechecks_before_and_after_write(self):
        self.assertEqual((await self.client.get(self.path)).status_code, 405)
        self.assertEqual((await self.client.post(self.path, headers={'Authorization': 'Bearer wrong'})).status_code, 401)
        self.runtime._command.assert_not_awaited()
        self.runtime._command.side_effect = [self.raw(), '{"updated":true}',
            self.raw(gsa='ok', ca=self.check.CA_SHA256)]
        result = (await self.client.post(self.path, json={'path': 'SECRET', 'ca': 'SECRET'})).json()
        self.assertEqual(result['ca_update'], 'updated')
        self.assertEqual(result['ca_status'], 'current')
        self.assertEqual(result['guest']['gsa'], 'ok')
        self.assertEqual(self.runtime._command.await_count, 3)
        calls = self.runtime._command.await_args_list
        self.assertEqual(calls[0].kwargs['input'], calls[2].kwargs['input'])
        self.assertNotEqual(calls[0].kwargs['input'], calls[1].kwargs['input'])
        self.assertNotIn(b'SECRET', calls[1].kwargs['input'])
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertEqual(self.check.latest(), result)
        self.assertEqual(self.host.await_count, 4)

    async def test_unverified_or_stale_updates_never_report_success(self):
        for second in ['{"updated":false}', '{"updated":"true"}', '{"updated":true}', TimeoutError('SECRET')]:
            self.runtime._command.side_effect = [self.raw(), second, self.raw()]
            result = (await self.client.post(self.path)).json()
            self.assertEqual(result['ca_update'], 'failed')
            self.assertNotIn('SECRET', json.dumps(result))
        for first in [self.raw(clock=0), self.raw(ca='SECRET'), self.raw(gsa='ok')]:
            self.runtime._command.reset_mock()
            self.runtime._command.side_effect = [first]
            result = (await self.client.post(self.path)).json()
            self.assertEqual(result['ca_update'], 'blocked')
            self.runtime._command.assert_awaited_once()

    async def test_busy_session_download_and_runtime_do_not_write(self):
        from fastapi import HTTPException
        for lock in [self.runtime._lock, apple_integration._session_lock]:
            async with lock:
                self.assertEqual((await self.client.post(self.path)).status_code, 409)
        with patch.object(apple_integration, '_pending_account', ('pending', 'private')):
            self.assertEqual((await self.client.post(self.path)).status_code, 409)
        with patch.object(apple_integration, 'ensure_idle', side_effect=HTTPException(409)):
            self.assertEqual((await self.client.post(self.path)).status_code, 409)
        self.runtime._command.assert_not_awaited()

    async def test_wsl_rechecks_keepalive_and_uses_only_the_windows_factory_digest(self):
        from windows_runtime_assets import CA_SHA256 as windows
        import tarfile
        import tempfile
        from pathlib import Path
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runtime.resources = Path(temp.name).resolve()
        source = Path(__file__).resolve().parents[2] / 'vendor/windows-native'
        with tarfile.open(next(source.glob('*.tar.xz'))) as archive:
            (self.runtime.resources / 'ca-certificates.crt').write_bytes(archive.extractfile('ca-certificates.crt').read())
        self.runtime.wsl = SimpleNamespace(_keepalive=MagicMock(), run=MagicMock())
        self.runtime._file = AsyncMock(return_value=self.raw())
        self.runtime._owned_running = True
        self.runtime.wsl._keepalive.poll.return_value = None
        self.assertNotEqual((await self.check.run(self.runtime)).get('ca_update'), 'available')
        self.runtime._file.return_value = self.raw(ca=windows)
        self.assertEqual((await self.check.run(self.runtime))['ca_update'], 'available')
        from apple_login_ca import WINDOWS_CA_SHA256
        self.runtime._file.side_effect = [self.raw(ca=windows, errors={'gsa': 19}), '{"updated":true}',
                                          self.raw(ca=WINDOWS_CA_SHA256, gsa='ok')]
        self.assertEqual((await self.client.post(self.path)).json()['ca_update'], 'updated')
        self.assertEqual(self.runtime._file.await_args.args[-1], '/var/lib/qrip-wrapper/rootfs/etc/ssl/certs/ca-certificates.crt')
        self.runtime.wsl._keepalive.poll.return_value = 1
        self.runtime._file.reset_mock()
        self.assertEqual((await self.client.post(self.path)).json()['ca_update'], 'blocked')
        self.runtime._file.assert_not_awaited()

    async def test_changed_candidate_never_reaches_a_guest(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / 'ca.pem'
            file.write_bytes(b'SECRET')
            self.runtime._command.return_value = self.raw()
            with patch('certifi.where', return_value=str(file)):
                self.assertNotEqual((await self.check.run(self.runtime)).get('ca_update'), 'available')
                self.assertNotIn('SECRET', repr(self.runtime._command.await_args_list))

    async def test_overlapping_update_and_cancellation_keep_the_runtime_locked_until_completion(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def hold(*args, **kwargs):
            entered.set()
            await release.wait()
            return self.raw(gsa='ok')
        self.runtime._command.side_effect = hold
        request = asyncio.create_task(self.client.post(self.path))
        await asyncio.wait_for(entered.wait(), 2)
        try:
            self.assertEqual((await self.client.post(self.path)).status_code, 409)
            request.cancel()
            await asyncio.sleep(0)
            self.assertTrue(self.runtime._lock.locked())
        finally:
            release.set()
            await asyncio.gather(request, return_exceptions=True)
            async with asyncio.timeout(2):
                async with self.runtime._lock:
                    pass
        self.runtime._command.assert_awaited_once()

    async def test_rejected_candidate_or_lost_ownership_is_not_a_success(self):
        for cause in ['certificate', 'transport', 'not-a-code-SECRET']:
            self.runtime._command.side_effect = [self.raw(), json.dumps({'updated': False, 'rejected': cause}), self.raw()]
            report = (await self.client.post(self.path)).json()
            expected = {'certificate': 'not_trusted', 'transport': 'unreachable'}.get(cause, 'failed')
            self.assertEqual(report['ca_update'], expected)
            self.assertNotIn('SECRET', json.dumps(report))
            self.assertEqual(report['previous_ca_status'], 'factory')
            self.assertEqual(report['previous_guest_errors'], {'gsa': 'issuer'})
        self.runtime._command.reset_mock()
        self.runtime._command.side_effect = [self.raw()]
        self.runtime._managed_record = MagicMock(side_effect=[{'bootstrap_complete': True}, None, None])
        self.assertEqual((await self.client.post(self.path)).json()['ca_update'], 'failed')
        self.runtime._command.assert_awaited_once()

    async def test_new_work_between_diagnosis_and_update_aborts_before_writing(self):
        from fastapi import HTTPException
        self.runtime._command.return_value = self.raw()
        with patch.object(apple_integration, 'ensure_idle', side_effect=[None, HTTPException(409)]):
            self.assertEqual((await self.client.post(self.path)).status_code, 409)
        self.runtime._command.assert_awaited_once()

    async def test_desktop_verification_code_does_not_expose_a_certificate_or_message(self):
        # Test the real classification without the fixture's desktop stub.
        check = self.check
        error = ssl.SSLCertVerificationError('SECRET')
        error.verify_code = 19
        with patch('asyncio.open_connection', new=AsyncMock(side_effect=error)):
            with patch.object(check, '_host', self.real_host):
                self.runtime._command.return_value = self.raw()
                report = await check.run(self.runtime)
        self.assertEqual(report['certificate_errors']['desktop']['gsa'], 'untrusted_root')
        self.assertNotIn('SECRET', json.dumps(report))
        self.assertNotIn('ca_update', report)

    async def test_clock_tolerance_is_inclusive_and_missing_time_is_never_assumed_safe(self):
        for stamp, can_update in [(700, True), (1300, True), (699, False), (1301, False), (True, False), (None, False)]:
            self.runtime._command.return_value = self.raw(clock=stamp)
            with patch.object(self.check, 'time', SimpleNamespace(time=lambda: 1000)):
                result = await self.check.run(self.runtime)
            self.assertEqual(result.get('ca_update') == 'available', can_update)

    async def test_healthy_host_and_guest_or_malformed_codes_never_trigger_an_update(self):
        for value in [self.raw(gsa='ok'), self.raw(errors={'gsa': [20]}), self.raw(errors={'gsa': {}}),
                      self.raw(idmsa='certificate', errors={'idmsa': 62, 'gsa': 19}), 'not-json',
                      self.raw(ca='missing', idmsa='dns'), self.raw(ca='factory')]:
            self.runtime._command.reset_mock()
            self.runtime._command.return_value = value
            self.assertEqual((await self.client.post(self.path)).json()['ca_update'], 'blocked')
            self.runtime._command.assert_awaited_once()

    async def test_pending_preparation_restore_logout_and_challenge_leave_the_guest_alone(self):
        task = asyncio.create_task(asyncio.sleep(10))
        try:
            with patch.object(self.runtime, '_prepare_task', task, create=True):
                self.assertEqual((await self.client.post(self.path)).status_code, 409)
            with patch.object(apple_integration, '_restore_task', task):
                self.assertEqual((await self.client.post(self.path)).status_code, 409)
            with patch.object(apple_integration, '_logout_pending', return_value=True):
                self.assertEqual((await self.client.post(self.path)).status_code, 409)
            self.runtime._command.assert_not_awaited()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
