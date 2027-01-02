"""Account switching and identity labels use only local fixtures (#155, #156)."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import apple_integration as apple
import auth
import config_api


class AccountSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.settings = self.folder / "settings.toml"
        stack.enter_context(patch.multiple(auth, _config=None, _logged_in=False, _DEV_MODE=False,
            _QRIP_SETTINGS_PATH=str(self.settings), _QRIP_CONFIG_PATH=str(self.folder / "credentials.toml"),
            _apple_settings=dict(auth._APPLE_DEFAULTS), _qobuz_label=""))
        stack.enter_context(patch.dict(os.environ, QRIP_API_TOKEN="fixture-only"))
        stack.enter_context(patch.multiple(apple, _session_lock=asyncio.Lock(), _restore_disabled=False,
            _restore_attempted=False, _restore_task=None, _restore_retry_handle=None,
            _restore_state={"state": "not_started"}, _pending_account=None))
        self.provider = SimpleNamespace(status=lambda: {"authenticated": self.connected}, close=AsyncMock(side_effect=self.detach),
            connect_wrapper=AsyncMock(side_effect=self.connect))
        self.connected = False
        self.real_request = apple.wrapper_request
        self.request = AsyncMock()
        stack.enter_context(patch.object(apple, "get_provider", return_value=self.provider))
        stack.enter_context(patch.object(apple, "wrapper_request", self.request))
        stack.enter_context(patch.object(apple, "wrapper_url", return_value="http://127.0.0.1:1"))
        stack.enter_context(patch("apple_runtime.get_runtime", return_value=SimpleNamespace()))
        stack.enter_context(patch.object(apple.session_lifecycle, "observe", new=AsyncMock()))
        stack.enter_context(patch.object(apple.session_diagnostics, "prepare_native_log", new=AsyncMock()))
        stack.enter_context(patch.object(apple.session_diagnostics, "collect_native_log", new=AsyncMock()))
        stack.enter_context(patch.object(apple.session_diagnostics, "_last", None))
        stack.enter_context(patch.object(apple.session_lifecycle, "_recorder", None))
        auth.get_config()

    async def connect(self, *args, **kwargs):
        self.connected = True

    async def detach(self):
        self.connected = False

    async def status(self, source="apple_music"):
        return (await auth.auth_status())["providers"][source]

    async def login(self, name):
        return await apple.login_apple(apple.LoginInput(username=name, password="mock-secret"))

    async def test_unconfirmed_logout_blocks_reuse_across_restart_and_allows_retry(self):
        auth.set_apple_setting("apple_connected", True)
        self.connected = True
        self.request.side_effect = OSError("sensitive text")
        with self.assertRaises(apple.HTTPException) as error:
            await auth.logout("apple_music")
        self.assertEqual(error.exception.detail["code"], "logout_pending")
        self.assertNotIn("sensitive", str(error.exception.detail))
        self.assertFalse(self.connected)
        self.assertFalse(auth.apple_settings()["apple_connected"])
        auth._config = None
        apple._restore_disabled = False
        apple._restore_attempted = False
        self.assertTrue((await self.status())["logout_pending"])
        self.request.reset_mock()
        with patch.dict(os.environ, QRIP_APPLE_AUTO_RESTORE="1"):
            await apple.restore_saved_session()
            self.assertFalse(apple.apple_restore_status()["saved_session"])
        for op in (self.login("second@example.com"), apple.restore_apple(),
                   apple.challenge_apple(apple.ChallengeInput(challenge_id="old", code="123456"))):
            with self.assertRaises(apple.HTTPException) as err:
                await op
            self.assertEqual(err.exception.detail["code"], "logout_pending")
        self.request.assert_not_awaited()
        self.request.side_effect = [(200, {"state": "authenticated"}), (200, {}), (200, {"state": "logged_out"})]
        self.assertEqual(await apple.logout_apple(), {"status": "logged_out"})
        self.assertFalse((await self.status()).get("logout_pending"))
        self.assertFalse(auth.apple_settings()["apple_connected"])

    async def test_close_response_alone_cannot_confirm_logout(self):
        for session in [(200, {"state": "authenticated"}), (200, {"state": "expired"}),
                        (202, {"state": "logged_out"}), (200, {"state": "busy"}),
                        (200, {}), (200, {"state": "logged_out", "operation_count": 1})]:
            with self.subTest(session=session):
                auth.set_apple_setting("apple_connected", False)
                self.request.side_effect = [(200, {"state": "logged_out"}), session]
                with self.assertRaises(apple.HTTPException):
                    await apple.logout_apple()
                self.assertTrue((await self.status())["logout_pending"])
                self.request.reset_mock()
                self.request.side_effect = [(200, {"state": "logged_out"})]
                await apple.logout_apple()
                self.request.assert_awaited_once_with("GET", "/session")

    async def test_existing_session_never_receives_second_accounts_password(self):
        self.request.return_value = (200, {"state": "authenticated"})
        with self.assertRaises(apple.HTTPException) as error:
            await self.login("another@example.com")
        self.assertEqual(error.exception.detail["code"], "session_already_authenticated")
        self.assertEqual([x.args[:2] for x in self.request.await_args_list], [("GET", "/session")])

    async def test_switch_survives_restart_until_a_new_login_succeeds(self):
        idle = (200, {"state": "logged_out"})
        self.request.side_effect = [idle, (200, {}), (200, {}), idle]
        await self.login("first@example.com")
        before = (await self.status())["catalog_revision"]
        auth.set_apple_setting("apple_quality", 1)
        await auth.logout("apple_music")
        auth._config = None
        auth._apple_settings = dict(auth._APPLE_DEFAULTS)
        apple._restore_attempted = apple._restore_disabled = False
        self.request.reset_mock()
        self.assertTrue((await self.status())["fresh_login"])
        with patch.dict(os.environ, QRIP_APPLE_AUTO_RESTORE="1"):
            await apple.restore_saved_session()
            self.assertFalse(apple.apple_restore_status()["saved_session"])
        with self.assertRaises(apple.HTTPException) as err:
            await apple.restore_apple()
        self.assertEqual(err.exception.detail["code"], "no_saved_session")
        self.assertFalse(json.loads((await apple.pending_apple_challenge()).body)["pending"])
        self.request.assert_not_awaited()
        self.request.side_effect = [idle, (202, {"challenge_id": "new"}), (200, {}), (200, {}), idle, idle, (200, {})]
        await self.login("second@example.com")
        self.assertEqual(json.loads((await apple.pending_apple_challenge()).body)["challenge_id"], "new")
        with self.assertRaises(apple.HTTPException) as err:
            await apple.challenge_apple(apple.ChallengeInput(challenge_id="old", code="123456"))
        self.assertEqual(err.exception.detail["code"], "invalid_challenge")
        await apple.challenge_apple(apple.ChallengeInput(challenge_id="new", code="123456"))
        second = await self.status()
        self.assertEqual(second["account_label"], "second@example.com")
        self.assertFalse(auth.apple_fresh_login())
        self.assertTrue(apple.apple_restore_status()["saved_session"])
        await auth.logout("apple_music")
        await self.login("first@example.com")
        last = await self.status()
        self.assertEqual(last["account_label"], "first@example.com")
        self.assertEqual(len({before, second["catalog_revision"], last["catalog_revision"]}), 3)
        self.assertEqual(auth.apple_settings()["apple_quality"], 1)

    async def test_direct_login_logout_and_replacement(self):
        self.request.side_effect = [(200, {"state": "logged_out"}), (200, {}), (200, {}),
                                    (200, {"state": "logged_out"}), (200, {"state": "logged_out"}), (200, {})]
        await self.login("first@example.com")
        self.assertEqual((await self.status())["account_label"], "first@example.com")
        auth._config = None
        self.assertEqual((await self.status())["account_label"], "first@example.com")
        self.assertNotIn("first@", json.dumps(await config_api.get_config_all()))
        self.assertNotIn("first@", json.dumps(apple.session_lifecycle.get_recorder().snapshot()))
        self.assertNotIn("mock-secret", self.settings.read_text())
        with patch.dict(os.environ, QRIP_API_TOKEN=""):
            self.assertNotIn("account_label", await self.status())
        await apple.logout_apple()
        self.assertNotIn("account_label", await self.status())
        self.assertNotIn("first@", self.settings.read_text())
        await self.login("+86 138 0000 1111")
        self.assertEqual((await self.status())["account_label"], "+8613800001111")

    async def test_challenge_bound_to_attempt_and_cancellation(self):
        self.request.side_effect = [(200, {"state": "logged_out"}), (202, {"challenge_id": "abc"}),
                                    (200, {"state": "logged_out"}), (200, {"state": "logged_out"}),
                                    (202, {"challenge_id": "xyz"}), (200, {})]
        await self.login("old@example.com")
        self.assertNotIn("account_label", await self.status())
        await apple.challenge_apple(apple.ChallengeInput(challenge_id="abc", code=""))
        self.assertIsNone(apple._pending_account)
        await self.login("new@example.com")
        self.assertNotIn("account_label", await self.status())
        await apple.challenge_apple(apple.ChallengeInput(challenge_id="xyz", code="012345"))
        self.assertEqual((await self.status())["account_label"], "new@example.com")
        self.assertIsNone(apple._pending_account)
        self.assertNotIn("012345", self.settings.read_text())

    async def test_challenge_from_another_attempt_cannot_inherit_label(self):
        self.request.side_effect = [(200, {"state": "logged_out"}), (202, {"challenge_id": "abc"}), (200, {})]
        await self.login("old@example.com")
        await apple.challenge_apple(apple.ChallengeInput(challenge_id="def", code="111111"))
        self.assertNotIn("account_label", await self.status())

    async def test_qobuz_uses_confirmed_email_or_id_and_never_token(self):
        for address, expected in [("person@example.com", "person@example.com"), ("", "ID: 123456")]:
            with self.subTest(address=address):
                client = SimpleNamespace(login=AsyncMock(), account_email=address)
                with patch("streamrip.client.qobuz.QobuzClient", return_value=client):
                    await auth.login_google(auth.GoogleLoginRequest(user_id="123456", token="mock-secret"))
                self.assertEqual((await self.status("qobuz"))["account_label"], expected)
                auth._config = None
                pending = await self.status("qobuz")
                self.assertTrue(pending["saved_session"])
                self.assertFalse(pending["authenticated"])
                self.assertNotIn("account_label", pending)
                with patch("streamrip.client.qobuz.QobuzClient", return_value=client):
                    await auth.restore_saved_qobuz()
                self.assertEqual((await self.status("qobuz"))["account_label"], expected)
                self.assertNotIn("mock-secret", json.dumps(await auth.auth_status()))
                await auth.logout("qobuz")
                self.assertNotIn("account_label", await self.status("qobuz"))

    async def test_http_logout_verification_and_private_status(self):
        import httpx
        import server
        original = httpx.AsyncClient
        wrapped = []
        replies = [(200, {}), (200, {"state": "authenticated"}), (200, {"state": "logged_out"})]

        def respond(request):
            if request.url.path == "/info":
                return httpx.Response(200, json={})
            wrapped.append((request.method, request.url.path))
            status, payload = replies.pop(0)
            return httpx.Response(status, json=payload)

        def client(**kwargs):
            return original(transport=httpx.MockTransport(respond), **kwargs)

        auth.set_apple_setting("apple_connected", True)
        auth.set_apple_setting("apple_account", "fixture@example.com")
        self.connected = True
        async with original(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1") as api:
            with patch.object(server, "_API_TOKEN", "fixture-only"), \
                    patch("gamdl.api.wrapper.WrapperApi.validate_info"), \
                    patch.object(apple, "wrapper_request", self.real_request), \
                    patch("httpx.AsyncClient", side_effect=client):
                self.assertEqual((await api.get("/auth/status")).status_code, 401)
                api.headers["Authorization"] = "Bearer fixture-only"
                self.assertIn("fixture@example.com", (await api.get("/auth/status")).text)
                failed = await api.post("/auth/logout?source=apple_music")
                self.assertEqual(failed.status_code, 409)
                self.assertEqual(failed.json()["detail"]["code"], "logout_pending")
                self.assertNotIn("fixture@example.com", (await api.get("/auth/status")).text)
                self.assertEqual((await api.post("/apple/restore")).status_code, 409)
                self.assertEqual((await api.post("/apple/logout")).json(), {"status": "logged_out"})
                report = (await api.get("/apple/session-diagnostics")).text
                self.assertIn("logout_unconfirmed", report)
                self.assertIn("logout_confirmed", report)
                self.assertNotIn("fixture@example.com", report)
                self.assertNotIn("fixture-only", report)
        self.assertEqual(wrapped, [("POST", "/session/close"), ("GET", "/session"), ("GET", "/session")])

    async def test_logout_cancellation_cannot_restore_the_previous_account(self):
        started = asyncio.Event()
        async def blocked(*args):
            started.set()
            await asyncio.Event().wait()
        self.request.side_effect = blocked
        task = asyncio.create_task(apple.logout_apple())
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(apple._session_lock.locked())
        auth._config = None
        self.assertTrue((await self.status())["logout_pending"])

    async def test_busy_or_unknown_preflight_never_submits_credentials(self):
        for value in [(200, {}), (200, {"state": "challenge"}), (202, {"state": "logged_out"}),
                      (200, {"state": "logged_out", "operation_count": 1})]:
            self.request.reset_mock()
            self.request.return_value = value
            with self.assertRaises(apple.HTTPException):
                await self.login("test@example.com")
            self.assertEqual([x.args[:2] for x in self.request.await_args_list], [("GET", "/session")])

    async def test_failed_confirmation_write_keeps_logout_pending(self):
        original = auth._save_settings
        def save(cfg):
            if auth.apple_logout_pending():
                original(cfg)
            else:
                raise OSError("private path")
        self.request.side_effect = [(200, {}), (200, {"state": "logged_out"})]
        with patch.object(auth, "_save_settings", side_effect=save):
            with self.assertRaises(apple.HTTPException):
                await apple.logout_apple()
        self.assertTrue(auth.apple_logout_pending())
        auth._config = None
        self.assertTrue(auth.apple_logout_pending())

    async def test_saved_account_label_does_not_leak_after_failed_replacement(self):
        auth.set_apple_setting("apple_account", "previous@example.com")
        self.request.side_effect = [(200, {"state": "expired"}), OSError("sensitive text")]
        with self.assertRaises(apple.HTTPException):
            await self.login("new@example.com")
        self.assertNotIn("previous@", self.settings.read_text())
        self.assertNotIn("new@", self.settings.read_text())
        self.assertNotIn("account_label", await self.status())

    async def test_old_profile_no_fabricated_label(self):
        self.connected = True
        auth.set_apple_setting("apple_connected", True)
        self.assertNotIn("account_label", await self.status())
        for malformed in ("", "not-an-account", "person@example.com\nhidden", "user\u202e@example.com"):
            auth.set_apple_setting("apple_account", malformed)
            self.assertNotIn("account_label", await self.status())

    async def test_catalog_revision_is_stable_until_successful_replacement_even_in_same_region(self):
        self.request.side_effect = [(200, {"state": "logged_out"}), (200, {}), (200, {}),
                                    (200, {"state": "logged_out"}), (200, {"state": "logged_out"}), (200, {})]
        await self.login("first@example.com")
        first = (await self.status())["catalog_revision"]
        self.assertEqual((await self.status())["catalog_revision"], first)
        self.assertNotIn("first@", first)
        await apple.logout_apple()
        self.assertNotIn("catalog_revision", await self.status())
        await self.login("second@example.com")
        self.assertNotEqual((await self.status())["catalog_revision"], first)

    async def test_qobuz_success_rotates_only_its_own_revision(self):
        import copy
        self.connected = True
        apple_before = (await self.status())["catalog_revision"]
        for name in ('first', 'next'):
            candidate = copy.deepcopy(auth.get_config())
            candidate.session.qobuz.email_or_userid = name
            auth._commit_qobuz(candidate, name + '@example.com', save=False)
            revision = (await self.status("qobuz"))["catalog_revision"]
            self.assertNotIn(name, revision)
            self.assertEqual((await self.status("qobuz"))["catalog_revision"], revision)
            if name == 'first':
                previous = revision
            else:
                self.assertNotEqual(revision, previous)
            self.assertEqual((await self.status())["catalog_revision"], apple_before)
