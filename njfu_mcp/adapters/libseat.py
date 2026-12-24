"""图书馆座位只读查询与学习时长统计适配器（libseat.njfu.edu.cn，统一经官方 WebVPN 访问）。

仅提供只读查询（楼层余座、位置/空闲时段查询、当前预约、信用分与个人学习时长统计），不含选座、预约、暂离或取消等写操作。
"""

from __future__ import annotations

from collections import defaultdict
import datetime
import hashlib
import html as htmllib
import http.cookiejar
import json
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..config import atomic_write_text
from ..errors import (
    AuthExpiredError,
    InvalidArgumentError,
    RateLimitedError,
    SchemaChangedError,
)
from ..http_client import HTTP_TIMEOUT, LOGIN_TIMEOUT, build_opener, fetch_url
from ..webvpn import (
    has_webvpn_ticket,
    resolve_webvpn_base,
    rewrite_url_to_webvpn,
    unwrap_uia_cas_redirect,
)
from .base import CampusAdapter

LIBSEAT_HOST = "libseat.njfu.edu.cn"
LIBSEAT_ORIGIN = f"https://{LIBSEAT_HOST}"
LIBSEAT_API_PREFIX = "/ic-web"
LIBIC_HOST = "libic.njfu.edu.cn"
LIBIC_ORIGIN = f"https://{LIBIC_HOST}"
BEIJING = datetime.timezone(datetime.timedelta(hours=8))

# 扣除暂离时单次调用最多新查 10 条未缓存预约的操作明细，并放慢间隔避免触发学校频率风控
MAX_OP_FETCH_PER_CALL = 10
OP_FETCH_DELAY_SECONDS = 1.2
MAX_OP_PAGES = 5

# 联创 IC 操作流水编码（kind=动作，consoleKind=操作端）
_OP_ACTIONS = {1: "预约成功", 2: "已生效", 4: "已签到", 8: "暂离", 16: "返回", 32: "已结束"}
_OP_SOURCES = {1: "系统", 4: "手机端", 8: "闸机"}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")

# 基于南林图书馆 12 个阅览区官方平面底图与实测座位百分比坐标建立的位置特征规则
_ROOM_LAYOUT_RULES: dict[int, dict[str, Any]] = {
    100455344: {"north_y_max": 10.5, "south_y_min": 84.5, "corner_x": (8.0, 90.0)},  # 二层A区
    100455346: {"east_x_min": 76.0, "south_y_min": 74.0, "corner_x": (24.0, 78.0)},  # 二层B区
    100455350: {"west_x_max": 6.0, "north_y_max": 10.0, "south_y_min": 89.0, "corner_x": (6.0, 92.0)},  # 三层A区
    100455352: {"east_x_min": 76.0, "south_y_min": 73.0, "corner_x": (24.0, 78.0)},  # 三层B区
    100455354: {"west_x_max": 9.0, "north_y_max": 12.0, "east_x_min": 90.0, "corner_x": (9.0, 90.0)},  # 三层C区
    111488386: {"quiet_mezzanine": True, "wall_x": (18.0, 78.0)},  # 三楼夹层
    100455356: {"west_x_max": 6.0, "north_y_max": 10.0, "south_y_min": 89.0, "corner_x": (6.0, 89.0)},  # 四层A区
    111488388: {"quiet_mezzanine": True, "wall_x": (18.0, 78.0)},  # 四楼夹层
    100455358: {"west_x_max": 6.0, "north_y_max": 10.0, "south_y_min": 89.0, "corner_x": (6.0, 91.0)},  # 五层A区
    100455360: {"west_x_max": 6.0, "north_y_max": 10.0, "south_y_min": 88.0, "corner_x": (6.0, 91.0)},  # 六层
    106658017: {"north_y_max": 12.0, "corner_x": (8.0, 78.0)},  # 七层北侧
    111488396: {"south_y_min": 75.0, "corner_x": (8.0, 92.0)},  # 七层南侧
}


# ---------- 座位位置标签与空闲时段计算 ----------


def classify_seat_position(room_id: Any, coordinate: Any) -> tuple[list[str], Optional[dict[str, float]]]:
    """根据阅览区平面规则与百分比坐标，为座位标注位置特征（靠窗/朝向/角落/夹层安静/中部）。"""
    coord_str = str(coordinate or "").strip()
    if "," not in coord_str:
        return [], None
    try:
        xs, ys = coord_str.split(",", 1)
        x, y = round(float(xs), 2), round(float(ys), 2)
    except ValueError:
        return [], None

    pos = {"x": x, "y": y}
    try:
        rid = int(room_id)
    except (TypeError, ValueError):
        return [], pos

    rule = _ROOM_LAYOUT_RULES.get(rid)
    if not rule:
        return [], pos

    tags: list[str] = []
    if rule.get("quiet_mezzanine"):
        tags.append("夹层安静")
        lx, rx = rule.get("wall_x", (18.0, 78.0))
        if x <= lx or x >= rx:
            tags.append("靠墙")
        if y <= 15.0 or y >= 68.0:
            tags.append("角落")
        return tags, pos

    window_sides: list[str] = []
    if "north_y_max" in rule and y <= rule["north_y_max"]:
        window_sides.append("北侧靠窗")
    if "south_y_min" in rule and y >= rule["south_y_min"]:
        window_sides.append("南侧靠窗")
    if "west_x_max" in rule and x <= rule["west_x_max"]:
        window_sides.append("西侧靠窗")
    if "east_x_min" in rule and x >= rule["east_x_min"]:
        window_sides.append("东侧靠窗")

    if window_sides:
        tags.append("靠窗")
        tags.extend(window_sides)
        cx_min, cx_max = rule.get("corner_x", (8.0, 90.0))
        if len(window_sides) >= 2 or x <= cx_min or x >= cx_max:
            tags.append("角落")
    else:
        tags.append("中部")
    return tags, pos


