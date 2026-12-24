"""超星泛雅 / 水杉一体化教学云平台适配器（njfu.fanya.chaoxing.com / mooc2-ans.chaoxing.com）。"""

from __future__ import annotations

import gzip
import html as htmllib
import http.cookiejar
import json
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from .base import CampusAdapter

CHAOXING_SSO_URL = "https://fysso.chaoxing.com/cassso/tonjfu?refer=https://njfu.fanya.chaoxing.com/portal"
CHAOXING_ORIGIN = "https://njfu.fanya.chaoxing.com"
CHAOXING_DOMAIN = "chaoxing.com"


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def _clean_text(raw: str) -> str:
    t = htmllib.unescape(re.sub(r"<[^>]+>", " ", raw or "")).replace("\xa0", " ")
    return re.sub(r"\s+", " ", t).strip()


def parse_chaoxing_courses_html(html_text: str) -> list[dict[str, Any]]:
    """解析 /mooc2-ans/visit/courselistdata 返回的课程卡片 HTML。"""
    courses: list[dict[str, Any]] = []
    # 每门课是一个 <div class="course clearfix ..."> 或 <li class="course ...">（排除 course-cover / course-info / course-list）
    blocks = re.split(r'<(?:div|li)[^>]*class="[^"]*(?<!-)\bcourse\b(?!-)[^"]*"[^>]*>', html_text or "")
    for blk in blocks[1:]:
        m_href = re.search(
            r'href="(https?://[^"]*(?:stucoursemiddle|mycourse/stu)[^"]*)"',
            blk,
            re.I,
        )
        if not m_href:
            continue
        url = htmllib.unescape(m_href.group(1))
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        cid = (qs.get("courseid") or qs.get("courseId") or [""])[0]
        clid = (qs.get("clazzid") or qs.get("clazzId") or qs.get("classId") or [""])[0]
        cpi = (qs.get("cpi") or [""])[0]

        m_name = re.search(r'class="[^"]*course-name[^"]*"[^>]*title="([^"]+)"', blk)
        if not m_name:
            m_name = re.search(r'class="[^"]*course-name[^"]*"[^>]*>(.*?)</span>', blk, re.S)
        name = _clean_text(m_name.group(1)) if m_name else ""

        m_teacher = re.search(r'class="[^"]*color3[^"]*"[^>]*title="([^"]+)"', blk)
        if not m_teacher:
            m_teacher = re.search(r'class="[^"]*color3[^"]*"[^>]*>(.*?)</p>', blk, re.S)
        teacher = _clean_text(m_teacher.group(1)) if m_teacher else ""

        m_school = re.search(r'class="[^"]*color2[^"]*"[^>]*title="([^"]+)"', blk)
        school = _clean_text(m_school.group(1)) if m_school else ""

        m_time = re.search(r"开课时间[：:]\s*([^<\n]+)", blk)
        period = _clean_text(m_time.group(1)) if m_time else ""

        is_ended = "已结课" in blk or "not-open-tip" in blk
        courses.append(
            {
                "courseId": cid,
                "classId": clid,
                "cpi": cpi,
                "name": name,
                "teacher": teacher,
                "school": school,
                "period": period,
                "ended": is_ended,
                "courseUrl": url,
            }
        )
    return courses


def parse_chaoxing_works_html(html_text: str) -> list[dict[str, Any]]:
    """解析 /mooc2/work/list 返回的课程作业列表 HTML。"""
    works: list[dict[str, Any]] = []
    for m in re.finditer(r'<li[^>]*onclick="goTask\(this\);?"[^>]*>(.*?)</li>', html_text or "", re.S | re.I):
        tag_head = m.group(0)[: m.group(0).find(">") + 1]
        inner = m.group(1)
        m_data = re.search(r'data="([^"]+)"', tag_head)
        task_url = htmllib.unescape(m_data.group(1)) if m_data else ""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(task_url).query) if task_url else {}
        work_id = (qs.get("workId") or qs.get("workid") or [""])[0]

        m_title = re.search(r'class="[^"]*overHidden2[^"]*"[^>]*>(.*?)</p>', inner, re.S)
        title = _clean_text(m_title.group(1)) if m_title else ""
        m_status = re.search(r'class="[^"]*status[^"]*"[^>]*>(.*?)</p>', inner, re.S)
        status = _clean_text(m_status.group(1)) if m_status else ""
        m_time = re.search(r'class="[^"]*time[^"]*"[^>]*>(.*?)</div>', inner, re.S)
        time_tip = _clean_text(m_time.group(1)) if m_time else ""
        m_score = re.search(r'class="[^"]*score[^"]*"[^>]*>(.*?)</(?:p|span|div)>', inner, re.S)
        score = _clean_text(m_score.group(1)) if m_score else ""

        works.append(
            {
                "workId": work_id,
                "title": title,
                "status": status,
                "pending": any(k in status for k in ("未交", "待做", "待完成", "重做", "进行中")),
                "deadlineTip": time_tip,
                "score": score,
            }
        )
    return works


