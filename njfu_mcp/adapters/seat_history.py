"""本人预约列表去重，并将已结束预约与操作明细核对。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Optional

from ..duration import Event, RecordError
from ..study_cache import digest
from ..study_sync import checkpoint
from ..study_stats import Session, add_coverage, summarize
from .seat_events import complete_session

BEIJING = timezone(timedelta(hours=8))
FINISHED = 128 | 8192 | 16384
MAX_DETAILS = 10
# 真实调用仅一批。只有离线合成测试替换此常量，不提供客户端或环境变量开关。
MAX_BATCHES = 1
MAX_OPERATION_PAGES = 5
# 仅包含与本人页面逐项核对过的编码。kind 是动作，consoleKind 是操作端。
ACTIONS = {1: "预约成功", 2: "已生效", 4: "已签到", 8: "暂离", 16: "返回", 32: "已结束"}
SOURCES = {1: "系统", 4: "手机端", 8: "闸机"}


@dataclass(frozen=True)
class Booking:
    start: Optional[datetime]
    end: Optional[datetime]
    floor: str
    room: str
    version: str
    planned_start: Optional[datetime] = None

    def estimate(self):
        if not self.start:
            return "missingCheckIn"
        if not self.end:
            return "missingActualEnd"
        return Session(((self.start, self.end),), "estimated", self.floor, self.room)

    def matches(self, session):
        return ((not self.start or self.start.replace(second=0, microsecond=0) == session.spans[0][0])
                and (not self.end or self.end.replace(second=0, microsecond=0) == session.spans[-1][1]))


def _time(value, *, allow_date=False) -> Optional[datetime]:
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
        if allow_date and len(text) == 10:
            return datetime.fromisoformat(text)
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
    # 已结束记录仍可能带有使用中位。列表时间缺失时只允许从完整操作明细恢复。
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
    end = _time(row.get("resvEndRealTime"))
    if start and end and end <= start:
        return "invalidInterval"
    devices = row.get("resvDevInfoList")
    first = devices[0] if isinstance(devices, list) and devices and isinstance(devices[0], dict) else {}

    def label(key):
        value = first.get(key) or row.get(key)
        return value.strip()[:40] if isinstance(value, str) else ""

    floor, room = label("labName"), label("roomName")
    # 版本同时包含列表修改时间和关键字段，解析规则变动时升级常量。
    version = digest("seat-v1", status, str(start), str(end), floor, room,
                     row.get("gmtModified"), row.get("resvBeginTime"), row.get("resvEndTime"))
    # 预约开始时间已经参与版本摘要。仅用它确定刷新归属，不能替代实际签到时间。
    planned_start = _time(row.get("resvBeginTime"), allow_date=True)
    return Booking(start, end, floor, room, version, planned_start)


def _operation(item, number):
    if not isinstance(item, dict) or str(item.get("resvId")) != str(number):
        raise RecordError("明细不属于当前预约")
    kind, source = item.get("kind"), item.get("consoleKind")
    if (item.get("classKind") != 8 or type(kind) is not int or kind not in ACTIONS
            or type(source) is not int or source not in SOURCES):
        raise RecordError("未确认的座位事件或操作端")
    at = _time(item.get("createTime"))
    if not at:
        raise RecordError("缺少操作时间")
    # 与网页显示的分钟精度一致，保留同分钟歧义检查。
    return Event(at.replace(second=0, microsecond=0), SOURCES[source], ACTIONS[kind])


def _read_operations(booking, number, fetch_page):
    events, total = [], None
    for page in range(1, MAX_OPERATION_PAGES + 1):
        rows, count = fetch_page(number, page)
        if type(count) is not int or count <= 0 or not rows or (total is not None and total != count):
            return "incompleteDetails"
        total = count
        if len(events) + len(rows) > total:
            return "incompleteDetails"
        try:
            events.extend(_operation(row, number) for row in rows)
            if len(set(events)) != len(events):
                return "incompleteDetails"
            if len(events) == total:
                session = complete_session(events, total=total, floor=booking.floor, room=booking.room)
                return session if booking.matches(session) else "changedBoundaries"
        except RecordError:
            return "invalidEvents"
    return "incompleteDetails"


def _match(key, online, details):
    """本地按预约编号而非 uuid 建索引，时间相同也不能替代编号核验。"""
    field, value = key
    digest = hashlib.sha256(value.encode()).hexdigest()
    if field != "resvId" or digest not in details:
        return "missingDetails"
    local = details[digest]
    if local is None:
        return "invalidEvents"
    # 只比较页面显示精度，真正计时仍按完整事件区间计算。
    if not online.start or not online.end:
        return "missingBoundaries"
    if not online.matches(local):
        return "changedBoundaries"
    return local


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

    def result(self, first, last, pages, truncated, details=None, fetch_page=None, *,
               total=None, cache=None, recheck=False):
        sessions, pending, verified = [], [], {}
        reasons = self.excluded.copy()
        list_complete = not truncated
        opened = hits = retried = 0
        if cache:
            stale = (number for (field, number), row in self.records.items()
                     if field == "resvId" and not isinstance(row, Booking))
            cache.discard(stale)
        for key, item in self.records.items():
            if isinstance(item, Booking) and fetch_page is not None:
                field, number = key
                if (field != "resvId" or not number.isascii() or not number.isdecimal()
                        or len(number) > 20 or number.startswith("0")):
                    reasons["missingId"] += 1
                    continue
                session, attempt = cache.lookup(number, item.version, item) if cache else (None, None)
                if session is not None:
                    hits += 1
                    verified[number] = (item.version, session)
                else:
                    pending.append((number, item, attempt))
                continue
            if isinstance(item, Booking):
                item = _match(key, item, details) if details is not None else item.estimate()
            if isinstance(item, Session):
                sessions.append(item)
            else:
                reasons[item] += 1

        # 未尝试项优先，异常按最早尝试时间轮换。显式复核可优先检查异常。
        def priority(row):
            attempted = row[2]
            first_group = (attempted is not None) if recheck else (attempted is None)
            return (not first_group, attempted or 0)

        pending.sort(key=priority)
        automatic = MAX_BATCHES > 1
        stop_reason = ""
        batches = 0
        if automatic and fetch_page is not None:
            if cache is None or truncated or total != len(self.records):
                stop_reason = "unconfirmedScope"
            elif any(k not in {"cancelled", "violation", "unfinished"} for k in reasons):
                stop_reason = "invalidList"
        # 一次列表快照形成有限队列。异常只能由用户在另一次调用中主动复核。
        limit = min(len(pending), MAX_BATCHES * MAX_DETAILS)
        for number, booking, attempt in pending[:limit]:
            if stop_reason:
                break
            if opened % MAX_DETAILS == 0:
                batches += 1
                checkpoint(f"第 {batches} 批，缓存命中 {hits}，本次待查 {limit - opened} 条",
                           delay=5 if batches > 1 else 0)
            opened += 1
            retried += int(attempt is not None)
            if cache:
                cache.save(number, booking.version, None)
            value = _read_operations(booking, int(number), fetch_page)
            if cache:
                cache.save(number, booking.version, value)
            if isinstance(value, Session):
                if automatic and any(value.spans[0][0] < old.spans[-1][1]
                                     and old.spans[0][0] < value.spans[-1][1]
                                     for _, old in verified.values()):
                    stop_reason = "overlap"
                verified[number] = (booking.version, value)
            else:
                reasons[value] += 1
                if automatic:
                    stop_reason = value
            checkpoint(f"第 {batches} 批，已处理 {opened}/{limit} 条待查预约")
        if len(pending) > opened:
            truncated = True
            reasons["notAttempted" if stop_reason else "detailLimit"] += len(pending) - opened

        sessions.extend(session for _, session in verified.values())
        conflicts = set()
        result = summarize(sessions, first, last, excluded=reasons, conflicts=conflicts,
                           breaks_known=details is not None or fetch_page is not None)
        if cache and conflicts:
            for number, (version, session) in verified.items():
                if session in conflicts:
                    cache.save(number, version, "overlap")

        note = "仅按列表估算，未扣暂离。使用 online 可读取本人操作明细。"
        if fetch_page is not None:
            result.update(detailsRead=opened, batchesRead=batches, cacheEnabled=cache is not None,
                          cacheHits=hits, rechecked=retried)
            if stop_reason:
                result["stopReason"] = stop_reason
            note = "按本人操作记录扣除成对暂离，系统结束单列估算。缺失、异常或超限明细不计时，见 excluded。"
            if cache is None:
                note += "未确认当前账号，未读取或写入缓存。"
        elif details is not None:
            note = ("只统计在线编号、签到和结束时间均与本地相符的完整明细。暂离来自本地，"
                    "未匹配的预约不计时。未下载新明细，也无法识别起止不变的明细修订。")
        result.update(pagesRead=pages, duplicates=self.duplicates, truncated=truncated, note=note)
        add_coverage(result, total=total, seen=len(self.records), list_complete=list_complete,
                     verified_details=fetch_page is not None or details is not None)
        if fetch_page is not None:
            result["resumeAvailable"] = bool(cache and not result["detailsComplete"])
            if result["resumeAvailable"]:
                if stop_reason:
                    result["note"] += "同步因异常停止，请先核对记录和查询范围。"
                elif not result["listComplete"]:
                    result["note"] += "列表总数或范围未核实，请缩小日期范围。"
                else:
                    result["note"] += "可由本人再次调用 resume 续查。"
        return result
