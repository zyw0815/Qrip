"""Qobuz CA parity, safe route diagnostics and macOS proxy discovery (#133)."""
import asyncio
import io
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import certifi
import proxy
from proxy_tls_fixture import tls_proxy_fixture


MATRIX_CHILD=r'''
import asyncio,io,json,logging,os,sys,urllib.request
cfg=json.loads(sys.stdin.read())
if cfg['ssl']:os.environ['SSL_CERT_FILE']=cfg['cert']
if cfg['proxy_env']:
 os.environ['HTTPS_PROXY']=cfg['proxy'];os.environ['HTTP_PROXY']=cfg['proxy']
# Model the OS-provided proxy while exercising real environment precedence.
urllib.request.getproxies=lambda:urllib.request.getproxies_environment() or {'https':cfg['proxy'],'http':cfg['proxy']}
import certifi
certifi.where=lambda:cfg['cert']
import proxy
proxy._PROBE_URL=cfg['remote'];proxy._PROBE_TIMEOUT=2
out=io.StringIO();handler=logging.StreamHandler(out);proxy.logger.addHandler(handler);proxy.logger.setLevel(logging.INFO)
async def main():
 value=await proxy.ensure_proxy_detected()
 print(json.dumps({'selected':value==cfg['proxy'],'detected':proxy._detected,'logs':out.getvalue()}))
asyncio.run(main())
'''


class ProbeTlsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture=tls_proxy_fixture();cls.net=cls.fixture.__enter__()
    @classmethod
    def tearDownClass(cls):cls.fixture.__exit__(None,None,None)

    async def test_probe_uses_same_explicit_ca_as_real_streamrip_session(self):
        from streamrip.client.client import Client
        from streamrip.utils.ssl_utils import get_aiohttp_connector_kwargs
        with patch.object(certifi,'where',return_value=self.net.cert),patch.object(proxy,'_PROBE_URL',self.net.direct):
            self.assertTrue(await proxy._can_reach(None))
            context=get_aiohttp_connector_kwargs()['ssl']
            self.assertTrue(context.check_hostname);self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
            with patch.object(proxy._sr_client,'PROXY_URL',None):
                async with await Client.get_session() as session:
                    async with session.get(self.net.direct) as response:self.assertEqual(response.status,200)

    async def test_real_connect_proxy_preserves_strict_server_name_validation(self):
        with patch.object(certifi,'where',return_value=self.net.cert):
            with patch.object(proxy,'_PROBE_URL',self.net.remote):
                self.assertTrue(await proxy._can_reach(self.net.proxy))
            with patch.object(proxy,'_PROBE_URL',self.net.wrong_host),self.assertLogs('proxy',level='WARNING') as logs:
                self.assertFalse(await proxy._can_reach(self.net.proxy))
            self.assertIn('tls_certificate',' '.join(logs.output))

    async def test_untrusted_real_certificate_fails_with_specific_safe_reason(self):
        with patch.object(proxy,'_PROBE_URL',self.net.direct),self.assertLogs('proxy',level='WARNING') as logs:
            self.assertFalse(await proxy._can_reach(None))
        self.assertIn('tls_certificate',' '.join(logs.output))
        self.assertNotIn(str(Path(self.net.cert).parent),' '.join(logs.output))

    async def test_missing_ca_file_is_classified_before_any_network_request(self):
        with patch.object(certifi,'where',return_value=self.net.cert+'.missing'),self.assertLogs('proxy',level='WARNING') as logs:
            self.assertFalse(await proxy._can_reach(None))
        self.assertIn('tls_configuration',' '.join(logs.output))
        self.assertNotIn('.missing',' '.join(logs.output))

    async def test_timeout_and_connection_failures_are_separate_and_do_not_leak_proxy_credentials(self):
        for error,reason in ((asyncio.TimeoutError('private-secret'),'timeout'),
                (aiohttp.ClientConnectionError('private-secret'),'connection')):
            session=Mock();session.__aenter__=AsyncMock(side_effect=error);session.__aexit__=AsyncMock()
            with patch.object(proxy.aiohttp,'ClientSession',return_value=session),self.assertLogs('proxy',level='WARNING') as logs:
                self.assertFalse(await proxy._can_reach('http://private-user:private-secret@127.0.0.1:1'))
            text=' '.join(logs.output);self.assertIn('reason='+reason,text)
            self.assertNotIn('private',text)

    async def test_dns_failure_is_distinct_from_proxy_connection_failure(self):
        key=Mock()
        cases=[(aiohttp.ClientConnectorError(key,socket.gaierror(-2,'private-secret')),'dns'),
            (aiohttp.ClientProxyConnectionError(key,ConnectionRefusedError('private-secret')),'proxy_connection')]
        for error,reason in cases:
            session=Mock();session.__aenter__=AsyncMock(side_effect=error);session.__aexit__=AsyncMock()
            with patch.object(proxy.aiohttp,'ClientSession',return_value=session),self.assertLogs('proxy',level='WARNING') as logs:
                self.assertFalse(await proxy._can_reach('http://127.0.0.1:1'))
            self.assertIn('reason='+reason,' '.join(logs.output));self.assertNotIn('private',' '.join(logs.output))

    async def test_http_failure_logs_only_status_not_response_text(self):
        response=Mock(status=503);request=Mock();request.__aenter__=AsyncMock(return_value=response);request.__aexit__=AsyncMock()
        session=Mock();session.__aenter__=AsyncMock(return_value=session);session.__aexit__=AsyncMock();session.get.return_value=request
        with patch.object(proxy.aiohttp,'ClientSession',return_value=session),self.assertLogs('proxy',level='WARNING') as logs:
            self.assertFalse(await proxy._can_reach(None))
        self.assertIn('reason=http_status',' '.join(logs.output));self.assertIn('status=503',' '.join(logs.output))

    async def test_connect_rejection_reports_proxy_status_without_raw_error(self):
        from aiohttp import RequestInfo
        from yarl import URL
        request=RequestInfo(URL('http://private.invalid/'), 'CONNECT', {}, URL('http://private.invalid/'))
        error=aiohttp.ClientHttpProxyError(request,(),status=407,message='private-secret')
        session=Mock();session.__aenter__=AsyncMock(side_effect=error);session.__aexit__=AsyncMock()
        with patch.object(proxy.aiohttp,'ClientSession',return_value=session),self.assertLogs('proxy',level='WARNING') as logs:
            self.assertFalse(await proxy._can_reach('http://private-user:private-secret@127.0.0.1:1'))
        text=' '.join(logs.output)
        self.assertIn('reason=proxy_http',text);self.assertIn('status=407',text);self.assertNotIn('private',text)

    async def test_cancelled_probe_is_not_converted_to_network_failure(self):
        session=Mock();session.__aenter__=AsyncMock(side_effect=asyncio.CancelledError());session.__aexit__=AsyncMock()
        with patch.object(proxy.aiohttp,'ClientSession',return_value=session):
            with self.assertRaises(asyncio.CancelledError):await proxy._can_reach(None)