def parse_chaoxing_exams_html(html_text: str) -> list[dict[str, Any]]:
    """解析 /exam-ans/mooc2/exam/exam-list 返回的课程考试列表 HTML。"""
    exams: list[dict[str, Any]] = []
    for m in re.finditer(r'<li[^>]*class="[^"]*exam[^"]*"[^>]*>(.*?)</li>|<li[^>]*onclick="[^"]*exam[^"]*"[^>]*>(.*?)</li>', html_text or "", re.S | re.I):
        inner = m.group(1) or m.group(2) or ""
        m_title = re.search(r'class="[^"]*overHidden2[^"]*"[^>]*>(.*?)</(?:p|span|div)>', inner, re.S)
        title = _clean_text(m_title.group(1)) if m_title else ""
        if not title:
            continue
        m_status = re.search(r'class="[^"]*status[^"]*"[^>]*>(.*?)</(?:p|span|div)>', inner, re.S)
        status = _clean_text(m_status.group(1)) if m_status else ""
        m_time = re.search(r'class="[^"]*time[^"]*"[^>]*>(.*?)</(?:p|span|div)>', inner, re.S)
        time_tip = _clean_text(m_time.group(1)) if m_time else ""
        exams.append({"title": title, "status": status, "timeTip": time_tip})
    return exams


def parse_chaoxing_notices_payload(payload: Any) -> list[dict[str, Any]]:
    """解析 notice.chaoxing.com/pc/notice/getNoticeList 返回的学习通知。"""
    if not isinstance(payload, dict):
        return []
    nobj = payload.get("notices") if isinstance(payload.get("notices"), dict) else {}
    raw_list = nobj.get("list") if isinstance(nobj.get("list"), list) else []
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "id": str(item.get("idCode") or item.get("uuid") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "content": str(item.get("content") or "").replace("\r", "\n").strip(),
                "sender": str(item.get("createrName") or "").strip(),
                "sendTime": str(item.get("sendTime") or "").strip(),
                "unread": not bool(item.get("isread")),
            }
        )
    return out


