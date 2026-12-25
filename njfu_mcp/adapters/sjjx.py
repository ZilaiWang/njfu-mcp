"""南京林业大学实践教学综合管理平台适配器（sjjx.njfu.edu.cn / kyxl.njfu.edu.cn）。"""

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

SJJX_ORIGIN = "https://sjjx.njfu.edu.cn"
SJJX_CAS_LOGIN = f"{SJJX_ORIGIN}/pt/UnifiedAuth/CAS2Login"
SJJX_HOME_URL = f"{SJJX_ORIGIN}/pt/System/Home/Index"
SJJX_PLATFORMS_URL = f"{SJJX_ORIGIN}/pt/System/Platform/GetEffectivePlatformList"
KYXL_ORIGIN = "https://kyxl.njfu.edu.cn"
XKJS_ORIGIN = f"{SJJX_ORIGIN}/js"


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


def parse_kyxl_grid_html(html_text: str) -> list[dict[str, Any]]:
    """解析 kyxl.njfu.edu.cn（大创系统）ASP.NET GridView HTML 表格。"""
    tables = re.findall(r"<table[^>]*>.*?</table>", html_text or "", re.S | re.I)
    for tb in tables:
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tb, re.S | re.I)
        if len(rows) < 2:
            continue
        headers = [_clean_text(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", rows[0], re.S | re.I)]
        headers = [h for h in headers if h]
        if len(headers) < 2:
            continue
        records: list[dict[str, Any]] = []
        for tr in rows[1:]:
            cells = [_clean_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if not cells or all(not c for c in cells):
                continue
            if len(cells) == 1 and ("暂无" in cells[0] or "没有" in cells[0]):
                continue
            row_obj: dict[str, Any] = {}
            for idx, val in enumerate(cells):
                col = headers[idx] if idx < len(headers) else f"col_{idx + 1}"
                if col in ("操作", "选择", "全选"):
                    continue
                row_obj[col] = val
            if row_obj:
                records.append(row_obj)
        if records:
            return records
    return []


def parse_xkjs_list_html(html_text: str, base_url: str = XKJS_ORIGIN) -> list[dict[str, Any]]:
    """解析学科竞赛网站（sjjx.njfu.edu.cn/js/XKJS/NJFU/...）公告、新闻与下载列表。"""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    # 优先解析表格行（如 NoticeBulletin4Index/Search 返回的 <tbody><tr>）
    for tr in re.findall(r"<tbody[^>]*>(.*?)</tbody>", html_text or "", re.S | re.I):
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", tr, re.S | re.I):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)
            if len(tds) < 2:
                continue
            texts = [_clean_text(c) for c in tds]
            m_href = re.search(r'href="([^"]+)"', row, re.I)
            title = texts[1] if len(texts) >= 2 and texts[0].isdigit() else texts[0]
            date_s = next((t for t in texts if re.match(r"^20\d{2}[-/]\d{2}[-/]\d{2}", t)), "")
            if not title or len(title) < 2 or "暂无" in title:
                continue
            full_url = urllib.parse.urljoin(base_url + "/", htmllib.unescape(m_href.group(1))) if m_href else ""
            key = f"{title}|{date_s}"
            if key in seen:
                continue
            seen.add(key)
            items.append({"title": title, "date": date_s, "url": full_url})
    if items:
        return items

    for m in re.finditer(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html_text or "", re.S | re.I):
        href = htmllib.unescape(m.group(1)).strip()
        title = _clean_text(m.group(2))
        if not title or len(title) < 4 or href.startswith("javascript:") or href == "#":
            continue
        if any(k in title for k in ("首页", "通知公告", "新闻动态", "竞赛宣传", "成果展示", "下载专区", "登录", "更多", "上一页", "下一页", "学科竞赛管理系统")):
            continue
        full_url = urllib.parse.urljoin(base_url + "/", href)
        if full_url in seen:
            continue
        seen.add(full_url)
        ctx = html_text[m.end() : m.end() + 200]
        m_date = re.search(r"(20\d{2}[-/]\d{2}[-/]\d{2})", ctx)
        items.append(
            {
                "title": title,
                "date": m_date.group(1) if m_date else "",
                "url": full_url,
            }
        )
    return items


class SjjxAdapter(CampusAdapter):
    """实践教学综合管理平台适配器（子平台总览、大学生创新训练 kyxl、学科竞赛 xkjs）。"""

    system_id = "sjjx"
    origin = SJJX_ORIGIN
    domain = "sjjx.njfu.edu.cn"
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, opener_factory=None) -> None:
        super().__init__(auth, origin=SJJX_ORIGIN, service_url=EHALL_SERVICE, opener_factory=opener_factory)

    def _login_and_list_platforms(self, jar: http.cookiejar.CookieJar) -> list[dict[str, Any]]:
        op = self._opener_factory(jar, follow_redirects=True)
        r0 = fetch_url(op, SJJX_CAS_LOGIN, timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
        if "uia.njfu.edu.cn/authserver/login" in r0.url:
            raise AuthExpiredError("实践教学平台统一认证会话失效", system="sjjx")
        if "Home/Index" not in r0.url:
            r0 = fetch_url(op, SJJX_HOME_URL, timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
        html_text = _decode_body(r0.body)
        m_tok = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', html_text)
        rvt = m_tok.group(1) if m_tok else ""
        req = urllib.request.Request(
            SJJX_PLATFORMS_URL,
            data=urllib.parse.urlencode({"__RequestVerificationToken": rvt}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": SJJX_HOME_URL,
            },
            method="POST",
        )
        rp = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
        try:
            payload = json.loads(_decode_body(rp.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("实践教学子平台接口未返回合法 JSON", system="sjjx") from e
        raw = payload.get("Data") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            return []
        return [
            {
                "code": str(p.get("PlatformCode") or "").strip(),
                "name": str(p.get("PlatformName") or "").strip(),
                "shortName": str(p.get("Abbreviation") or "").strip(),
                "accessUrl": str(p.get("PlatformUrl") or "").strip(),
            }
            for p in raw
            if isinstance(p, dict)
        ]

    def query(
        self,
        *,
        scope: str = "overview",
        section: str = "notices",
        limit: int = 20,
    ) -> dict[str, Any]:
        """只读查询实践教学综合管理平台：overview=子平台总览 / cxcy=大创项目与报告 / xkjs=学科竞赛通知与资讯 / messages=大创站内信。"""
        valid = ("overview", "cxcy", "xkjs", "messages")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))
        if section not in ("notices", "promotions", "news", "all"):
            raise InvalidArgumentError("section 仅支持 notices / promotions / news / all")

        lim = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            op = self._opener_factory(jar, follow_redirects=True)

            # scope == "xkjs": 学科竞赛网站通知公告（默认只拉 notices 快速返回，避免串行拉多栏目耗时过长）
            if scope == "xkjs":
                out_xkjs: dict[str, list[dict[str, Any]]] = {}
                if section in ("notices", "all"):
                    req_notice = urllib.request.Request(
                        f"{XKJS_ORIGIN}/NoticeBulletin4Index/Search/",
                        data=urllib.parse.urlencode({"pageIndex": 1, "pageSize": lim}).encode("utf-8"),
                        headers={
                            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                            "X-Requested-With": "XMLHttpRequest",
                            "Referer": f"{XKJS_ORIGIN}/XKJS/NJFU/NoticeBulletin",
                        },
                        method="POST",
                    )
                    rn = fetch_url(op, req_notice, timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
                    out_xkjs["notices"] = parse_xkjs_list_html(_decode_body(rn.body), base_url=XKJS_ORIGIN)[:lim]

                for key, path in (("promotions", "/XKJS/NJFU/JSXC"), ("news", "/XKJS/NJFU/News")):
                    if section not in (key, "all"):
                        continue
                    if out_xkjs:
                        time.sleep(0.15)
                    rx = fetch_url(op, f"{XKJS_ORIGIN}{path}", timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
                    out_xkjs[key] = parse_xkjs_list_html(_decode_body(rx.body), base_url=XKJS_ORIGIN)[:lim]
                return self.envelope(
                    scope="xkjs",
                    section=section,
                    summary={k: len(v) for k, v in out_xkjs.items()},
                    **out_xkjs,
                )

            platforms = self._login_and_list_platforms(jar)

            if scope == "overview":
                return self.envelope(
                    scope="overview",
                    count=len(platforms),
                    platforms=[
                        {
                            "code": p["code"],
                            "name": p["name"],
                            "shortName": p["shortName"],
                            "note": (
                                "毕业论文系统仅限校内网或 VPN 直接打开"
                                if p["code"] == "LW"
                                else "支持经本工具进一步查询"
                            ),
                        }
                        for p in platforms
                    ],
                )

            if scope in ("cxcy", "messages"):
                cxcy = next((p for p in platforms if p["code"] == "CXCY_V1"), None)
                if not cxcy or not cxcy["accessUrl"]:
                    raise SchemaChangedError("未在实践教学平台中找到大学生创新训练（CXCY_V1）入口", system="sjjx")
                r_enter = fetch_url(op, cxcy["accessUrl"], timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
                if "kyxl.njfu.edu.cn" not in r_enter.url:
                    raise AuthExpiredError("未能进入大学生创新训练系统（kyxl.njfu.edu.cn）", system="sjjx")

                if scope == "messages":
                    rm = fetch_url(op, f"{KYXL_ORIGIN}/Message/SelMessage.aspx", timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
                    msgs = parse_kyxl_grid_html(_decode_body(rm.body))
                    return self.envelope(scope="messages", count=len(msgs), items=msgs[:lim])

                sections = (
                    ("projects", "/Student/SelItem.aspx"),
                    ("quarterlyReports", "/Student/SelBaoGao.aspx"),
                    ("midtermChecks", "/Student/SelZhongQi.aspx"),
                    ("finalReports", "/Student/SelJieTi.aspx"),
                    ("achievements", "/Student/SelChengGuo.aspx"),
                )
                data: dict[str, Any] = {}
                for idx, (key, path) in enumerate(sections):
                    if idx > 0:
                        time.sleep(0.15)
                    rs = fetch_url(op, f"{KYXL_ORIGIN}{path}", timeout=HTTP_TIMEOUT, system="sjjx", check_maintenance=False)
                    rows = parse_kyxl_grid_html(_decode_body(rs.body))
                    data[key] = rows[:lim]
                return self.envelope(
                    scope="cxcy",
                    summary={k: len(v) for k, v in data.items()},
                    **data,
                )

            return self.envelope(scope=scope)

        return self.authenticated(action)