class DiscoveryTests(unittest.TestCase):
    def test_no_proxy_environment_item_cannot_hide_macos_system_proxy(self):
        with patch.object(proxy.urllib.request,'getproxies',return_value={'no':'localhost,127.0.0.1'}),\
                patch.object(proxy.sys,'platform','darwin'),\
                patch.object(proxy.urllib.request,'getproxies_macosx_sysconf',return_value={'https':'http://127.0.0.1:58123'},create=True) as native:
            self.assertEqual(proxy._system_proxies(),['http://127.0.0.1:58123'])
        native.assert_called_once()

    def test_explicit_environment_proxy_retains_precedence_and_duplicates_are_removed(self):
        with patch.object(proxy.urllib.request,'getproxies',return_value={'http':'http://127.0.0.1:58901','https':'http://127.0.0.1:58901'}),\
                patch.object(proxy.sys,'platform','darwin'),\
                patch.object(proxy.urllib.request,'getproxies_macosx_sysconf',side_effect=AssertionError('must not override explicit proxy'),create=True):
            self.assertEqual(proxy._system_proxies(),['http://127.0.0.1:58901'])

    def test_os_reader_exception_can_recover_through_macos_native_reader(self):
        with patch.object(proxy.urllib.request,'getproxies',side_effect=OSError('private-secret')),\
                patch.object(proxy.sys,'platform','darwin'),\
                patch.object(proxy.urllib.request,'getproxies_macosx_sysconf',return_value={'http':'http://127.0.0.1:58124'},create=True):
            self.assertEqual(proxy._system_proxies(),['http://127.0.0.1:58124'])

    def test_missing_proxy_and_failed_proxy_discovery_have_different_safe_reasons(self):
        for raw,error,reason in (({},None,'proxy_not_configured'),(None,OSError('private-secret'),'proxy_discovery_failed')):
            with patch.object(proxy.sys,'platform','win32'),patch.object(proxy.urllib.request,'getproxies',return_value=raw,side_effect=error),self.assertLogs('proxy',level='WARNING') as logs:
                self.assertEqual(proxy._system_proxies(),[])
            self.assertIn(reason,' '.join(logs.output));self.assertNotIn('private',' '.join(logs.output))

    def test_windows_does_not_call_macos_reader(self):
        with patch.object(proxy.sys,'platform','win32'),patch.object(proxy.urllib.request,'getproxies',return_value={}),\
                patch.object(proxy.urllib.request,'getproxies_macosx_sysconf',side_effect=AssertionError('Mac only'),create=True):
            self.assertEqual(proxy._system_proxies(),[])

    def test_explicit_no_proxy_match_does_not_get_overridden_by_native_fallback(self):
        with patch.object(proxy.sys,'platform','darwin'),\
                patch.object(proxy.urllib.request,'getproxies',return_value={'no':'*'}),\
                patch.object(proxy.urllib.request,'getproxies_macosx_sysconf',side_effect=AssertionError('explicit bypass'),create=True):
            self.assertEqual(proxy._system_proxies(),[])


class RouteSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_success_does_not_discover_a_proxy(self):
        with patch.multiple(proxy,_detected=False,_proxy=None),\
                patch.object(proxy,'_can_reach',new=AsyncMock(return_value=True)),\
                patch.object(proxy,'_system_proxies',side_effect=AssertionError('direct won')):
            self.assertIsNone(await proxy.ensure_proxy_detected());self.assertTrue(proxy._detected)

    async def test_failed_routes_are_rechecked_not_cached(self):
        with patch.multiple(proxy,_detected=False,_proxy=None),\
                patch.object(proxy,'_system_proxies',return_value=['http://127.0.0.1:58903']),\
                patch.object(proxy,'_can_reach',new=AsyncMock(return_value=False)) as probe:
            await proxy.ensure_proxy_detected();await proxy.ensure_proxy_detected()
            self.assertFalse(proxy._detected);self.assertIsNone(proxy._proxy);self.assertEqual(probe.await_count,4)

    async def test_success_log_does_not_expose_proxy_credentials(self):
        import streamrip.client.qobuz as qobuz
        url='http://private-user:private-secret@127.0.0.1:58903'
        with patch.multiple(proxy,_detected=False,_proxy=None),\
                patch.object(proxy._sr_client,'PROXY_URL',None),patch.object(qobuz,'PROXY_URL',None),\
                patch.object(proxy,'_system_proxies',return_value=[url]),\
                patch.object(proxy,'_can_reach',new=AsyncMock(side_effect=[False,True])),self.assertLogs('proxy',level='INFO') as logs:
            self.assertEqual(await proxy.ensure_proxy_detected(),url)
            self.assertEqual(proxy._sr_client.PROXY_URL,qobuz.PROXY_URL)
        self.assertNotIn('private',' '.join(logs.output))


class FreshProcessMatrixTests(unittest.TestCase):
    def test_four_workaround_combinations_use_bundled_ca_and_os_or_environment_proxy(self):
        with tls_proxy_fixture() as net:
            for use_ssl,use_proxy in ((False,False),(True,False),(False,True),(True,True)):
                with self.subTest(SSL_CERT_FILE=use_ssl,proxy_environment=use_proxy):
                    env={k:v for k,v in os.environ.items() if k.lower() not in ('http_proxy','https_proxy','all_proxy','no_proxy','ssl_cert_file','ssl_cert_dir')}
                    env['PYTHONPATH']=os.pathsep.join((str(Path(__file__).resolve().parents[2]/'python'),str(Path(__file__).resolve().parents[2])))
                    config={'cert':net.cert,'proxy':net.proxy,'remote':net.remote,'ssl':use_ssl,'proxy_env':use_proxy}
                    p=subprocess.run([sys.executable,'-c',MATRIX_CHILD],input=json.dumps(config),env=env,capture_output=True,text=True,timeout=15)
                    self.assertEqual(p.returncode,0,p.stderr);result=json.loads(p.stdout)
                    self.assertTrue(result['selected'],result);self.assertTrue(result['detected'])
