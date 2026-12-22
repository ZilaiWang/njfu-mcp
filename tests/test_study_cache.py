"""合成账号和事件，隔离在临时目录。不会连接学校或访问真实会话。"""

from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from njfu_mcp.adapters.libseat import LibseatAdapter, OPERATIONS
from njfu_mcp.config import get_paths
from njfu_mcp.errors import AuthExpiredError, InvalidArgumentError, NjfuError
from njfu_mcp.service import CampusService
from njfu_mcp.study_cache import account_key, study_cache
from njfu_mcp.study_stats import add_coverage, summarize


class CacheTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.owner = "synthetic-account-alpha"
        self.ids = [1, 2, 3]
        self.bad = set()
        self.stop = None
        self.log = []
        self.changed = {}
        self.pause = patch("njfu_mcp.study_sync.time.sleep")
        self.sleep = self.pause.start()
        self.addCleanup(self.pause.stop)
        self.restart()

    def restart(self):
        auth = Mock(paths=get_paths(self.root))
        self.adapter = LibseatAdapter(auth)
        self.adapter._api_json = self.api
        self.adapter._ensure_session = lambda jar: self.begin()
        self.service = CampusService(libseat=self.adapter)

    def begin(self):
        self.adapter._accept_user({"accNo": self.owner, "token": "dummy-secret"})

    def api(self, jar, path, *, params):
        self.begin()
        if path != OPERATIONS:
            self.assertEqual(path, "/reserve/resvInfo")
            rows = [dict(resvId=i, resvStatus=128, appAccNo=self.owner,
                         gmtModified=self.changed.get(i, 1), memo="身份占位") for i in self.ids]
            return dict(code=0, data=rows, count=len(rows))
        number = params["resvId"]
        self.log.append(number)
        if self.stop == number:
            raise AuthExpiredError("中断")
        events = [(0, 4), (5, 8), (10, 16), (20, 32)]
        if number in self.bad:
            events.pop(2)
        rows = [dict(resvId=number, kind=k, consoleKind=8 if k != 32 else 4, classKind=8,
                     createTime=f"2000-01-01 {number:02}:{minute:02}:00") for minute, k in events]
        return dict(code=0, data=rows, count=len(rows))

    def run_query(self, **options):
        self.log.clear()
        args = {"source": "online"}
        if not options.get("resume"):
            args.update(dateFrom="2000-01-01", dateTo="2000-01-02")
        stats = self.service.call("njfu_seat_status", {**args, **options})["studyStats"]
        if self.owner is not None:
            self.assertNotIn(self.owner, str(stats))
        self.assertNotIn("dummy-secret", str(stats))
        return stats

    def coverage(self, stats, total, verified, missing, pct):
        self.assertEqual((stats["totalReservations"], stats["verifiedReservations"],
                          stats["missingReservations"], stats["coveragePercent"]),
                         (total, verified, missing, pct))

    def test_user_isolation_restart_and_change(self):
        first = self.run_query()
        self.coverage(first, 3, 3, 0, 100)
        self.assertEqual(self.log, [1, 2, 3])
        self.assertEqual(self.sleep.call_count, 3)
        self.restart()
        self.assertEqual(self.run_query()["cacheHits"], 3)
        self.assertFalse(self.log)
        self.owner = "synthetic-account-beta"
        self.assertEqual(self.run_query()["cacheHits"], 0)
        self.assertEqual(self.log, [1, 2, 3])
        self.changed[2] = 2
        self.assertEqual(self.run_query()["cacheHits"], 2)
        self.assertEqual(self.log, [2])
        files = list(self.root.rglob("*.sqlite3"))
        self.assertEqual(len(files), 2)
        for file in files:
            for value in ("synthetic-account", "dummy-secret", "身份占位"):
                self.assertNotIn(value.encode(), file.read_bytes())
                self.assertNotIn(value, file.name)

    def test_verified_outside_window_does_not_create_permanent_resume(self):
        self.ids = [1]
        for _ in range(2):
            stats = self.run_query(dateFrom="2000-01-02")
            self.assertEqual(stats["recorded"]["sessions"], 0)
            self.assertEqual(stats["recorded"]["minutes"], 0)
            self.assertEqual(stats["recorded"]["awayMinutes"], 0)
            self.coverage(stats, 1, 1, 0, 100)
            self.assertTrue(stats["detailsComplete"])
            self.assertFalse(stats["resumeAvailable"])
        self.assertEqual(self.log, [])

    def test_verified_whole_day_away(self):
        self.ids = [1]

        def spanning(jar, path, *, params):
            data = self.api(jar, path, params=params)
            if path == OPERATIONS:
                for event in data["data"][2:]:
                    event["createTime"] = event["createTime"].replace("01-01", "01-03")
            return data

        with patch.object(self.adapter, "_api_json", side_effect=spanning):
            stats = self.run_query(dateFrom="2000-01-02")
        self.assertEqual(stats["recorded"]["minutes"], 0)
        self.assertEqual(stats["recorded"]["awayMinutes"], 1440)
        self.coverage(stats, 1, 1, 0, 100)
        self.assertTrue(stats["detailsComplete"])

    def test_refresh_disappeared_row_returns_after_finish(self):
        self.run_query()
        self.ids = [1, 2]
        self.assertTrue(self.run_query(refresh=True)["detailsComplete"])
        self.restart()
        self.ids.append(3)
        self.bad.add(3)
        stats = self.run_query()
        self.assertEqual(self.log, [3])
        self.coverage(stats, 3, 2, 1, 66.67)
        self.assertEqual(stats["cacheHits"], 2)
        self.assertFalse(stats["detailsComplete"])

    def test_refresh_interrupted_before_list_then_different_range(self):
        self.run_query()
        with patch.object(self.adapter, "_api_json", side_effect=AuthExpiredError("中断")):
            with self.assertRaises(AuthExpiredError):
                self.run_query(refresh=True)
        self.restart()
        self.assertEqual(self.run_query(dateTo="2000-01-01")["cacheHits"], 0)
        self.assertEqual(self.log, [1, 2, 3])
        self.assertEqual(self.run_query(resume=True)["cacheHits"], 3)
        self.assertFalse(self.log)

    def test_refresh_preserves_unrelated_days(self):
        self.run_query()
        self.ids = []
        self.run_query(dateFrom="2000-01-02", refresh=True)
        self.ids = [1, 2, 3]
        self.assertEqual(self.run_query()["cacheHits"], 3)
        self.assertFalse(self.log)

    def test_failure_persists_checkpoint_and_resume(self):
        self.stop = 2
        with self.assertRaises(AuthExpiredError):
            self.run_query()
        self.restart()
        self.stop = None
        self.owner = "synthetic-account-beta"
        with self.assertRaises(InvalidArgumentError):
            self.run_query(resume=True)
        self.owner = "synthetic-account-alpha"
        result = self.run_query(resume=True)
        self.assertCountEqual(self.log, [2, 3])
        self.assertEqual(result["recorded"]["minutes"], 45)
        self.coverage(result, 3, 3, 0, 100)
        with self.assertRaises(InvalidArgumentError):
            self.run_query(resume=True)

    def test_limit_refresh_and_anomaly_priority(self):
        self.ids = list(range(1, 13))
        self.bad.add(1)
        partial = self.run_query()
        self.coverage(partial, 12, 9, 3, 75)
        self.assertFalse(partial["detailsComplete"])
        self.assertIn("不能", partial["coverageSummary"])
        self.bad.clear()
        final = self.run_query(resume=True)
        self.assertEqual(self.log, [11, 12, 1])
        self.coverage(final, 12, 12, 0, 100)
        self.bad.add(1)
        partial = self.run_query(refresh=True)
        self.coverage(partial, 12, 9, 3, 75)
        self.assertEqual(partial["cacheHits"], 0)
        self.bad.clear()
        self.run_query(recheck=True)
        self.assertEqual(self.log, [1, 11, 12])

    def test_failed_refresh_does_not_resurrect_stale_rows(self):
        self.run_query()
        self.stop = 2
        with self.assertRaises(AuthExpiredError):
            self.run_query(refresh=True)
        self.stop = None
        self.bad.add(2)
        stats = self.run_query()
        self.assertCountEqual(self.log, [2, 3])
        self.coverage(stats, 3, 2, 1, 66.67)
        self.assertFalse(stats["detailsComplete"])
        self.assertEqual(stats["recorded"]["minutes"], 30)
        self.bad.clear()
        self.run_query()
        self.assertEqual(self.log, [2])

    def test_no_identity_no_shared_cache(self):
        self.run_query()
        self.owner = None
        stats = self.run_query()
        self.assertFalse(stats["cacheEnabled"])
        self.assertEqual(stats["cacheHits"], 0)
        self.assertEqual(len(self.log), 3)
        with self.assertRaises(InvalidArgumentError):
            self.run_query(resume=True)

    def test_invalid_options_fail_before_access(self):
        for args in (dict(source="local", refresh=True), dict(refresh=True, recheck=True),
                     dict(resume=True, dateFrom="2000-01-01"), dict(refresh=True, resume=True)):
            with self.assertRaises(InvalidArgumentError):
                self.run_query(**args)

    def test_corrupt_payload_reloaded_without_reusing_minutes(self):
        self.run_query()
        with closing(sqlite3.connect(next(self.root.rglob("*.sqlite3")))) as db, db:
            db.execute("UPDATE details SET payload='[]' WHERE rowid=(SELECT min(rowid) FROM details)")
        result = self.run_query()
        self.assertEqual(result["cacheHits"], 2)
        self.assertEqual(len(self.log), 1)
        self.assertEqual(result["recorded"]["minutes"], 45)

    def test_resume_after_interrupted_list_keeps_refresh_request(self):
        self.run_query()
        with patch.object(self.adapter, "_api_json", side_effect=AuthExpiredError("中断")):
            with self.assertRaises(AuthExpiredError):
                self.run_query(refresh=True)
        self.restart()
        self.assertEqual(self.run_query(resume=True)["cacheHits"], 0)
        self.assertEqual(len(self.log), 3)

    def test_refresh_resumes_when_list_was_incomplete(self):
        self.run_query()

        def partial(jar, path, *, params):
            data = self.api(jar, path, params=params)
            if path != OPERATIONS:
                data["data"] = data["data"][:1] if params["page"] == 1 else []
            return data

        with patch.object(self.adapter, "_api_json", side_effect=partial):
            self.coverage(self.run_query(refresh=True), 3, 1, 2, 33.33)
            self.assertEqual(self.log, [1])
        self.restart()
        self.coverage(self.run_query(resume=True), 3, 3, 0, 100)
        self.assertEqual(self.log, [2, 3])

    def test_owner_change_mid_request_stops_immediately(self):
        def switch(jar, path, *, params):
            self.owner = "second"
            return self.api(jar, path, params=params)
        with patch.object(self.adapter, "_api_json", side_effect=switch), self.assertRaises(AuthExpiredError):
            self.run_query()
        self.assertEqual(self.log, [])

    def test_busy_cache_prevents_concurrent_sync(self):
        with study_cache(self.root, account_key(self.owner)):
            with self.assertRaises(NjfuError) as error:
                self.run_query()
            self.assertEqual(error.exception.kind, "study_busy")
        self.assertEqual(self.log, [])
        self.assertTrue(self.run_query()["detailsComplete"])

    def test_incomplete_list_uses_remote_total(self):
        def partial(jar, path, *, params):
            data = self.api(jar, path, params=params)
            if path != OPERATIONS:
                data["count"] = 12
                if params["page"] > 1:
                    data["data"] = []
            return data
        with patch.object(self.adapter, "_api_json", side_effect=partial):
            stats = self.run_query()
        self.coverage(stats, 12, 3, 9, 25)
        self.assertFalse(stats["detailsComplete"])
        self.assertTrue(stats["truncated"])
        self.assertFalse(stats["listComplete"])

    def test_list_estimate_does_not_count_as_verified(self):
        stats = self.run_query(source="list")
        self.coverage(stats, 3, 0, 3, 0)
        self.assertFalse(stats["detailsComplete"])
        self.assertFalse(list(self.root.rglob("*.sqlite3")))

    def test_no_reservations(self):
        self.ids = []
        stats = self.run_query()
        self.coverage(stats, 0, 0, 0, None)
        self.assertIn("不适用", stats["coverageSummary"])
        self.assertFalse(stats["resumeAvailable"])

    def test_conflicting_intervals_are_checked_again(self):
        def overlap(jar, path, *, params):
            data = self.api(jar, path, params=params)
            if path == OPERATIONS and params["resvId"] == 2:
                for row in data["data"]:
                    row["createTime"] = row["createTime"].replace(" 02:", " 01:")
            return data
        with patch.object(self.adapter, "_api_json", side_effect=overlap):
            result = self.run_query()
        self.coverage(result, 3, 1, 2, 33.33)
        self.assertEqual(result["excluded"], {"overlap": 2})
        self.coverage(self.run_query(recheck=True), 3, 3, 0, 100)
        self.assertCountEqual(self.log, [1, 2])

    def test_unseen_changes_are_only_counted_when_freshly_returned(self):
        self.run_query()
        self.ids = [2]
        result = self.run_query()
        self.coverage(result, 1, 1, 0, 100)
        self.assertEqual(result["recorded"]["minutes"], 15)
        self.assertFalse(self.log)

    def test_unknown_total_and_exclusions(self):
        day = date(2000, 1, 1)
        stats = summarize([], day, day, excluded={"cancelled": 1, "violation": 1})
        add_coverage(stats, total=None, seen=3, list_complete=False)
        self.coverage(stats, None, 0, None, None)
        self.assertFalse(stats["detailsComplete"])
        add_coverage(stats, total=5, seen=3, list_complete=False)
        self.coverage(stats, 5, 0, 3, 0)
        self.assertFalse(stats["detailsComplete"])
