"""南京林业大学官方教师主页公开检索适配器（teacher.njfu.edu.cn，无需登录）。"""

from __future__ import annotations

import gzip
import html as htmllib
import json
import re
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..errors import InvalidArgumentError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, build_opener, fetch_url
from .base import utc_local_now_iso

TEACHER_ORIGIN = "https://teacher.njfu.edu.cn"
TEACHER_QUERY_URL = f"{TEACHER_ORIGIN}/_wp3services/generalQuery?queryObj=teacherHome"

_RETURN_INFOS = json.dumps(
    [
        {"field": "title", "name": "title"},
        {"field": "cnUrl", "name": "cnUrl"},
        {"field": "degree", "name": "degree"},
        {"field": "career", "name": "career"},
        {"field": "department", "name": "department"},
        {"field": "organization", "name": "organization"},
        {"field": "post", "name": "post"},
        {"field": "exField1", "name": "exField1"},
        {"field": "exField5", "name": "exField5"},
        {"field": "exField6", "name": "exField6"},
        {"field": "visitCount", "name": "visitCount"},
    ],
    ensure_ascii=False,
)


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def _clean_text(raw: str) -> str:
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw or "")
    t = re.sub(r"<br\s*/?>|</tr>|</p>|</div>|</li>|</h[1-6]>", "\n", t, flags=re.I)
    t = htmllib.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
    return "\n".join(lines)


def _normalize_teacher_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith("http://teacher.njfu.edu.cn/"):
        return "https://" + u[len("http://") :]
    if u.startswith("https://teacher.njfu.edu.cn/"):
        return u
    if u.startswith("/"):
        return TEACHER_ORIGIN + u
    return ""


