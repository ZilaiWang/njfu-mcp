"""图书馆座位只读查询、位置标签、学习时长统计（含暂离扣除与限频缓存）及 WebVPN 测试。"""

from __future__ import annotations

import http.cookiejar
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from njfu_mcp.adapters.libseat import (
    LIBSEAT_HOST,
    LIBSEAT_ORIGIN,
    LibseatAdapter,
    classify_seat_position,
    compute_free_slots,
    compute_study_stats,
    match_seat_preference,
    parse_operation_timeline,
    parse_reservation_records,
    parse_seat_list,
)
from njfu_mcp.auth import UiaAuthManager
from njfu_mcp.config import get_paths
from njfu_mcp.errors import (
    InvalidArgumentError,
    MaintenanceError,
    NjfuError,
    RateLimitedError,
    SchemaChangedError,
)
from njfu_mcp.http_client import HttpResponse
from njfu_mcp.service import TOOL_BY_NAME
from njfu_mcp.webvpn import (
    WEBVPN_ORIGIN,
    WEBVPN_TICKET_COOKIE,
    checked_redirect,
    has_webvpn_ticket,
    resolve_webvpn_base,
    rewrite_url_to_webvpn,
    unwrap_uia_cas_redirect,
)


def _cookie(
    name: str,
    value: str,
    domain: str = "webvpn.njfu.edu.cn",
    *,
    expires: int | None = None,
    domain_specified: bool = False,
) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=domain_specified,
        domain_initial_dot=domain.startswith("."),
        path="/",
        path_specified=True,
        secure=True,
        expires=expires,
        discard=expires is None,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


