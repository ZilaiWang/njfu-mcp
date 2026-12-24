"""MCP 服务器 stdio 协议端到端测试（零网络，全离线隔离沙箱）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_TOOLS = sorted(
    [
        "njfu_status",
        "njfu_login_begin",
        "njfu_login_verify",
        "njfu_refresh_login",
        "njfu_jw_calendar",
        "njfu_jw_schedule",
        "njfu_jw_lookup_schedule",
        "njfu_jw_classrooms",
        "njfu_jw_grades",
        "njfu_jw_exams",
        "njfu_jw_profile",
        "njfu_jw_plan",
        "njfu_jw_selection",
        "njfu_jw_certificates",
        "njfu_jw_modules",
        "njfu_jw_page",
        "njfu_ehall_card",
        "njfu_ehall_notices",
        "njfu_zhxg_leave_list",
        "njfu_zhxg_leave_detail",
        "njfu_zhxg_leave_notifications",
        "njfu_zhxg_leave_apply",
        "njfu_zhxg_leave_action",
        "njfu_lib_profile",
        "njfu_lib_loans",
        "njfu_lib_search",
        "njfu_lib_book_detail",
        "njfu_lib_action",
        "njfu_icard_summary",
        "njfu_icard_bills",
        "njfu_icard_electricity",
        "njfu_icard_charges",
        "njfu_badminton_status",
        "njfu_badminton_grid",
        "njfu_badminton_action",
        "njfu_bus_schedules",
        "njfu_bus_records",
        "njfu_bus_action",
        "njfu_seat_status",
        "njfu_seat_rooms",
        "njfu_lib_spaces",
        "njfu_teacher_search",
        "njfu_xz_badminton_status",
        "njfu_xz_badminton_grid",
        "njfu_xz_badminton_action",
        "njfu_sjyr_profile",
        "njfu_sjyr_activities",
        "njfu_sjyr_register",
        "njfu_repair_records",
        "njfu_repair_submit",
        "njfu_ehall_tasks",
        "njfu_ehall_schedule",
        "njfu_chaoxing_query",
        "njfu_zzdy_query",
        "njfu_pay_query",
        "njfu_pingjia_list",
        "njfu_pingjia_submit",
        "njfu_sjjx_query",
        "njfu_art_events",
        "njfu_art_action",
    ]
)


class _StdioClient:
    def __init__(self, config_dir: Path) -> None:
        env = os.environ.copy()
        env["NJFU_CONFIG_DIR"] = str(config_dir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "njfu_mcp"],
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._id = 1

    def raw(self, line: str) -> dict:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        out = self.proc.stdout.readline()
        return json.loads(out)

    def req(self, method: str, params: dict | None = None) -> dict:
        rid = self._id
        self._id += 1
        return self.raw(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}))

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


class TestMcpServerStdio(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = Path(self.tmp.name) / "njfu-cfg"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_initialize_ping_and_tools_list(self) -> None:
        c = _StdioClient(self.cfg_dir)
        try:
            init = c.req("initialize", {"protocolVersion": "2025-06-18"})
            self.assertEqual(init["result"]["serverInfo"]["name"], "njfu-mcp")
            self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")

            # 未知协议版本回退到服务端最新
            init2 = c.req("initialize", {"protocolVersion": "1999-01-01"})
            self.assertEqual(init2["result"]["protocolVersion"], "2025-06-18")

            # notification 不返回响应，后续 ping 正常
            assert c.proc.stdin
            c.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            c.proc.stdin.flush()
            self.assertEqual(c.req("ping")["result"], {})

            tools = c.req("tools/list")["result"]["tools"]
            names = sorted(t["name"] for t in tools)
            self.assertEqual(names, EXPECTED_TOOLS)

            by_name = {t["name"]: t for t in tools}
            for t in tools:
                self.assertEqual(t["inputSchema"]["additionalProperties"], False, t["name"])
                self.assertIsInstance(t["annotations"]["readOnlyHint"], bool, t["name"])

            # 除认证与请假/借阅/预约写操作外其余必须全部为只读
            non_ro = {
                "njfu_login_begin",
                "njfu_login_verify",
                "njfu_refresh_login",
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
            for n, t in by_name.items():
                expected_ro = n not in non_ro
                self.assertEqual(t["annotations"]["readOnlyHint"], expected_ro, n)
        finally:
            self.assertEqual(c.close(), 0)

    def test_malformed_json_and_unknown_methods_stay_alive(self) -> None:
        c = _StdioClient(self.cfg_dir)
        try:
            bad = c.raw("{not valid json")
            self.assertEqual(bad["error"]["code"], -32700)
            self.assertIsNone(bad["id"])

            unknown_m = c.req("no/such/method")
            self.assertEqual(unknown_m["error"]["code"], -32601)

            unknown_t = c.call("njfu_nope", {})
            self.assertEqual(unknown_t["error"]["code"], -32602)

            self.assertEqual(c.req("ping")["result"], {})
        finally:
            self.assertEqual(c.close(), 0)

    def test_argument_validation_and_write_path_rejection(self) -> None:
        c = _StdioClient(self.cfg_dir)
        try:
            cases = [
                ("njfu_login_begin", {"studentNo": "20250001"}),
                ("njfu_login_begin", {"password": "onlypassword"}),
                ("njfu_jw_schedule", {"weeks": [0]}),
                ("njfu_jw_schedule", {"weeks": [31]}),
                ("njfu_jw_schedule", {"semester": "2026"}),
                ("njfu_jw_schedule", {"format": "xml"}),
                ("njfu_jw_grades", {"unknown": 1}),
                ("njfu_jw_grades", {"kind": "bogus"}),
                ("njfu_jw_lookup_schedule", {"kind": "class", "query": "   "}),
                ("njfu_jw_lookup_schedule", {"kind": "room", "query": "502"}),
                ("njfu_jw_plan", {"kind": "bogus"}),
                ("njfu_jw_selection", {"kind": "enroll"}),
                ("njfu_jw_certificates", {"mode": "sign"}),
                ("njfu_ehall_card", {"includeSummary": "yes"}),
                ("njfu_ehall_notices", {"scope": "invalid"}),
                ("njfu_ehall_notices", {"limit": 100}),
                ("njfu_zhxg_leave_list", {"status": "unknown"}),
                ("njfu_zhxg_leave_detail", {}),
                ("njfu_zhxg_leave_apply", {"startTime": "bad", "endTime": "2026-12-26 10:00", "reason": "a", "destination": "b"}),
                ("njfu_zhxg_leave_action", {"action": "drop_table", "leaveId": "W12345678"}),
                ("njfu_lib_loans", {"kind": "delete"}),
                ("njfu_lib_search", {"mode": "search"}),
                ("njfu_lib_book_detail", {"recordId": 0}),
                ("njfu_lib_action", {"action": "cancel_request"}),
                ("njfu_icard_bills", {"dateFrom": "2026-99-99"}),
                ("njfu_icard_electricity", {"meter": "gas"}),
                ("njfu_icard_charges", {"limit": 100}),
                ("njfu_badminton_action", {"action": "book", "courtId": 1}),
                ("njfu_badminton_action", {"action": "cancel"}),
                ("njfu_bus_action", {"action": "book_friday_free", "date": "2026-12-25", "direction": "新庄到白马", "departureTime": "16:30"}),
                ("njfu_bus_action", {"action": "cancel"}),
                ("njfu_jw_classrooms", {}),
                ("njfu_jw_classrooms", {"week": 5, "weekday": 3}),
                ("njfu_jw_classrooms", {"week": 5, "slot": "0102"}),
                ("njfu_jw_classrooms", {"week": 5, "weekday": 9, "slot": "0102"}),
                ("njfu_jw_page", {"path": "https://evil.com/x"}),
                ("njfu_jw_page", {"path": "/kscj/cjcx_query"}),
                ("njfu_jw_page", {"path": "/jsxsd/xsxk/xsxk_list"}),
                ("njfu_jw_page", {"path": "/jsxsd/grsz/grsz_xgmm"}),
                ("njfu_jw_page", {"path": "/jsxsd/xspj/evaluate"}),
                ("njfu_jw_page", {"path": "/jsxsd/kscj/../etc"}),
                ("njfu_status", {"probe": "yes"}),
                ("njfu_seat_status", {"dateFrom": "2026-12-20", "dateTo": "2026-12-10"}),
                ("njfu_seat_status", {"deductTempLeave": "yes"}),
                ("njfu_seat_rooms", {"startTime": "09:00"}),
                ("njfu_seat_rooms", {"startTime": "12:00", "endTime": "09:00"}),
                ("njfu_lib_spaces", {"kind": "invalid"}),
                ("njfu_lib_spaces", {"startTime": "10:00"}),
                ("njfu_teacher_search", {"profileUrl": "https://evil.example.com/a"}),
                ("njfu_xz_badminton_action", {"action": "book", "date": "2026-12-28"}),
                ("njfu_xz_badminton_action", {"action": "cancel"}),
                ("njfu_sjyr_activities", {"scope": "detail"}),
                ("njfu_sjyr_register", {"activityId": "   "}),
                ("njfu_repair_submit", {"location": " ", "description": "灯坏了"}),
                ("njfu_ehall_tasks", {"scope": "bad"}),
                ("njfu_ehall_schedule", {"startDate": "2026/12/01"}),
                ("njfu_chaoxing_query", {"scope": "bad"}),
                ("njfu_zzdy_query", {"scope": "bad"}),
                ("njfu_pay_query", {"scope": "bill"}),
                ("njfu_pingjia_list", {"scope": "bad"}),
                ("njfu_pingjia_submit", {"action": "evaluate_course"}),
                ("njfu_pingjia_submit", {"action": "evaluate_course", "courseName": "高等数学", "preset": "bogus"}),
                ("njfu_sjjx_query", {"scope": "bad"}),
                ("njfu_art_events", {"eventId": 0}),
                ("njfu_art_action", {"action": "book", "eventId": 8}),
                ("njfu_art_action", {"action": "drop", "eventId": 8}),
            ]
            for name, args in cases:
                resp = c.call(name, args)
                self.assertTrue(resp["result"]["isError"], f"{name} {args}")
                body = json.loads(resp["result"]["content"][0]["text"])
                self.assertFalse(body["ok"], f"{name} {args}")
                self.assertEqual(body["error"]["kind"], "invalid_argument", f"{name} {args}")
        finally:
            self.assertEqual(c.close(), 0)

    def test_status_never_leaks_secrets_and_reports_perms_and_breaker(self) -> None:
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        cred = self.cfg_dir / "credential.json"
        cred.write_text('{"studentNo":"20259999","password":"SUPER_SECRET_PASSWORD"}', encoding="utf-8")
        os.chmod(cred, 0o644)  # 故意设为过宽权限
        state = self.cfg_dir / "auth-state.json"
        state.write_text(
            json.dumps({"tripped": True, "trippedKind": "credential_invalid", "trippedReason": "密码错误"}),
            encoding="utf-8",
        )
        os.chmod(state, 0o600)

        c = _StdioClient(self.cfg_dir)
        try:
            resp = c.call("njfu_status", {})
            self.assertFalse(resp["result"]["isError"])
            txt = resp["result"]["content"][0]["text"]
            self.assertNotIn("SUPER_SECRET_PASSWORD", txt)
            self.assertNotIn("20259999", txt)
            data = json.loads(txt)
            self.assertFalse(data["ok"])
            self.assertEqual(data["source"], "local")
            self.assertIn("fetchedAt", data)
            self.assertIn("permissions:credential.json", data["issues"])
            self.assertIn("circuit_open:credential_invalid", data["issues"])
            self.assertTrue(data["circuitBreaker"]["tripped"])
        finally:
            self.assertEqual(c.close(), 0)


if __name__ == "__main__":
    unittest.main()
