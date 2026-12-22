"""跨日刷新回归。所有预约、操作和旧版数据库均为本地合成数据。"""

from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from njfu_mcp.adapters.libseat import LibseatAdapter, OPERATIONS
from njfu_mcp.config import get_paths
from njfu_mcp.errors import AuthExpiredError
from njfu_mcp.service import CampusService
from njfu_mcp.study_cache import account_key, digest


class RefreshTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.account = "synthetic"
        # 第一条按 1 日预约，实际次日才签到。第三条与 1 日的刷新无关。
        self.plan = {1: "2000-01-01 23:50", 2: "2000-01-01 08:00", 3: "2000-01-08 08:00"}
        self.start = {1: datetime(2000, 1, 2), 2: datetime(2000, 1, 1, 8), 3: datetime(2000, 1, 8, 8)}
        self.visible = [1, 2]
        self.changed = False
        self.interrupt = False
        self.requests = []
        guard = patch("njfu_mcp.study_sync.time.sleep")
        guard.start()
        self.addCleanup(guard.stop)

    def api(self, jar, path, *, params):
        if path == OPERATIONS:
            number = params["resvId"]
            self.requests.append(number)
            events = [(0, 4), (60, 32)]
            if self.changed and number == 1:
                events[1:1] = [(20, 8), (30, 16)]
            rows = [dict(resvId=number, classKind=8, consoleKind=4 if kind == 32 else 8, kind=kind,
                         createTime=str(self.start[number] + timedelta(minutes=offset)))
                    for offset, kind in events]
        else:
            self.assertEqual(path, "/reserve/resvInfo")
            if self.interrupt:
                raise AuthExpiredError("合成中断")
            rows = [dict(resvId=n, appAccNo=self.account, resvStatus=128, gmtModified=1,
                         resvBeginTime=self.plan[n], signTime=str(self.start[n]),
                         resvEndRealTime=str(self.start[n] + timedelta(hours=1))) for n in self.visible]
        return dict(code=0, data=rows, count=len(rows))

    def query(self, first=1, last=31, **options):
        # 每次新建服务实例，验证失效记录和已核验的缓存能跨重启保留。
        self.requests.clear()
        adapter = LibseatAdapter(Mock(paths=get_paths(self.root)))
        adapter._ensure_session = lambda jar: adapter._accept_user({"accNo": self.account})
        adapter._api_json = self.api
        if not options.get("resume"):
            options.update(dateFrom=f"2000-01-{first:02}", dateTo=f"2000-01-{last:02}")
        return CampusService(libseat=adapter).call("njfu_seat_status", {"source": "online", **options})["studyStats"]

    def test_missing_during_day_refresh_then_back_in_month(self):
        self.assertEqual(self.query()["recorded"]["minutes"], 120)
        self.visible = [2]
        self.assertTrue(self.query(1, 1, refresh=True)["detailsComplete"])
        self.assertEqual(self.requests, [2])
        self.visible = [1, 2]
        self.changed = True
        result = self.query()
        self.assertEqual(self.requests, [1])
        self.assertEqual((result["detailsRead"], result["cacheHits"]), (1, 1))
        self.assertEqual((result["recorded"]["minutes"], result["recorded"]["awayMinutes"]), (110, 10))
        self.assertTrue(result["detailsComplete"])
        self.assertEqual(self.query()["cacheHits"], 2)
        self.assertEqual(self.requests, [])

    def test_overlap_keeps_unrelated_rows_and_reuses_reverified_details(self):
        self.visible = [1, 2, 3]
        self.query()
        self.visible = [2]
        self.query(1, 1, refresh=True)
        self.visible = [3]
        self.assertEqual(self.query(8, 8)["cacheHits"], 1)
        self.assertEqual(self.requests, [])
        self.visible = [1, 3]
        self.changed = True
        result = self.query(2, 8)
        self.assertEqual(self.requests, [1])
        self.assertEqual(result["recorded"]["minutes"], 110)
        self.visible = [1, 2, 3]
        self.assertEqual(self.query()["cacheHits"], 3)
        self.assertFalse(self.requests)

    def test_interrupted_refresh_then_wider_query_and_resume(self):
        self.visible = [1, 2, 3]
        self.query()
        self.interrupt = True
        with self.assertRaises(AuthExpiredError):
            self.query(1, 1, refresh=True)
        self.interrupt = False
        self.changed = True
        result = self.query()
        self.assertEqual(self.requests, [1, 2])
        self.assertEqual(result["cacheHits"], 1)
        self.assertEqual(result["recorded"]["minutes"], 170)
        self.visible = [1, 2]
        self.assertEqual(self.query(resume=True)["cacheHits"], 2)
        self.assertFalse(self.requests)

    def test_local_midnight_excludes_previous_day(self):
        # 北京时间 2 日零点，不能因为 UTC 仍是 1 日而误刷。
        self.plan[1] = "2000-01-01T16:00:00Z"
        self.query()
        self.visible = [2]
        self.query(1, 1, refresh=True)
        self.visible = [1, 2]
        self.assertEqual(self.query()["cacheHits"], 2)
        self.assertFalse(self.requests)

    def test_date_only_and_epoch_list_dates(self):
        # 日期字段只用于定位缓存。计时仍以次日的实际操作为准。
        for value in ("2000-01-01", int(datetime.fromisoformat("2000-01-01T23:50+08:00").timestamp() * 1000)):
            with self.subTest(value=value):
                self.plan[1] = value
                self.query()
                self.visible = [2]
                self.query(1, 1, refresh=True)
                self.visible = [1, 2]
                result = self.query()
                self.assertEqual(self.requests, [1])
                self.assertEqual(result["recorded"]["byDay"], {"2000-01-01": 60, "2000-01-02": 60})

    def test_actual_end_at_midnight_keeps_previous_day_cached(self):
        self.plan[1] = "2000-01-01 23:00"
        self.start[1] = datetime(2000, 1, 1, 23)
        self.query()
        self.visible = []
        self.query(2, 2, refresh=True)
        self.visible = [1, 2]
        self.assertEqual(self.query()["cacheHits"], 2)
        self.assertEqual(self.requests, [])

    def test_actual_interval_still_invalidates_across_midnight(self):
        self.start[1] = datetime(2000, 1, 1, 23, 55)
        self.query()
        self.visible = []
        self.query(2, 2, refresh=True)
        self.visible = [1, 2]
        self.changed = True
        self.assertEqual(self.query()["recorded"]["minutes"], 110)
        self.assertEqual(self.requests, [1])

    def legacy_cache(self, pending=False):
        # 按旧版 details / jobs 结构独立构造，不使用新版建表或写缓存函数。
        owner = account_key(self.account)
        path = self.root / "study-cache" / (owner + ".sqlite3")
        path.parent.mkdir()
        db = sqlite3.connect(path)
        try:
            db.executescript("""
                CREATE TABLE details (
                    id TEXT UNIQUE NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL,
                    payload TEXT, checksum TEXT, attempted INTEGER PRIMARY KEY AUTOINCREMENT
                );
                CREATE TABLE jobs (
                    first_day TEXT NOT NULL, last_day TEXT NOT NULL, updated INTEGER NOT NULL,
                    refresh_through INTEGER NOT NULL, PRIMARY KEY(first_day, last_day)
                );
            """)
            for n in (1, 2, 3):
                start = self.start[n]
                end = start + timedelta(hours=1)
                key = digest(owner, str(n))
                version = digest("seat-v1", 128, str(start), str(end), "", "", 1, self.plan[n], None)
                payload = json.dumps(["recorded", [[start.isoformat(), end.isoformat()]]])
                db.execute("INSERT INTO details VALUES(?,?,'ok',?,?,?)",
                           (key, version, payload, digest(key, version, payload), n))
            if pending:
                db.execute("INSERT INTO jobs VALUES('2000-01-01','2000-01-01',1,3)")
            db.commit()
        finally:
            db.close()
        return path

    def test_legacy_cache_upgrade_and_refresh(self):
        path = self.legacy_cache()
        self.visible = [1, 2, 3]
        self.assertEqual(self.query()["cacheHits"], 3)
        self.assertFalse(self.requests)
        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("SELECT count(*) FROM refreshes").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT max(attempted) FROM details").fetchone(), (3,))
        finally:
            db.close()
        self.visible = [2]
        self.query(1, 1, refresh=True)
        self.visible = [1, 2, 3]
        self.assertEqual(self.query()["cacheHits"], 2)
        self.assertEqual(self.requests, [1])

    def test_legacy_pending_refresh_keeps_cutoff(self):
        self.legacy_cache(pending=True)
        self.visible = [1, 2, 3]
        self.changed = True
        self.assertEqual(self.query()["recorded"]["minutes"], 170)
        self.assertEqual(self.requests, [1, 2])
        self.visible = [1, 2]
        self.assertTrue(self.query(resume=True)["detailsComplete"])
        self.assertEqual(self.requests, [])
