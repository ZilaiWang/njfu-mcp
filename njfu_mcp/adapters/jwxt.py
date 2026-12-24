"""教务系统只读适配器（jwxt.njfu.edu.cn）：周历、课表、成绩、考试、培养方案、选课与可信证明。"""

from __future__ import annotations

from collections import defaultdict
import datetime
import html as htmllib
import http.cookiejar
import json
import re
import time
from typing import Any, Optional
import urllib.parse

from ..auth import JWXT_SERVICE, UiaAuthManager
from ..errors import InvalidArgumentError, RateLimitedError, SchemaChangedError
from ..http_client import HttpResponse
from .base import CampusAdapter

JWXT_ORIGIN = "https://jwxt.njfu.edu.cn"
JWXT_DOMAIN = "jwxt.njfu.edu.cn"
JWXT_DEFAULT_PREFIX = "/jsxsd"
DEFAULT_KBJCMSID = "933E103D1CA84D64A71CE6FC60BFE57B"

DEFAULT_REL_ROUTES = {
    "main": "/framework/xsMainV.jsp",
    "calendar": "/jxzl/jxzl_query",
    "schedule": "/xskb/xskb_list.do",
    "class_schedule_query": "/kbcx/kbxx_xzb",
    "class_schedule": "/kbcx/kbxx_xzb_ifr",
    "teacher_schedule_query": "/kbcx/kbxx_teacher",
    "teacher_schedule": "/kbcx/kbxx_teacher_ifr",
    "course_schedule_query": "/kbcx/kbxx_kc",
    "course_schedule": "/kbcx/kbxx_kc_ifr",
    "classrooms_query": "/kbcx/kbxx_classroom",
    "classrooms": "/kbcx/kbxx_classroom_ifr",
    "grades_query": "/kscj/cjcx_query",
    "grades_list": "/kscj/cjcx_list",
    "level_exams": "/kscj/djkscj_list",
    "grade_recognition": "/kscj/cjrd_list",
    "policy_grades_query": "/gsglxsyzc/tmgl_fzysjf",
    "policy_grades_list": "/gsglxsyzc/tmgl_fzysjfList",
    "bonus_points": "/gsgl/tmgl_fzysjf",
    "exams_query": "/xsks/xsksap_query",
    "exams_sessions": "/xsks/xsksap_ksmc",
    "exams_list": "/xsks/xsksap_list",
    "exam_makeup": "/kscj/bkbm_query",
    "exam_defer_query": "/kscj/hksq_query",
    "exam_defer_list": "/kscj/hksq_list",
    "exam_exempt_query": "/kscj/xsmtsq_query",
    "exam_exempt_list": "/kscj/xsmtsq_list",
    "exam_retake": "/kscj/cxbmxk_query",
    "academic_warning_detail": "/view/xsxj/xjyjkcxx.htmlx",
    "profile": "/grxx/xsxx",
    "plan_query": "/pyfa/pyfazd_query",
    "plan_list": "/pyfa/pyfa_query",
    "plan_completion": "/pyfa/topyfamx",
    "plan_progress": "/pyfa/pyfajc_query",
    "audit_attr": "/xxwcqk/xxwcqkOnkcxz.do",
    "audit_nature": "/xxwcqk/xxwcqkOnkclb.do",
    "audit_system_index": "/xxwcqk/xxwcqk_idxOntx.do",
    "audit_system_report": "/xxwcqk/xxwcqkOnkctx.do",
    "audit_load_majors": "/xxwcqk/xxwcqk_loadNdzy.do",
    "preselect_query": "/xkgl/xsyxcx",
    "preselect_list": "/xkgl/loadYxxkList",
    "selected_query": "/xkgl/xsxkjgcx",
    "selected_list": "/xkgl/loadXsxkjgList",
    "cert_types": "/kxzm/kxzm_manage",
    "cert_history": "/kxzm/kxzm_generationsView",
}

CAMPUS_MAP = {
    "": ("1", "本部"),
    "1": ("1", "本部"),
    "本部": ("1", "本部"),
    "新庄": ("1", "本部"),
    "2": ("2", "汤山校区"),
    "汤山": ("2", "汤山校区"),
    "汤山校区": ("2", "汤山校区"),
    "3": ("3", "淮安校区"),
    "淮安": ("3", "淮安校区"),
    "淮安校区": ("3", "淮安校区"),
    "5D80F90DBBD64C1E8A95AD0B8FAE290C": ("5D80F90DBBD64C1E8A95AD0B8FAE290C", "白马校区"),
    "白马": ("5D80F90DBBD64C1E8A95AD0B8FAE290C", "白马校区"),
    "白马校区": ("5D80F90DBBD64C1E8A95AD0B8FAE290C", "白马校区"),
}

TERM_TYPE_MAP = {
    "": "",
    "期初": "1",
    "1": "1",
    "期中": "2",
    "2": "2",
    "期末": "3",
    "3": "3",
}

FORBIDDEN_PAGE_KEYWORDS = (
    "xk/", "xsxk", "tuik", "txk", "退课", "选课",
    "xspj", "pj_", "jxpj", "评教",
    "xgmm", "xggrxx", "grsz_xg", "_opt", "exit", "generation",
    "password", "pwd", "modify", "update", "save", "delete", "del",
    "remove", "submit", "insert", "edit", "apply", "cancel", "confirm", "drop", "logout",
)

_UNAUTH_PAT = re.compile(
    r"uia\.njfu\.edu\.cn/authserver/login|Logon\.do\?method=logout|"
    r"用户没有登录|请先登录系统|type=[\"']password[\"']|请重新登录",
    re.I,
)
_JWXT_RATE_LIMIT_PAT = re.compile(
    r"访问系统过于频繁|勿频繁点击|已被注销登录|uia\.njfu\.edu\.cn/authserver/logout",
    re.I,
)
_FEATURE_CLOSED_PAT = re.compile(r"系统功能暂未开放|功能暂未开放|不在开放时间|暂未开启|尚未开放", re.I)
_EXAMS_BATCH_INTERVAL_SECONDS = 0.8

MASK_KEYS = (
    "身份证", "证件号", "考生号", "入学考号", "准考证",
    "电话", "手机", "联系", "邮箱", "email",
    "家庭地址", "住址", "通讯地址", "银行卡", "一卡通号",
)

WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")
DEFAULT_BIG_PERIODS = ["01-02", "03-04", "05-06", "07-08", "09-11"]
CLASSROOM_SLOTS = ["0102", "0304", "0506", "0708", "091011"]
EMPTY_TABLE_HINTS = ("未查询到数据", "暂无数据", "没有符合条件", "暂无考试", "无记录", "没有数据", "没有查询到")


def strip_tags(raw: str) -> str:
    cleaned = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw or "")
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    return htmllib.unescape(cleaned).replace("\xa0", " ").strip()


def clean_cell(raw: str) -> str:
    return re.sub(r"\s+", " ", strip_tags(raw)).strip()


def mask_sensitive(profile: dict[str, str]) -> dict[str, str]:
    """对身份证、手机、邮箱、住址等敏感字段做标准脱敏（如 138****8000）。"""
    out: dict[str, str] = {}
    for k, v in profile.items():
        if any(mk.lower() in k.lower() for mk in MASK_KEYS) and len(v) > 4:
            if len(v) >= 11:
                out[k] = v[:3] + "*" * (len(v) - 7) + v[-4:]
            elif len(v) > 6:
                out[k] = v[:2] + "*" * (len(v) - 4) + v[-2:]
            else:
                out[k] = v[:2] + "*" * (len(v) - 2)
        else:
            out[k] = v
    return out


def parse_weeks(text: str) -> list[int]:
    """解析周次字符串：支持 '6(周)'、'1-16(周)'、'1-15(单周)'、'2-16(双周)'、'1-5,7-10,12-14(周)'。"""
    weeks: set[int] = set()
    for chunk, kind in re.findall(r"([\d,\-\s]+)\s*\(\s*(单周|双周|周)\s*\)", text or ""):
        for part in chunk.split(","):
            part = part.strip()
            if "-" in part:
                a_s, b_s = part.split("-", 1)
                if a_s.strip().isdigit() and b_s.strip().isdigit():
                    a, b = int(a_s.strip()), int(b_s.strip())
                    if a <= b <= 40:
                        for w in range(a, b + 1):
                            if kind == "单周" and w % 2 == 0:
                                continue
                            if kind == "双周" and w % 2 == 1:
                                continue
                            weeks.add(w)
            elif part.isdigit():
                w = int(part)
                if 1 <= w <= 40:
                    weeks.add(w)
    return sorted(weeks)


