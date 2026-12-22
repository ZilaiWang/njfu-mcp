"""在线学习统计的本机检查点。只缓存已校验的在馆区间，不保存原始响应。"""

from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from .config import _try_lock_fd, _unlock_fd, ensure_config_dir
from .errors import NjfuError
from .study_stats import Session


def digest(*parts) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def account_key(value):
    if type(value) not in (int, str) or str(value).strip() in ("", "0"):
        return None
    return digest("libseat-user", str(value).strip())


@contextmanager
def _exclusive(path):
    # 同一配置目录的多个 MCP 进程不能同时同步同一账号。异常退出由操作系统释放锁。
    with path.with_suffix(".lock").open("a+b") as handle:
        if not _try_lock_fd(handle.fileno()):
            raise NjfuError("本人学习统计正在同步，请等本次查询结束", kind="study_busy")
        try:
            yield
        finally:
            _unlock_fd(handle.fileno())


@contextmanager
def study_cache(root: Path, owner: str):
    folder = root / "study-cache"
    ensure_config_dir(folder)
    path = folder / (owner + ".sqlite3")
    with _exclusive(path), closing(sqlite3.connect(path, timeout=5)) as db:
        os.chmod(path, 0o600)
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS details (
                id TEXT UNIQUE NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL,
                payload TEXT, checksum TEXT, attempted INTEGER PRIMARY KEY AUTOINCREMENT
            );
            CREATE TABLE IF NOT EXISTS jobs (
                first_day TEXT NOT NULL, last_day TEXT NOT NULL, updated INTEGER NOT NULL,
                refresh_through INTEGER NOT NULL, PRIMARY KEY(first_day, last_day)
            );
            CREATE TABLE IF NOT EXISTS refreshes (
                first_day TEXT NOT NULL, last_day TEXT NOT NULL,
                refresh_through INTEGER NOT NULL, PRIMARY KEY(first_day, last_day)
            );
        """)
        yield StudyCache(db, owner)


class StudyCache:
    def __init__(self, db, owner):
        self.db = db
        self.owner = owner
        self.refreshes = []

    def key(self, number):
        return digest(self.owner, str(number))

    def pending(self):
        return self.db.execute(
            "SELECT first_day,last_day FROM jobs ORDER BY updated DESC LIMIT 1"
        ).fetchone()

    def begin(self, first, last, refresh):
        dates = first.isoformat(), last.isoformat()
        # 记录刷新开始前的最大写入序号。即使列表暂时缺页，续传也会复核后来才出现的旧记录。
        cutoff = self.db.execute("SELECT coalesce(max(attempted),0) FROM details").fetchone()[0] if refresh else 0
        with self.db:
            self.db.execute("""
                INSERT INTO jobs VALUES(?,?,?,?)
                ON CONFLICT(first_day,last_day) DO UPDATE SET
                    updated=excluded.updated, refresh_through=max(jobs.refresh_through,excluded.refresh_through)
            """, (*dates, time.time_ns(), cutoff))
        # 刷新起点在读列表前提交。旧版未完成的刷新也必须对其他查询范围生效。
        ranges = self.db.execute("""
            SELECT first_day,last_day,refresh_through FROM jobs WHERE refresh_through > 0
            UNION ALL
            SELECT first_day,last_day,refresh_through FROM refreshes
        """)
        self.refreshes = [
            (datetime.fromisoformat(a), datetime.fromisoformat(b) + timedelta(days=1),
             (a, b) == dates, cutoff)
            for a, b, cutoff in ranges
        ]

    def finish(self, first, last):
        dates = first.isoformat(), last.isoformat()
        with self.db:
            # 列表可能临时少行。任务完成后仍需保留失效界限，不能让旧行重新命中。
            self.db.execute("""
                INSERT INTO refreshes
                SELECT first_day,last_day,refresh_through FROM jobs
                WHERE first_day=? AND last_day=? AND refresh_through > 0
                ON CONFLICT(first_day,last_day) DO UPDATE SET
                    refresh_through=max(refreshes.refresh_through,excluded.refresh_through)
            """, dates)
            self.db.execute("DELETE FROM jobs WHERE first_day=? AND last_day=?", dates)
            # 比现存最早有效明细还旧的界限，之后也不可能再命中。
            self.db.execute("""
                DELETE FROM refreshes WHERE NOT EXISTS (
                    SELECT 1 FROM details WHERE state='ok' AND attempted <= refreshes.refresh_through
                )
            """)

    def _stale(self, attempted, spans, planned_start):
        # 列表按预约日返回的记录可能次日才签到。版本匹配后可直接使用当前列表的
        # 预约开始时间，即使刷新时该行暂缺，跨范围重查也不会漏掉它。
        start, end = spans[0][0], spans[-1][1]
        for low, high, same_range, cutoff in self.refreshes:
            if attempted > cutoff:
                continue
            if same_range or (planned_start is not None and low <= planned_start < high):
                return True
            if start < high and end > low:
                return True
        return False

    def discard(self, numbers):
        with self.db:
            self.db.executemany("DELETE FROM details WHERE id=?", ((self.key(n),) for n in numbers))

    def lookup(self, number, version, booking):
        key = self.key(number)
        row = self.db.execute(
            "SELECT version,state,payload,checksum,attempted FROM details WHERE id=?", (key,)
        ).fetchone()
        if not row:
            return None, None
        previous, state, payload, checksum, attempted = row
        if previous != version:
            self.discard([number])
            return None, None
        if state == "ok" and checksum == digest(key, version, payload):
            try:
                basis, values = json.loads(payload)
                spans = tuple((datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in values)
                session = Session(spans, basis, booking.floor, booking.room)
                if (spans and basis in ("recorded", "estimated")
                        and all(a < b and not a.tzinfo and not b.tzinfo for a, b in spans)
                        and all(a[1] < b[0] for a, b in zip(spans, spans[1:]))
                        and booking.matches(session)):
                    if self._stale(attempted, spans, booking.planned_start):
                        self.discard([number])
                        return None, None
                    return session, None
            except (ValueError, TypeError, OverflowError):
                pass
        return None, attempted

    def save(self, number, version, value):
        key = self.key(number)
        payload = checksum = None
        state = "pending" if value is None else "failed"
        if isinstance(value, Session):
            state = "ok"
            payload = json.dumps([value.basis, [[a.isoformat(), b.isoformat()] for a, b in value.spans]])
            checksum = digest(key, version, payload)
        # 每条单独提交。网络请求和等待期间不持有写锁。
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO details(id,version,state,payload,checksum) VALUES(?,?,?,?,?)",
                            (key, version, state, payload, checksum))
