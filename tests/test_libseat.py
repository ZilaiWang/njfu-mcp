"""合成的响应仅用于离线单元测试，不代表校方实测数据。"""

import json
import os
import unittest
from unittest.mock import Mock, patch

from njfu_mcp.adapters.libseat import LibseatAdapter
from njfu_mcp.errors import InvalidArgumentError, SchemaChangedError
from njfu_mcp.service import CampusService, TOOLS


def row(i=1, **fields):
    raw = dict(resvId=i, resvStatus=128, signTime="2000-01-01 10:00",
               resvBeginTime="2000-01-01 09:00", resvEndTime="2000-01-01 12:00",
               resvEndRealTime="2000-01-01 10:45", memo="敏感占位", devName="敏感占位")
    return {**raw, **fields}


class SeatTests(unittest.TestCase):
    def setUp(self):
        self.adapter = LibseatAdapter(Mock())
        self.adapter.authenticated = lambda fn: fn(None)
        self.service = CampusService(libseat=self.adapter)
        self.get = self.adapter._api_json = Mock()
        delay = patch("njfu_mcp.adapters.libseat.time.sleep")
        delay.start()
        self.addCleanup(delay.stop)

    def stats(self, *pages):
        self.get.side_effect = [{"code": 0, "data": page} for page in pages]
        return self.service.call("njfu_seat_status", {
            "dateFrom": "2000-01-01", "dateTo": "2000-01-01", "source": "list",
        })["studyStats"]

    def test_no_planned_time_or_in_progress(self):
        stats = self.stats([row(1, resvStatus=8192), row(2, signTime=""), row(3, resvEndRealTime=None),
                            row(4, resvStatus=256), row(5, resvStatus=512), row(6, resvStatus=64),
                            row(7, resvStatus=4096), row(8, resvEndRealTime="invalid"), row(1, resvStatus=8192)])
        self.assertEqual(stats["estimated"]["minutes"], 45)
        self.assertIsNone(stats["estimated"]["awayMinutes"])
        self.assertEqual(stats["recorded"]["sessions"], 0)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(sum(stats["excluded"].values()), 7)
        self.assertNotIn("敏感占位", json.dumps(stats, ensure_ascii=False))

    def test_no_gaps_between_pages(self):
        pages = [[row(i, resvStatus=256) for i in range(offset, offset+50)] for offset in (1, 51)]
        stats = self.stats(*pages, [row(101)])
        self.assertEqual(stats["excluded"]["cancelled"], 100)
        self.assertEqual(stats["estimated"]["minutes"], 45)
        self.assertEqual([(c.kwargs["params"]["page"], c.kwargs["params"]["pageNum"])
                          for c in self.get.call_args_list], [(1, 50), (2, 50), (3, 50)])
        self.assertTrue(all(c.args[1] == "/reserve/resvInfo" for c in self.get.call_args_list))

    def test_completed_session_retains_usage_flag_and_member_sign_time(self):
        member = {"signTime": "2000-01-01 10:00", "trueName": "敏感占位"}
        stats = self.stats([row(resvStatus=64 | 128, signTime=None, resvMemberInfoList=[member]),
                            row(2, signTime=None, resvMemberInfoList=[member, member]),
                            row(3, signTime=None, resvMemberInfoList=[]),
                            row(4, resvStatus=64, resvMemberInfoList=[member])])
        self.assertEqual(stats["estimated"]["minutes"], 45)
        self.assertEqual(stats["recorded"]["minutes"], 0)
        self.assertEqual(stats["excluded"], {"ambiguousMembers": 1, "missingCheckIn": 1, "unfinished": 1})
        self.assertNotIn("敏感占位", str(stats))

    def test_browser_requires_explicit_local_enablement(self):
        with self.assertRaises(InvalidArgumentError):
            self.service.call("njfu_seat_status", {"source": "browser"})
        self.get.assert_not_called()

    def test_redirect_is_restricted(self):
        from njfu_mcp.webvpn import checked_redirect
        for value in ("https://example.invalid/", "http://webvpn.njfu.edu.cn/",
                      "https://webvpn.njfu.edu.cn.example.invalid/"):
            with self.assertRaises(SchemaChangedError):
                checked_redirect(value)
        address = "https://webvpn.njfu.edu.cn:443/webvpn/"
        self.assertEqual(checked_redirect(address), address)

    def test_repeated_page_and_bad_response(self):
        page = [row(i, resvStatus=512) for i in range(1, 51)]
        stats = self.stats(page, page)
        self.assertTrue(stats["truncated"])
        self.assertEqual(stats["excluded"]["violation"], 50)
        with self.assertRaises(SchemaChangedError):
            self.stats(None)

    def test_timezone_and_conflict(self):
        stats = self.stats([row(1, signTime=946692000000, resvEndRealTime="2000-01-01T02:30:00Z"),
                            row(2, resvStatus=256), row(2, resvStatus=128)])
        self.assertEqual(stats["estimated"]["minutes"], 30)
        self.assertEqual(stats["excluded"], {"conflictingId": 1})

    def test_rooms_aggregate_only(self):
        self.get.return_value = {"code": 0, "data": [
            dict(name="二楼", totalCount=20, remainCount=9, children=[
                dict(id=1, name="A区", totalCount=10, remainCount=5),
                dict(id=2, name="B区", totalCount=10, remainCount=4)])]}
        result = self.service.call("njfu_seat_rooms", {"floor": "二楼", "roomName": "A区"})
        self.assertEqual((result["totalSeats"], result["remainSeats"]), (10, 5))
        self.assertNotIn("roomId", str(result))
        self.get.assert_called_once_with(None, "/seatMenu")

    def test_restricted_arguments_and_paths(self):
        names = {t["name"] for t in TOOLS if t["name"].startswith("njfu_seat_")}
        self.assertEqual(names, {"njfu_seat_rooms", "njfu_seat_status"})
        for arg in ("seatName", "preference", "roomId", "action", "url", "path", "resvId", "uuid"):
            for name in names:
                with self.assertRaises(InvalidArgumentError):
                    self.service.call(name, {arg: "x"})
        with self.assertRaises(InvalidArgumentError):
            self.service.call("njfu_seat_status", {"dateFrom": "2000-02-30"})
        with patch.dict(os.environ, {"NJFU_STUDY_DB": ""}), self.assertRaises(InvalidArgumentError):
            self.service.call("njfu_seat_status", {"source": "local"})
        with patch.dict(os.environ, {"NJFU_STUDY_DB": ""}), self.assertRaises(InvalidArgumentError):
            self.service.call("njfu_seat_status", {"source": "matched"})
        self.get.assert_not_called()
        with self.assertRaises(InvalidArgumentError):
            LibseatAdapter(Mock())._api_json(None, "/other")

    def test_page_limit_is_visible(self):
        pages = [[row(i, resvStatus=256) for i in range(start, start+50)]
                 for start in range(1, 501, 50)]
        stats = self.stats(*pages)
        self.assertTrue(stats["truncated"])
        self.assertEqual(stats["pagesRead"], 10)
        self.assertEqual(stats["excluded"]["cancelled"], 500)

    def test_filtered_window_and_timestamp_units(self):
        stats = self.stats([
            row(1, signTime=946692000, resvEndRealTime=946693800),
            row(2, signTime="1999-12-31 23:50", resvEndRealTime="2000-01-01 00:15"),
            row(3, signTime="2000-01-02 11:00", resvEndRealTime="2000-01-02 12:00"),
        ])
        self.assertEqual(stats["estimated"]["byDay"], {"2000-01-01": 45})

    def test_transport_uses_get_and_hides_error_body(self):
        adapter = LibseatAdapter(Mock())
        adapter.authenticated = lambda fn: fn(None)
        adapter._ensure_session = Mock(return_value="https://example.invalid")
        with patch("njfu_mcp.adapters.libseat.build_opener"), patch("njfu_mcp.adapters.libseat.fetch_url") as fetch:
            fetch.return_value = Mock(status=200, text='{"code":0,"data":[]}')
            adapter.get_rooms()
            req = fetch.call_args.args[1]
            self.assertEqual(req.get_method(), "GET")
            self.assertIsNone(req.data)
            self.assertTrue(req.full_url.endswith("/ic-web/seatMenu"))
            fetch.side_effect = SchemaChangedError("服务异常", detail="敏感占位")
            with self.assertRaises(SchemaChangedError) as error:
                adapter.get_rooms()
            self.assertNotIn("敏感占位", str(error.exception.to_dict()))
