"""融合门户只读适配器（ehall.njfu.edu.cn）：一卡通余额、通知公告与公开入口诊断。"""

from __future__ import annotations

import datetime
import gzip
import html as htmllib
import http.cookiejar
import json
import re
import time
from typing import Any, Optional
import urllib.parse

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, MaintenanceError, NetworkError, NjfuError, SchemaChangedError
from ..http_client import HttpResponse, PROBE_TIMEOUT, fetch_url
from .base import CampusAdapter, utc_local_now_iso

EHALL_ORIGIN = "https://ehall.njfu.edu.cn"
EHALL_DOMAIN = "ehall.njfu.edu.cn"
EHALL_HOME = "/sopcb/"

_P_COMMON = "YXM9MSZwPTEmbT1OJg__"
_P_PORTAL = "YXM9MiZ0PTUmZD0xMzMmcD0xJmY9NDQmbT1OJg__"
_P_EMAIL = "YXM9MiZ0PTUmZD05NyZwPTEmZj0yMiZtPU4m"
_P_EMAIL_JUMP = "YXM9MTAwMDAwMCZwPTEmbT1OJg__"
_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))

CAMPUS_ENDPOINTS = (
    {"id": "uia", "name": "统一身份认证", "url": "https://uia.njfu.edu.cn/authserver/login"},
    {"id": "jwxt", "name": "教务系统", "url": "https://jwxt.njfu.edu.cn/"},
    {"id": "ehall", "name": "融合门户", "url": "https://ehall.njfu.edu.cn/"},
    {"id": "zhxg", "name": "智慧学工", "url": "https://zhxgxt.njfu.edu.cn/swms/ehall/home/home.html"},
    {"id": "webvpn", "name": "WebVPN", "url": "https://webvpn.njfu.edu.cn/"},
    {"id": "lib", "name": "图书馆", "url": "https://lib.njfu.edu.cn/"},
    {"id": "tyb", "name": "体育美育部", "url": "https://tyb.njfu.edu.cn/"},
)


