"""统一认证层测试：登录流程、防锁号熔断、凭据变更自动解熔、维护不误熔、并发单飞锁、脱敏。"""

from __future__ import annotations

import http.cookiejar
import io
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error

from njfu_mcp.auth import JWXT_SERVICE, UiaAuthManager
from njfu_mcp.config import auth_file_lock, get_paths, save_credential
from njfu_mcp.errors import (
    ChallengeRequiredError,
    CircuitOpenError,
    CredentialInvalidError,
    MaintenanceError,
    NjfuError,
    RateLimitedError,
    SchemaChangedError,
    redact_secrets,
)


class _FakeHeaders(dict):
    def items(self):
        return super().items()


class _FakeResp:
    def __init__(self, status: int, url: str, body: str, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._url = url
        self._body = body.encode("utf-8")
        self.headers = _FakeHeaders(headers or {})

    def geturl(self) -> str:
        return self._url

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_cookie(name: str, value: str, domain: str, path: str = "/", expires: int | None = None) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=domain.startswith("."),
        domain_initial_dot=domain.startswith("."),
        path=path,
        path_specified=True,
        secure=True,
        expires=expires,
        discard=expires is None,
        comment=None,
        comment_url=None,
        rest={},
    )


class _MockOpener:
    def __init__(self, jar, follow_redirects: bool, handler) -> None:
        self.jar = jar
        self.follow_redirects = follow_redirects
        self.handler = handler

    def open(self, req, timeout=20):
        return self.handler(req, self.jar, self.follow_redirects)


