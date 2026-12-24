"""统一认证、跨平台锁、防锁号熔断、脱敏与国密/RSA 加密测试。"""

from __future__ import annotations

import http.cookiejar
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from njfu_mcp.adapters.pay import open_pay_v2_response, seal_pay_v2_request, verify_pay_pubkey
from njfu_mcp.auth import JWXT_SERVICE, UiaAuthManager
from njfu_mcp.config import auth_file_lock, get_paths, save_credential
from njfu_mcp.errors import (
    CircuitOpenError,
    CredentialInvalidError,
    MaintenanceError,
    NjfuError,
    SchemaChangedError,
    redact_secrets,
)
from njfu_mcp.rsa_uia import DEFAULT_EXPONENT_HEX, DEFAULT_MODULUS_HEX, encrypt_password
from njfu_mcp.smcrypto import hmac_sm3, sm2_encrypt_c1c3c2, sm3_hash, sm4_cbc_decrypt, sm4_cbc_encrypt


class _FakeResp:
    def __init__(self, status: int, url: str, body: str, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._url = url
        self._body = body.encode("utf-8")
        self.headers = dict(headers or {})

    def geturl(self) -> str:
        return self._url

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _MockOpener:
    def __init__(self, jar, follow_redirects: bool, handler) -> None:
        self.jar = jar
        self.follow_redirects = follow_redirects
        self.handler = handler

    def open(self, req, timeout=20):
        return self.handler(req, self.jar, self.follow_redirects)


def _cookie(name: str, val: str, domain: str) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0, name=name, value=val, port=None, port_specified=False,
        domain=domain, domain_specified=domain.startswith("."), domain_initial_dot=domain.startswith("."),
        path="/", path_specified=True, secure=True, expires=int(time.time()) + 3600,
        discard=False, comment=None, comment_url=None, rest={},
    )


