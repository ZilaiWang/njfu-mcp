"""南京林业大学课表与考试标准日历（RFC 5545 .ics）导出。

覆盖全校区（新庄/白马/淮安/汤山，支持自动识别白马 08:30 作息）、
常规排课、备注栏小字整周课设/实习（全天日程）与考试安排（含考场座位）。
"""

from __future__ import annotations

import datetime
import hashlib
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import Any, Mapping, Optional, Sequence

from .errors import InvalidArgumentError

_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TEACHER_TOK_RE = re.compile(r"^[\u4e00-\u9fa5·]+(?:[,，、][\u4e00-\u9fa5·]+)*$")

# 新庄（本部）/ 淮安 / 汤山作息；白马校区上午 08:30 起课，下午与晚上一致。
_XZ_TIMES: dict[int, tuple[str, str]] = {
    1: ("08:00", "08:45"), 2: ("08:55", "09:40"),
    3: ("10:00", "10:45"), 4: ("10:55", "11:40"),
    5: ("14:00", "14:45"), 6: ("14:50", "15:35"),
    7: ("15:55", "16:40"), 8: ("16:45", "17:30"),
    9: ("18:30", "19:15"), 10: ("19:20", "20:05"),
    11: ("20:10", "20:55"), 12: ("21:00", "21:45"),
}
_BM_TIMES: dict[int, tuple[str, str]] = {
    **_XZ_TIMES,
    1: ("08:30", "09:15"), 2: ("09:20", "10:05"),
    3: ("10:25", "11:10"), 4: ("11:15", "12:00"),
}

_CAMPUS_MAP: dict[str, tuple[str, str]] = {
    "auto": ("auto", "自动识别"),
    "xinzhuang": ("xinzhuang", "新庄校区"), "xz": ("xinzhuang", "新庄校区"), "新庄": ("xinzhuang", "新庄校区"), "本部": ("xinzhuang", "新庄校区"),
    "baima": ("baima", "白马校区"), "bm": ("baima", "白马校区"), "白马": ("baima", "白马校区"),
    "huaian": ("huaian", "淮安校区"), "ha": ("huaian", "淮安校区"), "淮安": ("huaian", "淮安校区"),
    "tangshan": ("tangshan", "汤山校区"), "汤山": ("tangshan", "汤山校区"),
}


def resolve_campus(campus: str, courses: Sequence[dict[str, Any]] = ()) -> tuple[str, str]:
    raw = (campus or "auto").strip()
    stripped = raw[:-2] if raw.endswith("校区") else raw
    hit = _CAMPUS_MAP.get(raw.lower()) or _CAMPUS_MAP.get(stripped)
    if not hit:
        raise InvalidArgumentError("campus 仅支持 auto / xinzhuang / baima / huaian / tangshan")
    key, label = hit
    if key == "auto":
        rooms = " ".join(str(c.get("classroom") or "") for c in courses)
        if "白马" in rooms:
            return "baima", "白马校区"
        if "淮安" in rooms:
            return "huaian", "淮安校区"
        if "汤山" in rooms:
            return "tangshan", "汤山校区"
        return "xinzhuang", "新庄校区"
    return key, label


def ics_escape(text: str) -> str:
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text or "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_fold(line: str) -> list[bytes]:
    chunks, part = [], bytearray()
    for ch in line:
        raw = ch.encode("utf-8")
        if part and len(part) + len(raw) > 75:
            chunks.append(bytes(part))
            part = bytearray(b" ")
        part.extend(raw)
    chunks.append(bytes(part))
    return chunks


def _utc(dt_bj: datetime.datetime) -> str:
    aware = dt_bj.replace(tzinfo=_BJ_TZ) if dt_bj.tzinfo is None else dt_bj
    return aware.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _parse_week_expr(expr: str) -> list[int]:
    """解析周次片段，兼容 '18周'、'17-18周'、'1,3,5-7周'、'1-16(单周)'。"""
    s = unicodedata.normalize("NFKC", expr or "").replace("、", ",").replace("；", ",")
    s = re.sub(r"第|\s+", "", s)
    parity = "odd" if "单" in s else ("even" if "双" in s else "")
    s = re.sub(r"[()单双周]", "", s)
    if not s or not re.fullmatch(r"[\d,-]+", s):
        return []
    weeks: set[int] = set()
    for part in s.split(","):
        if not part:
            continue
        if "-" in part:
            a_s, b_s = part.split("-", 1)
            if a_s.isdigit() and b_s.isdigit():
                a, b = int(a_s), int(b_s)
                if 1 <= a <= b <= 30:
                    for w in range(a, b + 1):
                        if (parity == "odd" and w % 2 == 0) or (parity == "even" and w % 2 == 1):
                            continue
                        weeks.add(w)
        elif part.isdigit():
            w = int(part)
            if 1 <= w <= 30:
                weeks.add(w)
    return sorted(weeks)