def parse_exact_period(week_raw: str) -> Optional[str]:
    """从强智周次节次串（如 '1-16(周)[01-02-03节]'）提取精确节次（如 '01-03'）。"""
    m = re.search(r"\[([\d\-\s]+)节\]", week_raw or "")
    if not m:
        return None
    nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
    if not nums:
        return None
    return f"{nums[0]:02d}-{nums[-1]:02d}"


def _extract_period_label_from_row(tr_html: str, fallback: str) -> str:
    ths = re.findall(r"<th[^>]*>(.*?)</th>", tr_html, re.S | re.I)
    if not ths:
        return fallback
    head = clean_cell(ths[0])
    m_range = re.search(r"(\d{1,2})\s*[-~～]\s*(\d{1,2})", head)
    if m_range:
        return f"{int(m_range.group(1)):02d}-{int(m_range.group(2)):02d}"
    m_digits = re.findall(r"\b(\d{2})\b", head)
    if len(m_digits) >= 2:
        return f"{int(m_digits[0]):02d}-{int(m_digits[-1]):02d}"
    return fallback


def _extract_kbcontent_blocks(cell_html: str) -> list[str]:
    """按 div 深度精确提取 class="kbcontent" 完整内容（移除内嵌 item-box 二维码占位块）。"""
    cleaned = re.sub(r"(?is)<div[^>]*class=['\"][^'\"]*\bitem-box\b[^'\"]*['\"][^>]*>.*?</div>", "", cell_html or "")
    blocks: list[str] = []
    pos = 0
    open_pat = re.compile(r'<div[^>]*class=["\'][^"\']*\bkbcontent\b[^"\']*["\'][^>]*>', re.I)
    tag_pat = re.compile(r"<(/?)div\b[^>]*>", re.I)
    while True:
        m = open_pat.search(cleaned, pos)
        if not m:
            break
        start = m.end()
        depth = 1
        cur = start
        end = -1
        for tm in tag_pat.finditer(cleaned, start):
            if tm.group(1) == "/":
                depth -= 1
                if depth == 0:
                    end = tm.start()
                    cur = tm.end()
                    break
            else:
                depth += 1
        if end != -1:
            blocks.append(cleaned[start:end])
            pos = cur
        else:
            break
    return blocks


def _parse_schedule_cell(cell_html: str) -> list[dict[str, Any]]:
    courses: list[dict[str, Any]] = []
    for block in _extract_kbcontent_blocks(cell_html):
        for piece in re.split(r"-{5,}", block):
            piece = re.sub(r"^\s*(?:<br\s*/?>\s*)+", "", piece, flags=re.I).strip()
            if not piece:
                continue
            teachers = re.findall(r'title=[\'"](?:老师|教师)[\'"][^>]*>([^<]*)<', piece)
            weeks_raw = re.findall(r'title=[\'"]周次(?:\(节次\))?[\'"][^>]*>([^<]*)<', piece)
            rooms = re.findall(r'title=[\'"]教室[\'"][^>]*>([^<]*)<', piece)

            # 兼容首行课名 + 次行课程子项（如「体育(5)」后紧跟「(羽毛球1)」）
            br_parts = [strip_tags(seg) for seg in re.split(r"<br\s*/?>", piece, flags=re.I)]
            br_parts = [p for p in br_parts if p]
            if not br_parts:
                continue
            course_name = br_parts[0]
            # 若第二段是纯括号子项名（如 (羽毛球1)）且不是教师/周次/教室，拼入课名
            if len(br_parts) >= 2 and re.match(r"^[（(][^）)]+[）)]$", br_parts[1]):
                course_name = f"{course_name} {br_parts[1]}"

            wraw = strip_tags(weeks_raw[0]) if weeks_raw else ""
            courses.append(
                {
                    "courseName": course_name,
                    "teacherName": ",".join(t for t in (strip_tags(x) for x in teachers) if t),
                    "classWeek": parse_weeks(wraw),
                    "weekRaw": wraw,
                    "exactPeriod": parse_exact_period(wraw),
                    "classroom": strip_tags(rooms[0]) if rooms else "",
                }
            )
    return courses


def parse_schedule_html(html_text: str) -> list[dict[str, Any]]:
    """解析强智学期理论课表 HTML；优先采用 [01-02-03节] 精确节次并去重合并。"""
    tables = re.findall(r"<table[^>]*>(.*?)</table>", html_text, re.S | re.I)
    grid = next((t for t in tables if "星期一" in t and "kbcontent" in t), None)
    if grid is None:
        raise SchemaChangedError("教务课表页面缺少预期网格（未找到含「星期一」与 kbcontent 的 table）", system="jwxt")

    data_rows: list[tuple[str, list[str]]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", grid, re.S | re.I):
        ths = re.findall(r"<th[^>]*>(.*?)</th>", tr, re.S | re.I)
        if ths and "星期一" in strip_tags(" ".join(ths)):
            continue
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) >= 7:
            idx = len(data_rows)
            fallback = DEFAULT_BIG_PERIODS[idx] if idx < len(DEFAULT_BIG_PERIODS) else f"{idx * 2 + 1:02d}-{idx * 2 + 2:02d}"
            period_label = _extract_period_label_from_row(tr, fallback)
            data_rows.append((period_label, tds[:7]))

    if not data_rows:
        raise SchemaChangedError("教务课表网格存在但未解析到任何节次行", system="jwxt")

    exact_seen: set[tuple[Any, ...]] = set()
    exact_items: list[dict[str, Any]] = []
    fallback_grouped: dict[tuple[Any, ...], list[tuple[int, str]]] = defaultdict(list)
    fallback_week_raw: dict[tuple[Any, ...], str] = {}

    for row_idx, (period_label, cells) in enumerate(data_rows):
        for day_idx, cell in enumerate(cells):
            weekday = day_idx + 1
            for c in _parse_schedule_cell(cell):
                exact_p = c.get("exactPeriod")
                if exact_p:
                    dedup_key = (
                        c["courseName"],
                        weekday,
                        exact_p,
                        c["classroom"],
                        tuple(c["classWeek"]),
                        c["teacherName"],
                    )
                    if dedup_key in exact_seen:
                        continue
                    exact_seen.add(dedup_key)
                    exact_items.append(
                        {
                            "courseName": c["courseName"],
                            "weekday": weekday,
                            "classPeriod": exact_p,
                            "classWeek": c["classWeek"],
                            "weekRaw": c["weekRaw"],
                            "classroom": c["classroom"],
                            "teacherName": c["teacherName"],
                            "source": "jwxt",
                        }
                    )
                else:
                    key = (
                        c["courseName"],
                        weekday,
                        c["classroom"],
                        tuple(c["classWeek"]),
                        c["teacherName"],
                    )
                    fallback_grouped[key].append((row_idx, period_label))
                    if c.get("weekRaw") and key not in fallback_week_raw:
                        fallback_week_raw[key] = c["weekRaw"]

    merged = list(exact_items)
    for (course, weekday, room, weeks_tuple, teacher), slots in fallback_grouped.items():
        uniq = sorted(set(slots), key=lambda x: x[0])
        runs: list[list[tuple[int, str]]] = [[uniq[0]]]
        for pair in uniq[1:]:
            if pair[0] == runs[-1][-1][0] + 1:
                runs[-1].append(pair)
            else:
                runs.append([pair])
        for run in runs:
            start_p = run[0][1].split("-", 1)[0]
            end_p = run[-1][1].split("-", 1)[-1]
            merged.append(
                {
                    "courseName": course,
                    "weekday": weekday,
                    "classPeriod": f"{start_p}-{end_p}",
                    "classWeek": list(weeks_tuple),
                    "weekRaw": fallback_week_raw.get((course, weekday, room, weeks_tuple, teacher), ""),
                    "classroom": room,
                    "teacherName": teacher,
                    "source": "jwxt",
                }
            )
    merged.sort(key=lambda x: (x["weekday"], x["classPeriod"], x["courseName"]))
    return merged


def _parse_titled_table_by_id(html_text: str, table_id: str) -> list[dict[str, str]]:
    """解析课表页下方带标题行的 dataTables / dataTables2（跳过首行标题，保留全部原始字段）。"""
    m = re.search(rf'<table[^>]*id=["\']{re.escape(table_id)}["\'][^>]*>(.*?)</table>', html_text, re.S | re.I)
    if not m:
        return []
    headers: list[str] = []
    items: list[dict[str, str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I):
        cells = [clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S | re.I)]
        if not cells or not any(cells):
            continue
        if len(cells) == 1:
            continue
        if not headers:
            headers = cells
            continue
        if len(cells) == 1 and any(k in cells[0] for k in EMPTY_TABLE_HINTS):
            continue
        row = {(headers[i] if i < len(headers) and headers[i] else f"col{i}"): val for i, val in enumerate(cells)}
        items.append(row)
    return items


