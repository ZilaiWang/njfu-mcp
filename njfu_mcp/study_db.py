"""只读访问本地同步库，按操作记录复算，不创建或升级数据库。"""

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from itertools import groupby
from pathlib import Path
from typing import Optional

from .duration import Event, RecordError, study_intervals
from .study_stats import Session, add_coverage, summarize


def local_details(path: Path, first: date, last: date) -> dict[str, Optional[Session]]:
    """按本地预约摘要索引已校验的时间线，None 表示有记录但明细不完整。"""
    sessions = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        rows = db.execute("""
            SELECT b.booking_key, b.floor, b.area, e.at, e.source, e.action
            FROM bookings AS b LEFT JOIN events AS e USING (booking_key)
            WHERE b.start_at < ? AND b.end_at > ?
            ORDER BY b.booking_key, e.at
        """, ((last + timedelta(days=1)).isoformat() + "T00:00", first.isoformat() + "T00:00"))
        for key, group in groupby(rows, key=lambda row: row[0]):
            entries = list(group)
            _, floor, room, *_ = entries[0]
            try:
                events = [Event(datetime.fromisoformat(at), source, action)
                          for _, _, _, at, source, action in entries]
                if any(e.at.tzinfo or e.source not in {"闸机", "手机端", "系统"} for e in events):
                    raise RecordError("操作记录格式异常")
                spans, basis = study_intervals(events)
            except (TypeError, ValueError):
                sessions[key] = None
                continue
            sessions[key] = Session(spans, basis, floor or "", room or "")
    return sessions


def local_stats(path: Path, first: date, last: date) -> dict:
    details = local_details(path, first, last)
    sessions = [session for session in details.values() if session is not None]
    excluded = Counter("invalidEvents" for session in details.values() if session is None)
    result = summarize(sessions, first, last, excluded=excluded)
    result["note"] = "仅含本机已同步的预约，已扣除成对暂离。系统结束单列估算，无法代表未同步的日期。"
    add_coverage(result, total=None, seen=len(details), list_complete=False)
    return result
