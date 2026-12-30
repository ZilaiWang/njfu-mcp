"""跨平台 MCP 协议与 Python SDK 测试（STDIO + Streamable HTTP + 64 个工具契约与脱敏自检）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from njfu_mcp import InvalidArgumentError, NjfuClient, __version__
from njfu_mcp.http_server import build_streamable_http_server
from njfu_mcp.server import NjfuMcpServer
from njfu_mcp.service import TOOLS

ROOT = Path(__file__).resolve().parent.parent

NON_READONLY_TOOLS = {
    "njfu_login_begin",
    "njfu_login_verify",
    "njfu_refresh_login",
    "njfu_jw_certificate_action",
    "njfu_jw_export_ics",
    "njfu_zhxg_leave_apply",
    "njfu_zhxg_leave_action",
    "njfu_lib_action",
    "njfu_badminton_action",
    "njfu_bus_action",
    "njfu_xz_badminton_action",
    "njfu_sjyr_register",
    "njfu_repair_submit",
    "njfu_pingjia_submit",
    "njfu_art_action",
}


class _StdioClient:
    def __init__(self, config_dir: Path) -> None:
        env = os.environ.copy()
        env["NJFU_CONFIG_DIR"] = str(config_dir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUTF8"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "njfu_mcp"],
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self._id = 1

    def raw(self, line: str) -> dict:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def req(self, method: str, params: dict | None = None) -> dict:
        rid = self._id
        self._id += 1
        return self.raw(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}, ensure_ascii=False))

    def call(self, name: str, args: dict | None = None) -> dict:
        return self.req("tools/call", {"name": name, "arguments": args or {}})

    def close(self) -> int:
        if self.proc.stdin:
            self.proc.stdin.close()
        code = self.proc.wait(timeout=10)
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()
        return code


class TestMcpAndHttp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = Path(self.tmp.name) / "njfu-cfg"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stdio_lifecycle_schema_validation_and_privacy(self) -> None:
        c = _StdioClient(self.cfg_dir)
        try:
            init = c.req("initialize", {"protocolVersion": "2025-06-18"})
            self.assertEqual(init["result"]["serverInfo"]["name"], "njfu-mcp")
            self.assertEqual(c.req("ping")["result"], {})

            tools = c.req("tools/list")["result"]["tools"]
            self.assertEqual(len(tools), 64)
            self.assertEqual(len(tools), len(TOOLS))
            for t in tools:
                self.assertEqual(t["inputSchema"]["additionalProperties"], False, t["name"])
                self.assertEqual(t["annotations"]["readOnlyHint"], t["name"] not in NON_READONLY_TOOLS, t["name"])

            # 异常 JSON 与未知方法不崩溃
            self.assertEqual(c.raw("{bad")["error"]["code"], -32700)
            self.assertEqual(c.req("no/such")["error"]["code"], -32601)
            self.assertEqual(c.call("njfu_nope", {})["error"]["code"], -32602)

            # 关键参数校验与教务写路径拦截
            bad_cases = [
                ("njfu_login_begin", {"studentNo": "20250001"}),
                ("njfu_jw_classrooms", {"week": 5, "weekday": 3}),
                ("njfu_jw_page", {"path": "/jsxsd/xsxk/xsxk_list"}),
                ("njfu_jw_page", {"path": "https://evil.example.com/x"}),
                ("njfu_zhxg_leave_apply", {"startTime": "bad", "endTime": "2026-12-26 10:00", "reason": "a", "destination": "b"}),
                ("njfu_icard_electricity", {"meter": "gas"}),
                ("njfu_pay_query", {"scope": "bill"}),
                ("njfu_pingjia_submit", {"action": "evaluate_course"}),
                ("njfu_art_action", {"action": "book", "eventId": 8}),
                ("njfu_teacher_search", {"profileUrl": "https://evil.example.com/a"}),
                ("njfu_xz_badminton_status", {"campus": "invalid"}),
                ("njfu_ehall_email", {"limit": 0}),
                ("njfu_sjjx_query", {"scope": "xkjs", "section": "bad"}),
                ("njfu_jw_gpa", {"displayMode": "invalid"}),
                ("njfu_jw_certificate_action", {"action": "generate"}),
                ("njfu_jw_export_ics", {"campus": "invalid"}),
            ]
            for name, args in bad_cases:
                resp = c.call(name, args)
                self.assertTrue(resp["result"]["isError"], f"{name} {args}")
                body = json.loads(resp["result"]["content"][0]["text"])
                self.assertEqual(body["error"]["kind"], "invalid_argument", f"{name} {args}")

            # 离线状态自检绝不泄露明文凭据；仅 POSIX 校验 chmod 权限告警（Windows 无 POSIX 权限位）
            self.cfg_dir.mkdir(parents=True, exist_ok=True)
            cred = self.cfg_dir / "credential.json"
            cred.write_text('{"studentNo":"20259999","password":"SUPER_SECRET_PASSWORD"}', encoding="utf-8")
            (self.cfg_dir / "auth-state.json").write_text(
                json.dumps({"tripped": True, "trippedKind": "credential_invalid", "trippedReason": "密码错误"}),
                encoding="utf-8",
            )
            if os.name != "nt":
                os.chmod(cred, 0o644)

            st_resp = c.call("njfu_status", {})
            txt = st_resp["result"]["content"][0]["text"]
            self.assertNotIn("SUPER_SECRET_PASSWORD", txt)
            self.assertNotIn("20259999", txt)
            data = json.loads(txt)
            self.assertTrue(data["circuitBreaker"]["tripped"])
            if os.name != "nt":
                self.assertIn("permissions:credential.json", data["issues"])
        finally:
            self.assertEqual(c.close(), 0)

    def test_python_sdk_surface(self) -> None:
        import http.cookiejar
        import njfu_mcp
        from njfu_mcp.service import TOOL_BY_NAME, validate_tool_args

        self.assertTrue(__version__)
        for sym in njfu_mcp.__all__:
            self.assertTrue(hasattr(njfu_mcp, sym), f"Missing export: {sym}")

        client = NjfuClient(config_dir=self.cfg_dir)
        self.assertEqual(len(client.list_tools()), 64)
        self.assertEqual(len(client.tool_names()), 64)
        self.assertEqual(client.tool_schema("njfu_status")["name"], "njfu_status")
        self.assertIs(client.auth, client.service.auth)
        self.assertEqual(client.paths.root.resolve(), self.cfg_dir.resolve())
        st = client.status()
        self.assertEqual(Path(st["configDir"]).resolve(), self.cfg_dir.resolve())
        self.assertEqual(st["server"]["version"], __version__)

        # 验证 number 类型校验（防 bool / 非数字 / NaN / 越界绕过）
        for bad_score in (True, "abc", float("nan"), 15, 105):
            with self.assertRaises(InvalidArgumentError):
                validate_tool_args(
                    TOOL_BY_NAME["njfu_pingjia_submit"],
                    {"action": "evaluate_course", "courseName": "高等数学", "targetScore": bad_score},
                )
        ok_args = validate_tool_args(
            TOOL_BY_NAME["njfu_pingjia_submit"],
            {"action": "evaluate_course", "courseName": "高等数学", "targetScore": 92.5},
        )
        self.assertEqual(ok_args["targetScore"], 92.5)

        # 验证 Path / tuple 规范化与切号清会话（防止跨账号内存令牌与旧 Cookie 残留）
        client.service.icard._token = "stale-tok"
        client.service.pingjia._token = "stale-pj"
        client.service.library._jwt = "stale-jwt"
        client.service.library._user_id = 12345
        client.service.libseat._token = "stale-seat"
        client.service.libseat._acc_no = 99
        client.service.sports._token = "stale-sp"
        client.service.sports._user_name = "前账号"
        client.service.zzdy._job_no = "20200001"
        jar = http.cookiejar.MozillaCookieJar(str(client.paths.cas_jar))
        ck = http.cookiejar.Cookie(0, "JSESSIONID", "OLD_USER", None, False, "jwxt.njfu.edu.cn", False, False, "/", True, False, None, False, None, None, {})
        jar.set_cookie(ck)
        client.auth.save_jar(jar)
        res_clear = client.clear_session()
        self.assertTrue(res_clear["cleared"])
        self.assertEqual(client.service.icard._token, "")
        self.assertEqual(client.service.pingjia._token, "")
        self.assertEqual(client.service.library._jwt, "")
        self.assertIsNone(client.service.library._user_id)
        self.assertEqual(client.service.libseat._token, "")
        self.assertIsNone(client.service.libseat._acc_no)
        self.assertEqual(client.service.sports._user_name, "")
        self.assertEqual(client.service.zzdy._job_no, "")
        self.assertFalse(client.paths.cas_jar.exists())

        # _finalize_login 必须清空旧账号遗留的子系统 Cookie
        old_jar = http.cookiejar.MozillaCookieJar(str(client.paths.cas_jar))
        old_jar.set_cookie(ck)
        fresh_jar = http.cookiejar.MozillaCookieJar()
        tgc = http.cookiejar.Cookie(0, "CASTGC", "TGT-NEW-USER", None, False, "uia.njfu.edu.cn", False, False, "/", True, True, None, False, None, None, {})
        fresh_jar.set_cookie(tgc)
        client.auth._finalize_login(fresh_jar, old_jar, "new_hash", "")
        reloaded = client.auth.load_jar()
        self.assertFalse(any(c.domain == "jwxt.njfu.edu.cn" for c in reloaded))
        self.assertTrue(any(c.name == "CASTGC" and c.value == "TGT-NEW-USER" for c in reloaded))

        with self.assertRaises(InvalidArgumentError):
            client.call("njfu_jw_certificate_action", action="generate")
        with self.assertRaises(InvalidArgumentError):
            client.gpa(display_mode="bad")
        with self.assertRaises(InvalidArgumentError):
            client.tool_schema("njfu_nonexistent")

    def test_streamable_http_auth_and_mcp_endpoint(self) -> None:
        # 公网无 token 必须拒绝启动
        with self.assertRaises(ValueError):
            build_streamable_http_server(NjfuMcpServer(), host="0.0.0.0", port=0, token="")

        srv = build_streamable_http_server(NjfuMcpServer(), host="127.0.0.1", port=0, token="secret-tok-123")
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])

            req_unauth = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_unauth, timeout=5)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}',
                headers={"Content-Type": "application/json", "Authorization": "Bearer secret-tok-123"},
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=5) as r:
                self.assertEqual(r.status, 200)
                body = json.loads(r.read().decode("utf-8"))
                self.assertEqual(body["result"]["serverInfo"]["name"], "njfu-mcp")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
