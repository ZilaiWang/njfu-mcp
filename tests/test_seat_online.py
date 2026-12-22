"""合成响应测试。校验请求范围、暂离配对、分页完整性和错误边界。"""

from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import Mock, patch

from njfu_mcp.adapters.libseat import LibseatAdapter
from njfu_mcp.errors import AuthExpiredError, SchemaChangedError
from njfu_mcp.service import CampusService


def booking(number=7, **fields):
    return {**dict(resvId=number, resvStatus=128 | 64, signTime="2000-01-01 09:00:13",
                   resvEndRealTime="2000-01-01 10:00:09"), **fields}


def operation(minute, kind, source=8, number=7):
    start = datetime(2000, 1, 1, 1, tzinfo=timezone.utc)
    return dict(resvId=number, kind=kind, consoleKind=source, classKind=8,
                createTime=int((start + timedelta(minutes=minute)).timestamp() * 1000),
                trueName="身份占位", uuid="私有标识")


def response(rows, count=None):
    return dict(code=0, count=len(rows) if count is None else count, data=rows)


class OnlineTests(unittest.TestCase):
    def setUp(self):
        self.auth = Mock()
        self.adapter = LibseatAdapter(self.auth)
        self.adapter._ensure_session = Mock()
        self.service = CampusService(libseat=self.adapter)
        self.api = self.adapter._api_json = Mock()
        for guard in [patch("njfu_mcp.adapters.libseat.time.sleep"),
                      patch.dict("os.environ", {"NJFU_STUDY_DB": ""})]:
            guard.start()
            self.addCleanup(guard.stop)
        self.events = [operation(60, 32, 4), operation(25, 16), operation(10, 8),
                       operation(0, 4), operation(-2, 2, 1), operation(-5, 1, 4)]

    def stats(self, rows, *pages):
        self.api.side_effect = [response(rows, len({r.get("resvId") for r in rows})), *pages]
        result = self.service.call("njfu_seat_status", {"dateFrom": "2000-01-01", "dateTo": "2000-01-01"})
        self.assertEqual(result["dataSource"], "online")
        self.assertNotIn("身份占位", str(result))
        self.assertNotIn("私有标识", str(result))
        self.assertNotIn("resvId", str(result))
        return result["studyStats"]

    def test_default_queries_only_own_completed_unique_booking(self):
        stats = self.stats([booking(), booking(), booking(8, resvStatus=512),
                            booking(9, resvStatus=64), booking(10, resvStatus=256)],
                           response(self.events))
        self.assertEqual(stats["recorded"]["minutes"], 45)
        self.assertEqual(stats["recorded"]["awayMinutes"], 15)
        self.assertEqual(stats["duplicates"], 1)
        self.assertTrue(stats["detailsComplete"])
        self.assertEqual(self.api.call_count, 2)
        detail = self.api.call_args_list[1]
        self.assertEqual(detail.args[1], "/reserve/operate/rec")
        self.assertEqual(detail.kwargs["params"], dict(resvId=7, pageNum=1, pageSize=10,
                                                       orderKey="createTime", orderModel="desc"))
        self.assertIs(detail.args[0], self.api.call_args_list[0].args[0])
        self.auth.ensure_service_session.assert_not_called()
        self.auth.save_jar.assert_not_called()

    def test_two_pages_four_breaks_and_system_end(self):
        rows = [operation(60, 32, 1)]
        for minute in (45, 30, 15, 5):
            rows.extend([operation(minute+3, 16), operation(minute, 8)])
        rows.extend(self.events[-3:])
        stats = self.stats([booking(signTime=None)], response(rows[:10], 12), response(rows[10:], 12))
        self.assertEqual(stats["estimated"]["minutes"], 48)
        self.assertEqual(stats["estimated"]["awayMinutes"], 12)
        self.assertEqual(stats["recorded"]["sessions"], 0)
        self.assertEqual(self.api.call_args.kwargs["params"]["pageNum"], 2)

    def test_never_falls_back_to_list_minutes(self):
        for replacement in ({"resvId": 123}, {"kind": 999}, {"consoleKind": 999},
                            {"createTime": None}, {"classKind": 999}):
            events = [dict(self.events[0], **replacement), *self.events[1:]]
            stats = self.stats([booking()], response(events))
            self.assertEqual(sum(stats["excluded"].values()), 1)
            self.assertEqual(stats["recorded"]["minutes"] + stats["estimated"]["minutes"], 0)
        stats = self.stats([booking(signTime="2000-01-01 09:05")], response(self.events))
        self.assertEqual(stats["excluded"], {"changedBoundaries": 1})

    def test_missing_and_repeated_pages_are_never_counted(self):
        for pages in ([response(self.events, 7), response([], 7)],
                      [response(self.events, 12), response(self.events, 12)],
                      [response(self.events, 8), response(self.events[:2], 9)],
                      [response(self.events) | {"count": None}]):
            stats = self.stats([booking()], *pages)
            self.assertEqual(stats["recorded"]["minutes"], 0)
            self.assertEqual(sum(stats["excluded"].values()), 1)
            self.assertFalse(stats["detailsComplete"])

    def test_list_short_pages_and_detail_page_limit(self):
        self.api.side_effect = [
            response([booking(8, resvStatus=256)], 2),
            response([booking()], 2),
            *[response([event], 6) for event in self.events[:5]],
        ]
        stats = self.service.call("njfu_seat_status", {"source": "online"})["studyStats"]
        self.assertEqual(stats["pagesRead"], 2)
        self.assertEqual(stats["excluded"], {"cancelled": 1, "incompleteDetails": 1})
        self.assertFalse(stats["detailsComplete"])
        self.assertEqual(self.api.call_count, 7)

    def test_conflicting_ids_never_fetch_details(self):
        stats = self.stats([booking(), booking(resvStatus=256)])
        self.assertEqual(stats["excluded"], {"conflictingId": 1})
        self.assertFalse(stats["detailsComplete"])
        self.assertEqual(self.api.call_count, 1)

    def test_no_guessing_ids_or_retry_on_login_failure(self):
        stats = self.stats([booking(None, uuid="something"), booking("abc"), booking(0)])
        self.assertEqual(stats["detailsRead"], 0)
        self.assertEqual(self.api.call_count, 1)
        with self.assertRaises(AuthExpiredError):
            self.stats([booking()], AuthExpiredError("登录已失效"))
        self.auth.ensure_service_session.assert_not_called()
        with self.assertRaises(SchemaChangedError) as caught:
            self.stats([booking()], {"code": 1, "message": "身份占位"})
        self.assertNotIn("身份占位", json.dumps(caught.exception.to_dict(), ensure_ascii=False))

    def test_limit_reported(self):
        rows = [booking(n) for n in range(1, 12)]
        stats = self.stats(rows, *[response([]) for _ in range(10)])
        self.assertEqual(stats["detailsRead"], 10)
        self.assertTrue(stats["truncated"])
        self.assertFalse(stats["detailsComplete"])
        self.assertEqual(self.api.call_count, 11)
