"""只接收经过校验的北京时间区间。无 I/O，不读取系统时间。"""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterable, Optional

from .duration import Basis, Intervals

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)


def add_coverage(result, *, total, seen, list_complete, verified_details=True):
    """总数以查询方提供的范围为准，未知总数不得用已读条数替代。"""
    skipped = result["excluded"]
    exempt = sum(skipped.get(k, 0) for k in ("cancelled", "violation", "unfinished"))
    verified = result["verifiedReservations"] if verified_details else 0
    if total is not None and (total < seen or total < verified + exempt):
        total = None
    eligible = None if total is None else total - exempt
    missing = None if eligible is None else eligible - verified
    percent = round(100 * verified / eligible, 2) if eligible else None
    if percent is not None and missing:
        percent = min(99.99, percent)
    complete = bool(verified_details and list_complete and seen == total and missing == 0
                    and not result.get("truncated") and not any(
                        v for k, v in skipped.items() if k not in {"cancelled", "violation", "unfinished"}
                    ))

    def show(value):
        return "未知" if value is None else str(value)

    rate = f"{percent:g}%" if percent is not None else ("未知" if eligible is None else "不适用")
    summary = (f"预约总数 {show(total)}，已读 {seen}，不适用 {exempt}，已核验 {verified}，"
               f"缺失 {show(missing)}，数据覆盖率 {rate}。")
    if not complete:
        summary += "数据不完整，仅显示当前可统计部分，不能作为完整学期总时长。"
    else:
        summary += "只覆盖本次查询返回的已结束预约，不能据此推断未查询的学期时段。"
    if result["estimated"]["sessions"]:
        summary += "估算时长单列，不计入按记录计算的时长。"
    result.update(totalReservations=total, seenReservations=seen, exemptReservations=exempt,
                  eligibleReservations=eligible, verifiedReservations=verified,
                  missingReservations=missing, coveragePercent=percent, detailsComplete=complete,
                  coverageSummary=summary, listComplete=bool(list_complete and total == seen))
    result["note"] = summary + result.get("note", "")


@dataclass(frozen=True)
class Session:
    spans: Intervals
    basis: Basis
    floor: str = ""
    room: str = ""


def _without_overlap(sessions, excluded, conflicts=None):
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
                if conflicts is not None:
                    conflicts.update(group)
            group = []
        until = max(end, until) if group else end
        group.append(session)
    if len(group) == 1:
        yield group[0]
    elif group:
        excluded["overlap"] += len(group)
        if conflicts is not None:
            conflicts.update(group)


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
              excluded: Optional[dict[str, int]] = None, breaks_known: bool = True, conflicts=None) -> dict:
    """日期两端均包含，计时区间左闭右开。按记录和估算分别给出指标。"""
    if first > last or last == date.max:
        raise ValueError("日期范围无效")
    low = datetime.combine(first, time.min)
    high = datetime.combine(last + DAY, time.min)
    skipped = Counter(excluded or {})
    groups = {"recorded": [], "estimated": []}
    # 明细核验按预约计数。日期裁剪只影响时长，整日暂离也可以是完整明细。
    verified = 0
    for session in _without_overlap(sessions, skipped, conflicts):
        verified += 1
        if session.spans[0][0] < high and session.spans[-1][1] > low:
            groups[session.basis].append(session)
    return {
        "dateFrom": first.isoformat(), "dateTo": last.isoformat(), "timezone": "UTC+08:00",
        "excluded": dict(skipped), "verifiedReservations": verified if breaks_known else 0,
        **{key: _bucket(group, low, high, breaks_known) for key, group in groups.items()},
    }