def parse_schedule_extras_html(html_text: str) -> dict[str, Any]:
    """从学期理论课表 HTML 中提取未排课/集中实践课程（#dataTables）、备注栏及全部课程名册（#dataTables2）。"""
    remarks: list[str] = []
    m_tb = re.search(r'<table[^>]*id=["\']timetable["\'][^>]*>(.*?)</table>', html_text, re.S | re.I)
    if m_tb:
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m_tb.group(1), re.S | re.I):
            tds = [clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S | re.I)]
            if tds and re.match(r"^备注[:：]?$", tds[0]):
                txt = " ".join(x for x in tds[1:] if x).strip()
                if txt:
                    remarks.append(txt)

    unscheduled = _parse_titled_table_by_id(html_text, "dataTables")
    roster = _parse_titled_table_by_id(html_text, "dataTables2")
    return {
        "remarks": remarks,
        "unscheduledCourses": unscheduled,
        "courseRoster": roster,
    }


def parse_academic_warning_main_html(html_text: str) -> dict[str, Any]:
    """从教务主页 xsMainV.jsp 解析学业预警通知文案与详情弹窗 ID（xjyj04id）。"""
    warning_ids: list[str] = []
    for m in re.finditer(r"ckyjxx\(\s*['\"]([^'\"]+)['\"]\s*\)", html_text, re.I):
        wid = m.group(1).strip()
        if wid and wid not in warning_ids:
            warning_ids.append(wid)

    notices: list[str] = []
    for div_id in ("light", "winpop"):
        m = re.search(rf'<div[^>]*id=["\']{div_id}["\'][^>]*>(.*?)</div>', html_text, re.S | re.I)
        if m:
            txt = clean_cell(m.group(1))
            cleaned = re.sub(r"学业预警结果通知", "", txt).strip()
            if cleaned:
                notices.append(cleaned)

    has_warning = bool(warning_ids or notices)
    return {
        "hasWarning": has_warning,
        "warningIds": warning_ids,
        "notices": notices,
    }


def parse_exam_affair_html(html_text: str, *, kind: str) -> dict[str, Any]:
    """解析补考/缓考/免听/重修页面：提取开放状态、时间窗口/提示文案与完整原始表格数据。"""
    clean_html = re.sub(r"<!--.*?-->", "", html_text, flags=re.S)
    text_plain = visible_text(clean_html, limit=800)

    # 提取报名/申请时间窗口与提示语
    window = ""
    m_win = re.search(
        r"(?:报名时间|申请时间为|时间范围[：:]?)\s*[:：]?\s*([0-9\-:\s]+(?:至|~|-)[0-9\-:\s]+)",
        text_plain,
    )
    if m_win:
        window = re.sub(r"\s+", " ", m_win.group(1)).strip()

    closed_pat = re.compile(r"不在(?:报名|申请)时间范围内|未启用报名|暂未开放|尚未开放|已结束", re.I)
    closed_m = closed_pat.search(text_plain)

    notice_lines = []
    for ln in text_plain.splitlines():
        s = ln.strip()
        if len(s) > 6 and any(k in s for k in ("报名时间", "申请时间", "不在", "未启用", "提示", "注意", "暂未开放")):
            notice_lines.append(s)
    notice = "；".join(dict.fromkeys(notice_lines))[:300]

    cols: list[str] = []
    items: list[dict[str, str]] = []
    if "<th" in clean_html.lower():
        try:
            cols, items = parse_datalist_table(clean_html, table_id=None)
        except SchemaChangedError:
            pass

    return {
        "kind": kind,
        "open": not bool(closed_m),
        "window": window or None,
        "notice": notice or None,
        "columns": cols,
        "count": len(items),
        "items": items,
    }


