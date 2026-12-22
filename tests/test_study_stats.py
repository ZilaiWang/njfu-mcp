"""使用合成时间线和边界，验证统计与只读查询。"""

import hashlib
import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from njfu_mcp.duration import Event
from collections import namedtuple
from unittest.mock import patch
from njfu_mcp.service import CampusService
from njfu_mcp.study_db import local_stats
from njfu_mcp.study_stats import Session, summarize


# 最小兼容库只存合成操作，不依赖独立项目安装。
Location = namedtuple("Location", "floor room seat")


def open_database(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE bookings(booking_key, start_at, end_at, floor, area, seat);
        CREATE TABLE events(booking_key, at, source, action);
    """)
    return db


def save_booking(db, key, events, origin, location=None):
    with db:
        db.execute("INSERT INTO bookings VALUES (?,?,?,?,?,?)",
                   (key, events[0].at.isoformat(), events[-1].at.isoformat(),
                    *(location or ("", "", ""))))
        db.executemany("INSERT INTO events VALUES (?,?,?,?)",
                       [(key, e.at.isoformat(), e.source, e.action) for e in events])


DAY = date(2000, 1, 1)


def event(at, action, source="闸机"):
    return Event(datetime.fromisoformat("2000-01-" + at), source, action)


class StudyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "测试 #1.sqlite3"
        self.db = open_database(self.path)
        self.addCleanup(self.db.close)

    def matched(self, rows):
        service = CampusService()
        with patch.dict("os.environ", {"NJFU_STUDY_DB": str(self.path)}), \
                patch.object(service.libseat, "authenticated", side_effect=lambda query: query(None)), \
                patch.object(service.libseat, "_api_json", return_value={"code": 0, "data": rows}) as api:
            result = service.call("njfu_seat_status", {
                "source": "matched", "dateFrom": DAY.isoformat(), "dateTo": DAY.isoformat()
            })
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.args[1], "/reserve/resvInfo")
        self.assertEqual(result["dataSource"], "matched")
        return result["studyStats"]

    def test_matching_requires_number_and_both_boundaries(self):
        key = hashlib.sha256(b"synthetic").hexdigest()
        save_booking(self.db, key, [
            event("01 09:00", "已签到"), event("01 09:10", "暂离"),
            event("01 09:25", "返回"), event("01 10:00", "已结束", "手机端"),
        ], "browser")
        row = dict(resvId="synthetic", resvStatus=128 | 64,
                   resvMemberInfoList=[{"signTime": "2000-01-01 09:00:26"}],
                   resvEndRealTime="2000-01-01 10:00:19")
        before = self.path.read_bytes()
        stats = self.matched([row, row, dict(row, resvId="other")])
        self.assertEqual(stats["recorded"]["minutes"], 45)
        self.assertEqual(stats["recorded"]["awayMinutes"], 15)
        self.assertEqual(stats["estimated"]["minutes"], 0)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(stats["excluded"], {"missingDetails": 1})
        self.assertNotIn(key, str(stats))
        self.assertNotIn("synthetic", str(stats))
        for change in ({"signTime": "2000-01-01 09:02"}, {"resvEndRealTime": "2000-01-01 10:01"}):
            result = self.matched([{**row, **change}])
            self.assertEqual(result["excluded"], {"changedBoundaries": 1})
            self.assertEqual(result["recorded"]["sessions"], 0)
        self.assertEqual(before, self.path.read_bytes())
        self.assertIsNone(stats["totalReservations"])
        self.assertEqual(stats["verifiedReservations"], 1)
        self.assertIsNone(stats["missingReservations"])
        self.assertIsNone(stats["coveragePercent"])
        self.assertFalse(stats["detailsComplete"])

    def test_matched_missing_or_broken_details_never_use_list_duration(self):
        key = hashlib.sha256(b"synthetic").hexdigest()
        save_booking(self.db, key, [event("01 09:00", "已签到"), event("01 10:00", "已结束")], "browser")
        with self.db:
            self.db.execute("DELETE FROM events")
        row = dict(resvId="synthetic", resvStatus=128, signTime="2000-01-01 09:00",
                   resvEndRealTime="2000-01-01 10:00")
        stats = self.matched([row, dict(row, resvId="b", resvStatus=512)])
        self.assertEqual(stats["excluded"], {"invalidEvents": 1, "violation": 1})
        self.assertEqual(stats["estimated"]["sessions"], 0)
        self.assertEqual(stats["recorded"]["sessions"], 0)

    def test_net_and_system_end_are_separate(self):
        save_booking(self.db, "test1", [
            event("01 09:00", "已签到"), event("01 10:00", "暂离"),
            event("01 10:20", "返回"), event("01 12:20", "已结束", "手机端"),
        ], "manual", Location("二楼", "A区", "隐私占位符"))
        save_booking(self.db, "test2", [
            event("01 19:00", "已签到"), event("01 19:15", "暂离"),
            event("01 19:20", "返回"), event("01 19:30", "暂离"),
            event("01 19:40", "返回"), event("01 20:00", "已结束", "系统"),
        ], "manual")
        before = self.path.read_bytes()
        service = CampusService()
        with patch.dict("os.environ", {"NJFU_STUDY_DB": str(self.path)}), \
                patch.object(service.auth, "run_authenticated", side_effect=AssertionError):
            stats = service.call("njfu_seat_status", {
                "dateFrom": DAY.isoformat(), "dateTo": DAY.isoformat()
            })["studyStats"]
        self.assertEqual(before, self.path.read_bytes())
        self.assertIsNone(stats["totalReservations"])
        self.assertEqual(stats["verifiedReservations"], 2)
        self.assertIsNone(stats["missingReservations"])
        self.assertIsNone(stats["coveragePercent"])
        self.assertFalse(stats["detailsComplete"])
        self.assertEqual(stats["recorded"]["minutes"], 180)
        self.assertEqual(stats["recorded"]["awayMinutes"], 20)
        self.assertEqual(stats["estimated"]["minutes"], 45)
        self.assertEqual(stats["estimated"]["awayMinutes"], 15)
        self.assertEqual(stats["recorded"]["byRoom"], {"A区": 180})
        self.assertNotIn("隐私占位符", str(stats))

    def test_midnight_break_clipped_to_selected_day(self):
        save_booking(self.db, "test3", [
            event("01 23:30", "已签到"), event("01 23:55", "暂离"),
            event("02 00:05", "返回"), event("02 00:30", "已结束"),
        ], "manual")
        end = date(2000, 1, 2)
        part = local_stats(self.path, end, end)["recorded"]
        self.assertEqual((part["minutes"], part["awayMinutes"]), (25, 5))
        both = local_stats(self.path, DAY, end)["recorded"]
        self.assertEqual(both["byDay"], {"2000-01-01": 25, "2000-01-02": 25})
        self.assertEqual(both["longestStreakDays"], 2)
        self.assertEqual(both["byWeek"], {"1999-W52": 50})

    def test_missing_events_and_no_database_creation(self):
        save_booking(self.db, "test4", [event("01 10:00", "已签到"), event("01 11:00", "已结束")], "manual")
        with self.db:
            self.db.execute("DELETE FROM events")
        self.assertEqual(local_stats(self.path, DAY, DAY)["excluded"], {"invalidEvents": 1})
        other = self.path.with_name("missing.db")
        with self.assertRaises(sqlite3.Error):
            local_stats(other, DAY, DAY)
        self.assertFalse(other.exists())

    def test_conflicting_intervals_are_excluded(self):
        def session(hour):
            return Session(((datetime(2000, 1, 1, hour), datetime(2000, 1, 1, hour+2)),), "estimated")
        result = summarize([session(8), session(9), session(11)], DAY, DAY)
        self.assertEqual(result["estimated"]["minutes"], 120)
        self.assertEqual(result["excluded"], {"overlap": 2})