def match_seat_preference(tags: list[str], preference: str, *, room_name: str = "") -> bool:
    """按自然语言偏好（如 靠窗/南侧靠窗/北侧靠窗/角落/安静/中部）匹配座位标签。"""
    pref = (preference or "").strip()
    if not pref:
        return True
    haystack = " ".join(tags) + " " + (room_name or "")
    tokens = [t for t in re.split(r"[\s,，、/]+", pref) if t]
    aliases = {
        "窗": "靠窗",
        "窗边": "靠窗",
        "临窗": "靠窗",
        "靠窗": "靠窗",
        "安静": "安静",
        "夹层": "夹层",
        "边": "靠窗",
        "靠边": "靠窗",
        "角": "角落",
        "角落": "角落",
        "中间": "中部",
        "中部": "中部",
        "北": "北侧",
        "南": "南侧",
        "西": "西侧",
        "东": "东侧",
    }
    for tok in tokens:
        mapped = aliases.get(tok, tok)
        if mapped in haystack or tok in haystack:
            continue
        if tok == "安静" and ("角落" in haystack or "夹层" in haystack):
            continue
        if tok in ("靠边", "边") and ("靠墙" in haystack or "角落" in haystack):
            continue
        return False
    return True


def _today_str() -> str:
    return datetime.datetime.now(BEIJING).date().isoformat()


def _validate_date(val: str, field: str = "date") -> str:
    s = (val or "").strip()
    if not s:
        return _today_str()
    if not _DATE_RE.match(s):
        raise InvalidArgumentError(f"{field} 须为 YYYY-MM-DD 格式")
    try:
        datetime.date.fromisoformat(s)
    except ValueError as e:
        raise InvalidArgumentError(f"{field} 不是合法日期：{s}") from e
    return s


def _validate_hhmm(val: str, field: str) -> str:
    s = (val or "").strip()
    if not _TIME_RE.match(s):
        raise InvalidArgumentError(f"{field} 须为 HH:MM 格式（例如 09:00）")
    hh, mm = int(s[:2]), int(s[3:])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise InvalidArgumentError(f"{field} 不是合法时间：{s}")
    return s


def _hhmm_to_min(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def _min_to_hhmm(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _parse_ts_or_str(val: Any) -> Optional[datetime.datetime]:
    """兼容毫秒/秒级时间戳与 'YYYY-MM-DD HH:MM[:SS]' 字符串，统一按北京时间解析。"""
    if val is None or val == "" or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)) or (isinstance(val, str) and val.strip().isdigit()):
        iv = float(val)
        if iv <= 0:
            return None
        ts = iv / 1000.0 if iv > 10_000_000_000 else iv
        return datetime.datetime.fromtimestamp(ts, BEIJING).replace(tzinfo=None)
    s = str(val).strip().replace("/", "-").replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def _fmt_dt(dt: Optional[datetime.datetime]) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""


def decode_resv_status(status_bits: Any) -> tuple[str, list[str]]:
    """解析联创 IC 预约状态位掩码。"""
    try:
        bits = int(status_bits or 0)
    except (TypeError, ValueError):
        return "未知", []
    tags: list[str] = []
    for bit, name in (
        (1024, "生效"),
        (2048, "待生效"),
        (64, "使用中"),
        (128, "已结束"),
        (256, "已取消"),
        (512, "违约"),
        (4096, "暂离"),
        (8192, "提前结束"),
        (16384, "已签退"),
    ):
        if bits & bit:
            tags.append(name)

    if bits & 256:
        label = "已取消"
    elif bits & 512:
        label = "违约"
    elif bits & 4096:
        label = "暂离中"
    elif bits & 8192:
        label = "提前结束"
    elif bits & 128:
        label = "已结束"
    elif bits & 64:
        label = "使用中"
    elif bits & 2048:
        label = "已预约（待签到）"
    elif bits & 1024:
        label = "预约生效"
    else:
        label = f"状态({bits})"
    return label, tags


def compute_free_slots(
    open_start: str,
    open_end: str,
    booked_intervals: list[tuple[int, int]],
    *,
    min_minutes: int = 30,
) -> list[dict[str, Any]]:
    """根据开放时段和已有占用区间，计算单座当日全部连续空闲时段。"""
    start_m = _hhmm_to_min(open_start or "07:30")
    end_m = _hhmm_to_min(open_end or "22:00")
    if end_m <= start_m:
        return []
    merged: list[tuple[int, int]] = []
    for bs, be in sorted(booked_intervals):
        cs, ce = max(start_m, bs), min(end_m, be)
        if ce <= cs:
            continue
        if merged and cs <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ce))
        else:
            merged.append((cs, ce))

    free: list[dict[str, Any]] = []
    cur = start_m
    for bs, be in merged:
        if bs - cur >= min_minutes:
            free.append({"start": _min_to_hhmm(cur), "end": _min_to_hhmm(bs), "minutes": bs - cur})
        cur = max(cur, be)
    if end_m - cur >= min_minutes:
        free.append({"start": _min_to_hhmm(cur), "end": _min_to_hhmm(end_m), "minutes": end_m - cur})
    return free


def parse_seat_menu(raw: Any) -> list[dict[str, Any]]:
    """解析 /ic-web/seatMenu 返回的楼层与分区实时余座。"""
    items = raw.get("data") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    floors: list[dict[str, Any]] = []
    for fl in items:
        if not isinstance(fl, dict):
            continue
        rooms: list[dict[str, Any]] = []
        for ch in fl.get("children") or []:
            if not isinstance(ch, dict):
                continue
            rooms.append(
                {
                    "roomId": ch.get("id"),
                    "roomName": str(ch.get("name") or "").strip(),
                    "totalCount": int(ch.get("totalCount") or 0),
                    "remainCount": int(ch.get("remainCount") or 0),
                }
            )
        floors.append(
            {
                "floorName": str(fl.get("name") or "").strip(),
                "totalCount": int(fl.get("totalCount") or 0),
                "remainCount": int(fl.get("remainCount") or 0),
                "rooms": rooms,
            }
        )
    return floors