def parse_datalist_table(html_text: str, table_id: Optional[str] = "dataList") -> tuple[list[str], list[dict[str, str]]]:
    """解析强智标准列表 table（按 table_id 或首个带 <th> 表头的列表 table）。"""
    inner: Optional[str] = None
    if table_id:
        m = re.search(rf'<table[^>]*id=["\']{re.escape(table_id)}["\'][^>]*>(.*?)</table>', html_text, re.S | re.I)
        if m:
            inner = m.group(1)
    if inner is None:
        # 兼容部分页面（如成绩认定、预选查询、选课结果、形势与政策、可信证明）未给 table 加 id="dataList"
        for m in re.finditer(r"<table[^>]*>(.*?)</table>", html_text, re.S | re.I):
            if "<th" in m.group(1).lower():
                inner = m.group(1)
                break
    if inner is None:
        raise SchemaChangedError(f"教务列表页结构变化：未找到预期数据表（{table_id or 'table'}）", system="jwxt")

    headers: list[str] = []
    items: list[dict[str, str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", inner, re.S | re.I):
        ths = re.findall(r"<th[^>]*>(.*?)</th>", tr, re.S | re.I)
        if ths:
            headers = [clean_cell(x) for x in ths]
            continue
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if not tds:
            continue
        cells = [clean_cell(x) for x in tds]
        if not any(cells):
            continue
        if len(cells) == 1 and any(k in cells[0] for k in EMPTY_TABLE_HINTS):
            continue
        rec: dict[str, str] = {}
        for i, val in enumerate(cells):
            key = headers[i] if i < len(headers) and headers[i] else f"col{i}"
            rec[key] = val
        items.append(rec)
    return headers, items


def parse_profile_html(html_text: str) -> dict[str, str]:
    m = re.search(r'<table[^>]*id=["\']xjkpTable["\'][^>]*>(.*?)</table>', html_text, re.S | re.I)
    if not m:
        raise SchemaChangedError("学籍卡片页面结构变化：未找到 table#xjkpTable", system="jwxt")
    out: dict[str, str] = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(cells) < 2:
            continue
        pending: Optional[str] = None
        for raw in cells:
            is_val = raw.lstrip().startswith("&nbsp;") or raw.lstrip().startswith("\xa0")
            txt = clean_cell(raw)
            if is_val:
                if pending and txt:
                    out[pending] = txt
                pending = None
            else:
                if re.match(r"^[^：:]{1,10}[：:]", txt):
                    k, v = re.split(r"[：:]", txt, maxsplit=1)
                    if v.strip():
                        out[k.strip()] = v.strip()
                    else:
                        pending = k.strip()
                elif txt and len(txt) <= 10:
                    pending = txt
                else:
                    pending = None
    if not out:
        raise SchemaChangedError("学籍卡片 #xjkpTable 存在但未提取到任何字段", system="jwxt")
    return mask_sensitive(out)


def parse_modules_html(html_text: str, prefix: str = JWXT_DEFAULT_PREFIX) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(name: str, raw_path: str, group: str = "") -> None:
        p = htmllib.unescape(raw_path or "").strip()
        if not p.startswith("/") or p.startswith("//"):
            return
        if any(skip in p.lower() for skip in ("logout", "javascript:", "main.jsp", "xsmainv.jsp", "exit")):
            return
        if prefix and not p.startswith(prefix + "/"):
            p = prefix + p
        clean_name = clean_cell(name)
        if not clean_name or p in seen:
            return
        seen.add(p)
        item = {"name": clean_name, "path": p}
        if group:
            item["group"] = group
        out.append(item)

    for name, group, raw_path in re.findall(
        r"checkPerson\s*\(\s*this\s*,\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]*)['\"]\s*,\s*['\"][^'\"]*['\"]\s*,\s*['\"]([^'\"]+)['\"]",
        html_text or "",
        re.I,
    ):
        _add(name, raw_path, group)

    for raw_path, label in re.findall(r'data-url=["\']([^"\']+)["\'][^>]*>(.*?)</', html_text or "", re.S | re.I):
        _add(label, raw_path)

    for href, label in re.findall(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html_text or "", re.S | re.I):
        _add(label, href)

    return out


def parse_timetable_grid(html_text: str, *, entity_label: str = "实体") -> list[dict[str, Any]]:
    """统一解析强智 36/37 列全校课表网格（教室 / 班级 / 教师 / 课程）。

    列结构：
      Col 0: 实体名（教室名 / 班级号 / 教师名 / 课程名）
      Col 1..35: 7 天 × 5 大节（0102/0304/0506/0708/091011）
      Col 36 (可选): 备注（如整周实践课、课程设计）
    """
    entities: list[dict[str, Any]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(cells) not in (36, 37, 43, 44):
            continue
        name = clean_cell(cells[0])
        if not name or "\\" in name or name.startswith(("教室", "班级", "教师", "课程")):
            continue
        has_remark = len(cells) in (37, 44)
        grid_cells = cells[1:-1] if has_remark else cells[1:]
        remark = clean_cell(cells[-1]) if has_remark else ""
        slots_per_day = len(grid_cells) // 7
        slot_names = CLASSROOM_SLOTS if slots_per_day == 5 else [f"S{i + 1}" for i in range(slots_per_day)]

        busy: list[dict[str, Any]] = []
        for i, cell in enumerate(grid_cells):
            txt = clean_cell(cell)
            if not txt:
                continue
            day = i // slots_per_day + 1
            slot = slot_names[i % slots_per_day]
            busy.append({"day": day, "weekday": f"周{WEEKDAYS[day - 1]}", "slot": slot, "content": txt})

        rec: dict[str, Any] = {
            "name": name,
            "slotsPerDay": slots_per_day,
            "freeSlots": len(grid_cells) - len(busy),
            "busy": busy,
        }
        if remark:
            rec["remark"] = remark
        entities.append(rec)

    if not entities:
        # 检查是否是空查询结果（仅含表头行）
        if any(k in html_text for k in ("\\节次", "星期一", "kbtable", "dataList")):
            return []
        raise SchemaChangedError(f"{entity_label}课表页未解析到有效网格", system="jwxt")
    return entities


def parse_classroom_grid(html_text: str) -> list[dict[str, Any]]:
    rows = parse_timetable_grid(html_text, entity_label="教室")
    if not rows:
        raise SchemaChangedError("教室占用页未解析到有效网格（预期每行 36 或 43 列）", system="jwxt")
    return [
        {
            "classroom": r["name"],
            "slotsPerDay": r["slotsPerDay"],
            "freeSlots": r["freeSlots"],
            "busy": [{"day": b["day"], "slot": b["slot"], "course": b["content"]} for b in r["busy"]],
        }
        for r in rows
    ]


def parse_calendar_html(html_text: str, *, today: Optional[datetime.date] = None) -> dict[str, Any]:
    """解析教学周历（/jsxsd/jxzl/jxzl_query），提取精确 ISO 日期与当前教学周。"""
    m = re.search(r'<table[^>]*id=["\']kbtable["\'][^>]*>(.*?)</table>', html_text, re.S | re.I)
    if not m:
        raise SchemaChangedError("教学周历页面缺少 table#kbtable", system="jwxt")

    sel_m = re.search(r'<option[^>]*selected[^>]*>(.*?)</option>', html_text, re.I | re.S)
    semester = clean_cell(sel_m.group(1)) if sel_m else ""

    weeks: list[dict[str, Any]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I):
        tds = re.findall(r"<td([^>]*)>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 8:
            continue
        wk_str = clean_cell(tds[0][1])
        if not wk_str.isdigit():
            continue
        wk_num = int(wk_str)
        dates: list[str] = []
        for attrs, _ in tds[1:8]:
            tm = re.search(r"title=['\"](\d{4})年(\d{2})月(\d{2})['\"]", attrs)
            if tm:
                dates.append(f"{tm.group(1)}-{tm.group(2)}-{tm.group(3)}")
        remark = clean_cell(tds[8][1]) if len(tds) >= 9 else ""
        if dates:
            entry: dict[str, Any] = {"week": wk_num, "startDate": dates[0], "endDate": dates[-1]}
            if remark:
                entry["remark"] = remark
            weeks.append(entry)

    if not weeks:
        raise SchemaChangedError("教学周历未解析到有效周次与日期", system="jwxt")

    ref_date = today or datetime.date.today()
    ref_iso = ref_date.isoformat()
    current_week: Optional[int] = None
    for w in weeks:
        if w["startDate"] <= ref_iso <= w["endDate"]:
            current_week = w["week"]
            break

    return {
        "semester": semester,
        "termStartDate": weeks[0]["startDate"],
        "termEndDate": weeks[-1]["endDate"],
        "totalWeeks": len(weeks),
        "today": ref_iso,
        "currentWeek": current_week,
        "weeks": weeks,
    }


def parse_plan_completion_html(html_text: str) -> dict[str, Any]:
    """解析培养方案及完成情况（/jsxsd/pyfa/topyfamx）：按课程体系提取应修/已修与明细。"""
    m = re.search(r'<table[^>]*id=["\']dataList["\'][^>]*>(.*?)</table>', html_text, re.S | re.I)
    if not m:
        raise SchemaChangedError("培养方案及完成情况页缺少 table#dataList", system="jwxt")

    title_m = re.search(r"<(?:h\d|div|p|td)[^>]*>([^<]*培养方案[^<]*教学计划[^<]*)</", html_text, re.I)
    plan_title = clean_cell(title_m.group(1)) if title_m else ""

    categories: list[dict[str, Any]] = []
    current_cat: Optional[dict[str, Any]] = None
    cat_summary_re = re.compile(r"^(.*?)\s*\(\s*应修\s*([\d.]+)\s*/\s*已修\s*([\d.]+)\s*\)")

    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I):
        tds = [clean_cell(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(tds) < 6:
            continue

        # 检测首列是否是新课程体系汇总（rowspan 首行，通常 10+ 列）
        offset = 0
        cm = cat_summary_re.match(tds[0])
        if cm:
            current_cat = {
                "category": cm.group(1).strip(),
                "requiredCredits": float(cm.group(2)),
                "earnedCredits": float(cm.group(3)),
                "courses": [],
            }
            categories.append(current_cat)
            offset = 1

        # 剩余列定位：选课组(可空)、课程编号、课程名称、完成情况、课程性质、课程属性、学分、讲课学时...
        rest = tds[offset:]
        # 找到课程编号列（一般为 6-10 位字母数字，如 2201003 / S0801184）
        code_idx = -1
        for i in range(min(3, len(rest))):
            if re.match(r"^[A-Za-z0-9]{5,12}$", rest[i]):
                code_idx = i
                break
        if code_idx == -1 or code_idx + 5 >= len(rest):
            continue

        group_name = rest[code_idx - 1] if code_idx >= 1 else ""
        code = rest[code_idx]
        name = rest[code_idx + 1]
        status_raw = rest[code_idx + 2]
        nature = rest[code_idx + 3]
        attr = rest[code_idx + 4]
        credits = rest[code_idx + 5]
        if not name or name == "课程名称":
            continue

        if current_cat is None:
            current_cat = {"category": nature or "未分类", "requiredCredits": None, "earnedCredits": None, "courses": []}
            categories.append(current_cat)

        course_rec: dict[str, Any] = {
            "code": code,
            "name": name,
            "completed": status_raw.startswith("已修"),
            "status": status_raw or "未修",
            "nature": nature,
            "attr": attr,
            "credits": credits,
        }
        if group_name:
            course_rec["group"] = group_name
        current_cat["courses"].append(course_rec)

    if not categories:
        raise SchemaChangedError("培养方案及完成情况未解析到任何课程体系", system="jwxt")

    total_courses = sum(len(c["courses"]) for c in categories)
    completed_courses = sum(1 for c in categories for item in c["courses"] if item["completed"])
    return {
        "title": plan_title,
        "categoryCount": len(categories),
        "totalCourses": total_courses,
        "completedCourses": completed_courses,
        "categories": categories,
    }


def parse_study_audit_html(html_text: str) -> dict[str, Any]:
    """解析学习完成情况审核报告（按课程属性 / 按课程性质 / 按课程体系与跨专业对比），保留全部原始表格数据。"""
    clean_html = re.sub(r"<!--.*?-->", "", html_text, flags=re.S)
    tables = re.findall(r"<table[^>]*>(.*?)</table>", clean_html, re.S | re.I)
    if len(tables) < 2:
        raise SchemaChangedError("学习完成情况审核报告缺少预期数据表", system="jwxt")

    title_cells = [clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tables[0], re.S | re.I)]
    report_title = " ".join(c for c in title_cells if c)

    def _extract_rows(table_html: str) -> list[list[str]]:
        out: list[list[str]] = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S | re.I):
            cells = [clean_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S | re.I)]
            if any(cells):
                out.append(cells)
        return out

    # Table 1: 汇总学分表（保留全部原始列与原始行）
    sum_rows = _extract_rows(tables[1])
    sum_cols = sum_rows[0] if sum_rows else []
    summary: list[dict[str, str]] = []
    for row in sum_rows[1:]:
        if len(row) == len(sum_cols):
            summary.append({sum_cols[i]: row[i] for i in range(len(sum_cols))})
        elif row:
            summary.append({(sum_cols[i] if i < len(sum_cols) else f"col_{i}"): row[i] for i in range(len(row))})

    # Table 2: 课程明细表（保留全部分组与原始行，跳过纯空占位行）
    course_cols: list[str] = []
    courses: list[dict[str, str]] = []
    if len(tables) >= 3:
        det_rows = _extract_rows(tables[2])
        if det_rows:
            course_cols = det_rows[0]
            current_group = ""
            for row in det_rows[1:]:
                if len(row) == 1:
                    current_group = row[0]
                    continue
                if len(row) >= len(course_cols):
                    item = {course_cols[i]: row[i] for i in range(len(course_cols))}
                else:
                    item = {(course_cols[i] if i < len(course_cols) else f"col_{i}"): row[i] for i in range(len(row))}
                if current_group:
                    item["分组"] = current_group
                courses.append(item)

    return {
        "reportTitle": report_title,
        "summaryColumns": sum_cols,
        "summaryCount": len(summary),
        "summary": summary,
        "courseColumns": course_cols,
        "courseCount": len(courses),
        "courses": courses,
    }


def parse_audit_compare_index_html(html_text: str) -> dict[str, Any]:
    """解析学习完成情况（体系）入口页：提取本人修读方案 ndzydm 与可选年级/院系列表。"""
    m_nd = re.search(r'name=["\']ndzydm["\'][^>]*value=["\']([^"\']+)["\']', html_text, re.I)
    own_ndzydm = m_nd.group(1).strip() if m_nd else ""

    m_plan = re.search(r"修读方案：\s*</td>\s*<td[^>]*>(.*?)</td>", html_text, re.S | re.I)
    own_plan = clean_cell(m_plan.group(1)) if m_plan else ""

    grades: list[str] = []
    m_nj = re.search(r'<select[^>]*id=["\']nj["\'][^>]*>(.*?)</select>', html_text, re.S | re.I)
    if m_nj:
        for val in re.findall(r'<option[^>]*value=["\']([^"\']+)["\']', m_nj.group(1), re.I):
            if val.strip():
                grades.append(val.strip())

    colleges: list[dict[str, str]] = []
    m_yx = re.search(r'<select[^>]*id=["\']yxdm["\'][^>]*>(.*?)</select>', html_text, re.S | re.I)
    if m_yx:
        for val, lbl in re.findall(r'<option[^>]*value=["\']([^"\']+)["\'][^>]*>(.*?)</option>', m_yx.group(1), re.S | re.I):
            v = val.strip()
            name = clean_cell(lbl)
            if v and name:
                colleges.append({"code": v, "name": name})

    return {"ownPlan": own_plan, "ownMajorId": own_ndzydm, "grades": grades, "colleges": colleges}


def parse_certificates_html(html_text: str, *, mode: str) -> list[dict[str, str]]:
    """解析可信证明类型列表（mode='types'）或历史生成记录（mode='history'）。"""
    rows: list[dict[str, str]] = []
    if mode == "types":
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.S | re.I):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
            if len(tds) < 3:
                continue
            seq = clean_cell(tds[0])
            name = clean_cell(tds[1])
            if not seq.isdigit() or not name:
                continue
            m = re.search(r"manageid=([A-Za-z0-9_-]+)", tds[2])
            rows.append({"index": seq, "name": name, "manageId": m.group(1) if m else ""})
        return rows

    # history
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 6:
            continue
        seq = clean_cell(tds[0])
        if not seq.isdigit():
            continue
        view_m = re.search(r"JsMod\(\s*'([^']+)'", tds[5])
        dl_m = re.search(r"operate\(\s*'([^']+)'", tds[5])
        view_path = view_m.group(1) if view_m else ""
        dl_path = dl_m.group(1) if dl_m else ""
        if dl_path and not dl_path.startswith(JWXT_DEFAULT_PREFIX):
            dl_path = JWXT_DEFAULT_PREFIX + dl_path
        rows.append(
            {
                "index": seq,
                "type": clean_cell(tds[1]),
                "appliedAt": clean_cell(tds[2]),
                "email": clean_cell(tds[3]),
                "sendStatus": clean_cell(tds[4]),
                "previewPath": view_path,
                "downloadPath": dl_path,
            }
        )
    return rows


def parse_all_tables(html_text: str) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    for m in re.finditer(r"<table([^>]*)>(.*?)</table>", html_text, re.S | re.I):
        attrs, inner = m.group(1), m.group(2)
        tid = re.search(r'id=["\']([^"\']+)["\']', attrs)
        head: list[str] = []
        rows: list[list[str]] = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", inner, re.S | re.I):
            ths = re.findall(r"<th[^>]*>(.*?)</th>", tr, re.S | re.I)
            if ths:
                head = [clean_cell(x) for x in ths]
                continue
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
            cells = [clean_cell(x) for x in tds]
            if cells and any(cells):
                rows.append(cells)
        if rows:
            tables.append({"id": tid.group(1) if tid else "", "columns": head, "rows": rows[:80], "rowCount": len(rows)})
    return tables


def visible_text(html_text: str, limit: int = 3500) -> str:
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html_text or "")
    t = re.sub(r"<br\s*/?>|</tr>|</p>|</div>", "\n", t, flags=re.I)
    t = htmllib.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    lines = [ln.strip() for ln in t.split("\n") if ln.strip() and not ln.strip().startswith("Copyright")]
    t = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return t[:limit] + ("\n…（已截断）" if len(t) > limit else "")