class TestAuthAndCrypto(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = get_paths(Path(self.tmp.name) / "cfg")
        save_credential("20250001", "CorrectPass#1", self.paths)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_login_breaker_and_maintenance(self) -> None:
        def _req_info(req) -> tuple[str, str]:
            return ("GET", req) if isinstance(req, str) else (req.get_method(), req.full_url)

        def handler_wrong(req, jar, follow):
            method, url = _req_info(req)
            if method == "GET":
                return _FakeResp(200, url, '<input name="execution" value="e1s1"/>')
            return _FakeResp(200, url, '<span id="errorTip">您提供的用户名或者密码有误</span>')

        auth = UiaAuthManager(
            self.paths,
            opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler_wrong),
            password_cooldown_seconds=0.0,
        )
        with self.assertRaises(CredentialInvalidError):
            auth.refresh_login(force=True, service=JWXT_SERVICE)
        # 熔断后拒绝再次尝试密码登录
        with self.assertRaises(CircuitOpenError):
            auth.refresh_login(force=False, service=JWXT_SERVICE)

        # 更换凭据后维护 500 不应误触发熔断
        save_credential("20250001", "UpdatedPass#2", self.paths)

        def handler_500(req, jar, follow):
            _, url = _req_info(req)
            return _FakeResp(500, url, "<html>500 维护中</html>")

        auth_m = UiaAuthManager(
            self.paths,
            opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler_500),
            password_cooldown_seconds=0.0,
        )
        with self.assertRaises(MaintenanceError):
            auth_m.refresh_login(force=True, service=JWXT_SERVICE)
        self.assertFalse(self.paths.auth_state.is_file() and '"tripped": true' in self.paths.auth_state.read_text(encoding="utf-8"))

        # 正常登录应落盘会话 Cookie（仅 POSIX 检查 0600 权限）
        def handler_ok(req, jar, follow):
            method, url = _req_info(req)
            if method == "GET" and "authserver/login" in url and not any(c.name == "TGC" for c in jar):
                return _FakeResp(200, url, '<input name="execution" value="e1s1"/>')
            if method == "POST" and "authserver/login" in url:
                jar.set_cookie(_cookie("TGC", "TGT-TEST-999999", "uia.njfu.edu.cn"))
                return _FakeResp(302, url, "", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-TEST-123"})
            if method == "GET" and "authserver/login" in url and not follow:
                return _FakeResp(302, url, "", {"Location": "http://jwxt.njfu.edu.cn/?ticket=ST-TEST-123"})
            jar.set_cookie(_cookie("bzb_jsxsd", "SESSION-JWXT", "jwxt.njfu.edu.cn"))
            return _FakeResp(200, "https://jwxt.njfu.edu.cn/jsxsd/framework/xsMainV.jsp", "<html>ok</html>")

        auth_ok = UiaAuthManager(
            self.paths,
            opener_factory=lambda jar, follow_redirects=True: _MockOpener(jar, follow_redirects, handler_ok),
            password_cooldown_seconds=0.0,
        )
        res = auth_ok.refresh_login(force=True, service=JWXT_SERVICE)
        self.assertTrue(res["ok"])
        self.assertTrue(self.paths.cas_jar.is_file())
        if os.name != "nt":
            self.assertEqual(self.paths.cas_jar.stat().st_mode & 0o777, 0o600)

    def test_cross_platform_lock_timeout_reports_pid(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def holder() -> None:
            with auth_file_lock(self.paths, timeout_seconds=2.0):
                entered.set()
                release.wait(timeout=3.0)

        t = threading.Thread(target=holder, daemon=True)
        t.start()
        self.assertTrue(entered.wait(timeout=2.0))
        try:
            with self.assertRaises(NjfuError) as ctx:
                with auth_file_lock(self.paths, timeout_seconds=0.15):
                    pass
            self.assertEqual(ctx.exception.kind, "lock_timeout")
            self.assertIn(str(os.getpid()), ctx.exception.message)
        finally:
            release.set()
            t.join(timeout=2.0)

    def test_secret_redaction_and_crypto(self) -> None:
        raw = "password=Secret#1; TGC=TGT-1234567890; token-cas=abc123456; accessToken=tok999888; ssoUuid=uuid777666; 320102200001011234"
        red = redact_secrets(raw)
        for leak in ("Secret#1", "TGT-1234567890", "abc123456", "tok999888", "uuid777666", "20000101123"):
            self.assertNotIn(leak, red)

        # RSA UIA 加密向量
        rsa_hex = encrypt_password("test123", DEFAULT_EXPONENT_HEX, DEFAULT_MODULUS_HEX)
        self.assertEqual(len(rsa_hex), 256)

        # SM3 / SM4 / SM2 / paygateway v2 封包解包
        self.assertEqual(
            sm3_hash(b"abc").hex(),
            "66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0",
        )
        key = bytes.fromhex("0123456789abcdeffedcba9876543210")
        iv = bytes.fromhex("00112233445566778899aabbccddeeff")
        self.assertEqual(sm4_cbc_decrypt(sm4_cbc_encrypt(b'{"ok":true}', key, iv), key, iv), b'{"ok":true}')
        self.assertEqual(len(hmac_sm3(key, b"msg")), 32)

        g_pub = (
            "04"
            "32c4ae2c1f1981195f9904466a39c9948fe30bbff2660be1715a4589334c74c7"
            "bc3736a2f4f6779c59bdcee36b692153d0a9877cc62a474002df32e52139f0a0"
        )
        self.assertEqual(len(sm2_encrypt_c1c3c2(b"0123456789abcdef0123456789abcdef", g_pub)), 1 + 64 + 32 + 32)
        sig = sm3_hash((g_pub + "paygateway-sm2-pk-salt-2026").encode("utf-8")).hex()
        self.assertTrue(verify_pay_pubkey(g_pub, sig))

        sk = key + iv
        sealed = seal_pay_v2_request({"code": 200, "data": []}, sk)
        self.assertEqual(open_pay_v2_response(sealed, sk), {"code": 200, "data": []})
        with self.assertRaises(SchemaChangedError):
            open_pay_v2_response(sealed[:-4] + ("AAAA" if not sealed.endswith("AAAA") else "BBBB"), sk)


if __name__ == "__main__":
    unittest.main()