def parse_remark_practices(remarks: Sequence[str]) -> list[dict[str, Any]]:
    """解析强智课表底部备注栏的小字课设/实习/实验（如 '专业实习 蒋小川,张颖 9周;'）。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, tuple[int, ...]]] = set()
    for line in remarks or ():
        for entry in re.split(r"[;；\n]+", str(line or "")):
            parts = [p for p in entry.strip().split() if p]
            if len(parts) < 2:
                continue
            weeks = _parse_week_expr(parts[-1])
            if not weeks:
                continue
            has_teacher = len(parts) >= 3 and bool(_TEACHER_TOK_RE.match(parts[-2]))
            teacher = parts[-2].replace("，", ",").replace("、", ",") if has_teacher else ""
            name = " ".join(parts[:-2] if has_teacher else parts[:-1]).strip()
            if not name:
                continue
            key = (name, teacher, tuple(weeks))
            if key in seen:
                continue
            seen.add(key)
            out.append({"name": name, "teacher": teacher, "weeks": weeks, "weekRaw": parts[-1]})
    return out


def _parse_rules(
    closed_dates: Optional[Sequence[str]],
    makeup_dates: Optional[Mapping[str, str]],
) -> tuple[set[datetime.date], dict[datetime.date, datetime.date]]:
    def _iso(val: Any, label: str) -> datetime.date:
        s = str(val or "").strip()
        if not _DATE_RE.match(s):
            raise InvalidArgumentError(f"{label} 日期格式须为 YYYY-MM-DD：{s}")
        try:
            return datetime.date.fromisoformat(s)
        except ValueError as e:
            raise InvalidArgumentError(f"{label} 不是合法日期：{s}") from e

    closed = {_iso(d, "closedDates") for d in (closed_dates or ())}
    makeup = {_iso(k, "makeupDates 补课日"): _iso(v, "makeupDates 原授课日") for k, v in (makeup_dates or {}).items()}
    return closed, makeup


def _week_monday(weeks_map: dict[int, datetime.date], wn: int) -> Optional[datetime.date]:
    if wn in weeks_map:
        return weeks_map[wn]
    if not weeks_map:
        return None
    ref = 1 if 1 in weeks_map else min(weeks_map)
    return weeks_map[ref] + datetime.timedelta(weeks=wn - ref)


def _expand_courses(
    calendar_data: dict[str, Any],
    schedule_data: dict[str, Any],
    *,
    campus_key: str,
    term: str,
    closed: set[datetime.date],
    makeup: Mapping[datetime.date, datetime.date],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    times = _BM_TIMES if campus_key == "baima" else _XZ_TIMES
    weeks_map: dict[int, datetime.date] = {}
    for w in calendar_data.get("weeks") or []:
        try:
            s = datetime.date.fromisoformat(str(w["startDate"]))
            weeks_map[int(w["week"])] = s - datetime.timedelta(days=s.weekday())
        except (KeyError, TypeError, ValueError):
            continue

    events: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    if not weeks_map:
        return events, [{"item": "教学周历", "reason": "教学周历缺少有效周次日期"}]

    # 1. 常规理论/实验排课
    for row in schedule_data.get("courses") or []:
        title = str(row.get("courseName") or "").strip()
        weekday = row.get("weekday")
        nums = [int(x) for x in re.findall(r"\d+", str(row.get("classPeriod") or ""))]
        weeks = [w for w in (row.get("classWeek") or []) if isinstance(w, int) and 1 <= w <= 30]
        if not title or not isinstance(weekday, int) or not 1 <= weekday <= 7 or not nums or not weeks:
            skipped.append({"item": title or "未知课程", "reason": "课程时间或周次信息不完整"})
            continue
        p1, p2 = nums[0], nums[-1]
        if p1 not in times or p2 not in times or p1 > p2:
            skipped.append({"item": title, "reason": f"节次超出作息表：{p1}-{p2}"})
            continue
        t1 = datetime.time(*map(int, times[p1][0].split(":")))
        t2 = datetime.time(*map(int, times[p2][1].split(":")))
        desc = " | ".join(
            x for x in (
                f"节次：第{p1}-{p2}节" if p1 != p2 else f"节次：第{p1}节",
                f"教师：{row['teacherName']}" if row.get("teacherName") else "",
                f"周次：{row['weekRaw']}" if row.get("weekRaw") else "",
            ) if x
        )
        for wn in weeks:
            mon = _week_monday(weeks_map, wn)
            if mon is None:
                continue
            orig = mon + datetime.timedelta(days=weekday - 1)
            dates = {a for a, src in makeup.items() if src == orig}
            if orig not in closed:
                dates.add(orig)
            for day in sorted(dates):
                events.append({
                    "kind": "courses", "term": term, "allDay": False, "title": title,
                    "begin": datetime.datetime.combine(day, t1),
                    "end": datetime.datetime.combine(day, t2),
                    "location": str(row.get("classroom") or "").strip(),
                    "description": desc,
                })

    # 2. 备注栏小字课设 / 实习 / 集中实践（导出为周一至周五全天日程，不挤占具体节次）
    exported_practice_names: set[str] = set()
    for p in parse_remark_practices(schedule_data.get("remarks") or []):
        exported_practice_names.add(p["name"])
        desc = " | ".join(x for x in (
            f"教师：{p['teacher']}" if p["teacher"] else "",
            f"周次：{p['weekRaw']}",
            "来源：课表备注（集中实践/课设/实习）",
        ) if x)
        for wn in p["weeks"]:
            mon = _week_monday(weeks_map, wn)
            if mon is None:
                continue
            events.append({
                "kind": "practice", "term": term, "allDay": True,
                "title": f"[实践] {p['name']}",
                "begin": mon,
                "end": mon + datetime.timedelta(days=5),  # RFC 5545 全天事件结束日为排他日（周一~周五）
                "location": "",
                "description": desc,
            })

    # 仅记录真正既无排课又无备注周次的未排课项
    for un in schedule_data.get("unscheduledCourses") or []:
        cname = str(un.get("courseName") or un.get("课程名称") or "").strip() if isinstance(un, dict) else ""
        if cname and cname not in exported_practice_names:
            skipped.append({"item": cname, "reason": "未排课且备注中无具体周次"})

    return events, skipped


def _expand_exams(exams_data: dict[str, Any], *, term: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    events: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    clock = r"(\d{1,2}:\d{2}(?::\d{2})?)"
    for row in exams_data.get("items") or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("课程名称") or row.get("考试科目") or "").strip()
        raw = unicodedata.normalize("NFKC", f"{row.get('考试日期') or ''} {row.get('考试时间') or ''}").strip()
        md = re.search(r"(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})", raw)
        mt = re.search(rf"(?<![\d:]){clock}\s*[-~至到—]\s*{clock}(?![\d:])", raw)
        if not name or not md or not mt:
            skipped.append({"item": name or "未知考试", "reason": f"考试时间待定或格式未含起止时刻：{raw or '空'}"})
            continue
        try:
            d = datetime.date(*map(int, md.groups()))
            begin = datetime.datetime.combine(d, datetime.time(*map(int, mt.group(1).split(":"))))
            end = datetime.datetime.combine(d, datetime.time(*map(int, mt.group(2).split(":"))))
        except ValueError as e:
            skipped.append({"item": name, "reason": f"考试时间异常：{e}"})
            continue
        if end <= begin:
            skipped.append({"item": name, "reason": f"考试起止时间无效：{raw}"})
            continue
        desc = " | ".join(
            x for x in (
                f"座位号：{row['座位号']}" if row.get("座位号") else "",
                f"授课教师：{row['授课教师']}" if row.get("授课教师") else "",
                f"考试批次：{row['考试批次']}" if row.get("考试批次") else "",
            ) if x
        )
        events.append({
            "kind": "exams", "term": term, "allDay": False, "title": f"[考试] {name}",
            "begin": begin, "end": end,
            "location": str(row.get("考场") or row.get("考试地点") or "").strip(),
            "description": desc,
        })
    return events, skipped


def render_ics(events: Sequence[dict[str, Any]], *, cal_name: str, alarm_minutes: int = 15) -> tuple[bytes, int]:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//NJFU MCP//Campus Calendar//CN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        f"X-WR-CALNAME:{ics_escape(cal_name)}", "X-WR-TIMEZONE:Asia/Shanghai",
    ]
    seen: set[str] = set()
    written = 0

    def _sort_key(ev: dict[str, Any]) -> tuple[str, str]:
        b = ev["begin"]
        return (b.isoformat(), ev["title"])

    for ev in sorted(events, key=_sort_key):
        title = ev["title"].strip()
        begin, end = ev["begin"], ev["end"]
        if not title or end <= begin:
            continue
        uid = hashlib.sha256(f"{ev['term']}/{ev['kind']}/{begin.isoformat()}/{title}".encode()).hexdigest()[:32]
        if uid in seen:
            continue
        seen.add(uid)
        written += 1

        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@njfu-mcp.local", f"DTSTAMP:{stamp}"])
        if ev.get("allDay"):
            lines.extend([f"DTSTART;VALUE=DATE:{begin.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}"])
        else:
            lines.extend([f"DTSTART:{_utc(begin)}", f"DTEND:{_utc(end)}"])
        lines.append(f"SUMMARY:{ics_escape(title)}")
        if ev.get("location"):
            lines.append(f"LOCATION:{ics_escape(ev['location'])}")
        if ev.get("description"):
            lines.append(f"DESCRIPTION:{ics_escape(ev['description'])}")
        if alarm_minutes > 0 and not ev.get("allDay"):
            lines.extend(["BEGIN:VALARM", "ACTION:DISPLAY", f"TRIGGER:-PT{alarm_minutes}M", f"DESCRIPTION:{ics_escape(title)}", "END:VALARM"])
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return b"".join(chunk + b"\r\n" for ln in lines for chunk in ics_fold(ln)), written


def export_campus_ics(
    *,
    calendar_data: Optional[dict[str, Any]] = None,
    schedule_data: Optional[dict[str, Any]] = None,
    exams_data: Optional[dict[str, Any]] = None,
    kind: str = "courses",
    semester: str = "",
    campus: str = "auto",
    closed_dates: Optional[Sequence[str]] = None,
    makeup_dates: Optional[Mapping[str, str]] = None,
    alarm_minutes: int = 15,
    save_dir: str = "",
    save_path: str = "",
) -> dict[str, Any]:
    """将已获取的教务课表/实践备注/考试数据导出为本地标准 .ics 文件（空结果不覆写旧文件）。"""
    if kind not in ("courses", "exams", "all"):
        raise InvalidArgumentError("kind 仅支持 courses / exams / all")
    closed, makeup = _parse_rules(closed_dates, makeup_dates)
    alarm_m = max(0, min(1440, int(alarm_minutes)))
    campus_key, campus_label = resolve_campus(campus, (schedule_data or {}).get("courses") or ())
    term = (semester or "").strip() or str((calendar_data or {}).get("semester") or (exams_data or {}).get("semester") or "current")

    events: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    if kind in ("courses", "all") and schedule_data is not None:
        ev, sk = _expand_courses(calendar_data or {}, schedule_data, campus_key=campus_key, term=term, closed=closed, makeup=makeup)
        events.extend(ev)
        skipped.extend(sk)
    if kind in ("exams", "all") and exams_data is not None:
        ev, sk = _expand_exams(exams_data, term=term)
        events.extend(ev)
        skipped.extend(sk)

    safe_term = re.sub(r"[^0-9A-Za-z_-]+", "_", term).strip("_") or "current"
    fname = f"njfu_{'calendar' if kind == 'all' else kind}_{safe_term}.ics"
    if save_path.strip():
        p = Path(save_path.strip()).expanduser().resolve()
        out_path = (p / fname) if (p.exists() and p.is_dir()) else (p if p.suffix.lower() == ".ics" else p.with_suffix(".ics"))
    elif save_dir.strip():
        out_path = Path(save_dir.strip()).expanduser().resolve() / fname
    else:
        dl = Path.home() / "Downloads"
        out_path = (dl if dl.exists() else Path.cwd()).resolve() / fname

    if not events:
        return {
            "exported": False, "kind": kind, "semester": term, "campus": campus_label,
            "eventCount": 0, "skippedCount": len(skipped), "skipped": skipped[:30],
            "savePath": str(out_path), "message": "未找到可导出的有效日程，未覆写本地文件。",
        }

    cal_title = {"courses": f"南林课表 ({term})", "exams": f"南林考试 ({term})", "all": f"南林课表与考试 ({term})"}[kind]
    payload, written = render_ics(events, cal_name=cal_title, alarm_minutes=alarm_m)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out_path.parent, prefix=".njfu_ics_", suffix=".tmp", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.flush()
            tmp.close()
            if os.name != "nt":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            os.replace(tmp_path, out_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    return {
        "exported": True, "kind": kind, "semester": term, "campus": campus_label,
        "eventCount": written, "skippedCount": len(skipped), "skipped": skipped[:30],
        "alarmMinutes": alarm_m, "savePath": str(out_path), "sizeBytes": len(payload),
    }