def format_schedule_text(
    courses: list[dict[str, Any]],
    weeks: Optional[list[int]] = None,
    *,
    unscheduled: Optional[list[dict[str, str]]] = None,
    remarks: Optional[list[str]] = None,
) -> str:
    lines: list[str] = []
    if weeks:
        lines.append(f"（已筛选第 {','.join(str(w) for w in weeks)} 周）")
    if courses:
        by_day: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for c in courses:
            by_day[int(c["weekday"])].append(c)
        for d in sorted(by_day):
            wd = WEEKDAYS[d - 1] if 1 <= d <= 7 else str(d)
            lines.append(f"周{wd}：")
            for c in sorted(by_day[d], key=lambda x: x["classPeriod"]):
                ws = c.get("classWeek") or []
                if len(ws) > 8:
                    w_txt = f"{ws[0]}-{ws[-1]}周等{len(ws)}周"
                elif ws:
                    w_txt = f"{','.join(str(x) for x in ws)}周"
                else:
                    w_txt = c.get("weekRaw") or "未标周次"
                tail = " ".join(x for x in (c.get("teacherName"), c.get("classroom")) if x)
                lines.append(f"  {c['classPeriod']}  {c['courseName']}  [{w_txt}]  {tail}".rstrip())
    else:
        lines.append("（网格课表中没有匹配的课程）")

    if unscheduled:
        lines.append("未排课 / 集中实践课程：")
        for u in unscheduled:
            name = u.get("课程名称") or ""
            code = u.get("课程编号") or ""
            teacher = u.get("授课教师") or ""
            attr = u.get("课程属性") or ""
            parts = [p for p in (name, f"({code})" if code else "", teacher, attr) if p]
            lines.append("  " + "  ".join(parts))
    if remarks:
        lines.append("课表备注：")
        for rm in remarks:
            lines.append(f"  {rm}")
    return "\n".join(lines)


def validate_safe_jwxt_path(path: str) -> str:
    """严格限制通用只读探测路径：仅允许 /jsxsd/ 站内查询路径，拦截任何写接口与遍历。"""
    p = (path or "").strip()
    if not p.startswith(JWXT_DEFAULT_PREFIX + "/") or p.startswith("//"):
        raise InvalidArgumentError(f"path 必须以 {JWXT_DEFAULT_PREFIX}/ 开头")
    if ".." in p or "\\" in p or re.search(r"[\s\x00-\x1f\x7f]", p) or re.search(r"%2e|%2f|%5c|%00", p, re.I):
        raise InvalidArgumentError("path 含不允许的遍历、空白或转义字符")
    lower = p.lower()
    for bad in FORBIDDEN_PAGE_KEYWORDS:
        if bad in lower:
            raise InvalidArgumentError(f"只读保护：禁止访问含「{bad}」的路径")
    return p