def parse_seat_list(
    raw: Any,
    *,
    date: str,
    start_time: str = "",
    end_time: str = "",
    seat_name: str = "",
    preference: str = "",
    only_available: bool = False,
) -> dict[str, Any]:
    """解析 /ic-web/reserve 只读座位状态与空闲时段（不返回写操作用 devId）。"""
    items = raw.get("data") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return {"date": date, "seats": [], "totalMatched": 0, "availableCount": 0, "windowAvailableCount": 0}

    want_s = _hhmm_to_min(start_time) if start_time else None
    want_e = _hhmm_to_min(end_time) if end_time else None
    kw = (seat_name or "").strip().lower()
    pref = (preference or "").strip()

    seats_out: list[dict[str, Any]] = []
    available_count = 0
    window_available_count = 0

    for s in items:
        if not isinstance(s, dict):
            continue
        dev_name = str(s.get("devName") or "").strip()
        if kw and kw not in dev_name.lower():
            continue

        room_name_s = str(s.get("roomName") or "").strip()
        tags, pos = classify_seat_position(s.get("roomId"), s.get("coordinate"))
        if pref and not match_seat_preference(tags, pref, room_name=room_name_s):
            continue

        open_start = str(s.get("openStart") or "07:30")[:5]
        open_end = str(s.get("openEnd") or "22:00")[:5]

        booked_ranges: list[tuple[int, int]] = []
        booked_display: list[dict[str, str]] = []
        for rv in s.get("resvInfo") or []:
            if not isinstance(rv, dict):
                continue
            status_bits = int(rv.get("resvStatus") or 0)
            if status_bits & (128 | 256 | 512):
                continue
            dt_s = _parse_ts_or_str(rv.get("startTime") or rv.get("resvBeginTime"))
            dt_e = _parse_ts_or_str(rv.get("resvEndRealTime") or rv.get("endTime") or rv.get("resvEndTime"))
            if not dt_s or not dt_e:
                continue
            bs = dt_s.hour * 60 + dt_s.minute
            be = dt_e.hour * 60 + dt_e.minute
            if be > bs:
                booked_ranges.append((bs, be))
                booked_display.append({"start": dt_s.strftime("%H:%M"), "end": dt_e.strftime("%H:%M")})

        min_m = int((s.get("resvRule") or {}).get("minResvTime") or 30)
        free_slots = compute_free_slots(open_start, open_end, booked_ranges, min_minutes=min(min_m, 30))

        open_s_m = _hhmm_to_min(open_start)
        open_e_m = _hhmm_to_min(open_end)
        dev_ok = int(s.get("openState") or 0) == 1 and int(s.get("devStatus") or 0) == 0

        if want_s is not None and want_e is not None:
            in_hours = want_s >= open_s_m and want_e <= open_e_m
            conflict = any(want_s < be and want_e > bs for bs, be in booked_ranges)
            avail = dev_ok and in_hours and not conflict
        else:
            avail = dev_ok and len(free_slots) > 0

        if avail:
            available_count += 1
            if "靠窗" in tags:
                window_available_count += 1
        if only_available and not avail:
            continue

        seats_out.append(
            {
                "seatName": dev_name,
                "floorName": str(s.get("labName") or "").strip(),
                "roomName": room_name_s,
                "tags": tags,
                "position": pos,
                "openStart": open_start,
                "openEnd": open_end,
                "available": avail,
                "freeSlots": free_slots,
                "bookedSlots": booked_display,
            }
        )

    return {
        "date": date,
        "totalMatched": len(seats_out),
        "availableCount": available_count,
        "windowAvailableCount": window_available_count,
        "seats": seats_out,
    }


# ---------- 预约记录解析、暂离扣除与学习时长统计 ----------


