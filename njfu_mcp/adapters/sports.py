"""新庄 & 白马校区羽毛球场馆预约适配器（sports.njfu.edu.cn / bmsports.njfu.edu.cn）。"""

from __future__ import annotations

import datetime
import html as htmllib
import http.cookiejar
import json
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, MaintenanceError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from .base import CampusAdapter

SPORTS_ORIGIN = "https://sports.njfu.edu.cn"
SPORTS_DOMAIN = "sports.njfu.edu.cn"
SPORTS_CAMPUS_CONFIG: dict[str, dict[str, Any]] = {
    "xinzhuang": {
        "origin": "https://sports.njfu.edu.cn",
        "domain": "sports.njfu.edu.cn",
        "prefix": "/mj_njfu",
        "label": "新庄校区",
        "require_password": True,
    },
    "baima": {
        "origin": "https://bmsports.njfu.edu.cn",
        "domain": "bmsports.njfu.edu.cn",
        "prefix": "/mj_njfu_bm",
        "label": "白马校区",
        "require_password": False,
    },
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEKDAY_NAMES = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def _clean_html(raw: str) -> str:
    txt = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", raw or "", flags=re.I)
    txt = htmllib.unescape(re.sub(r"<[^>]+>", " ", txt)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def _venue_name(court_no: Any, campus_label: str = "新庄校区") -> str:
    if campus_label != "新庄校区":
        return "羽毛球馆"
    try:
        return "综合羽毛球馆" if int(str(court_no).strip()) > 9 else "羽毛球馆"
    except ValueError:
        return "羽毛球馆"


def _status_from_yyuse(yyuse: Any) -> dict[str, Any]:
    code = str(yyuse or "").strip()
    if code in ("0", "1"):
        return {"code": code, "payStatus": "未支付", "useStatus": "未使用", "cancelable": True}
    if code == "2":
        return {"code": code, "payStatus": "已支付", "useStatus": "未使用", "cancelable": False}
    if code == "3":
        return {"code": code, "payStatus": "已支付", "useStatus": "已使用", "cancelable": False}
    if code == "9":
        return {"code": code, "payStatus": "已取消", "useStatus": "已取消", "cancelable": False}
    return {"code": code, "payStatus": "未知", "useStatus": "未知", "cancelable": False}


def next_week_dates(today: Optional[datetime.date] = None) -> list[dict[str, str]]:
    """计算新庄羽毛球馆可预约的下周七天日期（周一至周日）。"""
    base = today or datetime.date.today()
    days_to_next_mon = 7 - base.weekday()
    monday = base + datetime.timedelta(days=days_to_next_mon)
    out = []
    for i in range(7):
        d = monday + datetime.timedelta(days=i)
        out.append({"date": d.isoformat(), "weekday": _WEEKDAY_NAMES[d.weekday()]})
    return out


def parse_sports_grid_payload(
    payload: Any,
    *,
    date_str: str,
    campus_label: str = "新庄校区",
    venue: str = "",
    only_available: bool = False,
) -> dict[str, Any]:
    """解析新庄 / 白马羽毛球馆 getVuenuSiteList 返回的时段×场地矩阵。"""
    if not isinstance(payload, dict) or str(payload.get("code")) != "1000":
        raise SchemaChangedError(f"{campus_label}羽毛球馆场地列表返回异常结构", system="sports", detail=str(payload)[:200])
    raw_slots = payload.get("date")
    if not isinstance(raw_slots, list):
        raise SchemaChangedError(f"{campus_label}羽毛球馆响应缺少 date 时段数组", system="sports")

    kw = (venue or "").strip()
    slots: list[dict[str, Any]] = []
    total_courts = 0
    available_courts = 0

    for row in raw_slots:
        if not isinstance(row, dict):
            continue
        ssk = str(row.get("ssk") or "").strip()
        esk = str(row.get("esk") or "").strip()
        courts: list[dict[str, Any]] = []
        for c in row.get("data") or []:
            if not isinstance(c, dict):
                continue
            sitenum = str(c.get("sitenum") or "").strip()
            vname = _venue_name(sitenum, campus_label)
            if kw and kw not in vname and kw != sitenum and kw != f"场地{sitenum}":
                continue
            avail = str(c.get("status") or "") == "1"
            total_courts += 1
            if avail:
                available_courts += 1
            if only_available and not avail:
                continue
            label = "可预约" if avail else (str(c.get("tname") or "").strip() or "不可约")
            courts.append(
                {
                    "courtNo": sitenum,
                    "venue": vname,
                    "available": avail,
                    "statusLabel": label,
                    "price": str(c.get("setmoneys") or "").strip(),
                    "cgid": str(c.get("cgid") or "").strip(),
                    "siteId": str(c.get("siteid") or "").strip(),
                    "slotId": str(c.get("id") or "").strip(),
                }
            )
        if courts or not only_available:
            slots.append(
                {
                    "startTime": ssk,
                    "endTime": esk,
                    "timeRange": f"{ssk}-{esk}" if ssk and esk else ssk,
                    "availableCount": sum(1 for x in courts if x["available"]),
                    "courts": courts,
                }
            )

    dt = datetime.date.fromisoformat(date_str)
    return {
        "campus": campus_label,
        "date": date_str,
        "weekday": _WEEKDAY_NAMES[dt.weekday()],
        "slotCount": len(slots),
        "totalCourtSlots": total_courts,
        "availableCourtSlots": available_courts,
        "slots": slots,
    }


def parse_sports_reservations_payload(payload: Any, *, campus_label: str = "新庄校区") -> list[dict[str, Any]]:
    """解析新庄 / 白马羽毛球馆 getMyReservation 返回的预约记录。"""
    if not isinstance(payload, dict) or str(payload.get("code")) != "1000":
        raise SchemaChangedError(f"{campus_label}羽毛球馆我的预约返回异常结构", system="sports", detail=str(payload)[:200])
    rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    items: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        cdbh = str(r.get("cdbh") or "").strip()
        st = _status_from_yyuse(r.get("yyuse"))
        items.append(
            {
                "reservationId": str(r.get("id") or "").strip(),
                "venue": _venue_name(cdbh, campus_label),
                "courtNo": cdbh,
                "date": str(r.get("yydate") or "").strip(),
                "startTime": str(r.get("sdatetime") or "").strip(),
                "endTime": str(r.get("edatetime") or "").strip(),
                "price": str(r.get("yyjg") or "").strip(),
                "payStatus": st["payStatus"],
                "useStatus": st["useStatus"],
                "cancelable": st["cancelable"],
                "statusCode": st["code"],
            }
        )
    return items


def parse_sports_messages_payload(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or str(payload.get("code")) != "1000":
        return []
    rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    out: list[dict[str, Any]] = []
    for r in reversed(rows):
        if not isinstance(r, dict):
            continue
        out.append(
            {
                "title": str(r.get("title") or "").strip(),
                "content": str(r.get("content") or "").strip(),
                "createdAt": str(r.get("createdate") or "").strip(),
            }
        )
    return out


class SportsAdapter(CampusAdapter):
    """新庄 & 白马校区羽毛球场馆预约适配器（sports.njfu.edu.cn / bmsports.njfu.edu.cn）。"""

    system_id = "sports"
    origin = SPORTS_ORIGIN
    domain = SPORTS_DOMAIN
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(
        self,
        auth: UiaAuthManager,
        *,
        campus: str = "xinzhuang",
        origin: Optional[str] = None,
        prefix: Optional[str] = None,
        opener_factory=None,
    ) -> None:
        cfg = SPORTS_CAMPUS_CONFIG.get(campus)
        if not cfg:
            raise InvalidArgumentError("campus 仅支持 xinzhuang / baima")
        self.campus_key = campus
        self.campus_label = str(cfg["label"])
        self.prefix = prefix if prefix is not None else str(cfg["prefix"])
        self._require_password = bool(cfg["require_password"])
        eff_origin = origin or str(cfg["origin"])
        self.domain = str(cfg["domain"])
        self.system_id = "sports" if campus == "xinzhuang" else "bmsports"
        super().__init__(auth, origin=eff_origin, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token: str = ""
        self._token_at: float = 0.0
        self._user_name: str = ""

    def _clear_token(self) -> None:
        self._token = ""
        self._token_at = 0.0

    def reset_session(self) -> None:
        self._clear_token()
        self._user_name = ""

    def _clear_domain_cookies(self, jar: http.cookiejar.CookieJar) -> None:
        for c in list(jar):
            if self.domain in (c.domain or "").lower():
                try:
                    jar.clear(c.domain, c.path, c.name)
                except KeyError:
                    pass

    def _follow_https(self, jar: http.cookiejar.CookieJar, start_url: str):
        """跟随 CAS 跳转并将明文 http:// 升级为 https://（避免 80 端口超时）。"""
        op = self._opener_factory(jar, follow_redirects=False)
        u = start_url
        last = None
        for _ in range(8):
            res = fetch_url(op, u, timeout=HTTP_TIMEOUT, system=self.system_id, allow_redirect_codes=True, check_maintenance=False)
            last = res
            loc = res.headers.get("location") or ""
            if res.status in (301, 302, 303, 307, 308) and loc:
                u = urllib.parse.urljoin(u, loc)
                if u.startswith(f"http://{self.domain}"):
                    u = "https://" + u[len("http://") :]
                continue
            break
        if last is None:
            raise SchemaChangedError(f"{self.campus_label}羽毛球馆未返回有效响应", system=self.system_id)
        if "uia.njfu.edu.cn/authserver/login" in last.url or 'id="fm1"' in last.text:
            raise AuthExpiredError(f"{self.campus_label}羽毛球馆统一身份认证会话失效", system=self.system_id)
        return last

    def _ensure_login(self, jar: http.cookiejar.CookieJar) -> None:
        if self._token and (time.time() - self._token_at) < 1200.0:
            return
        last_err: Optional[Exception] = None
        for attempt in range(2):
            if attempt > 0:
                self._clear_domain_cookies(jar)
                time.sleep(0.3)
            res = self._follow_https(jar, f"{self.origin}{self.prefix}/publicForWard/forwordJsp?url=console/page/login")
            m_name = re.search(r"var\s+name\s*=\s*['\"]([^'\"]+)['\"]", res.text)
            m_pass = re.search(r"var\s+password\s*=\s*['\"]([^'\"]+)['\"]", res.text)
            if not m_name or (self._require_password and not m_pass):
                raise AuthExpiredError(f"{self.campus_label}羽毛球馆未能完成 CAS 身份注入", system=self.system_id)

            login_obj: dict[str, Any] = {"parameter": "login", "name": m_name.group(1)}
            if m_pass:
                login_obj["password"] = m_pass.group(1)

            op = self._opener_factory(jar, follow_redirects=False)
            body = urllib.parse.urlencode({"json": json.dumps(login_obj, separators=(",", ":"))}).encode("utf-8")
            req = urllib.request.Request(
                f"{self.origin}{self.prefix}/publicForWard/forWard",
                data=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest",
                    "Origin": self.origin,
                    "Referer": res.url or f"{self.origin}{self.prefix}/publicForWard/forwordJsp?url=console/page/login",
                },
                method="POST",
            )
            rl = fetch_url(op, req, timeout=HTTP_TIMEOUT, system=self.system_id, allow_redirect_codes=True, check_maintenance=False)
            if rl.status in (301, 302, 401, 403):
                raise AuthExpiredError(f"{self.campus_label}羽毛球馆登录态失效", system=self.system_id)
            if rl.status == 404 and ("/publicForWard/null" in rl.text or not rl.text.strip()):
                last_err = MaintenanceError(
                    f"{self.campus_label}羽毛球馆后端服务暂不可用（疑似校方维护、重启或处于非开放时段；接口未变更，请稍后再试）",
                    system=self.system_id,
                    http_status=rl.status,
                )
                continue
            if rl.status == 404 or not rl.text.strip():
                last_err = SchemaChangedError(
                    f"{self.campus_label}羽毛球馆登录接口返回 HTTP {rl.status}（代理或会话抖动）",
                    system=self.system_id,
                    http_status=rl.status,
                )
                continue
            try:
                dl = json.loads(rl.text)
            except json.JSONDecodeError as e:
                last_err = SchemaChangedError(
                    f"{self.campus_label}羽毛球馆登录接口未返回合法 JSON（HTTP {rl.status}）",
                    system=self.system_id,
                    http_status=rl.status,
                    detail=rl.text[:200],
                )
                continue
            if str(dl.get("code")) != "1000" or not dl.get("logintoken"):
                raise AuthExpiredError(
                    f"{self.campus_label}羽毛球馆登录失败：{dl.get('message') or dl.get('msg') or '未知原因'}",
                    system=self.system_id,
                )
            self._token = str(dl["logintoken"])
            self._token_at = time.time()
            self._user_name = str(dl.get("name") or "")
            return
        if last_err is not None:
            raise last_err

    def _forward(self, jar: http.cookiejar.CookieJar, payload: dict[str, Any]) -> dict[str, Any]:
        last_err: Optional[Exception] = None
        for attempt in range(2):
            if attempt > 0:
                self._clear_token()
                self._clear_domain_cookies(jar)
                time.sleep(0.3)
            self._ensure_login(jar)
            op = self._opener_factory(jar, follow_redirects=False)
            body = urllib.parse.urlencode(
                {"logintoken": self._token, "json": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{self.origin}{self.prefix}/publicForWard/forWard",
                data=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest",
                    "Origin": self.origin,
                    "Referer": f"{self.origin}{self.prefix}/publicForWard/forwordJsp?url=console/page/reservation",
                },
                method="POST",
            )
            res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system=self.system_id, allow_redirect_codes=True, check_maintenance=False)
            if res.status in (301, 302, 401, 403):
                self._clear_token()
                raise AuthExpiredError(f"{self.campus_label}羽毛球馆会话已过期", system=self.system_id)
            if res.status == 404 and ("/publicForWard/null" in res.text or not res.text.strip()):
                last_err = MaintenanceError(
                    f"{self.campus_label}羽毛球馆后端服务暂不可用（疑似校方维护、重启或处于非开放时段；接口未变更，请稍后再试）",
                    system=self.system_id,
                    http_status=res.status,
                )
                continue
            if res.status == 404 or not res.text.strip():
                last_err = SchemaChangedError(
                    f"{self.campus_label}羽毛球馆转发接口返回 HTTP {res.status}",
                    system=self.system_id,
                    http_status=res.status,
                )
                continue
            try:
                obj = json.loads(res.text)
            except json.JSONDecodeError as e:
                last_err = SchemaChangedError(
                    f"{self.campus_label}羽毛球馆转发接口未返回合法 JSON（HTTP {res.status}）",
                    system=self.system_id,
                    http_status=res.status,
                )
                continue
            if str(obj.get("code")) != "1000" and any(k in str(obj.get("msg") or obj.get("message") or "") for k in ("登录", "token", "过期", "失效")):
                self._clear_token()
                raise AuthExpiredError(f"{self.campus_label}羽毛球馆令牌已失效", system=self.system_id)
            return obj
        assert last_err is not None
        raise last_err

    def _fetch_notice(self, jar: http.cookiejar.CookieJar) -> dict[str, Any]:
        op = self._opener_factory(jar, follow_redirects=False)
        req = urllib.request.Request(
            f"{self.origin}{self.prefix}/loginAPI/getGGDataInfo",
            data=b"",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": self.origin,
            },
            method="POST",
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system=self.system_id, allow_redirect_codes=True, check_maintenance=False)
        if res.status != 200:
            return {"open": None, "notice": ""}
        try:
            d = json.loads(res.text)
        except json.JSONDecodeError:
            return {"open": None, "notice": ""}
        return {
            "open": str(d.get("use") or "") == "1",
            "notice": _clean_html(str(d.get("info") or "")),
        }

    def get_status(self) -> dict[str, Any]:
        """查询新庄 / 白马校区羽毛球馆开放公告、个人预约记录与系统通知。"""

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_login(jar)
            notice = self._fetch_notice(jar)
            my_raw = self._forward(jar, {"parameter": "getMyReservation"})
            reservations = parse_sports_reservations_payload(my_raw, campus_label=self.campus_label)
            messages: list[dict[str, Any]] = []
            try:
                msg_raw = self._forward(jar, {"parameter": "getMessageList"})
                messages = parse_sports_messages_payload(msg_raw)
            except SchemaChangedError:
                messages = []
            return self.envelope(
                campus=self.campus_label,
                memberName=self._user_name,
                systemOpen=notice["open"],
                notice=notice["notice"],
                bookableWeekDates=next_week_dates(),
                reservationCount=len(reservations),
                reservations=reservations,
                messageCount=len(messages),
                messages=messages,
            )

        return self.authenticated(action)

    def get_grid(self, *, date: str = "", venue: str = "", only_available: bool = False) -> dict[str, Any]:
        """查询新庄 / 白马校区羽毛球馆指定日期的各时段与场地余量（默认下周一）。"""
        d_str = (date or "").strip()
        if d_str:
            if not _DATE_RE.match(d_str):
                raise InvalidArgumentError("date 格式须为 YYYY-MM-DD")
            try:
                datetime.date.fromisoformat(d_str)
            except ValueError as e:
                raise InvalidArgumentError(f"date 不是合法日期：{d_str}") from e
        else:
            d_str = next_week_dates()[0]["date"]

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_login(jar)
            notice = self._fetch_notice(jar)
            raw = self._forward(jar, {"parameter": "getVuenuSiteList", "cgid": "", "date": d_str})
            parsed = parse_sports_grid_payload(
                raw,
                date_str=d_str,
                campus_label=self.campus_label,
                venue=venue,
                only_available=only_available,
            )
            return self.envelope(
                systemOpen=notice["open"],
                notice=notice["notice"],
                bookableWeekDates=next_week_dates(),
                **parsed,
            )

        return self.authenticated(action)

    def sports_action(
        self,
        *,
        action: str,
        date: str = "",
        start_time: str = "",
        court_no: str = "",
        reservation_id: str = "",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """预约或取消新庄 / 白马校区羽毛球场地（默认 dryRun=true）。"""
        if action not in ("book", "cancel"):
            raise InvalidArgumentError("action 仅支持 book / cancel")

        def run(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            if action == "cancel":
                rid = (reservation_id or "").strip()
                if not rid:
                    raise InvalidArgumentError("action=cancel 时必须提供 reservationId")
                my_raw = self._forward(jar, {"parameter": "getMyReservation"})
                reservations = parse_sports_reservations_payload(my_raw, campus_label=self.campus_label)
                target = next((r for r in reservations if r["reservationId"] == rid), None)
                if not target:
                    raise InvalidArgumentError(f"未在当前预约记录中找到编号 {rid}")
                if dry_run:
                    return self.envelope(
                        dryRun=True,
                        executed=False,
                        preview={"action": "cancel", "campus": self.campus_label, **target},
                        hint="已核对取消预约信息（尚未提交）。待用户确认后传 dryRun=false 取消预约。",
                    )
                res = self._forward(jar, {"parameter": "cancelReservation", "id": rid})
                if str(res.get("code")) != "1000":
                    raise InvalidArgumentError(f"{self.campus_label}羽毛球馆取消失败：{res.get('msg') or res.get('message') or res}")
                return self.envelope(
                    dryRun=False,
                    executed=True,
                    action="cancel",
                    campus=self.campus_label,
                    reservationId=rid,
                    serverMessage=str(res.get("msg") or res.get("message") or "取消成功"),
                )

            # action == "book"
            d_str = (date or "").strip()
            if not _DATE_RE.match(d_str):
                raise InvalidArgumentError("action=book 时 date 必须为 YYYY-MM-DD")
            st = (start_time or "").strip()
            cno = str(court_no or "").strip()
            if not st or not cno:
                raise InvalidArgumentError("action=book 时必须提供 startTime（如 17:15）与 courtNo（如 1）")

            grid_raw = self._forward(jar, {"parameter": "getVuenuSiteList", "cgid": "", "date": d_str})
            grid = parse_sports_grid_payload(grid_raw, date_str=d_str, campus_label=self.campus_label)
            matched_slot = next((s for s in grid["slots"] if s["startTime"] == st or s["timeRange"] == st), None)
            if not matched_slot:
                avail_times = [s["startTime"] for s in grid["slots"]]
                raise InvalidArgumentError(f"{d_str} 未找到时段 {st}，可选开始时间：{' / '.join(avail_times) if avail_times else '当前无开放时段'}")
            matched_court = next((c for c in matched_slot["courts"] if c["courtNo"] == cno), None)
            if not matched_court:
                raise InvalidArgumentError(f"未找到场地号 {cno}")
            if not matched_court["available"]:
                raise InvalidArgumentError(
                    f"{d_str} {matched_slot['timeRange']} {matched_court['venue']} {cno}号场当前不可约（{matched_court['statusLabel']}）"
                )

            info_raw = self._forward(jar, {"parameter": "getVuenuSiteInfo", "id": matched_court["slotId"]})
            if str(info_raw.get("code")) != "1000":
                raise InvalidArgumentError(f"获取场地价格/信息失败：{info_raw.get('msg') or info_raw.get('message') or info_raw}")
            money = str(info_raw.get("money") if info_raw.get("money") is not None else matched_court["price"])

            preview = {
                "action": "book",
                "campus": self.campus_label,
                "memberName": self._user_name,
                "venue": matched_court["venue"],
                "courtNo": matched_court["courtNo"],
                "date": d_str,
                "weekday": grid["weekday"],
                "startTime": matched_slot["startTime"],
                "endTime": matched_slot["endTime"],
                "price": money,
                "slotId": matched_court["slotId"],
            }
            if dry_run:
                return self.envelope(
                    dryRun=True,
                    executed=False,
                    preview=preview,
                    hint=f"已核对{self.campus_label}羽毛球场地余量与费用（尚未提交）。待用户确认后传 dryRun=false 提交预约。",
                )

            save_payload = {
                "parameter": "saveReservation",
                "yydate": d_str,
                "yytime": matched_slot["startTime"],
                "yyjg": money,
                "cgid": matched_court["cgid"],
                "siteid": matched_court["siteId"],
                "cdbh": matched_court["courtNo"],
                "sdatetime": matched_slot["startTime"],
                "edatetime": matched_slot["endTime"],
                "id": matched_court["slotId"],
            }
            res = self._forward(jar, save_payload)
            if str(res.get("code")) != "1000":
                raise InvalidArgumentError(f"{self.campus_label}羽毛球馆预约失败：{res.get('msg') or res.get('message') or res}")
            return self.envelope(
                dryRun=False,
                executed=True,
                action="book",
                preview=preview,
                serverMessage=str(res.get("msg") or res.get("message") or "预约成功"),
            )

        return self.authenticated(run)