class JwxtAdapter(CampusAdapter):
    """南京林业大学教务系统（jwxt.njfu.edu.cn）只读适配器。"""

    system_id = "jwxt"
    origin = JWXT_ORIGIN
    domain = JWXT_DOMAIN
    service_url = JWXT_SERVICE
    requires_intranet = False

    def __init__(
        self,
        auth: UiaAuthManager,
        *,
        origin: str = JWXT_ORIGIN,
        service_url: str = JWXT_SERVICE,
        opener_factory=None,
    ) -> None:
        super().__init__(auth, origin=origin, service_url=service_url, opener_factory=opener_factory)
        self._prefix: Optional[str] = None
        self._discovered_routes: dict[str, str] = {}

    def is_unauthenticated(self, res: HttpResponse) -> bool:
        if super().is_unauthenticated(res):
            return True
        if "/xsrkxz.htmlx" in (res.url or ""):
            return True
        return bool(_UNAUTH_PAT.search(res.text))

    def _route(self, key: str) -> str:
        if key in self._discovered_routes:
            return self._discovered_routes[key]
        prefix = self._prefix if self._prefix is not None else JWXT_DEFAULT_PREFIX
        return prefix + DEFAULT_REL_ROUTES[key]

    def _raw_request(
        self,
        jar: http.cookiejar.CookieJar,
        path: str,
        *,
        method: str = "GET",
        form_data: Optional[dict[str, str]] = None,
        referer: Optional[str] = None,
    ) -> str:
        res = self.request_raw(
            jar,
            path,
            method=method,
            form_data=form_data,
            referer=referer or self._route("main"),
        )
        text = res.text
        if _JWXT_RATE_LIMIT_PAT.search(text):
            # 教务端已注销本次会话，清除失效的 jwxt 会话 Cookie，避免下次请求继续复用死会话
            for ck in list(jar):
                if JWXT_DOMAIN in (ck.domain or "") and ck.name in ("bzb_jsxsd", "JSESSIONID"):
                    jar.clear(ck.domain, ck.path, ck.name)
            raise RateLimitedError(
                "教务系统提示访问过于频繁（已触发频率保护并注销当前教务会话），请稍候再试",
                http_status=res.status,
                system="jwxt",
                retryable=False,
                hint="教务系统对短时间内连续高频请求会主动限流并注销会话，请等待几秒后再查询（下次会自动重新换票）。",
            )
        return text

    def _detect_and_load_main(self, jar: http.cookiejar.CookieJar) -> tuple[str, list[dict[str, str]]]:
        candidates = (
            ("/jsxsd", "/jsxsd/framework/xsMainV.jsp"),
            ("/jsxsd", "/jsxsd/framework/xsMain.jsp"),
            ("", "/framework/main.jsp"),
        )
        last_err: Optional[Exception] = None
        for prefix, path in candidates:
            try:
                html_text = self._raw_request(jar, path, method="GET", referer=path)
                mods = parse_modules_html(html_text, prefix=prefix)
                if mods:
                    self._prefix = prefix
                    self._discovered_routes["main"] = path
                    return path, mods
            except Exception as e:
                last_err = e
                if isinstance(e, SchemaChangedError):
                    continue
                raise
        if last_err is not None:
            raise last_err
        raise SchemaChangedError("未能从教务主菜单提取到功能链接", system="jwxt")

    def _ensure_prefix(self) -> None:
        if self._prefix is None:
            self._prefix = JWXT_DEFAULT_PREFIX

    @staticmethod
    def _infer_current_semester(today: Optional[datetime.date] = None) -> str:
        d = today or datetime.date.today()
        if d.month >= 8:
            return f"{d.year}-{d.year + 1}-1"
        if d.month <= 1:
            return f"{d.year - 1}-{d.year}-1"
        return f"{d.year - 1}-{d.year}-2"

    def get_calendar(self, *, semester: Optional[str] = None) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            path = self._route("calendar")
            if semester:
                html_text = self._raw_request(jar, path, method="POST", form_data={"xnxq01id": semester}, referer=path)
            else:
                html_text = self._raw_request(jar, path, method="GET")
            data = parse_calendar_html(html_text)
            return self.envelope(**data)

        return self.authenticated(action)

    def get_modules(self) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            main_path, mods = self._detect_and_load_main(jar)
            return self.envelope(mainPath=main_path, detectedPrefix=self._prefix or "/", count=len(mods), modules=mods)

        return self.authenticated(action)

    def get_profile(self) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            html_text = self._raw_request(jar, self._route("profile"), method="GET")
            prof = parse_profile_html(html_text)
            return self.envelope(count=len(prof), profile=prof)

        return self.authenticated(action)

    def get_schedule(
        self,
        *,
        weeks: Optional[list[int]] = None,
        semester: Optional[str] = None,
        fmt: str = "text",
    ) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            path = self._route("schedule")
            if semester:
                html_text = self._raw_request(jar, path, method="POST", form_data={"xnxq01id": semester})
            else:
                html_text = self._raw_request(jar, path, method="GET")
            courses = parse_schedule_html(html_text)
            extras = parse_schedule_extras_html(html_text)
            total = len(courses)
            if weeks:
                want = set(weeks)
                courses = [c for c in courses if any(w in want for w in c.get("classWeek") or [])]
            if fmt == "json":
                extra: dict[str, Any] = {
                    "courses": courses,
                    "unscheduledCourses": extras["unscheduledCourses"],
                    "unscheduledCount": len(extras["unscheduledCourses"]),
                    "remarks": extras["remarks"],
                    "courseRoster": extras["courseRoster"],
                }
            else:
                extra = {
                    "text": format_schedule_text(
                        courses,
                        weeks,
                        unscheduled=extras["unscheduledCourses"],
                        remarks=extras["remarks"],
                    ),
                    "unscheduledCourses": extras["unscheduledCourses"],
                    "unscheduledCount": len(extras["unscheduledCourses"]),
                    "remarks": extras["remarks"],
                }
            return self.envelope(semester=semester or "current", count=len(courses), total=total, **extra)

        return self.authenticated(action)

    def lookup_schedule(
        self,
        *,
        kind: str,
        query: str,
        semester: Optional[str] = None,
        week: Optional[int] = None,
    ) -> dict[str, Any]:
        """统一查询全校班级课表 / 教师课表 / 课程课表。"""
        mapping = {
            "class": ("class_schedule", "class_schedule_query", "skbj", "班级"),
            "teacher": ("teacher_schedule", "teacher_schedule_query", "skjs", "教师"),
            "course": ("course_schedule", "course_schedule_query", "kcmc", "课程"),
        }
        if kind not in mapping:
            raise InvalidArgumentError("kind 仅支持 class / teacher / course")
        ep_key, ref_key, field_name, label = mapping[kind]

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            sem = semester or self._infer_current_semester()
            form = {
                "xnxqh": sem,
                "kbjcmsid": DEFAULT_KBJCMSID,
                "skyx": "",
                "zc1": str(week) if week else "",
                "zc2": str(week) if week else "",
                "skxq1": "",
                "skxq2": "",
                "jc1": "",
                "jc2": "",
                field_name: query.strip(),
            }
            html_text = self._raw_request(jar, self._route(ep_key), method="POST", form_data=form, referer=self._route(ref_key))
            items = parse_timetable_grid(html_text, entity_label=label)
            return self.envelope(kind=kind, query=query.strip(), semester=sem, week=week, count=len(items), items=items[:30])

        return self.authenticated(action)

    def get_classrooms(
        self,
        *,
        week: int,
        semester: Optional[str] = None,
        campus: str = "",
        match: str = "",
        weekday: Optional[int] = None,
        slot: Optional[str] = None,
    ) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            sem = semester or self._infer_current_semester()
            xqid, campus_name = CAMPUS_MAP.get(campus.strip(), (campus.strip() or "1", campus.strip() or "本部"))
            html_text = self._raw_request(
                jar,
                self._route("classrooms"),
                method="POST",
                form_data={
                    "xnxqh": sem,
                    "kbjcmsid": DEFAULT_KBJCMSID,
                    "skyx": "",
                    "xqid": xqid,
                    "jzwid": "",
                    "zc1": str(week),
                    "zc2": str(week),
                    "xq": "1",
                    "xq2": "7",
                    "jc1": "1",
                    "jc2": "12",
                },
                referer=self._route("classrooms_query"),
            )
            rooms = parse_classroom_grid(html_text)
            if match:
                rooms = [r for r in rooms if match in r["classroom"]]
            payload = self.envelope(
                semester=sem,
                week=week,
                campus=campus_name,
                campusId=xqid,
                count=len(rooms),
                items=[
                    {
                        "classroom": r["classroom"],
                        "freeSlots": r["freeSlots"],
                        "busy": [f"周{WEEKDAYS[b['day'] - 1]}/{b['slot']}" for b in r["busy"]],
                    }
                    for r in rooms
                ],
            )
            if weekday and slot:
                free = [
                    r["classroom"]
                    for r in rooms
                    if not any(b["day"] == weekday and b["slot"] == slot for b in r["busy"])
                ]
                payload["query"] = f"第{week}周 周{WEEKDAYS[weekday - 1]} {slot}"
                payload["freeRooms"] = free
                payload["freeCount"] = len(free)
            return payload

        return self.authenticated(action)

    def get_grades(
        self,
        *,
        kind: str = "course",
        semester: str = "",
        course: str = "",
        display_mode: str = "all",
        only_failed: bool = False,
        include_makeup: bool = False,
    ) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            if kind == "course":
                form = {
                    "kksj": semester,
                    "kcxz": "",
                    "kcsx": "",
                    "kcmc": course,
                    "xsfs": display_mode or "all",
                }
                if only_failed:
                    form["zxsbjg"] = "1"
                if include_makeup:
                    form["sfxsbcxq"] = "1"
                html_text = self._raw_request(
                    jar, self._route("grades_list"), method="POST", form_data=form, referer=self._route("grades_query")
                )
                cols, items = parse_datalist_table(html_text, table_id="dataList")
                semesters = sorted({it.get("开课学期", "") for it in items if it.get("开课学期")})
                return self.envelope(kind=kind, count=len(items), columns=cols, semesters=semesters, items=items)

            if kind == "level":
                html_text = self._raw_request(jar, self._route("level_exams"), method="GET")
                cols, items = parse_datalist_table(html_text, table_id="dataList")
                return self.envelope(kind=kind, count=len(items), columns=cols, items=items)

            if kind == "recognition":
                html_text = self._raw_request(jar, self._route("grade_recognition"), method="GET")
                cols, items = parse_datalist_table(html_text, table_id=None)
                return self.envelope(kind=kind, count=len(items), columns=cols, items=items)

            if kind == "policy":
                html_text = self._raw_request(
                    jar,
                    self._route("policy_grades_list"),
                    method="POST",
                    form_data={"xnxqid": semester, "kcxx": course},
                    referer=self._route("policy_grades_query"),
                )
                cols, items = parse_datalist_table(html_text, table_id=None)
                return self.envelope(kind=kind, count=len(items), columns=cols, items=items)

            if kind == "bonus":
                html_text = self._raw_request(jar, self._route("bonus_points"), method="GET")
                if _FEATURE_CLOSED_PAT.search(html_text):
                    return self.envelope(
                        kind=kind,
                        available=False,
                        notice=visible_text(html_text, limit=200),
                        count=0,
                        items=[],
                    )
                cols, items = parse_datalist_table(html_text, table_id=None)
                return self.envelope(kind=kind, available=True, count=len(items), columns=cols, items=items)

            raise InvalidArgumentError("kind 仅支持 course / level / recognition / policy / bonus")

        return self.authenticated(action)

    def get_exams(
        self,
        *,
        kind: str = "schedule",
        semester: Optional[str] = None,
        exam_name: str = "",
        term_type: str = "",
    ) -> dict[str, Any]:
        valid_kinds = ("schedule", "makeup", "defer", "exempt", "retake", "affairs")
        if kind not in valid_kinds:
            raise InvalidArgumentError(f"kind 仅支持 {' / '.join(valid_kinds)}")

        def _fetch_affair(jar: http.cookiejar.CookieJar, affair_kind: str, sem: str) -> dict[str, Any]:
            if affair_kind == "makeup":
                html_text = self._raw_request(jar, self._route("exam_makeup"), method="GET")
            elif affair_kind == "defer":
                html_text = self._raw_request(
                    jar,
                    self._route("exam_defer_list"),
                    method="POST",
                    form_data={"xnxqid": sem},
                    referer=self._route("exam_defer_query"),
                )
            elif affair_kind == "exempt":
                html_text = self._raw_request(
                    jar,
                    self._route("exam_exempt_list"),
                    method="POST",
                    form_data={"xnxqid": sem},
                    referer=self._route("exam_exempt_query"),
                )
            else:  # retake
                html_text = self._raw_request(jar, self._route("exam_retake"), method="GET")
            return parse_exam_affair_html(html_text, kind=affair_kind)

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            sem = semester or self._infer_current_semester()

            if kind in ("makeup", "defer", "exempt", "retake"):
                return self.envelope(semester=sem, **_fetch_affair(jar, kind, sem))

            if kind == "affairs":
                summary: dict[str, Any] = {}
                for idx, ak in enumerate(("makeup", "defer", "exempt", "retake")):
                    if idx > 0:
                        time.sleep(0.6)
                    summary[ak] = _fetch_affair(jar, ak, sem)
                return self.envelope(kind=kind, semester=sem, affairs=summary)

            xqlb = TERM_TYPE_MAP.get(term_type.strip(), "")

            # 1. 先查该学期的全部考试场次（否则 kw0401id 为空永远返回 0 条）
            sess_raw = self._raw_request(
                jar,
                f"{self._route('exams_sessions')}?xnxqid={urllib.parse.quote(sem, safe='')}",
                method="POST",
                form_data={},
                referer=self._route("exams_query"),
            )
            sessions: list[dict[str, str]] = []
            try:
                parsed = json.loads(sess_raw)
            except json.JSONDecodeError as e:
                raise SchemaChangedError(
                    "教务考试批次接口未返回合法 JSON",
                    system="jwxt",
                    detail=sess_raw[:200],
                ) from e
            if isinstance(parsed, list):
                for s in parsed:
                    if isinstance(s, dict) and s.get("kw0401id"):
                        sessions.append({"id": str(s["kw0401id"]), "name": str(s.get("ksmc") or "")})

            targets = sessions
            if exam_name.strip():
                kw = exam_name.strip().lower()
                targets = [s for s in sessions if kw in s["name"].lower()]

            all_items: list[dict[str, str]] = []
            cols: list[str] = []
            for idx, sess in enumerate(targets[:12]):
                # 多批次连续 POST 时放慢节奏，避免触发南林强智教务短窗频率注销
                if idx > 0:
                    time.sleep(_EXAMS_BATCH_INTERVAL_SECONDS)
                html_text = self._raw_request(
                    jar,
                    self._route("exams_list"),
                    method="POST",
                    form_data={"xnxqid": sem, "kw0401id": sess["id"], "xqlb": xqlb},
                    referer=self._route("exams_query"),
                )
                c, items = parse_datalist_table(html_text, table_id="dataList")
                if c and not cols:
                    cols = c
                for it in items:
                    it["考试批次"] = sess["name"]
                    all_items.append(it)

            return self.envelope(
                semester=sem,
                sessionCount=len(sessions),
                sessions=[s["name"] for s in sessions],
                count=len(all_items),
                columns=cols,
                items=all_items,
            )

        return self.authenticated(action)

    def get_plan(
        self,
        *,
        kind: str = "execution",
        semester: Optional[str] = None,
        years: int = 4,
        start_year: Optional[int] = None,
        detail: bool = False,
        grade: str = "",
        college: str = "",
        major: str = "",
        major_id: str = "",
    ) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            if kind == "completion":
                html_text = self._raw_request(jar, self._route("plan_completion"), method="GET")
                parsed = parse_plan_completion_html(html_text)
                return self.envelope(kind=kind, **parsed)

            if kind == "progress":
                html_text = self._raw_request(jar, self._route("plan_progress"), method="GET")
                cols, items = parse_datalist_table(html_text, table_id="dataList")
                return self.envelope(kind=kind, count=len(items), columns=cols, items=items)

            if kind == "audit_attr":
                html_text = self._raw_request(jar, self._route("audit_attr"), method="GET")
                parsed = parse_study_audit_html(html_text)
                return self.envelope(kind=kind, **parsed)

            if kind == "audit_nature":
                html_text = self._raw_request(jar, self._route("audit_nature"), method="GET")
                parsed = parse_study_audit_html(html_text)
                return self.envelope(kind=kind, **parsed)

            if kind in ("audit_system", "audit_compare"):
                idx_path = self._route("audit_system_index")
                idx_html = self._raw_request(jar, idx_path, method="GET")
                meta = parse_audit_compare_index_html(idx_html)

                nj_s = (grade or "").strip()
                col_s = (college or "").strip()
                maj_s = (major or "").strip()
                mid_s = (major_id or "").strip()
                want_compare = kind == "audit_compare" or bool(nj_s or col_s or maj_s or mid_s)

                if not want_compare:
                    if not meta["ownMajorId"]:
                        raise SchemaChangedError("学习完成情况（体系）入口页未找到本人修读方案 ID", system="jwxt")
                    rep_html = self._raw_request(
                        jar,
                        self._route("audit_system_report"),
                        method="POST",
                        form_data={"ndzydm": meta["ownMajorId"], "jx0301zxjhid": ""},
                        referer=idx_path,
                    )
                    parsed = parse_study_audit_html(rep_html)
                    return self.envelope(kind=kind, ownPlan=meta["ownPlan"], **parsed)

                # 跨专业对比：解析院系与目标专业 ID（支持模糊名称或直接传代码/majorId）
                matched_college: Optional[dict[str, str]] = None
                if col_s:
                    matched_college = next(
                        (c for c in meta["colleges"] if c["code"] == col_s or col_s in c["name"]),
                        None,
                    )
                    if not matched_college:
                        return self.envelope(
                            kind=kind,
                            matched=False,
                            ownPlan=meta["ownPlan"],
                            message=f"未匹配到院系「{col_s}」，请从 colleges 中选择",
                            grades=meta["grades"],
                            colleges=meta["colleges"],
                        )

                # 若未提供年级或院系且未直接传 majorId，返回完整可选年级与院系列表
                if not mid_s and (not nj_s or not matched_college):
                    return self.envelope(
                        kind=kind,
                        matched=False,
                        ownPlan=meta["ownPlan"],
                        message="跨专业对比需提供 grade（年级）与 college（院系名称或代码），可再指定 major（专业名）或先查询该院系专业列表",
                        grades=meta["grades"],
                        colleges=meta["colleges"],
                    )

                majors_list: list[dict[str, Any]] = []
                if nj_s and matched_college:
                    raw_maj = self._raw_request(
                        jar,
                        self._route("audit_load_majors"),
                        method="POST",
                        form_data={"nj": nj_s, "yxdm": matched_college["code"]},
                        referer=idx_path,
                    )
                    try:
                        maj_data = json.loads(raw_maj)
                    except json.JSONDecodeError as e:
                        raise SchemaChangedError("跨专业对比专业列表接口未返回 JSON", system="jwxt") from e
                    if isinstance(maj_data, list):
                        majors_list = [
                            {
                                "majorId": str(m.get("jx01ndid") or ""),
                                "majorCode": str(m.get("zyh") or ""),
                                "majorName": str(m.get("zy_mc") or ""),
                                "grade": str(m.get("ksnd") or nj_s),
                                "collegeCode": str(m.get("xx0301id") or matched_college["code"]),
                            }
                            for m in maj_data
                            if isinstance(m, dict)
                        ]

                target_major: Optional[dict[str, Any]] = None
                if mid_s:
                    target_major = next((m for m in majors_list if m["majorId"] == mid_s), {"majorId": mid_s, "majorName": maj_s or mid_s})
                elif maj_s:
                    exact = [m for m in majors_list if m["majorName"] == maj_s]
                    fuzzy = [m for m in majors_list if maj_s in m["majorName"] or m["majorCode"] == maj_s]
                    hits = exact or fuzzy
                    if len(hits) == 1:
                        target_major = hits[0]
                    elif len(hits) > 1:
                        return self.envelope(
                            kind=kind,
                            matched=False,
                            ownPlan=meta["ownPlan"],
                            grade=nj_s,
                            college=matched_college,
                            message=f"关键词「{maj_s}」匹配到多个专业，请指定更准确的专业名称或 majorId",
                            majors=hits,
                        )
                    else:
                        return self.envelope(
                            kind=kind,
                            matched=False,
                            ownPlan=meta["ownPlan"],
                            grade=nj_s,
                            college=matched_college,
                            message=f"未在该院系找到专业「{maj_s}」，请从 majors 中选择",
                            majors=majors_list,
                        )
                else:
                    return self.envelope(
                        kind=kind,
                        matched=False,
                        ownPlan=meta["ownPlan"],
                        grade=nj_s,
                        college=matched_college,
                        majors=majors_list,
                        message="已列出该年级院系下全部专业，请传入 major 或 majorId 获取跨专业修读对比报告",
                    )

                rep_html = self._raw_request(
                    jar,
                    self._route("audit_system_report"),
                    method="POST",
                    form_data={
                        "nj": nj_s,
                        "yxdm": matched_college["code"] if matched_college else "",
                        "tzydm": target_major["majorId"],
                    },
                    referer=idx_path,
                )
                parsed = parse_study_audit_html(rep_html)
                return self.envelope(
                    kind=kind,
                    matched=True,
                    ownPlan=meta["ownPlan"],
                    comparedTarget={
                        "grade": nj_s,
                        "college": matched_college,
                        "major": target_major,
                    },
                    **parsed,
                )

            if kind == "academic_warning":
                main_html = self._raw_request(jar, self._route("main"), method="GET")
                meta = parse_academic_warning_main_html(main_html)
                details: list[dict[str, Any]] = []
                for idx, wid in enumerate(meta["warningIds"][:10]):
                    if idx > 0:
                        time.sleep(0.5)
                    det_html = self._raw_request(
                        jar,
                        f"{self._route('academic_warning_detail')}?xjyj04id={urllib.parse.quote(wid, safe='')}",
                        method="GET",
                        referer=self._route("main"),
                    )
                    if _FEATURE_CLOSED_PAT.search(det_html):
                        details.append({"warningId": wid, "available": False, "notice": visible_text(det_html, limit=200)})
                        continue
                    cols, items = [], []
                    if "<th" in det_html.lower():
                        try:
                            cols, items = parse_datalist_table(det_html, table_id=None)
                        except SchemaChangedError:
                            pass
                    details.append(
                        {
                            "warningId": wid,
                            "available": True,
                            "columns": cols,
                            "count": len(items),
                            "items": items,
                            "text": visible_text(det_html, limit=1500) if not items else "",
                        }
                    )
                return self.envelope(
                    kind=kind,
                    hasWarning=meta["hasWarning"],
                    warningIds=meta["warningIds"],
                    notices=meta["notices"],
                    details=details,
                    message="当前无学业预警通知" if not meta["hasWarning"] else f"发现 {len(meta['warningIds']) or len(meta['notices'])} 条学业预警信息",
                )

            if kind != "execution":
                raise InvalidArgumentError(
                    "kind 仅支持 execution / completion / progress / audit_attr / audit_nature / audit_system / audit_compare / academic_warning"
                )

            html_text = self._raw_request(
                jar,
                self._route("plan_list"),
                method="POST",
                form_data={"xnxq": semester or "", "kctxs": "", "kcsx": "", "kctx": ""},
                referer=self._route("plan_query"),
            )
            _, items = parse_datalist_table(html_text, table_id="dataList")

            by_sem: dict[str, list[dict[str, str]]] = defaultdict(list)
            for it in items:
                sem_val = (it.get("开课学期") or "").strip() or "未标注学期"
                if semester and sem_val != semester:
                    continue
                if start_year and sem_val[:4].isdigit():
                    y = int(sem_val[:4])
                    if y < start_year or y >= start_year + years:
                        continue
                by_sem[sem_val].append(it)

            terms: list[dict[str, Any]] = []
            total_courses = 0
            total_credits = 0.0
            for sem_key in sorted(by_sem):
                sem_items = by_sem[sem_key]
                credits = 0.0
                for it in sem_items:
                    try:
                        credits += float(it.get("学分") or 0)
                    except ValueError:
                        pass
                courses = [
                    {
                        "code": it.get("课程编号", ""),
                        "name": it.get("课程名称", ""),
                        "credits": it.get("学分", ""),
                        "hours": it.get("总学时", ""),
                        "exam": it.get("考核方式", ""),
                        "dept": it.get("开课单位", ""),
                        "attr": it.get("课程属性", ""),
                        "nature": it.get("课程性质", ""),
                    }
                    if detail
                    else {"name": it.get("课程名称", ""), "credits": it.get("学分", "")}
                    for it in sem_items
                ]
                total_courses += len(sem_items)
                total_credits += credits
                terms.append({"semester": sem_key, "count": len(sem_items), "credits": round(credits, 1), "courses": courses})

            return self.envelope(kind=kind, totalCourses=total_courses, totalCredits=round(total_credits, 1), terms=terms)

        return self.authenticated(action)

    def get_selection(self, *, kind: str = "result", semester: Optional[str] = None) -> dict[str, Any]:
        if kind not in ("result", "preselect"):
            raise InvalidArgumentError("kind 仅支持 result / preselect")

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            sem = semester or self._infer_current_semester()
            ep = self._route("selected_list" if kind == "result" else "preselect_list")
            ref = self._route("selected_query" if kind == "result" else "preselect_query")
            html_text = self._raw_request(jar, ep, method="POST", form_data={"xnxqid": sem}, referer=ref)
            cols, items = parse_datalist_table(html_text, table_id=None)
            return self.envelope(kind=kind, semester=sem, count=len(items), columns=cols, items=items)

        return self.authenticated(action)

    def get_certificates(self, *, mode: str = "history") -> dict[str, Any]:
        if mode not in ("types", "history"):
            raise InvalidArgumentError("mode 仅支持 types / history")

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_prefix()
            ep = self._route("cert_types" if mode == "types" else "cert_history")
            html_text = self._raw_request(jar, ep, method="GET")
            items = parse_certificates_html(html_text, mode=mode)
            return self.envelope(mode=mode, count=len(items), items=items)

        return self.authenticated(action)

    def fetch_readonly_page(self, *, path: str) -> dict[str, Any]:
        safe_path = validate_safe_jwxt_path(path)

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            html_text = self._raw_request(jar, safe_path, method="GET")
            title_m = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.S | re.I)
            return self.envelope(
                path=safe_path,
                title=clean_cell(title_m.group(1)) if title_m else "",
                tables=parse_all_tables(html_text),
                links=parse_modules_html(html_text)[:80],
                text=visible_text(html_text),
            )

        return self.authenticated(action)