def parse_teacher_search_payload(payload: Any) -> dict[str, Any]:
    """解析 teacherHome generalQuery 返回的教师检索结果。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise SchemaChangedError("教师主页检索接口返回异常格式", system="teacher")
    items: list[dict[str, Any]] = []
    for r in payload["data"]:
        if not isinstance(r, dict):
            continue
        items.append(
            {
                "name": str(r.get("title") or "").strip(),
                "title": str(r.get("career") or "").strip(),
                "degree": str(r.get("degree") or "").strip(),
                "department": str(r.get("department") or r.get("exField1") or "").strip(),
                "organization": str(r.get("organization") or "").strip(),
                "post": str(r.get("post") or "").strip(),
                "disciplines": str(r.get("exField6") or "").strip(),
                "visitCount": int(r.get("visitCount") or 0),
                "profileUrl": _normalize_teacher_url(str(r.get("cnUrl") or "")),
            }
        )
    return {
        "total": int(payload.get("total") or len(items)),
        "count": len(items),
        "items": items,
    }


def _sanitize_section_html(raw_html: str) -> str:
    """清洗教师主页富文本块：保留段落、列表、表格、加粗与链接，剥离固定深色内联样式以便客户端自适应浅色/深色模式。"""
    h = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", "", raw_html or "")
    h = re.sub(r'(?i)\s+style=["\'][^"\']*["\']', "", h)
    h = re.sub(r'(?i)\s+class=["\'][^"\']*["\']', "", h)
    h = re.sub(r'(?i)(src|href)=["\'](/[^"\']+)["\']', rf'\1="{TEACHER_ORIGIN}\2"', h)
    h = re.sub(r"(?is)<span>\s*</span>|<p>\s*</p>|<div>\s*</div>", "", h)
    return h.strip()


def parse_teacher_profile_html(html_text: str, *, profile_url: str = "") -> dict[str, Any]:
    """解析教师个人主页公开正文（头像、基本属性、电子邮件、结构化章节与清洗后的 HTML 富文本）。"""
    src_html = html_text or ""
    name_m = re.search(r'class=["\'][^"\']*wzbox[^"\']*["\'][^>]*>(.*?)</div>\s*</div>', src_html, re.S | re.I)
    if not name_m:
        name_m = re.search(r'class=["\'][^"\']*t_name[^"\']*["\'][^>]*>(.*?)</div>', src_html, re.S | re.I)
    name = _clean_text(name_m.group(1)).splitlines()[0] if name_m and _clean_text(name_m.group(1)) else ""

    title_m = re.search(r'class=["\'][^"\']*zct[^"\']*["\'][^>]*>(.*?)</div>', src_html, re.S | re.I)
    academic_title = _clean_text(title_m.group(1)) if title_m else ""

    tutor_m = re.search(r'class=["\'][^"\']*news_text\s+p1[^"\']*["\'][^>]*>(.*?)</p>', src_html, re.S | re.I)
    tutor_role = _clean_text(tutor_m.group(1)) if tutor_m else ""

    avatar_url = ""
    img_m = re.search(r'class=["\'][^"\']*imgbox[^"\']*["\'][^>]*>.*?<img[^>]+src=["\']([^"\']+)["\']', src_html, re.S | re.I)
    if img_m:
        raw_src = img_m.group(1).strip()
        if raw_src.startswith("http://") or raw_src.startswith("https://"):
            avatar_url = raw_src.replace("http://teacher.njfu.edu.cn/", "https://teacher.njfu.edu.cn/")
        elif raw_src.startswith("/"):
            avatar_url = TEACHER_ORIGIN + raw_src

    # 提取右侧各结构化栏目（个人简介 / 研究方向 / 教学情况 / 科研项目 / 研究成果 / 获奖情况 等）
    sections: list[dict[str, str]] = []
    sec_pattern = re.compile(
        r'<div[^>]*class=["\'][^"\']*post1[^"\']*["\'][^>]*>\s*'
        r'<div[^>]*class=["\'][^"\']*tt[^"\']*["\'][^>]*>.*?<span[^>]*class=["\'][^"\']*title[^"\']*["\'][^>]*>(.*?)</span>.*?</div>\s*'
        r'<div[^>]*class=["\'][^"\']*con[^"\']*["\'][^>]*>(.*?)</div>\s*</div>',
        re.S | re.I,
    )
    # 由于 con 内部可能嵌套 cont div，改用按 post1 分块精准提取
    post_blocks = re.split(r'(?=<div[^>]*class=["\'][^"\']*post\s+post1\b)', src_html, flags=re.I)
    for blk in post_blocks[1:]:
        t_m = re.search(r'<span[^>]*class=["\'][^"\']*title[^"\']*["\'][^>]*>(.*?)</span>', blk, re.S | re.I)
        c_m = re.search(r'<div[^>]*class=["\'][^"\']*\bcon\b[^"\']*["\'][^>]*>(.*)', blk, re.S | re.I)
        if not t_m or not c_m:
            continue
        sec_title = _clean_text(t_m.group(1))
        raw_con = c_m.group(1)
        # 截断到页脚或下一个外层闭合前
        foot_m = re.search(r'<div[^>]*class=["\'][^"\']*(?:footer|foot|wrapper\s+foot)', raw_con, re.I)
        if foot_m:
            raw_con = raw_con[: foot_m.start()]
        sec_text = _clean_text(raw_con)
        sec_html = _sanitize_section_html(raw_con)
        if sec_title and sec_text:
            sections.append({"title": sec_title, "text": sec_text[:4000], "html": sec_html[:8000]})

    text = _clean_text(src_html)
    # 去掉页眉导航与页脚版权噪声
    m_end = re.search(r"(?:本科生招生\s*\n\s*研究生招生|地址：江苏省南京市龙蟠路159号|总访问量)", text)
    if m_end:
        text = text[: m_end.start()].strip()
    m_start = re.search(r"最新更新\s*\n", text)
    if m_start:
        text = text[m_start.end() :].strip()
    if not name and text:
        first_line = text.splitlines()[0].strip()
        if 1 <= len(first_line) <= 20:
            name = first_line

    email_m = re.search(r"电子邮件[：:]\s*([^\s\n]+@[^\s\n]+)", text)
    dept_m = re.search(r"所在单位[：:]\s*([^\n]+)", text)
    major_m = re.search(r"招生专业[：:]\s*([^\n]+)", text)
    updated_m = re.search(r"最后更新时间[：:]\s*([0-9/\-]+)", text)

    combined_html = ""
    if sections:
        combined_html = "\n".join(f"<section><h3>{htmllib.escape(s['title'])}</h3>{s['html']}</section>" for s in sections)

    return {
        "profileUrl": profile_url,
        "name": name,
        "title": academic_title,
        "tutorRole": tutor_role,
        "avatarUrl": avatar_url,
        "department": dept_m.group(1).strip() if dept_m else "",
        "admissionsMajor": major_m.group(1).strip() if major_m else "",
        "email": email_m.group(1).strip() if email_m else "",
        "lastUpdated": updated_m.group(1).strip() if updated_m else "",
        "sections": sections,
        "htmlContent": combined_html[:24000],
        "content": text[:6000],
    }


class TeacherAdapter:
    """南京林业大学官方教师主页公开检索适配器（无需校园账号登录）。"""

    system_id = "teacher"

    def __init__(self, *, opener_factory=None) -> None:
        self._opener_factory = opener_factory or build_opener

    @staticmethod
    def _envelope(**fields: Any) -> dict[str, Any]:
        return {"ok": True, "source": "teacher", "fetchedAt": utc_local_now_iso(), **fields}

    def search_teachers(
        self,
        *,
        name: str = "",
        department: str = "",
        discipline: str = "",
        title: str = "",
        profile_url: str = "",
        page: int = 1,
        limit: int = 16,
    ) -> dict[str, Any]:
        """按姓名/学院/学科/职称检索官方教师主页，或传入 profileUrl 直接读取某位教师完整公开简介。"""
        op = self._opener_factory(None, follow_redirects=True)

        purl = (profile_url or "").strip()
        if purl:
            norm = _normalize_teacher_url(purl)
            if not norm:
                raise InvalidArgumentError("profileUrl 必须属于 teacher.njfu.edu.cn 站内地址")
            res = fetch_url(op, norm, timeout=HTTP_TIMEOUT, system="teacher", check_maintenance=False)
            profile = parse_teacher_profile_html(_decode_body(res.body), profile_url=norm)
            return self._envelope(mode="profile", **profile)

        conds: list[dict[str, str]] = [
            {"field": "language", "value": "1", "judge": "="},
            {"field": "published", "value": "1", "judge": "="},
        ]
        if (name or "").strip():
            conds.append({"field": "title", "value": name.strip(), "judge": "like"})
        if (department or "").strip():
            conds.append({"field": "department", "value": department.strip(), "judge": "like"})
        if (discipline or "").strip():
            conds.append({"field": "exField6", "value": discipline.strip(), "judge": "like"})
        if (title or "").strip():
            conds.append({"field": "career", "value": title.strip(), "judge": "like"})

        pg = max(1, int(page or 1))
        rows = max(1, min(int(limit or 16), 50))
        form_body = urllib.parse.urlencode(
            {
                "pageIndex": str(pg),
                "rows": str(rows),
                "conditions": json.dumps(conds, ensure_ascii=False),
                "returnInfos": _RETURN_INFOS,
                "articleType": "1",
                "level": "0",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            TEACHER_QUERY_URL,
            data=form_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                "Referer": f"{TEACHER_ORIGIN}/jsjs/list.htm",
                "Accept": "application/json, text/javascript, */*",
            },
            method="POST",
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="teacher", check_maintenance=False)
        try:
            data = json.loads(_decode_body(res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("教师主页检索未返回合法 JSON", system="teacher", detail=res.text[:200]) from e
        parsed = parse_teacher_search_payload(data)
        return self._envelope(mode="search", page=pg, limit=rows, **parsed)