def _clean(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", htmllib.unescape(txt)).strip()


def _format_ms_ts(raw_ts: Any) -> str:
    try:
        ms = int(str(raw_ts).strip())
        if ms <= 0:
            return ""
        dt = datetime.datetime.fromtimestamp(ms / 1000.0, tz=_BJ_TZ)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def parse_card_info_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or str(payload.get("result")) != "1":
        raise SchemaChangedError("一卡通余额接口返回异常结构", system="ehall", detail=str(payload)[:200])
    outer = payload.get("data")
    if not isinstance(outer, dict):
        raise SchemaChangedError("一卡通余额响应缺少 data 对象", system="ehall")
    inner = outer.get("data") if isinstance(outer.get("data"), dict) else {}
    balance = inner.get("balance")
    if balance is None:
        raise SchemaChangedError("一卡通余额响应缺少 balance 字段", system="ehall", detail=str(outer)[:200])
    return {
        "balance": float(balance),
        "currency": "CNY",
        "cardPortalUrl": str(outer.get("url") or ""),
        "message": str(outer.get("msg") or ""),
    }


def parse_articles_payload(payload: Any, *, site_name: str = "", column_name: str = "") -> dict[str, Any]:
    if not isinstance(payload, dict) or str(payload.get("result")) != "1":
        raise SchemaChangedError("融合门户资讯/通知接口返回异常结构", system="ehall", detail=str(payload)[:200])
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    raw_articles = data.get("articles") if isinstance(data.get("articles"), list) else []
    items: list[dict[str, Any]] = []
    for a in raw_articles:
        if not isinstance(a, dict):
            continue
        url = str(a.get("articleUrl") or a.get("linkUrl") or "").strip()
        items.append(
            {
                "id": a.get("id"),
                "title": str(a.get("title") or "").strip(),
                "publishedAt": _format_ms_ts(a.get("publishTimestamp")),
                "author": str(a.get("author") or "").strip(),
                "from": str(a.get("from") or site_name or "").strip(),
                "url": url,
            }
        )
    return {
        "siteName": site_name,
        "columnName": column_name,
        "columnUrl": str(data.get("columnLinkUrl") or ""),
        "total": int(data.get("count") or len(items)),
        "count": len(items),
        "items": items,
    }


def parse_taskcenter_payload(payload: Any) -> dict[str, Any]:
    """解析融合门户任务中心（todotask / donetask / processApply / processTrack）响应。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise SchemaChangedError("融合门户任务中心接口返回异常结构", system="ehall", detail=str(payload)[:200])
    res = payload["result"]
    raw_items = res.get("data") if isinstance(res.get("data"), list) else []
    items: list[dict[str, Any]] = []
    for r in raw_items:
        if not isinstance(r, dict):
            continue
        items.append(
            {
                "id": r.get("id") or r.get("taskId") or r.get("instanceId") or "",
                "title": str(r.get("title") or r.get("name") or r.get("processName") or "").strip(),
                "source": str(r.get("appName") or r.get("systemName") or r.get("source") or "").strip(),
                "category": str(r.get("taskType") or r.get("category") or "").strip(),
                "applicant": str(r.get("startUserName") or r.get("creator") or r.get("applicant") or "").strip(),
                "status": str(r.get("statusName") or r.get("status") or "").strip(),
                "createdAt": str(r.get("createTime") or r.get("startTime") or "").strip(),
                "receivedAt": str(r.get("receiveTime") or r.get("updateTime") or "").strip(),
                "url": str(r.get("pcUrl") or r.get("url") or r.get("mobileUrl") or "").strip(),
            }
        )
    return {
        "total": int(res.get("total") or len(items)),
        "count": len(items),
        "items": items,
    }


def parse_calendar_events_payload(payload: Any) -> list[dict[str, Any]]:
    """解析融合门户「我的日程」calendarList.rst 返回的日历事件数组。"""
    if not isinstance(payload, list):
        raise SchemaChangedError("融合门户日程接口返回异常结构", system="ehall", detail=str(payload)[:200])
    events: list[dict[str, Any]] = []
    for day_or_evt in payload:
        if not isinstance(day_or_evt, dict):
            continue
        nested = day_or_evt.get("events")
        raw_list = nested if isinstance(nested, list) else [day_or_evt]
        day_str = str(day_or_evt.get("date") or "")
        for ev in raw_list:
            if not isinstance(ev, dict):
                continue
            sch = ev.get("schedule") if isinstance(ev.get("schedule"), dict) else ev
            if not sch.get("title") and not sch.get("id"):
                continue
            events.append(
                {
                    "id": sch.get("id") or "",
                    "date": day_str or str(sch.get("startDate") or "")[:10],
                    "title": str(sch.get("title") or "").strip(),
                    "location": str(sch.get("location") or "").strip(),
                    "startTime": str(sch.get("startDate") or sch.get("startTime") or "").strip(),
                    "endTime": str(sch.get("endDate") or sch.get("endTime") or "").strip(),
                    "allDay": bool(sch.get("allDay")),
                    "category": str((sch.get("cateGory") or {}).get("name") if isinstance(sch.get("cateGory"), dict) else (sch.get("categoryName") or "")),
                    "description": str(sch.get("remark") or sch.get("content") or sch.get("description") or "").strip(),
                }
            )
    return events


def parse_email_summary_payload(
    unread_payload: Any,
    msg_payload: Any,
    jump_payload: Any = None,
    *,
    profile_email: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """解析融合门户校内邮箱未读计数与近期收件摘要。"""
    bound = True
    bind_hint = ""
    if isinstance(jump_payload, dict) and str(jump_payload.get("result")) == "0":
        reason = str(jump_payload.get("reason") or "").strip()
        if "未绑定" in reason:
            bound = False
            bind_hint = reason

    unread_count = 0
    if isinstance(unread_payload, dict) and isinstance(unread_payload.get("data"), dict):
        ud = unread_payload["data"]
        for k in ("unreadCount", "unReadCount", "count", "unread", "total"):
            if ud.get(k) not in (None, ""):
                try:
                    unread_count = int(ud[k])
                    break
                except (TypeError, ValueError):
                    pass

    raw_list: list[Any] = []
    if isinstance(msg_payload, dict):
        d = msg_payload.get("data")
        if isinstance(d, list):
            raw_list = d
        elif isinstance(d, dict):
            for k in ("list", "items", "records", "emails", "messages"):
                if isinstance(d.get(k), list):
                    raw_list = d[k]
                    break

    messages: list[dict[str, Any]] = []
    for item in raw_list[: max(1, limit)]:
        if not isinstance(item, dict):
            continue
        raw_time = item.get("sendTime") or item.get("sendDate") or item.get("receiveTime") or item.get("createTime") or item.get("time") or ""
        t_str = _format_ms_ts(raw_time) if str(raw_time).isdigit() and len(str(raw_time)) >= 12 else str(raw_time).strip()
        messages.append(
            {
                "id": str(item.get("id") or item.get("uid") or item.get("msgId") or "").strip(),
                "subject": str(item.get("subject") or item.get("title") or item.get("mailSubject") or "").strip(),
                "sender": str(item.get("sender") or item.get("from") or item.get("senderName") or item.get("fromAddress") or "").strip(),
                "time": t_str,
                "unread": bool(item.get("unread") or item.get("isRead") in (0, "0", False)),
                "summary": _clean(str(item.get("summary") or item.get("content") or item.get("abstract") or ""))[:160],
            }
        )

    if messages and unread_count == 0:
        unread_count = sum(1 for m in messages if m["unread"])

    return {
        "email": profile_email,
        "bound": bound,
        "unreadCount": unread_count,
        "count": len(messages),
        "messages": messages,
        **({"hint": f"{bind_hint.rstrip('！!。.')}，如需通过门户查看收件箱请先在融合门户首页「我的邮件-邮箱绑定」完成一次绑定。"} if not bound else {}),
    }


def parse_calendar_categories_payload(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        return []
    raw = payload["result"].get("data")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for grp in raw:
        if not isinstance(grp, dict):
            continue
        subs = []
        for c in grp.get("teamCategoryVOS") or []:
            if isinstance(c, dict):
                subs.append(
                    {
                        "id": c.get("calendarCateId"),
                        "name": str(c.get("calendarCateName") or c.get("name") or "").strip(),
                        "allowEdit": bool(c.get("allowEdit")),
                    }
                )
        out.append({"groupId": grp.get("id"), "groupName": str(grp.get("name") or "").strip(), "categories": subs})
    return out


class EhallAdapter(CampusAdapter):
    """融合门户与公开入口诊断适配器。"""

    system_id = "ehall"
    origin = EHALL_ORIGIN
    domain = EHALL_DOMAIN
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(
        self,
        auth: UiaAuthManager,
        *,
        origin: str = EHALL_ORIGIN,
        service_url: str = EHALL_SERVICE,
        opener_factory=None,
    ) -> None:
        super().__init__(auth, origin=origin, service_url=service_url, opener_factory=opener_factory)

    def is_unauthenticated(self, res: HttpResponse) -> bool:
        if super().is_unauthenticated(res):
            return True
        # 未认证时部分接口会跳回登录页 HTML 而非 JSON
        if res.text.lstrip().startswith("<") and "uia.njfu.edu.cn/authserver/login" in res.text:
            return True
        return False

    def _ehall_json(self, jar: http.cookiejar.CookieJar, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        url = path
        if params:
            sep = "&" if "?" in url else "?"
            url += sep + urllib.parse.urlencode(params)
        res = self.request_raw(
            jar,
            url,
            method="GET",
            referer=self.origin + "/",
            headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*"},
        )
        raw_bytes = res.body
        if raw_bytes[:2] == b"\x1f\x8b":
            try:
                raw_bytes = gzip.decompress(raw_bytes)
            except OSError:
                pass
        txt = raw_bytes.decode("utf-8", "replace")
        try:
            return json.loads(txt)
        except json.JSONDecodeError as e:
            raise SchemaChangedError(
                f"{self.system_id} 接口未返回合法 JSON",
                system=self.system_id,
                http_status=res.status,
                detail=txt[:300],
            ) from e

    def get_card_balance(self, *, include_summary: bool = False) -> dict[str, Any]:
        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            raw = self._ehall_json(jar, "/customize/njfu/card/getCardInfo", {"_p": _P_COMMON})
            parsed = parse_card_info_payload(raw)
            if include_summary:
                try:
                    bk = self._ehall_json(jar, "/customize/njfu/book/getBookBorrowingInfo", {"_p": _P_COMMON})
                    if isinstance(bk, dict) and isinstance(bk.get("data"), dict):
                        parsed["borrowedBooks"] = bk["data"].get("total", 0)
                        parsed["libraryUrl"] = bk["data"].get("url", "")
                except Exception:
                    pass
                try:
                    wk = self._ehall_json(jar, "/customize/njfu/jxz/getJxz", {"_p": _P_COMMON})
                    if isinstance(wk, dict) and isinstance(wk.get("data"), dict):
                        parsed["semester"] = wk["data"].get("xnxq", "")
                        parsed["currentWeek"] = wk["data"].get("zc", "")
                except Exception:
                    pass
            return self.envelope(**parsed)

        return self.authenticated(action)

    def _load_sites_and_columns(self, jar: http.cookiejar.CookieJar) -> list[dict[str, Any]]:
        res = self._ehall_json(jar, "/sopplus/mobile/queryAllSiteAndColumn.mo")
        if not isinstance(res, dict) or not isinstance(res.get("data"), list):
            raise SchemaChangedError("融合门户站点栏目接口返回异常结构", system="ehall")
        return res["data"]

    def get_notices(
        self,
        *,
        scope: str = "dept",
        site: str = "",
        column: str = "",
        limit: int = 10,
    ) -> dict[str, Any]:
        if scope not in ("dept", "school", "columns"):
            raise InvalidArgumentError("scope 仅支持 dept / school / columns")

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            sites = self._load_sites_and_columns(jar)

            if scope == "columns":
                kw_s = site.strip().lower()
                out_sites = []
                for s in sites:
                    sname = str(s.get("siteName") or "")
                    if kw_s and kw_s not in sname.lower():
                        continue
                    cols = [
                        {"columnId": str(c.get("columnId") or ""), "columnName": str(c.get("columnName") or "")}
                        for c in (s.get("columns") or [])
                    ]
                    out_sites.append({"siteId": str(s.get("siteId") or ""), "siteName": sname, "columns": cols})
                return self.envelope(scope="columns", count=len(out_sites), sites=out_sites)

            target_site_kw = site.strip()
            target_col_kw = column.strip()

            if scope == "dept" and not target_site_kw:
                # 自动从融合门户 loginInfo 读取当前学生所属学院
                try:
                    uinfo = self._ehall_json(jar, "/sopplus/_web/portal/api/user/loginInfo.rst", {"_p": _P_COMMON})
                    if isinstance(uinfo, dict) and isinstance(uinfo.get("data"), dict):
                        target_site_kw = str(uinfo["data"].get("userDept") or "").strip()
                except Exception:
                    pass
                if not target_col_kw:
                    target_col_kw = "通知"
            elif scope == "school":
                if not target_site_kw:
                    target_site_kw = "南京林业大学"
                if not target_col_kw:
                    target_col_kw = "南林要闻"

            # 匹配站点
            chosen_site = None
            for s in sites:
                sname = str(s.get("siteName") or "")
                if target_site_kw and (target_site_kw in sname or sname in target_site_kw):
                    chosen_site = s
                    break
            if chosen_site is None and target_site_kw:
                # 兜底按前缀子串匹配（如院系含顿号全称）
                short_kw = re.split(r"[、,，\s]", target_site_kw)[0]
                for s in sites:
                    if short_kw and short_kw in str(s.get("siteName") or ""):
                        chosen_site = s
                        break
            if chosen_site is None:
                chosen_site = sites[0] if sites else None
            if not chosen_site:
                raise SchemaChangedError("未找到可用的融合门户站点配置", system="ehall")

            # 匹配栏目
            cols = chosen_site.get("columns") or []
            chosen_col = None
            if target_col_kw:
                for c in cols:
                    if target_col_kw in str(c.get("columnName") or ""):
                        chosen_col = c
                        break
            if chosen_col is None and cols:
                chosen_col = cols[0]
            if not chosen_col:
                raise SchemaChangedError(f"站点「{chosen_site.get('siteName')}」下没有可用栏目", system="ehall")

            raw = self._ehall_json(
                jar,
                "/mnews/mobile/getPortalArticleList16.rst",
                {
                    "_p": _P_PORTAL,
                    "siteId": str(chosen_site["siteId"]),
                    "columnId": str(chosen_col["columnId"]),
                    "beginIndex": "0",
                    "pageSize": str(max(1, min(50, limit))),
                },
            )
            parsed = parse_articles_payload(
                raw,
                site_name=str(chosen_site.get("siteName") or ""),
                column_name=str(chosen_col.get("columnName") or ""),
            )
            return self.envelope(scope=scope, siteId=str(chosen_site["siteId"]), columnId=str(chosen_col["columnId"]), **parsed)

        return self.authenticated(action)

    def get_tasks(
        self,
        *,
        scope: str = "all",
        page: int = 1,
        limit: int = 20,
    ) -> dict[str, Any]:
        """查询融合门户「我的任务」（全校统一待阅办 / 已阅办 / 我的申请 / 流程跟踪）。"""
        valid = ("all", "todo", "done", "apply", "track")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))

        pg = max(1, int(page or 1))
        ps = max(1, min(50, int(limit or 20)))
        endpoints = {
            "todo": "/ywtbapi/_web/_apps/taskcenter/query/api/v3/taskcenter/todotask",
            "done": "/ywtbapi/_web/_apps/taskcenter/query/api/v3/taskcenter/donetask",
            "apply": "/ywtbapi/_web/_apps/taskcenter/query/api/v3/taskcenter/processApply",
            "track": "/ywtbapi/_web/_apps/taskcenter/query/api/v3/taskcenter/processTrack",
        }
        targets = list(endpoints.keys()) if scope == "all" else [scope]

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            sections: dict[str, Any] = {}
            for key in targets:
                raw = self._ehall_json(
                    jar,
                    endpoints[key],
                    {"_p": _P_COMMON, "pageIndex": str(pg), "pageSize": str(ps)},
                )
                sections[key] = parse_taskcenter_payload(raw)
            return self.envelope(scope=scope, page=pg, limit=ps, **sections)

        return self.authenticated(action)

    def get_schedule(
        self,
        *,
        start_date: str = "",
        end_date: str = "",
        include_categories: bool = True,
        include_ics: bool = False,
    ) -> dict[str, Any]:
        """查询融合门户「我的日程」（个人与共享日历事件及分类）。"""
        today = datetime.date.today()
        s_str = (start_date or "").strip() or (today - datetime.timedelta(days=today.weekday())).isoformat()
        e_str = (end_date or "").strip() or (today + datetime.timedelta(days=30)).isoformat()
        for label, val in (("startDate", s_str), ("endDate", e_str)):
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", val):
                raise InvalidArgumentError(f"{label} 格式须为 YYYY-MM-DD")
            try:
                datetime.date.fromisoformat(val)
            except ValueError as e:
                raise InvalidArgumentError(f"{label} 不是合法日期：{val}") from e

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            raw = self._ehall_json(
                jar,
                "/calendar/mgr/api/njfu/calendarList.rst",
                {
                    "_p": _P_COMMON,
                    "fromDate": f"{s_str}T00:00:00.000Z",
                    "endDate": f"{e_str}T23:59:59.000Z",
                    "categoryIds": "",
                    "type": "0",
                    "queryType": "0",
                },
            )
            events = parse_calendar_events_payload(raw)
            out: dict[str, Any] = {
                "startDate": s_str,
                "endDate": e_str,
                "count": len(events),
                "events": events,
            }
            if include_categories:
                try:
                    cat_raw = self._ehall_json(jar, "/calendar/mgr/api/category/list.rst", {"_p": _P_COMMON})
                    out["categories"] = parse_calendar_categories_payload(cat_raw)
                except Exception:
                    out["categories"] = []
            if include_ics:
                try:
                    ics_raw = self._ehall_json(jar, "/calendar/mgr/api/ics/getIcsUrl.rst", {"_p": _P_COMMON})
                    out["ics"] = (ics_raw.get("result") if isinstance(ics_raw, dict) else None)
                except Exception:
                    out["ics"] = None
            return self.envelope(**out)

        return self.authenticated(action)

    def get_email(self, *, limit: int = 20) -> dict[str, Any]:
        """只读查询融合门户校内邮箱绑定状态、未读邮件数与近期收件摘要。"""
        lim = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            profile_email = ""
            try:
                uinfo = self._ehall_json(jar, "/sopplus/_web/portal/api/user/loginInfo.rst", {"_p": _P_COMMON})
                if isinstance(uinfo, dict) and isinstance(uinfo.get("data"), dict):
                    profile_email = str(uinfo["data"].get("email") or "").strip()
            except Exception:
                pass

            unread_raw = self._ehall_json(jar, "/sopplus/_web/customized/email/loadUnreadCount.jsp", {"_p": _P_EMAIL})
            msg_raw = self._ehall_json(
                jar,
                "/sopplus/_web/user/api/email/getEmailMsg.rst",
                {"_p": _P_EMAIL, "selectType": "list"},
            )
            jump_raw: Any = None
            try:
                jump_raw = self._ehall_json(
                    jar,
                    "/sopplus/_web/customized/email/jumpToEmail.jsp",
                    {"_p": _P_EMAIL_JUMP, "alias": ""},
                )
            except Exception:
                pass

            parsed = parse_email_summary_payload(
                unread_raw,
                msg_raw,
                jump_raw,
                profile_email=profile_email,
                limit=lim,
            )
            return self.envelope(**parsed)

        return self.authenticated(action)

    def probe_systems(self) -> dict[str, Any]:
        op = self._opener_factory(None, follow_redirects=False)
        results: list[dict[str, Any]] = []
        for ep in CAMPUS_ENDPOINTS:
            t0 = time.monotonic()
            item: dict[str, Any] = {"id": ep["id"], "name": ep["name"], "url": ep["url"]}
            try:
                res = fetch_url(
                    op,
                    ep["url"],
                    timeout=PROBE_TIMEOUT,
                    system=ep["id"],
                    allow_redirect_codes=True,
                    check_maintenance=True,
                    throttle_seconds=0.0,
                )
                item.update(
                    {
                        "status": "ok",
                        "httpStatus": res.status,
                        "location": res.headers.get("location") or None,
                        "latencyMs": round((time.monotonic() - t0) * 1000),
                    }
                )
            except MaintenanceError as e:
                item.update(
                    {
                        "status": "maintenance",
                        "httpStatus": e.http_status,
                        "message": e.message,
                        "latencyMs": round((time.monotonic() - t0) * 1000),
                    }
                )
            except (NetworkError, NjfuError) as e:
                item.update(
                    {
                        "status": e.kind,
                        "message": e.message,
                        "latencyMs": round((time.monotonic() - t0) * 1000),
                    }
                )
            results.append(item)

        return {
            "ok": all(r["status"] == "ok" for r in results),
            "source": "probe",
            "fetchedAt": utc_local_now_iso(),
            "systems": results,
        }
