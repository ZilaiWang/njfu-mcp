"""将个人列表转换为估算区间。只保留去重与统计所需的字段。"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..study_stats import Session, summarize

BEIJING = timezone(timedelta(hours=8))
FINISHED = 128 | 8192 | 16384


def _time(value) -> Optional[datetime]:
    if not value or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            number = float(value)
            if number <= 0:
                return None
            stamp = number / 1000 if number > 10_000_000_000 else number
            return datetime.fromtimestamp(stamp, BEIJING).replace(tzinfo=None)
        text = str(value).strip().replace("/", "-").replace("Z", "+00:00")
        if len(text) < 16 or text[10] not in " T" or text[13] != ":":
            return None
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo:
            return parsed.astimezone(BEIJING).replace(tzinfo=None)
        return parsed
    except (ValueError, OverflowError, OSError):
        return None


def _parse(row):
    try:
        status = int(row.get("resvStatus") or 0)
    except (TypeError, ValueError, OverflowError):
        return "invalidStatus"
    if status <= 0:
        return "invalidStatus"
    if status & 256:
        return "cancelled"
    if status & 512:
        return "violation"
    # 已结束记录仍可能带有使用中位。只有终态位和实际结束时刻齐全才估算。
    if not status & FINISHED:
        return "unfinished"
    members = row.get("resvMemberInfoList") or []
    if not isinstance(members, list) or len(members) > 1:
        return "ambiguousMembers"
    member = members[0] if members and isinstance(members[0], dict) else {}
    start = next((dt for dt in map(_time, (
        row.get("signTime"), member.get("signTime"), row.get("resvCheckInTime"),
        row.get("checkInTime"), row.get("signInTime"),
    )) if dt is not None), None)
    if start is None:
        return "missingCheckIn"
    end = _time(row.get("resvEndRealTime"))
    if end is None:
        return "missingActualEnd"
    if end <= start:
        return "invalidInterval"
    devices = row.get("resvDevInfoList")
    first = devices[0] if isinstance(devices, list) and devices and isinstance(devices[0], dict) else {}

    def label(key):
        value = first.get(key) or row.get(key)
        return value.strip()[:40] if isinstance(value, str) else ""

    return Session(((start, end),), "estimated", label("labName"), label("roomName"))


class History:
    def __init__(self):
        self.records = {}
        self.duplicates = 0
        self.excluded = Counter()

    def extend(self, rows):
        before = len(self.records)
        for row in rows:
            if not isinstance(row, dict):
                self.excluded["invalidRow"] += 1
                continue
            key = next(((field, str(row[field]).strip()) for field in ("resvId", "uuid")
                        if isinstance(row.get(field), (int, str)) and str(row[field]).strip()), None)
            if not key:
                self.excluded["missingId"] += 1
                continue
            parsed = _parse(row)
            if key not in self.records:
                self.records[key] = parsed
            elif self.records[key] == parsed:
                self.duplicates += 1
            else:
                self.records[key] = "conflictingId"
        return len(self.records) - before

    def result(self, first, last, pages, truncated):
        sessions = []
        reasons = self.excluded.copy()
        for item in self.records.values():
            if isinstance(item, Session):
                sessions.append(item)
            else:
                reasons[item] += 1
        result = summarize(sessions, first, last, excluded=reasons, breaks_known=False)
        result.update(
            pagesRead=pages, duplicates=self.duplicates, truncated=truncated,
            note=("翻页未完成，仅显示部分结果。" if truncated else "") +
                 "列表缺少暂离明细，签到至实际结束仅作估算。需要净时长请用浏览器明细或本地库。",
        )
        return result
