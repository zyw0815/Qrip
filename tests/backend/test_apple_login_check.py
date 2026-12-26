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
        with patch('sys.argv', ['-', '/fixture/ca.crt']), patch('ssl.create_default_context') as context, \
                patch('socket.create_connection', side_effect=[socket.gaierror('NOT-SAFE'), ssl.SSLCertVerificationError('NOT-SAFE')]) as connect, \
                redirect_stdout(stream):
            exec(compile(check.GUEST_SCRIPT, '<guest-check>', 'exec'), {'__name__': '__main__'})
        context.assert_called_once_with(cafile='/fixture/ca.crt')
        self.assertEqual({args.args[0][0] for args in connect.call_args_list}, {'idmsa.apple.com', 'gsa.apple.com'})
        self.assertNotIn('NOT-SAFE', stream.getvalue())
        data = json.loads(stream.getvalue())
        self.assertEqual({data['idmsa'], data['gsa']}, {'dns', 'certificate'})
