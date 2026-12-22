"""合成响应与临时会话。模拟 WebVPN 撤销旧票据和正常 CAS 回调，不访问校网。"""

from email.message import Message
from http.cookiejar import MozillaCookieJar
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request
from urllib.error import HTTPError

from njfu_mcp import webvpn as vpn
from njfu_mcp.adapters import seat_webvpn as seat_vpn
from njfu_mcp.auth import UiaAuthManager
from njfu_mcp.config import get_paths
from njfu_mcp.adapters.libseat import LIBSEAT_ORIGIN, LibseatAdapter
from njfu_mcp.errors import AuthExpiredError, MaintenanceError, NjfuError, SchemaChangedError
from njfu_mcp.http_client import HttpResponse, fetch_url


def response(status=200, text="", location=""):
    return HttpResponse(status, "", {"location": location}, text.encode())


LOGIN = response(302, location="/rump_frontend/login/")
SUCCESS = response(302, location="/webvpn/example/")


class WebVpnTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = get_paths(Path(folder.name))
        self.path = self.paths.cas_jar
        self.jar = MozillaCookieJar(str(self.path))
        self.auth = Mock(login_url="https://uia.njfu.edu.cn/authserver/login")
        self.auth.load_jar.return_value = self.jar
        self.cookie("old")
        self.cookie("other", origin="https://example.invalid")
        self.jar.save(ignore_discard=True)
        self.initial = self.path.read_bytes()
        self.calls = []
        self.issue = True
        self.replies = []
        self.remove = False
        self.cas = response(302, location=vpn.WEBVPN_CAS_SERVICE + "?ticket=x")
        for guard in (patch.object(seat_vpn, "build_opener"),
                      patch.object(seat_vpn, "fetch_url", side_effect=self.fetch),
                      patch("njfu_mcp.webvpn.build_opener"),
                      patch("njfu_mcp.webvpn.fetch_url", side_effect=self.fetch),
                      patch("socket.socket.connect", side_effect=AssertionError("不得联网"))):
            guard.start()
            self.addCleanup(guard.stop)

    def tearDown(self):
        self.assertEqual(self.path.read_bytes(), self.initial)
        self.auth.save_jar.assert_not_called()
        self.auth.ensure_service_session.assert_not_called()
        self.assertTrue(any(c.domain == "example.invalid" for c in self.jar))

    def cookie(self, value, *, origin=vpn.WEBVPN_ORIGIN, revoke=False):
        headers = Message()
        headers["Set-Cookie"] = f"{vpn.WEBVPN_TICKET_COOKIE}={value}; Path=/; Secure" + (
            "; Max-Age=0" if revoke else "")
        self.jar.extract_cookies(Mock(info=lambda: headers), Request(origin + "/"))

    def fetch(self, opener, url, **kwargs):
        if url.startswith(vpn.WEBVPN_CONNECT_URL):
            self.calls.append("connect")
            if self.remove:
                self.cookie("", revoke=True)
                self.remove = False
            return self.replies.pop(0)
        if url.startswith(self.auth.login_url + "?"):
            self.calls.append("cas")
            self.assertFalse(seat_vpn.has_seat_ticket(self.jar))
            return self.cas
        self.assertTrue(url.startswith(vpn.WEBVPN_CAS_SERVICE))
        self.calls.append("callback")
        if self.issue:
            self.cookie("new")
        return response(302, location="/")

    def resolve(self, *replies):
        self.replies = list(replies)
        return seat_vpn.resolve_seat_base(self.auth, self.jar, LIBSEAT_ORIGIN)

    def test_valid_ticket_fast_path(self):
        self.assertEqual(self.resolve(SUCCESS), vpn.WEBVPN_ORIGIN + "/webvpn/example")
        self.assertEqual(self.calls, ["connect"])

    def test_real_http_error_classification_with_portal_link(self):
        # 不模拟 fetch_url 的返回值，保留公共层对 HTTPError 正文的实际处理。
        url = vpn.WEBVPN_CONNECT_URL
        for status, kind in [(401, None), (403, "access_denied"), (429, "rate_limited")]:
            with self.subTest(status=status):
                body = BytesIO(b'<a href="https://webvpn.njfu.edu.cn/">private-marker</a>')
                opener = Mock()
                opener.open.side_effect = HTTPError(url, status, "test", Message(), body)
                with patch.object(seat_vpn, "build_opener", return_value=opener), \
                        patch.object(seat_vpn, "fetch_url", fetch_url):
                    if kind is None:
                        self.assertIsNone(seat_vpn._connect(self.jar, url))
                    else:
                        with self.assertRaises(NjfuError) as caught:
                            seat_vpn._connect(self.jar, url)
                        self.assertEqual(caught.exception.kind, kind)
                        self.assertFalse(caught.exception.retryable)
                        self.assertNotIn("private-marker", str(caught.exception.to_dict()))
                self.assertEqual(opener.open.call_count, 1)

    def test_online_200_revokes_ticket_then_recovers_before_reading_list(self):
        self.remove = True
        self.replies = [response(200, "opaque"), SUCCESS]
        adapter = LibseatAdapter(self.auth)
        self.auth.paths.root = self.path.parent
        with patch("njfu_mcp.adapters.libseat.build_opener"), patch(
                "njfu_mcp.adapters.libseat.fetch_url", side_effect=[
                    response(text='{"code":0,"data":{"accNo":1}}'),
                    response(text='{"code":0,"data":[],"count":0}')]) as seat:
            result = adapter.get_status(date_from="2000-01-01", date_to="2000-01-01", source="online")
        self.assertTrue(result["studyStats"]["detailsComplete"])
        self.assertEqual(seat.call_count, 2)
        self.assertEqual(self.calls, ["connect", "cas", "callback", "connect"])

    def test_login_markers_and_redirect(self):
        for page in (LOGIN, response(302, location="/frontend_static/frontend/login"),
                     response(302, location=self.auth.login_url + "?service=x"),
                     response(401), response(text="<title>WebVPN 登录</title>"),
                     response(text='<form id="fm1"><input type="password"></form>'),
                     response(text="登录已过期，请重新登录")):
            with self.subTest(status=page.status):
                self.calls.clear()
                self.resolve(page, SUCCESS)
                self.assertEqual(self.calls, ["connect", "cas", "callback", "connect"])

    def test_expired_on_disk_and_unrelated_domain_skipped(self):
        for cookie in self.jar:
            if cookie.domain == "webvpn.njfu.edu.cn":
                cookie.expires = 1
        self.assertFalse(seat_vpn.has_seat_ticket(self.jar))
        with self.assertRaises(AuthExpiredError):
            self.resolve(LOGIN)
        self.assertEqual(self.calls, ["cas", "callback", "connect"])

    def test_rejected_new_session_prompts_once(self):
        with self.assertRaises(AuthExpiredError) as caught:
            self.resolve(LOGIN, LOGIN)
        self.assertIn("重新登录", caught.exception.message)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(self.calls, ["connect", "cas", "callback", "connect"])

    def test_callback_must_issue_a_new_ticket(self):
        self.issue = False
        with self.assertRaises(AuthExpiredError):
            self.resolve(LOGIN)
        self.assertEqual(self.calls, ["connect", "cas", "callback"])

    def test_expired_cas_never_submits_password(self):
        self.cas = response(text='<form id="fm1"></form>')
        with self.assertRaises(AuthExpiredError) as caught:
            self.resolve(LOGIN)
        self.assertIn("重新登录", caught.exception.message)
        self.assertEqual(self.calls, ["connect", "cas"])

    def test_real_loader_keeps_expired_entries_but_seat_skips_them(self):
        for cookie in self.jar:
            if cookie.domain == "webvpn.njfu.edu.cn":
                cookie.expires = 1
        self.jar.save(ignore_discard=True, ignore_expires=True)
        self.initial = self.path.read_bytes()
        self.jar = UiaAuthManager(self.paths).load_jar()
        self.assertTrue(any(c.is_expired() for c in self.jar))
        self.assertFalse(seat_vpn.has_seat_ticket(self.jar))
        self.assertEqual(self.resolve(SUCCESS), vpn.WEBVPN_ORIGIN + "/webvpn/example")
        self.assertEqual(self.calls, ["cas", "callback", "connect"])

    def test_maintenance_even_if_ticket_was_revoked(self):
        self.remove = True
        with self.assertRaises(MaintenanceError):
            self.resolve(response(text="<title>系统维护中</title>请重新登录"))
        self.assertEqual(self.calls, ["connect"])

    def test_unknown_or_external_redirect_stops_without_auth(self):
        for page in (response(text="<title>WebVPN</title>private-marker"),
                     response(text='<a href="/rump_frontend/login">帮助</a>'),
                     response(302, location="https://example.invalid/rump_frontend/login"),
                     response(302, location="/webvpn/unexpected?x=1")):
            self.calls.clear()
            with self.assertRaises(SchemaChangedError) as caught:
                self.resolve(page)
            self.assertNotIn("private-marker", str(caught.exception.to_dict()))
            self.assertEqual(self.calls, ["connect"])

    def test_rate_limit_and_denial_do_not_trigger_cas(self):
        for status, kind in [(429, "rate_limited"), (403, "access_denied")]:
            self.calls.clear()
            with self.assertRaises(NjfuError) as caught:
                self.resolve(response(status))
            self.assertEqual(caught.exception.kind, kind)
            self.assertEqual(self.calls, ["connect"])
