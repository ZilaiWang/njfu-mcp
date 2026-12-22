"""只接收经过校验的北京时间区间。无 I/O，不读取系统时间。"""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterable, Optional

from .duration import Basis, Intervals

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Session:
    spans: Intervals
    basis: Basis
    floor: str = ""
    room: str = ""


def _without_overlap(sessions, excluded):
    # 不同编号覆盖同一时段时，整组留待核查，避免重复计时。
    group = []
    until = None
    for session in sorted(sessions, key=lambda s: s.spans[0][0]):
        start, end = session.spans[0][0], session.spans[-1][1]
        if group and start >= until:
            if len(group) == 1:
                yield group[0]
            else:
                excluded["overlap"] += len(group)
            group = []
        until = max(end, until) if group else end
        group.append(session)
    if len(group) == 1:
        yield group[0]
    elif group:
        excluded["overlap"] += len(group)


def _bucket(sessions, low, high, breaks_known):
    by_day, by_week, by_month, by_floor, by_room = (Counter() for _ in range(5))
    count = longest = away = 0
    for session in sessions:
        minutes = 0
        remainder = timedelta()
        for start, end in session.spans:
            cursor, stop = max(low, start), min(high, end)
            while cursor < stop:
                boundary = min(stop, datetime.combine(cursor.date() + DAY, time.min))
                # 在线列表可能精确到秒，跨午夜时保留不足一分钟的余数。
                part, remainder = divmod(boundary - cursor + remainder, MINUTE)
                if part:
                    by_day[cursor.date()] += part
                    minutes += part
                cursor = boundary
        if breaks_known:
            elapsed = (min(high, session.spans[-1][1]) - max(low, session.spans[0][0])) // MINUTE
            away += elapsed - minutes
        if minutes:
            count += 1
            longest = max(longest, minutes)
            by_floor[session.floor or "未知"] += minutes
            by_room[session.room or "未知"] += minutes

    streak = best = 0
    previous = None
    for day in sorted(by_day):
        year, week, _ = day.isocalendar()
        by_week[f"{year:04d}-W{week:02d}"] += by_day[day]
        by_month[day.isoformat()[:7]] += by_day[day]
        streak = streak + 1 if previous and day - previous == DAY else 1
        best = max(best, streak)
        previous = day
    total = sum(by_day.values())
    return {
        "sessions": count, "minutes": total, "awayMinutes": away if breaks_known else None,
        "activeDays": len(by_day), "longestStreakDays": best, "longestSessionMinutes": longest,
        "averageMinutesPerActiveDay": round(total / len(by_day), 1) if by_day else None,
        "byDay": {day.isoformat(): by_day[day] for day in sorted(by_day)},
        "byWeek": dict(by_week), "byMonth": dict(by_month),
        "byFloor": dict(by_floor.most_common()), "byRoom": dict(by_room.most_common()),
    }


def summarize(sessions: Iterable[Session], first: date, last: date, *,
              excluded: Optional[dict[str, int]] = None, breaks_known: bool = True) -> dict:
    """日期两端均包含，计时区间左闭右开。按记录和估算分别给出指标。"""
    if first > last or last == date.max:
        raise ValueError("日期范围无效")
    low = datetime.combine(first, time.min)
    high = datetime.combine(last + DAY, time.min)
    skipped = Counter(excluded or {})
    groups = {"recorded": [], "estimated": []}
    selected = (s for s in sessions if s.spans[0][0] < high and s.spans[-1][1] > low)
    for session in _without_overlap(selected, skipped):
        groups[session.basis].append(session)
    return {
        "dateFrom": first.isoformat(), "dateTo": last.isoformat(), "timezone": "UTC+08:00",
        "excluded": dict(skipped),
        **{key: _bucket(group, low, high, breaks_known) for key, group in groups.items()},
    }