def parse_operation_timeline(rows: list[Any], resv_id: Any) -> Optional[dict[str, Any]]:
    """解析单条预约的 /ic-web/reserve/operate/rec 流水，配对扣除成对暂离，返回净时长与暂离时长。"""
    events: list[tuple[datetime.datetime, str, str]] = []
    for item in rows:
        if not isinstance(item, dict) or str(item.get("resvId")) != str(resv_id):
            return None
        kind, console = item.get("kind"), item.get("consoleKind")
        if item.get("classKind") != 8 or kind not in _OP_ACTIONS or console not in _OP_SOURCES:
            return None
        at = _parse_ts_or_str(item.get("createTime"))
        if not at:
            return None
        events.append((at.replace(second=0, microsecond=0), _OP_SOURCES[console], _OP_ACTIONS[kind]))

    timeline = sorted(set(events), key=lambda e: e[0])
    started: Optional[datetime.datetime] = None
    ended: Optional[tuple[datetime.datetime, str]] = None
    away_since: Optional[datetime.datetime] = None
    since: Optional[datetime.datetime] = None
    net_minutes = 0
    away_minutes = 0
    prev_at: Optional[datetime.datetime] = None

    for at, src, action in timeline:
        if action in ("预约成功", "已生效"):
            continue
        if prev_at is not None and at == prev_at:
            return None
        prev_at = at
        if ended is not None:
            return None

        if action == "已签到":
            if started is not None:
                return None
            started = since = at
        elif started is None or since is None:
            return None
        elif action == "暂离":
            if away_since is not None:
                return None
            net_minutes += int((at - since).total_seconds() // 60)
            away_since = at
        elif action == "返回":
            if away_since is None:
                return None
            away_minutes += int((at - away_since).total_seconds() // 60)
            since = at
            away_since = None
        elif action == "已结束":
            if away_since is not None:
                return None
            net_minutes += int((at - since).total_seconds() // 60)
            ended = (at, src)
        else:
            return None

    if started is None or ended is None:
        return None
    return {
        "netMinutes": max(0, net_minutes),
        "awayMinutes": max(0, away_minutes),
        "systemEnded": ended[1] == "系统",
    }


def parse_reservation_records(raw: Any) -> list[dict[str, Any]]:
    """解析 /ic-web/reserve/resvInfo 返回的个人预约与历史记录。"""
    items = raw.get("data") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        bits = int(it.get("resvStatus") or 0)
        status_label, status_tags = decode_resv_status(bits)
        dt_begin = _parse_ts_or_str(it.get("resvBeginTime"))
        dt_end = _parse_ts_or_str(it.get("resvEndTime"))
        dt_real_end = _parse_ts_or_str(it.get("resvEndRealTime"))
        dt_checkin = _parse_ts_or_str(
            it.get("signTime") or it.get("resvCheckInTime") or it.get("checkInTime") or it.get("signInTime")
        )

        dev_list = it.get("resvDevInfoList") or []
        first_dev = dev_list[0] if isinstance(dev_list, list) and dev_list and isinstance(dev_list[0], dict) else {}
        seat_name = str(first_dev.get("devName") or it.get("devName") or "").strip()
        room_name = str(first_dev.get("roomName") or it.get("roomName") or "").strip()
        floor_name = str(first_dev.get("labName") or it.get("labName") or "").strip()

        planned_min = int((dt_end - dt_begin).total_seconds() // 60) if (dt_begin and dt_end and dt_end > dt_begin) else 0

        is_cancelled = bool(bits & 256)
        is_violated = bool(bits & 512)
        is_in_use = bool(bits & (64 | 4096))
        is_finished = bool(bits & (128 | 8192 | 16384))
        effective_min = 0
        duration_source = "none"
        if not is_cancelled and not is_violated and dt_begin:
            eff_start = dt_checkin if (dt_checkin and dt_checkin >= dt_begin) else dt_begin
            if dt_real_end and dt_real_end > eff_start:
                effective_min = int((dt_real_end - eff_start).total_seconds() // 60)
                duration_source = "actual_end"
            elif is_finished and dt_end and dt_end > eff_start:
                effective_min = int((dt_end - eff_start).total_seconds() // 60)
                duration_source = "completed_planned"
            elif is_in_use:
                now = datetime.datetime.now(BEIJING).replace(tzinfo=None)
                eff_end = min(now, dt_end) if dt_end else now
                if eff_end > eff_start:
                    effective_min = int((eff_end - eff_start).total_seconds() // 60)
                    duration_source = "in_progress"

        out.append(
            {
                "resvId": it.get("resvId"),
                "seatName": seat_name,
                "roomName": room_name,
                "floorName": floor_name,
                "date": dt_begin.strftime("%Y-%m-%d") if dt_begin else str(it.get("resvDate") or ""),
                "startTime": _fmt_dt(dt_begin),
                "endTime": _fmt_dt(dt_end),
                "actualEndTime": _fmt_dt(dt_real_end) or None,
                "checkInTime": _fmt_dt(dt_checkin) or None,
                "plannedMinutes": planned_min,
                "effectiveMinutes": effective_min,
                "awayMinutes": None,
                "systemEnded": None,
                "durationSource": duration_source,
                "status": status_label,
                "statusBits": bits,
                "statusTags": status_tags,
            }
        )
    return out


def compute_study_stats(
    records: list[dict[str, Any]],
    *,
    date_from: str,
    date_to: str,
    deduct_temp_leave: bool = False,
    checked_count: int = 0,
    pending_count: int = 0,
) -> dict[str, Any]:
    """汇总图书馆学习时长统计（总时长、扣除暂离、按日/按周/按月/按区域分布与最长连续打卡天数）。"""
    total_sessions = len(records)
    effective_sessions = 0
    cancelled_sessions = 0
    violated_sessions = 0
    system_ended_sessions = 0
    total_minutes = 0
    total_away_minutes = 0
    longest_minutes = 0

    by_day_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"minutes": 0, "awayMinutes": 0, "sessions": 0})
    by_week_map: dict[str, int] = defaultdict(int)
    by_month_map: dict[str, int] = defaultdict(int)
    by_room_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"minutes": 0, "sessions": 0})

    for r in records:
        bits = int(r.get("statusBits") or 0)
        if bits & 256:
            cancelled_sessions += 1
            continue
        if bits & 512:
            violated_sessions += 1
            continue
        mins = int(r.get("effectiveMinutes") or 0)
        away = int(r.get("awayMinutes") or 0)
        if r.get("systemEnded"):
            system_ended_sessions += 1
        if mins <= 0:
            continue
        effective_sessions += 1
        total_minutes += mins
        total_away_minutes += away
        if mins > longest_minutes:
            longest_minutes = mins
        day = str(r.get("date") or "")[:10]
        if day:
            by_day_map[day]["minutes"] += mins
            by_day_map[day]["awayMinutes"] += away
            by_day_map[day]["sessions"] += 1
        room_key = " ".join(x for x in (r.get("floorName"), r.get("roomName")) if x).strip() or "图书馆"
        by_room_map[room_key]["minutes"] += mins
        by_room_map[room_key]["sessions"] += 1

    active_days = sorted(by_day_map.keys())
    longest_streak = 0
    cur_streak = 0
    prev_d: Optional[datetime.date] = None
    for ds in active_days:
        try:
            d = datetime.date.fromisoformat(ds)
        except ValueError:
            continue
        y, w, _ = d.isocalendar()
        by_week_map[f"{y:04d}-W{w:02d}"] += by_day_map[ds]["minutes"]
        by_month_map[ds[:7]] += by_day_map[ds]["minutes"]
        if prev_d and (d - prev_d).days == 1:
            cur_streak += 1
        else:
            cur_streak = 1
        longest_streak = max(longest_streak, cur_streak)
        prev_d = d

    by_day = [
        {
            "date": d,
            "minutes": by_day_map[d]["minutes"],
            "hours": round(by_day_map[d]["minutes"] / 60.0, 2),
            **({"awayMinutes": by_day_map[d]["awayMinutes"]} if deduct_temp_leave else {}),
            "sessions": by_day_map[d]["sessions"],
        }
        for d in active_days
    ]
    by_room = sorted(
        [
            {
                "room": k,
                "minutes": v["minutes"],
                "hours": round(v["minutes"] / 60.0, 2),
                "sessions": v["sessions"],
            }
            for k, v in by_room_map.items()
        ],
        key=lambda x: (-x["minutes"], -x["sessions"]),
    )

    if deduct_temp_leave:
        note = "已逐条核对操作流水扣除成对暂离（已核对结果会本地缓存）；系统自动结束场次计为估算。"
        if pending_count > 0:
            note += f"为控制学校访问频率，本次最多新核对 {MAX_OP_FETCH_PER_CALL} 条，尚有 {pending_count} 条未核对（再次查询可自动续查剩余记录）。"
    else:
        note = "按预约签到至实际签退/结束时间统计（排除取消与违约），未扣除中途暂离；如需扣除暂离请传 deductTempLeave=true。"

    return {
        "dateFrom": date_from,
        "dateTo": date_to,
        "totalRecords": total_sessions,
        "effectiveSessions": effective_sessions,
        "cancelledSessions": cancelled_sessions,
        "violatedSessions": violated_sessions,
        "activeStudyDays": len(active_days),
        "longestStreakDays": longest_streak,
        "totalMinutes": total_minutes,
        "totalHours": round(total_minutes / 60.0, 2),
        "tempLeaveDeducted": deduct_temp_leave,
        "awayMinutes": total_away_minutes if deduct_temp_leave else None,
        "awayHours": round(total_away_minutes / 60.0, 2) if deduct_temp_leave else None,
        "systemEndedSessions": system_ended_sessions if deduct_temp_leave else None,
        "tempLeaveCheckedCount": checked_count if deduct_temp_leave else 0,
        "tempLeavePendingCount": pending_count if deduct_temp_leave else 0,
        "avgMinutesPerSession": round(total_minutes / effective_sessions, 1) if effective_sessions else 0.0,
        "avgMinutesPerActiveDay": round(total_minutes / len(active_days), 1) if active_days else 0.0,
        "longestSessionMinutes": longest_minutes,
        "byDay": by_day,
        "byWeek": dict(by_week_map),
        "byMonth": dict(by_month_map),
        "byRoom": by_room,
        "note": note,
    }


def parse_libic_spaces_payload(
    raw: Any,
    *,
    date: str,
    keyword: str = "",
    start_time: str = "",
    end_time: str = "",
    only_available: bool = False,
) -> dict[str, Any]:
    """解析 libic.njfu.edu.cn（IC2 空间预约系统）返回的研修间/设备及当日空闲时段。"""
    if not isinstance(raw, dict) or raw.get("ret") != 1 or not isinstance(raw.get("data"), list):
        raise SchemaChangedError("图书馆空间查询接口返回异常格式", system="libic")

    want_s = _hhmm_to_min(start_time) if start_time else None
    want_e = _hhmm_to_min(end_time) if end_time else None
    kw = (keyword or "").strip().lower()

    spaces: list[dict[str, Any]] = []
    avail_count = 0
    for item in raw["data"]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("devName") or item.get("title") or "").strip()
        kind_name = str(item.get("kindName") or item.get("className") or "").strip()
        lab_name = str(item.get("labName") or "").strip()
        if kw and kw not in f"{name} {kind_name} {lab_name}".lower():
            continue

        open_start = str(item.get("openStart") or "08:00")[:5]
        open_end = str(item.get("openEnd") or "21:30")[:5]
        ops = item.get("ops")
        if isinstance(ops, list) and ops and isinstance(ops[0], dict):
            os_s = str(ops[0].get("start") or "")
            oe_s = str(ops[0].get("end") or "")
            if len(os_s) >= 5:
                open_start = os_s[-5:]
            if len(oe_s) >= 5:
                open_end = oe_s[-5:]

        booked_ranges: list[tuple[int, int]] = []
        booked_display: list[dict[str, str]] = []
        for ts in item.get("ts") or []:
            if not isinstance(ts, dict):
                continue
            dt_s = _parse_ts_or_str(ts.get("start"))
            dt_e = _parse_ts_or_str(ts.get("end"))
            if not dt_s or not dt_e:
                continue
            bs = dt_s.hour * 60 + dt_s.minute
            be = dt_e.hour * 60 + dt_e.minute
            if be > bs:
                booked_ranges.append((bs, be))
                booked_display.append({"start": dt_s.strftime("%H:%M"), "end": dt_e.strftime("%H:%M")})

        min_m = int(item.get("min") or 60)
        free_slots = compute_free_slots(open_start, open_end, booked_ranges, min_minutes=min(min_m, 60))
        open_ok = int(item.get("devsta") or 0) == 0

        if want_s is not None and want_e is not None:
            in_hours = want_s >= _hhmm_to_min(open_start) and want_e <= _hhmm_to_min(open_end)
            conflict = any(want_s < be and want_e > bs for bs, be in booked_ranges)
            avail = open_ok and in_hours and not conflict
        else:
            avail = open_ok and len(free_slots) > 0

        if avail:
            avail_count += 1
        if only_available and not avail:
            continue

        spaces.append(
            {
                "name": name,
                "category": lab_name,
                "area": kind_name,
                "minUsers": int(item.get("minUser") or 1),
                "maxUsers": int(item.get("maxUser") or 1),
                "minMinutes": min_m,
                "maxMinutes": int(item.get("max") or 0),
                "openStart": open_start,
                "openEnd": open_end,
                "available": avail,
                "freeSlots": free_slots,
                "bookedSlots": booked_display,
            }
        )

    return {
        "date": date,
        "count": len(spaces),
        "availableCount": avail_count,
        "spaces": spaces,
    }


def _parse_credit(raw: Any) -> dict[str, Any]:
    d = raw.get("data") if isinstance(raw, dict) else {}
    if not isinstance(d, dict):
        return {"score": None, "maxScore": None}
    score = d.get("8") if d.get("8") is not None else d.get("remainScore")
    max_score = d.get("total8") if d.get("total8") is not None else d.get("maxScore")
    return {"score": score, "maxScore": max_score}


# ---------- 只读适配器 ----------


def _check_status(code: Any) -> None:
    if code in (429, "429"):
        raise RateLimitedError("图书馆座位接口触发频率限制，请稍后再试", retryable=False, system="libseat")
    if code in (300, 401, 403, "300", "401", "403"):
        raise AuthExpiredError("图书馆座位会话已失效，请重新登录", system="libseat")


class LibseatAdapter(CampusAdapter):
    """图书馆座位只读查询与学习时长统计适配器（全程经官方 WebVPN 访问）。"""

    system_id = "libseat"
    origin = LIBSEAT_ORIGIN
    domain = ""
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager) -> None:
        super().__init__(auth, origin=LIBSEAT_ORIGIN, service_url=EHALL_SERVICE)
        self._vpn_base: str = ""
        self._token: str = ""
        self._acc_no: Optional[int] = None

    def _ops_cache_path(self):
        return self.auth.paths.root / "libseat-ops-cache.json"

    def _load_ops_cache(self) -> dict[str, dict[str, Any]]:
        fp = self._ops_cache_path()
        if not fp.is_file():
            return {}
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_ops_cache(self, cache: dict[str, dict[str, Any]]) -> None:
        try:
            atomic_write_text(self._ops_cache_path(), json.dumps(cache, ensure_ascii=False, separators=(",", ":")), mode=0o600)
        except OSError:
            pass

    def _op_cache_key(self, rec: dict[str, Any]) -> str:
        raw = f"{self._acc_no}|{rec.get('resvId')}|{rec.get('statusBits')}|{rec.get('actualEndTime')}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _ensure_session(self, jar: http.cookiejar.CookieJar) -> str:
        if self._vpn_base and not has_webvpn_ticket(jar):
            self._vpn_base = ""
            self._token = ""
            self._acc_no = None
        if not self._vpn_base:
            self._vpn_base = resolve_webvpn_base(self.auth, jar, LIBSEAT_ORIGIN)

        if self._token and self._acc_no:
            return self._vpn_base

        op = build_opener(jar, follow_redirects=True)
        r_check = fetch_url(
            op,
            f"{self._vpn_base}{LIBSEAT_API_PREFIX}/auth/userInfo",
            timeout=HTTP_TIMEOUT,
            system="libseat",
            check_maintenance=False,
        )
        _check_status(r_check.status)
        try:
            j_check = json.loads(r_check.text)
        except json.JSONDecodeError:
            j_check = {}
        if isinstance(j_check, dict) and j_check.get("code") == 0 and isinstance(j_check.get("data"), dict):
            self._token = str(j_check["data"].get("token") or "")
            self._acc_no = j_check["data"].get("accNo")
            return self._vpn_base

        # 经 WebVPN 走 auth/address -> authcenter -> CAS -> doAuth -> auth/token
        addr_q = urllib.parse.urlencode(
            {
                "finalAddress": LIBSEAT_ORIGIN,
                "errPageUrl": f"{LIBSEAT_ORIGIN}/#/error",
                "manager": "false",
                "consoleType": "16",
            }
        )
        r_addr = fetch_url(
            op,
            f"{self._vpn_base}{LIBSEAT_API_PREFIX}/auth/address?{addr_q}",
            timeout=LOGIN_TIMEOUT,
            system="libseat",
            check_maintenance=False,
        )
        _check_status(r_addr.status)
        try:
            d_addr = json.loads(r_addr.text)
        except json.JSONDecodeError as e:
            raise AuthExpiredError("图书馆座位系统未返回认证跳转地址", system="libseat") from e
        login_url = d_addr.get("data") if isinstance(d_addr, dict) else None
        if not isinstance(login_url, str) or not login_url:
            raise SchemaChangedError("图书馆座位认证入口返回异常", system="libseat")

        cur = rewrite_url_to_webvpn(login_url, LIBSEAT_HOST, self._vpn_base)
        op_nr = build_opener(jar, follow_redirects=False)
        last_res = None
        for _ in range(10):
            r = fetch_url(
                op_nr,
                cur,
                timeout=LOGIN_TIMEOUT,
                system="libseat",
                allow_redirect_codes=True,
                check_maintenance=False,
            )
            _check_status(r.status)
            loc = htmllib.unescape(r.headers.get("location") or "")
            if r.status not in (301, 302, 303, 307, 308) or not loc:
                last_res = r
                break
            nxt = urllib.parse.urljoin(cur, loc)
            nxt = unwrap_uia_cas_redirect(nxt, self.auth.login_url)
            if "uia.njfu.edu.cn/authserver/login" in nxt and "service=" not in nxt:
                raise AuthExpiredError("统一认证会话已过期，需重新登录", system="libseat")
            cur = rewrite_url_to_webvpn(nxt, LIBSEAT_HOST, self._vpn_base)

        if last_res is None:
            raise AuthExpiredError("图书馆座位认证跳转次数超限", system="libseat")

        m_tok = re.search(r"https?://libseat\.njfu\.edu\.cn/ic-web/+auth/token\?[^'\"\s<>]+", last_res.text)
        if not m_tok:
            if "uia.njfu.edu.cn/authserver/login" in last_res.url or 'id="fm1"' in last_res.text:
                raise AuthExpiredError("统一认证会话已过期，请重新登录", system="libseat")
            raise SchemaChangedError("图书馆座位认证页未返回回调地址", system="libseat")

        tok_url = rewrite_url_to_webvpn(m_tok.group(0), LIBSEAT_HOST, self._vpn_base)
        cb = fetch_url(op, tok_url, timeout=LOGIN_TIMEOUT, system="libseat", check_maintenance=False)
        _check_status(cb.status)

        r_me = fetch_url(
            op,
            f"{self._vpn_base}{LIBSEAT_API_PREFIX}/auth/userInfo",
            timeout=HTTP_TIMEOUT,
            system="libseat",
            check_maintenance=False,
        )
        _check_status(r_me.status)
        try:
            j_me = json.loads(r_me.text)
        except json.JSONDecodeError as e:
            raise SchemaChangedError("图书馆座位用户信息未返回 JSON", system="libseat") from e
        if not isinstance(j_me, dict) or j_me.get("code") != 0 or not isinstance(j_me.get("data"), dict):
            raise AuthExpiredError("图书馆座位单点登录失败，请重新登录", system="libseat")
        self._token = str(j_me["data"].get("token") or "")
        self._acc_no = j_me["data"].get("accNo")
        self.auth.save_jar(jar)
        return self._vpn_base

    def _api_json(
        self,
        jar: http.cookiejar.CookieJar,
        endpoint: str,
        *,
        params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """仅支持只读 GET 查询。"""
        base = self._ensure_session(jar)
        url = f"{base}{LIBSEAT_API_PREFIX}{endpoint}"
        if params:
            q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
            if q:
                url = f"{url}?{q}"

        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{base}/",
            "lan": "1",
        }
        if self._token:
            headers["token"] = self._token

        op = build_opener(jar, follow_redirects=False)
        req = urllib.request.Request(url, headers=headers, method="GET")
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="libseat", allow_redirect_codes=True, check_maintenance=False)
        _check_status(res.status)
        if res.status in (301, 302, 303, 307, 308):
            self._token = ""
            self._vpn_base = ""
            raise AuthExpiredError("图书馆座位会话已失效，请重试", system="libseat")
        try:
            data = json.loads(res.text)
        except json.JSONDecodeError as e:
            self._token = ""
            self._vpn_base = ""
            raise AuthExpiredError("图书馆座位接口未返回 JSON（会话已过期）", system="libseat") from e
        if not isinstance(data, dict):
            raise SchemaChangedError("图书馆座位接口返回格式异常", system="libseat")
        _check_status(data.get("code"))
        return data

    def _fetch_resv_operations(self, jar: http.cookiejar.CookieJar, resv_id: Any) -> Optional[dict[str, Any]]:
        """串行分页拉取单条预约的操作明细，返回扣除暂离后的净时长与暂离分钟数。"""
        rows_all: list[Any] = []
        expected: Optional[int] = None
        for page in range(1, MAX_OP_PAGES + 1):
            payload = self._api_json(
                jar,
                "/reserve/operate/rec",
                params={
                    "resvId": resv_id,
                    "pageNum": page,
                    "pageSize": 10,
                    "orderKey": "createTime",
                    "orderModel": "desc",
                },
            )
            data = payload.get("data")
            count = payload.get("count")
            if not isinstance(data, list) or not data or not isinstance(count, int) or count <= 0:
                return None
            if expected is not None and expected != count:
                return None
            expected = count
            rows_all.extend(data)
            if len(rows_all) >= expected:
                break
            time.sleep(OP_FETCH_DELAY_SECONDS)
        if expected is None or len(rows_all) != expected:
            return None
        return parse_operation_timeline(rows_all, resv_id)

    # ---------- 公开只读能力 ----------

    def get_rooms(
        self,
        *,
        floor: str = "",
        room_name: str = "",
        date: str = "",
        start_time: str = "",
        end_time: str = "",
        seat_name: str = "",
        preference: str = "",
        only_available: bool = False,
        limit: int = 40,
    ) -> dict[str, Any]:
        """查询图书馆各楼层与阅览区实时余座；指定楼层/区域及偏好或时段时，返回对应空位与空闲时段（仅只读）。"""
        fl_kw = (floor or "").strip()
        rm_kw = (room_name or "").strip()
        pref = (preference or "").strip()
        seat_kw = (seat_name or "").strip()
        date_s = _validate_date(date, "date") if (date or "").strip() else _today_str()
        start_s = _validate_hhmm(start_time, "startTime") if (start_time or "").strip() else ""
        end_s = _validate_hhmm(end_time, "endTime") if (end_time or "").strip() else ""

        if bool(start_s) != bool(end_s):
            raise InvalidArgumentError("筛选时间段时需同时提供 startTime 和 endTime")
        if start_s and end_s and _hhmm_to_min(end_s) <= _hhmm_to_min(start_s):
            raise InvalidArgumentError("endTime 必须晚于 startTime")

        need_seats = bool(pref or seat_kw or start_s or (date or "").strip() or only_available)
        lim = max(1, min(int(limit or 40), 200))

        def _do(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            menu_raw = self._api_json(jar, "/seatMenu")
            floors_all = parse_seat_menu(menu_raw)
            floors_out: list[dict[str, Any]] = []
            matched_room_ids: list[int] = []

            for fl in floors_all:
                if fl_kw and fl_kw not in fl["floorName"]:
                    continue
                rooms_clean: list[dict[str, Any]] = []
                for rm in fl["rooms"]:
                    if rm_kw and rm_kw not in rm["roomName"]:
                        continue
                    if rm.get("roomId") is not None:
                        matched_room_ids.append(int(rm["roomId"]))
                    rooms_clean.append(
                        {
                            "roomName": rm["roomName"],
                            "totalCount": rm["totalCount"],
                            "remainCount": rm["remainCount"],
                        }
                    )
                if rm_kw and not rooms_clean:
                    continue
                floors_out.append(
                    {
                        "floorName": fl["floorName"],
                        "totalCount": sum(r["totalCount"] for r in rooms_clean) if rm_kw else fl["totalCount"],
                        "remainCount": sum(r["remainCount"] for r in rooms_clean) if rm_kw else fl["remainCount"],
                        "rooms": rooms_clean,
                    }
                )

            result: dict[str, Any] = {
                "viaWebVpn": True,
                "floors": floors_out,
                "floorCount": len(floors_out),
                "totalSeats": sum(f["totalCount"] for f in floors_out),
                "remainSeats": sum(f["remainCount"] for f in floors_out),
            }

            if need_seats:
                if not fl_kw and not rm_kw and not seat_kw:
                    raise InvalidArgumentError("筛选具体座位或靠窗/时段偏好时，请先指定 floor 或 roomName（例如 floor=\"七层\"）")
                if len(matched_room_ids) > 4:
                    raise InvalidArgumentError("匹配的阅览区过多，请指定更具体的 floor 或 roomName 后再查看具体座位")
                resv_date = date_s.replace("-", "")
                raw_seats: list[Any] = []
                for idx, rid in enumerate(matched_room_ids):
                    if idx > 0:
                        time.sleep(0.3)
                    resp = self._api_json(jar, "/reserve", params={"roomIds": rid, "resvDates": resv_date, "sysKind": 8})
                    if isinstance(resp.get("data"), list):
                        raw_seats.extend(resp["data"])
                parsed = parse_seat_list(
                    raw_seats,
                    date=date_s,
                    start_time=start_s,
                    end_time=end_s,
                    seat_name=seat_kw,
                    preference=pref,
                    only_available=only_available,
                )
                result.update(
                    date=parsed["date"],
                    totalMatchedSeats=parsed["totalMatched"],
                    availableSeatCount=parsed["availableCount"],
                    windowAvailableSeatCount=parsed["windowAvailableCount"],
                    seats=parsed["seats"][:lim],
                    seatsTruncated=len(parsed["seats"]) > lim,
                )
            return self.envelope(**result)

        return self.authenticated(_do)

    def get_status(
        self,
        *,
        date_from: str = "",
        date_to: str = "",
        include_stats: bool = True,
        deduct_temp_leave: bool = False,
        page: int = 1,
        limit: int = 50,
    ) -> dict[str, Any]:
        """查询当前有效预约、信用分与历史记录，并汇总学习时长统计（可选温和限频扣除暂离时长）。"""
        today = datetime.datetime.now(BEIJING).date()
        end_s = _validate_date(date_to, "dateTo") if date_to else today.isoformat()
        start_s = _validate_date(date_from, "dateFrom") if date_from else (today - datetime.timedelta(days=89)).isoformat()
        if start_s > end_s:
            raise InvalidArgumentError("dateFrom 不能晚于 dateTo")

        pg = max(1, int(page or 1))
        lim = max(1, min(int(limit or 50), 200))

        def _do(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            # 1) 信用分（单次轻量 GET，非认证/限流异常不阻塞主流程）
            try:
                credit_raw = self._api_json(jar, "/creditPunishRec/surPlus")
                credit = _parse_credit(credit_raw)
            except (AuthExpiredError, RateLimitedError):
                raise
            except Exception:
                credit = {"score": None, "maxScore": None}

            # 2) 区间预约历史（需统计时最多自动拉取 5 页，共 500 条）
            all_records: list[dict[str, Any]] = []
            first_page_records: list[dict[str, Any]] = []
            max_pages = 5 if include_stats else 1
            for p_idx in range(1, max_pages + 1):
                if p_idx > 1:
                    time.sleep(0.5)
                cur_page = pg if not include_stats else p_idx
                cur_size = lim if not include_stats else 100
                resv_raw = self._api_json(
                    jar,
                    "/reserve/resvInfo",
                    params={
                        "beginDate": start_s,
                        "endDate": end_s,
                        "page": cur_page,
                        "pageNum": cur_size,
                        "orderKey": "gmt_create",
                        "orderModel": "desc",
                    },
                )
                batch = parse_reservation_records(resv_raw)
                if p_idx == 1:
                    first_page_records = batch
                all_records.extend(batch)
                if len(batch) < cur_size:
                    break

            # 按 resvId 去重，避免跨页重复统计
            seen_ids: set[Any] = set()
            unique_records: list[dict[str, Any]] = []
            for r in all_records:
                rid = r.get("resvId")
                if rid is not None:
                    if rid in seen_ids:
                        continue
                    seen_ids.add(rid)
                unique_records.append(r)

            active = [
                r
                for r in unique_records
                if (r["statusBits"] & (64 | 1024 | 2048 | 4096)) and not (r["statusBits"] & (128 | 256 | 512 | 8192))
            ]

            checked_count = 0
            pending_count = 0
            if include_stats and deduct_temp_leave:
                ops_cache = self._load_ops_cache()
                cache_dirty = False
                fetched_now = 0
                for r in unique_records:
                    bits = int(r.get("statusBits") or 0)
                    is_finished = bool(bits & (128 | 8192 | 16384)) and not (bits & (256 | 512))
                    if not is_finished or r.get("resvId") is None:
                        continue
                    ck = self._op_cache_key(r)
                    cached = ops_cache.get(ck)
                    if isinstance(cached, dict) and "netMinutes" in cached and "awayMinutes" in cached:
                        r["effectiveMinutes"] = int(cached["netMinutes"])
                        r["awayMinutes"] = int(cached["awayMinutes"])
                        r["systemEnded"] = bool(cached.get("systemEnded"))
                        r["durationSource"] = "operations_cached"
                        checked_count += 1
                        continue
                    if fetched_now >= MAX_OP_FETCH_PER_CALL:
                        pending_count += 1
                        continue
                    if fetched_now > 0:
                        time.sleep(OP_FETCH_DELAY_SECONDS)
                    fetched_now += 1
                    parsed_op = self._fetch_resv_operations(jar, r["resvId"])
                    if parsed_op is not None:
                        r["effectiveMinutes"] = parsed_op["netMinutes"]
                        r["awayMinutes"] = parsed_op["awayMinutes"]
                        r["systemEnded"] = parsed_op["systemEnded"]
                        r["durationSource"] = "operations"
                        ops_cache[ck] = parsed_op
                        cache_dirty = True
                        checked_count += 1
                if cache_dirty:
                    self._save_ops_cache(ops_cache)

            payload: dict[str, Any] = {
                "viaWebVpn": True,
                "dateFrom": start_s,
                "dateTo": end_s,
                "credit": credit,
                "activeReservations": active,
                "activeCount": len(active),
                "records": first_page_records[:lim] if include_stats else unique_records[:lim],
                "recordCount": len(unique_records),
            }
            if include_stats:
                payload["studyStats"] = compute_study_stats(
                    unique_records,
                    date_from=start_s,
                    date_to=end_s,
                    deduct_temp_leave=deduct_temp_leave,
                    checked_count=checked_count,
                    pending_count=pending_count,
                )
            return self.envelope(**payload)

        return self.authenticated(_do)

    def get_spaces(
        self,
        *,
        kind: str = "study_room",
        date: str = "",
        keyword: str = "",
        start_time: str = "",
        end_time: str = "",
        only_available: bool = False,
    ) -> dict[str, Any]:
        """经官方 WebVPN 只读查询图书馆研修间（study_room）或投影仪（projector）实时占用与空闲时段。"""
        kind_map = {"study_room": "1", "projector": "4"}
        if kind not in kind_map:
            raise InvalidArgumentError("kind 仅支持 study_room（研修间）或 projector（投影仪）")
        date_s = _validate_date(date, "date") if (date or "").strip() else _today_str()
        start_s = _validate_hhmm(start_time, "startTime") if (start_time or "").strip() else ""
        end_s = _validate_hhmm(end_time, "endTime") if (end_time or "").strip() else ""
        if bool(start_s) != bool(end_s):
            raise InvalidArgumentError("筛选时间段时需同时提供 startTime 和 endTime")
        if start_s and end_s and _hhmm_to_min(end_s) <= _hhmm_to_min(start_s):
            raise InvalidArgumentError("endTime 必须晚于 startTime")

        def _do(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            vpn = resolve_webvpn_base(self.auth, jar, LIBIC_ORIGIN)
            cas_url = f"{self.auth.login_url}?service={urllib.parse.quote(f'http://{LIBIC_HOST}/loginall.aspx?page=', safe='')}"
            op_nr = build_opener(jar, follow_redirects=False)
            r_st = fetch_url(op_nr, cas_url, timeout=LOGIN_TIMEOUT, system="uia", allow_redirect_codes=True)
            loc = htmllib.unescape(r_st.headers.get("location") or "")
            if r_st.status not in (301, 302, 303) or "ticket=" not in loc:
                raise AuthExpiredError("CAS 未签发图书馆空间系统票据，请重新登录", system="libic")
            op = build_opener(jar, follow_redirects=True)
            fetch_url(op, rewrite_url_to_webvpn(loc, LIBIC_HOST, vpn), timeout=LOGIN_TIMEOUT, system="libic", check_maintenance=False)

            q = urllib.parse.urlencode(
                {
                    "byType": "devcls",
                    "classkind": kind_map[kind],
                    "display": "fp",
                    "md": "d",
                    "date": date_s,
                    "act": "get_rsv_sta",
                }
            )
            r_dev = fetch_url(op, f"{vpn}/ClientWeb/pro/ajax/device.aspx?{q}", timeout=HTTP_TIMEOUT, system="libic", check_maintenance=False)
            try:
                raw = json.loads(r_dev.text)
            except json.JSONDecodeError as e:
                raise SchemaChangedError("图书馆空间接口未返回合法 JSON", system="libic", detail=r_dev.text[:200]) from e

            parsed = parse_libic_spaces_payload(
                raw,
                date=date_s,
                keyword=keyword,
                start_time=start_s,
                end_time=end_s,
                only_available=only_available,
            )

            # 同步查询个人当前空间预约（轻量单次 GET，失败不阻断）
            my_resvs: list[dict[str, Any]] = []
            try:
                r_my = fetch_url(
                    op,
                    f"{vpn}/ClientWeb/pro/ajax/reserve.aspx?act=get_my_resv&stat_flag=9",
                    timeout=HTTP_TIMEOUT,
                    system="libic",
                    check_maintenance=False,
                )
                j_my = json.loads(r_my.text)
                if isinstance(j_my, dict) and isinstance(j_my.get("data"), list):
                    my_resvs = j_my["data"]
            except Exception:
                pass

            return self.envelope(viaWebVpn=True, kind=kind, myReservations=my_resvs, **parsed)

        return self.authenticated(_do)