class TestLibseatReadOnly(unittest.TestCase):
    def test_no_booking_or_write_tool_exposed(self) -> None:
        self.assertIn("njfu_seat_rooms", TOOL_BY_NAME)
        self.assertIn("njfu_seat_status", TOOL_BY_NAME)
        self.assertNotIn("njfu_seat_action", TOOL_BY_NAME)
        self.assertFalse(hasattr(LibseatAdapter, "seat_action"))

    def test_webvpn_rewriting_ticket_expiry_and_recovery(self) -> None:
        vpn_base = "https://webvpn.njfu.edu.cn:443/webvpn/aaa/bbb"
        self.assertEqual(
            rewrite_url_to_webvpn("https://libseat.njfu.edu.cn/ic-web/seatMenu", LIBSEAT_HOST, vpn_base),
            f"{vpn_base}/ic-web/seatMenu",
        )
        with self.assertRaises(SchemaChangedError):
            checked_redirect("https://evil.example.com/steal")

        unwrapped = unwrap_uia_cas_redirect(
            "https://webvpn.njfu.edu.cn/webvpn/xxx/authserver/login?service=https%3A%2F%2Flibseat.njfu.edu.cn%2F",
            "https://uia.njfu.edu.cn/authserver/login",
        )
        self.assertEqual(
            unwrapped,
            "https://uia.njfu.edu.cn/authserver/login?service=https%3A%2F%2Flibseat.njfu.edu.cn%2F",
        )

        jar = http.cookiejar.CookieJar()
        now = int(time.time())
        jar.set_cookie(_cookie(WEBVPN_TICKET_COOKIE, "expired", expires=now - 60))
        self.assertFalse(has_webvpn_ticket(jar))
        jar.clear()
        jar.set_cookie(_cookie(WEBVPN_TICKET_COOKIE, "wrong", domain="other.njfu.edu.cn", expires=now + 3600))
        self.assertFalse(has_webvpn_ticket(jar))
        jar.clear()
        jar.set_cookie(_cookie(WEBVPN_TICKET_COOKIE, "valid", expires=now + 3600))
        self.assertTrue(has_webvpn_ticket(jar))

        with tempfile.TemporaryDirectory() as td:
            auth = UiaAuthManager(get_paths(Path(td)))
            calls: list[str] = []

            def fake_fetch(_op, url, **_kw):
                u = url.full_url if hasattr(url, "full_url") else str(url)
                calls.append(u)
                if "connect" in u and len(calls) == 1:
                    return HttpResponse(401, u, {}, b"unauthorized")
                if "authserver/login" in u:
                    return HttpResponse(
                        302, u, {"location": f"{WEBVPN_ORIGIN}/rump_frontend/loginFromCas/?ticket=ST-1"}, b""
                    )
                if "loginFromCas" in u:
                    jar.set_cookie(_cookie(WEBVPN_TICKET_COOKIE, "fresh", expires=now + 3600))
                    return HttpResponse(302, u, {"location": f"{WEBVPN_ORIGIN}/rump_frontend/nav/"}, b"")
                if "connect" in u:
                    return HttpResponse(302, u, {"location": "/webvpn/token123/"}, b"")
                raise AssertionError(u)

            with mock.patch("njfu_mcp.webvpn.fetch_url", side_effect=fake_fetch):
                base = resolve_webvpn_base(auth, jar, LIBSEAT_ORIGIN)
            self.assertEqual(base, f"{WEBVPN_ORIGIN}/webvpn/token123")
            self.assertEqual(sum("authserver/login" in c for c in calls), 1)

            with mock.patch("njfu_mcp.webvpn.fetch_url", return_value=HttpResponse(429, "https://webvpn.njfu.edu.cn", {}, b"429")):
                with self.assertRaises(RateLimitedError):
                    resolve_webvpn_base(auth, jar, LIBSEAT_ORIGIN)
            with mock.patch("njfu_mcp.webvpn.fetch_url", return_value=HttpResponse(403, "https://webvpn.njfu.edu.cn", {}, b"403")):
                with self.assertRaises(NjfuError) as ctx:
                    resolve_webvpn_base(auth, jar, LIBSEAT_ORIGIN)
                self.assertEqual(ctx.exception.kind, "access_denied")
            with mock.patch("njfu_mcp.webvpn.fetch_url", return_value=HttpResponse(503, "https://webvpn.njfu.edu.cn", {}, b"503")):
                with self.assertRaises(MaintenanceError):
                    resolve_webvpn_base(auth, jar, LIBSEAT_ORIGIN)

    def test_position_tags_and_free_slots_without_dev_id(self) -> None:
        tags_north, _ = classify_seat_position(106658017, "5.2,9.8")
        self.assertIn("靠窗", tags_north)
        self.assertIn("北侧靠窗", tags_north)
        self.assertIn("角落", tags_north)

        tags_south, _ = classify_seat_position(111488396, "30.0,80.0")
        self.assertIn("南侧靠窗", tags_south)
        self.assertTrue(match_seat_preference(tags_south, "南侧 靠窗"))

        tags_mid, _ = classify_seat_position(111488396, "50.0,45.0")
        self.assertEqual(tags_mid, ["中部"])
        self.assertFalse(match_seat_preference(tags_mid, "靠窗"))

        free = compute_free_slots("07:30", "22:00", [(9 * 60, 12 * 60), (14 * 60, 16 * 60)])
        self.assertEqual([f["start"] + "-" + f["end"] for f in free], ["07:30-09:00", "12:00-14:00", "16:00-22:00"])

        parsed = parse_seat_list(
            {
                "data": [
                    {
                        "devId": 111488641,
                        "devName": "7F-B002",
                        "labName": "图书馆七层",
                        "roomId": 111488396,
                        "roomName": "七层南侧",
                        "coordinate": "12.0,82.0",
                        "openStart": "07:30",
                        "openEnd": "22:00",
                        "openState": 1,
                        "devStatus": 0,
                        "resvRule": {"minResvTime": 120},
                        "resvInfo": [
                            {"resvStatus": 1024, "startTime": "2026-12-24 09:00:00", "endTime": "2026-12-24 12:00:00"}
                        ],
                    }
                ]
            },
            date="2026-12-24",
            start_time="14:00",
            end_time="17:00",
            preference="南侧靠窗",
            only_available=True,
        )
        self.assertEqual(parsed["totalMatched"], 1)
        self.assertEqual(parsed["seats"][0]["seatName"], "7F-B002")
        self.assertNotIn("devId", parsed["seats"][0])

    def test_operation_timeline_temp_leave_deduction_and_study_stats(self) -> None:
        # 多次暂离扣除（09:10~17:10 共 480 分钟，扣除 30 + 45 = 75 分钟 -> 净 405 分钟）
        ops = [
            {"resvId": 101, "classKind": 8, "kind": 1, "consoleKind": 4, "createTime": "2026-12-20 09:00:00"},
            {"resvId": 101, "classKind": 8, "kind": 4, "consoleKind": 8, "createTime": "2026-12-20 09:10:00"},
            {"resvId": 101, "classKind": 8, "kind": 8, "consoleKind": 4, "createTime": "2026-12-20 11:00:00"},
            {"resvId": 101, "classKind": 8, "kind": 16, "consoleKind": 8, "createTime": "2026-12-20 11:30:00"},
            {"resvId": 101, "classKind": 8, "kind": 8, "consoleKind": 4, "createTime": "2026-12-20 14:00:00"},
            {"resvId": 101, "classKind": 8, "kind": 16, "consoleKind": 8, "createTime": "2026-12-20 14:45:00"},
            {"resvId": 101, "classKind": 8, "kind": 32, "consoleKind": 4, "createTime": "2026-12-20 17:10:00"},
        ]
        res = parse_operation_timeline(list(reversed(ops)), 101)
        self.assertEqual(res, {"netMinutes": 405, "awayMinutes": 75, "systemEnded": False})

        # 系统自动结束标注 systemEnded=True
        sys_ops = [
            {"resvId": 102, "classKind": 8, "kind": 4, "consoleKind": 8, "createTime": "2026-12-21 09:00:00"},
            {"resvId": 102, "classKind": 8, "kind": 8, "consoleKind": 4, "createTime": "2026-12-21 10:00:00"},
            {"resvId": 102, "classKind": 8, "kind": 16, "consoleKind": 8, "createTime": "2026-12-21 10:20:00"},
            {"resvId": 102, "classKind": 8, "kind": 32, "consoleKind": 1, "createTime": "2026-12-21 12:00:00"},
        ]
        self.assertEqual(parse_operation_timeline(sys_ops, 102), {"netMinutes": 160, "awayMinutes": 20, "systemEnded": True})

        # 暂离未返回即结束属于异常流水，返回 None（不瞎猜）
        bad_ops = [
            {"resvId": 103, "classKind": 8, "kind": 4, "consoleKind": 8, "createTime": "2026-12-21 09:00:00"},
            {"resvId": 103, "classKind": 8, "kind": 8, "consoleKind": 4, "createTime": "2026-12-21 10:00:00"},
            {"resvId": 103, "classKind": 8, "kind": 32, "consoleKind": 1, "createTime": "2026-12-21 12:00:00"},
        ]
        self.assertIsNone(parse_operation_timeline(bad_ops, 103))

        # 基础学习时长统计：排除取消与违约，计算连续打卡天数
        recs = parse_reservation_records(
            {
                "data": [
                    {
                        "resvId": 1,
                        "resvStatus": 128 | 16384,
                        "resvBeginTime": "2026-12-20 09:00:00",
                        "resvEndTime": "2026-12-20 12:00:00",
                        "signTime": "2026-12-20 09:10:00",
                        "resvEndRealTime": "2026-12-20 11:40:00",
                        "resvDevInfoList": [{"devName": "7F-B002", "roomName": "七层南侧", "labName": "图书馆七层"}],
                    },
                    {
                        "resvId": 2,
                        "resvStatus": 128,
                        "resvBeginTime": "2026-12-21 14:00:00",
                        "resvEndTime": "2026-12-21 17:00:00",
                        "resvDevInfoList": [{"devName": "2F-A001", "roomName": "二层A区", "labName": "图书馆二层"}],
                    },
                    {
                        "resvId": 3,
                        "resvStatus": 256,
                        "resvBeginTime": "2026-12-22 09:00:00",
                        "resvEndTime": "2026-12-22 12:00:00",
                    },
                ]
            }
        )
        stats = compute_study_stats(recs, date_from="2026-12-20", date_to="2026-12-22")
        self.assertEqual(stats["effectiveSessions"], 2)
        self.assertEqual(stats["cancelledSessions"], 1)
        self.assertEqual(stats["totalMinutes"], 150 + 180)
        self.assertEqual(stats["longestStreakDays"], 2)
        self.assertFalse(stats["tempLeaveDeducted"])

    def test_get_status_temp_leave_cap_and_local_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            auth = UiaAuthManager(get_paths(Path(td)))
            adapter = LibseatAdapter(auth)
            adapter._acc_no = 10001

            # 12 条已结束记录：开启 deduct_temp_leave=True 时单次最多新查 10 条，二次调用命中缓存补齐剩余 2 条
            rows = [
                {
                    "resvId": 500 + i,
                    "resvStatus": 128 | 16384,
                    "resvBeginTime": f"2026-12-{10 + i:02d} 09:00:00",
                    "resvEndTime": f"2026-12-{10 + i:02d} 12:00:00",
                    "signTime": f"2026-12-{10 + i:02d} 09:00:00",
                    "resvEndRealTime": f"2026-12-{10 + i:02d} 11:00:00",
                    "resvDevInfoList": [{"devName": "7F-B002", "roomName": "七层南侧", "labName": "图书馆七层"}],
                }
                for i in range(12)
            ]
            op_calls: list[int] = []

            def fake_api(_jar, endpoint, params=None):
                if endpoint == "/creditPunishRec/surPlus":
                    return {"code": 0, "data": {"total8": 600, "8": 600}}
                if endpoint == "/reserve/resvInfo":
                    return {"code": 0, "data": rows}
                if endpoint == "/reserve/operate/rec":
                    rid = int(params["resvId"])
                    op_calls.append(rid)
                    day = 10 + (rid - 500)
                    return {
                        "code": 0,
                        "count": 4,
                        "data": [
                            {"resvId": rid, "classKind": 8, "kind": 4, "consoleKind": 8, "createTime": f"2026-12-{day:02d} 09:00:00"},
                            {"resvId": rid, "classKind": 8, "kind": 8, "consoleKind": 4, "createTime": f"2026-12-{day:02d} 10:00:00"},
                            {"resvId": rid, "classKind": 8, "kind": 16, "consoleKind": 8, "createTime": f"2026-12-{day:02d} 10:15:00"},
                            {"resvId": rid, "classKind": 8, "kind": 32, "consoleKind": 4, "createTime": f"2026-12-{day:02d} 11:00:00"},
                        ],
                    }
                raise AssertionError(endpoint)

            with (
                mock.patch.object(adapter, "authenticated", side_effect=lambda fn: fn(http.cookiejar.CookieJar())),
                mock.patch.object(adapter, "_api_json", side_effect=fake_api),
                mock.patch("njfu_mcp.adapters.libseat.time.sleep"),
            ):
                # 默认模式不拉任何明细
                r0 = adapter.get_status(date_from="2026-12-01", date_to="2026-12-25")
                self.assertEqual(len(op_calls), 0)
                self.assertEqual(r0["credit"]["score"], 600)
                self.assertEqual(r0["studyStats"]["totalMinutes"], 12 * 120)

                # 第 1 次开启扣暂离：最多新查 10 条，剩余 2 条记为 pending
                r1 = adapter.get_status(date_from="2026-12-01", date_to="2026-12-25", deduct_temp_leave=True)
                self.assertEqual(len(op_calls), 10)
                self.assertEqual(r1["studyStats"]["tempLeaveCheckedCount"], 10)
                self.assertEqual(r1["studyStats"]["tempLeavePendingCount"], 2)
                self.assertEqual(r1["studyStats"]["awayMinutes"], 10 * 15)

                # 第 2 次开启扣暂离：前 10 条命中本地缓存，仅新查剩余 2 条
                r2 = adapter.get_status(date_from="2026-12-01", date_to="2026-12-25", deduct_temp_leave=True)
                self.assertEqual(len(op_calls), 12)
                self.assertEqual(r2["studyStats"]["tempLeaveCheckedCount"], 12)
                self.assertEqual(r2["studyStats"]["tempLeavePendingCount"], 0)
                self.assertEqual(r2["studyStats"]["totalMinutes"], 12 * 105)
                self.assertEqual(r2["studyStats"]["awayMinutes"], 12 * 15)

                # 第 3 次：全部命中缓存，0 次新增明细请求
                r3 = adapter.get_status(date_from="2026-12-01", date_to="2026-12-25", deduct_temp_leave=True)
                self.assertEqual(len(op_calls), 12)
                self.assertEqual(r3["studyStats"]["totalMinutes"], 12 * 105)

    def test_get_rooms_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            adapter = LibseatAdapter(UiaAuthManager(get_paths(Path(td))))
            with mock.patch.object(adapter, "authenticated", side_effect=lambda fn: fn(http.cookiejar.CookieJar())), \
                 mock.patch.object(adapter, "_api_json", return_value={"code": 0, "data": []}):
                with self.assertRaises(InvalidArgumentError):
                    adapter.get_rooms(preference="靠窗")


if __name__ == "__main__":
    unittest.main()