class TestUiaAuth(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = get_paths(Path(self.tmp.name) / "cfg")
        save_credential("20250001", "CorrectPass#1", self.paths)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _login_page_html(self, extra: str = "") -> str:
        return f'<html><body><form id="fm1"><input name="execution" value="exec-token-123"/>{extra}</form></body></html>'

    def _make_mgr(self, handler, **kwargs) -> UiaAuthManager:
        kwargs.setdefault("password_cooldown_seconds", 0.0)
        kwargs.setdefault("sms_cooldown_seconds", 0.0)
        return UiaAuthManager(
            self.paths,
            opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler),
            **kwargs,
        )

    def test_successful_login_and_sso_exchange(self) -> None:
        calls = []

        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            calls.append((method, url))
            if "uia.njfu.edu.cn/authserver/login" in url and method == "GET":
                if any(c.name == "TGC" for c in jar):
                    raise urllib.error.HTTPError(
                        url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-valid-12345"}, io.BytesIO(b"")
                    )
                return _FakeResp(200, url, self._login_page_html())
            if "uia.njfu.edu.cn/authserver/login" in url and method == "POST":
                jar.set_cookie(_make_cookie("TGC", "TGT-secret-99999", "uia.njfu.edu.cn", "/authserver", int(time.time()) + 86400 * 14))
                raise urllib.error.HTTPError(
                    url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-valid-12345"}, io.BytesIO(b"")
                )
            if "jwxt.njfu.edu.cn/?ticket=ST-" in url:
                jar.set_cookie(_make_cookie("JSESSIONID", "JW-SESSION-XYZ", "jwxt.njfu.edu.cn", "/"))
                return _FakeResp(200, "https://jwxt.njfu.edu.cn/framework/main.jsp", "<html><title>教务</title></html>")
            raise AssertionError(f"Unexpected request: {method} {url}")

        mgr = UiaAuthManager(self.paths, opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler))
        info = mgr.refresh_login(service=JWXT_SERVICE)
        self.assertTrue(info["ok"])
        self.assertEqual(info["tgcCookie"], "TGC")
        self.assertGreaterEqual(info["expiresInDays"], 13)
        self.assertTrue(self.paths.cas_jar.is_file())
        self.assertEqual(os.stat(self.paths.cas_jar).st_mode & 0o777, 0o600)

        jar = mgr.load_jar()
        self.assertIsNotNone(mgr.find_tgc(jar))
        self.assertTrue(mgr.has_domain_cookie(jar, "jwxt.njfu.edu.cn"))

    def test_wrong_password_trips_circuit_breaker_and_blocks_retry(self) -> None:
        post_count = 0

        def handler(req, jar, follow):
            nonlocal post_count
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            if method == "GET":
                return _FakeResp(200, url, self._login_page_html())
            post_count += 1
            return _FakeResp(200, url, '<html><span id="msg1">用户名或密码错误</span></html>')

        mgr = self._make_mgr(handler)
        with self.assertRaises(CredentialInvalidError):
            mgr.refresh_login()
        self.assertEqual(post_count, 1)

        # 第二次自动调用必须直接熔断，不能再向学校服务器发任何请求！
        with self.assertRaises(CircuitOpenError):
            mgr.refresh_login()
        self.assertEqual(post_count, 1)

        # 用户更新凭据后，熔断自动解除
        save_credential("20250001", "NewPass#2", self.paths)
        with self.assertRaises(CredentialInvalidError):
            mgr.refresh_login()
        self.assertEqual(post_count, 2)

    def test_otp_and_challenge_trip_breaker_immediately(self) -> None:
        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            return _FakeResp(200, url, self._login_page_html('<input id="otpauthcode" name="otpauthcode"/>'))

        mgr = UiaAuthManager(self.paths, opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler))
        with self.assertRaises(ChallengeRequiredError):
            mgr.refresh_login()
        with self.assertRaises(CircuitOpenError):
            mgr.refresh_login()

    def test_maintenance_does_not_trip_breaker(self) -> None:
        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, io.BytesIO(b"503 Service Unavailable"))

        mgr = self._make_mgr(handler)
        with self.assertRaises(MaintenanceError):
            mgr.refresh_login()
        # 维护错误不应把熔断器锁死
        with self.assertRaises(MaintenanceError):
            mgr.refresh_login()

    def test_missing_execution_raises_schema_changed(self) -> None:
        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            return _FakeResp(200, url, "<html><body>改版后的登录页</body></html>")

        mgr = UiaAuthManager(self.paths, opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler))
        with self.assertRaises(SchemaChangedError):
            mgr.refresh_login()

    def test_concurrent_single_flight_login(self) -> None:
        login_posts = 0
        lock = threading.Lock()

        def handler(req, jar, follow):
            nonlocal login_posts
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            if "uia.njfu.edu.cn" in url and method == "GET":
                if any(c.name == "TGC" for c in jar):
                    raise urllib.error.HTTPError(url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-1"}, io.BytesIO(b""))
                return _FakeResp(200, url, self._login_page_html())
            if "uia.njfu.edu.cn" in url and method == "POST":
                time.sleep(0.15)
                with lock:
                    login_posts += 1
                jar.set_cookie(_make_cookie("TGC", "TGT-single-flight", "uia.njfu.edu.cn", "/authserver", int(time.time()) + 36000))
                raise urllib.error.HTTPError(url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-1"}, io.BytesIO(b""))
            if "jwxt.njfu.edu.cn" in url:
                jar.set_cookie(_make_cookie("JSESSIONID", "JW-SF", "jwxt.njfu.edu.cn", "/"))
                return _FakeResp(200, "https://jwxt.njfu.edu.cn/framework/main.jsp", "<html>ok</html>")
            raise AssertionError(url)

        mgr = UiaAuthManager(self.paths, opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler))
        before = mgr.jar_mtime()
        errs = []

        def worker():
            try:
                mgr.ensure_service_session(JWXT_SERVICE, system="jwxt", previous_jar_mtime=before)
            except Exception as e:
                errs.append(e)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errs, [])
        self.assertEqual(login_posts, 1, "并发刷新应单飞，只提交 1 次密码登录")

    def test_secret_redaction(self) -> None:
        raw = (
            "Cookie: CASTGC=TGT-abc123456789; CAS_DEVICE=dev999; bzb_jsxsd=jw123; "
            "_sop_session_=eh456; JSESSIONID=SECRET999; password=MyRealPwd; "
            "ticket=ST-xyz123456789; id=320102200501011234"
        )
        red = redact_secrets(raw)
        for leaked in ("TGT-abc123456789", "dev999", "jw123", "eh456", "SECRET999", "MyRealPwd", "ST-xyz123456789", "20050101"):
            self.assertNotIn(leaked, red)

    def test_password_and_sms_cooldown_protection(self) -> None:
        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            if url.endswith("/smsLogin/sendSms_double"):
                return _FakeResp(200, url, '{"success": true}')
            if method == "GET":
                return _FakeResp(200, url, self._login_page_html())
            return _FakeResp(
                200,
                url,
                '<html><body><form id="fm1">'
                '<input name="phone" value="138****8000"/><input name="username" value="20250001"/>'
                '<input name="smsCode" value=""/><input name="execution" value="exec-2"/>'
                '<input name="_eventId" value="doubleSubmit"/></form></body></html>',
            )

        mgr = self._make_mgr(handler, password_cooldown_seconds=5.0, sms_cooldown_seconds=30.0)
        r1 = mgr.login_begin(send_sms=True)
        self.assertEqual(r1["status"], "sms_sent")
        with self.assertRaises(RateLimitedError):
            mgr.login_begin(send_sms=True)

    def test_lock_timeout_returns_structured_error_with_pid(self) -> None:
        with auth_file_lock(self.paths, timeout_seconds=1.0):
            with self.assertRaises(NjfuError) as ctx:
                with auth_file_lock(self.paths, timeout_seconds=0.15):
                    pass
        self.assertEqual(ctx.exception.kind, "lock_timeout")
        self.assertIn(str(os.getpid()), ctx.exception.message)

    def test_double_submit_2fa_raises_challenge_and_trips_breaker(self) -> None:
        long_head = "<head>" + ("<meta name='x' content='y'/>" * 200) + "</head>"
        twofa_html = (
            f"<html>{long_head}<body>"
            '<div class="authTips">系统检测到您本次登录属于更换设备/异地登录，需完成双因子校验。</div>'
            '<form id="fm1">'
            '<input name="phone" value="138****8000" readonly />'
            '<input name="smsCode" value="" />'
            '<input type="hidden" name="execution" value="exec-2fa" />'
            '<input type="hidden" name="_eventId" value="doubleSubmit" />'
            "</form></body></html>"
        )
        post_count = 0

        def handler(req, jar, follow):
            nonlocal post_count
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            if method == "GET":
                return _FakeResp(200, url, self._login_page_html())
            post_count += 1
            return _FakeResp(200, url, twofa_html)

        mgr = UiaAuthManager(self.paths, opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler))
        with self.assertRaises(ChallengeRequiredError) as ctx:
            mgr.refresh_login()
        self.assertIn("138****8000", ctx.exception.message)
        self.assertEqual(post_count, 1)
        # 必须已熔断，不能再发第二次请求
        with self.assertRaises(CircuitOpenError):
            mgr.refresh_login()
        self.assertEqual(post_count, 1)

    def test_mcp_two_step_login_send_sms_double_and_auto_trust(self) -> None:
        step = {"n": 0}
        seen_trust_on_relogin = {"ok": False}
        seen_double_sms_payload = {"body": ""}

        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            body = req.data.decode("utf-8") if getattr(req, "data", None) else ""
            if url.endswith("/smsLogin/sendSms_double"):
                seen_double_sms_payload["body"] = body
                return _FakeResp(200, url, '{"success": true}')
            if "uia.njfu.edu.cn/authserver/login" in url and method == "GET":
                if any(c.name == "TGC" for c in jar):
                    raise urllib.error.HTTPError(
                        url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-after-2fa"}, io.BytesIO(b"")
                    )
                if any(c.name == "CAS_DEVICE" for c in jar):
                    seen_trust_on_relogin["ok"] = True
                return _FakeResp(200, url, self._login_page_html())
            if "uia.njfu.edu.cn/authserver/login" in url and method == "POST":
                if "_eventId=submit" in body and step["n"] == 0:
                    step["n"] = 1
                    return _FakeResp(
                        200,
                        url,
                        '<html><body><form id="fm1">'
                        '<input name="phone" value="138****8000"/>'
                        '<input name="username" value="20250001"/>'
                        '<input name="smsCode" value=""/>'
                        '<input name="execution" value="exec-step2"/>'
                        '<input name="_eventId" value="doubleSubmit"/>'
                        '<input name="loginType" value="2"/>'
                        '<input name="type" value="1"/>'
                        "</form></body></html>",
                    )
                if "_eventId=doubleSubmit" in body:
                    self.assertIn("smsCode=654321", body)
                    return _FakeResp(
                        200,
                        url,
                        '<html><body><input name="execution" value="exec-trust"/>'
                        "<script>openDeviceTrustModal();</script></body></html>",
                    )
                if "_eventId=trustDevice" in body:
                    jar.set_cookie(_make_cookie("CAS_DEVICE", "trusted-token", "uia.njfu.edu.cn", "/authserver", int(time.time()) + 86400 * 90))
                    jar.set_cookie(_make_cookie("TGC", "TGT-2fa-ok", "uia.njfu.edu.cn", "/authserver", int(time.time()) + 86400 * 30))
                    raise urllib.error.HTTPError(
                        url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-after-2fa"}, io.BytesIO(b"")
                    )
                if "_eventId=submit" in body and step["n"] >= 1:
                    jar.set_cookie(_make_cookie("TGC", "TGT-relogin-ok", "uia.njfu.edu.cn", "/authserver", int(time.time()) + 86400 * 30))
                    raise urllib.error.HTTPError(
                        url, 302, "Found", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-relogin"}, io.BytesIO(b"")
                    )
            if "jwxt.njfu.edu.cn/?ticket=ST-" in url:
                jar.set_cookie(_make_cookie("JSESSIONID", "JW-2FA", "jwxt.njfu.edu.cn", "/"))
                return _FakeResp(200, "https://jwxt.njfu.edu.cn/framework/main.jsp", "<html>ok</html>")
            raise AssertionError(f"Unexpected: {method} {url} {body}")

        mgr = self._make_mgr(handler)
        # Step 1: MCP login_begin 自动发 sendSms_double 并暂存 2FA 会话
        r1 = mgr.login_begin(send_sms=True)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["source"], "uia")
        self.assertEqual(r1["status"], "sms_sent")
        self.assertEqual(r1["phone"], "138****8000")
        self.assertIn("request_username=20250001", seen_double_sms_payload["body"])
        self.assertIn("type=1", seen_double_sms_payload["body"])
        self.assertTrue(self.paths.pending_2fa.is_file())

        # Step 2: MCP login_verify 自动完成 doubleSubmit + trustDevice 并清理挂起文件
        r2 = mgr.login_verify("654321")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["source"], "uia")
        self.assertTrue(r2["trustedDevice"])
        self.assertFalse(self.paths.pending_2fa.exists())

        # Step 3: 后续强制密码重登时，可信设备 Cookie 完整保留
        mgr.refresh_login(force=True)
        self.assertTrue(seen_trust_on_relogin["ok"])

    def test_send_sms_double_error_is_reported_not_faked(self) -> None:
        def handler(req, jar, follow):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            method = req.get_method() if hasattr(req, "get_method") else "GET"
            if url.endswith("/smsLogin/sendSms_double"):
                return _FakeResp(200, url, '{"success": false, "errormsg": "发送过于频繁，请60秒后再试"}')
            if method == "GET":
                return _FakeResp(200, url, self._login_page_html())
            return _FakeResp(
                200,
                url,
                '<html><body><form id="fm1">'
                '<input name="phone" value="138****8000"/>'
                '<input name="username" value="20250001"/>'
                '<input name="smsCode" value=""/>'
                '<input name="execution" value="exec-step2"/>'
                '<input name="_eventId" value="doubleSubmit"/>'
                "</form></body></html>",
            )

        mgr = UiaAuthManager(self.paths, opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler))
        with self.assertRaises(ChallengeRequiredError) as ctx:
            mgr.login_begin(send_sms=True)
        self.assertIn("发送过于频繁", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