class ChaoxingAdapter(CampusAdapter):
    """南京林业大学超星泛雅 / 水杉一体化教学云平台只读适配器。"""

    system_id = "chaoxing"
    origin = CHAOXING_ORIGIN
    domain = CHAOXING_DOMAIN
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, opener_factory=None) -> None:
        super().__init__(auth, origin=CHAOXING_ORIGIN, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._sso_at: float = 0.0

    def _ensure_sso(self, jar: http.cookiejar.CookieJar) -> None:
        has_uid = any(c.name == "UID" and "chaoxing.com" in c.domain for c in jar)
        if has_uid and (time.time() - self._sso_at) < 1200.0:
            return
        op = self._opener_factory(jar, follow_redirects=True)
        res = fetch_url(op, CHAOXING_SSO_URL, timeout=HTTP_TIMEOUT, system="chaoxing", check_maintenance=False)
        if "uia.njfu.edu.cn/authserver/login" in res.url or 'id="fm1"' in res.text:
            raise AuthExpiredError("超星泛雅统一身份认证会话失效", system="chaoxing")
        if not any(c.name == "UID" and "chaoxing.com" in c.domain for c in jar):
            raise AuthExpiredError("超星泛雅单点登录未写入会话 Cookie", system="chaoxing")
        self._sso_at = time.time()

    def _fetch_courses(self, jar: http.cookiejar.CookieJar, *, course_type: str = "1") -> list[dict[str, Any]]:
        self._ensure_sso(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        req = urllib.request.Request(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata",
            data=urllib.parse.urlencode(
                {
                    "courseType": course_type,
                    "courseFolderId": "0",
                    "baseEducation": "0",
                    "superstarClass": "",
                    "courseFolderSize": "0",
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Referer": "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/interaction",
                "X-Requested-With": "XMLHttpRequest",
            },
            method="POST",
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="chaoxing", check_maintenance=False)
        body_text = _decode_body(res.body)
        if "passport2" in res.url or "<title>用户登录</title>" in body_text:
            self._sso_at = 0.0
            raise AuthExpiredError("超星泛雅课程页会话已过期", system="chaoxing")
        return parse_chaoxing_courses_html(body_text)

    def _fetch_course_detail(
        self,
        jar: http.cookiejar.CookieJar,
        course: dict[str, Any],
        *,
        include_exams: bool = True,
    ) -> dict[str, Any]:
        op = self._opener_factory(jar, follow_redirects=True)
        rm = fetch_url(op, course["courseUrl"], timeout=HTTP_TIMEOUT, system="chaoxing", check_maintenance=False)
        mt = _decode_body(rm.body)
        em = dict(re.findall(r'id="(courseid|clazzid|cpi|enc|workEnc|examEnc)"[^>]*value="([^"]*)"', mt))
        cid = em.get("courseid") or course["courseId"]
        clid = em.get("clazzid") or course["classId"]
        cpi = em.get("cpi") or course["cpi"]
        wenc = em.get("workEnc") or em.get("enc") or ""
        eenc = em.get("examEnc") or em.get("enc") or ""

        works: list[dict[str, Any]] = []
        if cid and clid and wenc:
            time.sleep(0.2)
            wu = f"https://mooc1.chaoxing.com/mooc2/work/list?courseId={cid}&classId={clid}&cpi={cpi}&ut=s&enc={wenc}"
            rw = fetch_url(op, wu, timeout=HTTP_TIMEOUT, system="chaoxing", check_maintenance=False)
            works = parse_chaoxing_works_html(_decode_body(rw.body))

        exams: list[dict[str, Any]] = []
        if include_exams and cid and clid and eenc:
            time.sleep(0.2)
            eu = f"https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list?courseId={cid}&classId={clid}&cpi={cpi}&ut=s&enc={eenc}"
            re_ = fetch_url(op, eu, timeout=HTTP_TIMEOUT, system="chaoxing", check_maintenance=False)
            exams = parse_chaoxing_exams_html(_decode_body(re_.body))

        return {
            **course,
            "workCount": len(works),
            "pendingWorkCount": sum(1 for w in works if w["pending"]),
            "works": works,
            "examCount": len(exams),
            "exams": exams,
        }

    def query(
        self,
        *,
        scope: str = "courses",
        course_name: str = "",
        course_id: str = "",
        include_ended: bool = False,
        only_pending: bool = False,
        limit: int = 20,
    ) -> dict[str, Any]:
        """只读查询超星泛雅/水杉一体化：courses=课程列表 / works=课程作业与考试 / notices=学习通知。"""
        valid = ("courses", "works", "notices")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 courses / works / notices")

        lim = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_sso(jar)
            op = self._opener_factory(jar, follow_redirects=True)

            if scope == "notices":
                rn = fetch_url(
                    op,
                    f"https://notice.chaoxing.com/pc/notice/getNoticeList?type=2&page=1&pageSize={lim}",
                    timeout=HTTP_TIMEOUT,
                    system="chaoxing",
                    check_maintenance=False,
                )
                try:
                    nd = json.loads(_decode_body(rn.body))
                except json.JSONDecodeError as e:
                    raise SchemaChangedError("超星通知接口未返回合法 JSON", system="chaoxing") from e
                items = parse_chaoxing_notices_payload(nd)
                return self.envelope(scope="notices", count=len(items), items=items)

            courses = self._fetch_courses(jar)
            if not include_ended:
                active = [c for c in courses if not c["ended"]]
                if active:
                    courses = active

            kw = (course_name or "").strip().lower()
            cid_f = (course_id or "").strip()
            if cid_f:
                courses = [c for c in courses if c["courseId"] == cid_f]
            elif kw:
                courses = [c for c in courses if kw in c["name"].lower() or kw in c["teacher"].lower()]

            if scope == "courses":
                return self.envelope(scope="courses", count=len(courses), courses=courses[:lim])

            # scope == "works": 为防一次拉取过多页面，未筛选课程时最多检查前 8 门在修课程
            targets = courses[: (lim if (kw or cid_f) else min(8, lim))]
            detailed: list[dict[str, Any]] = []
            pending_all: list[dict[str, Any]] = []
            for idx, c in enumerate(targets):
                if idx > 0:
                    time.sleep(0.25)
                det = self._fetch_course_detail(jar, c, include_exams=True)
                if only_pending:
                    det["works"] = [w for w in det["works"] if w["pending"]]
                    det["workCount"] = len(det["works"])
                for w in det["works"]:
                    if w["pending"]:
                        pending_all.append({"courseName": c["name"], "courseId": c["courseId"], **w})
                detailed.append(det)

            return self.envelope(
                scope="works",
                checkedCourses=len(detailed),
                totalMatchedCourses=len(courses),
                pendingCount=len(pending_all),
                pendingWorks=pending_all,
                courses=detailed,
            )

        return self.authenticated(action)
