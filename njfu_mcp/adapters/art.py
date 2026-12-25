"""南京林业大学艺术演出 / 室内活动预约适配器（nlzhxg.njfu.edu.cn）。"""

from __future__ import annotations

import datetime as dt
import gzip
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

NLZHXG_ORIGIN = "https://nlzhxg.njfu.edu.cn"
NLZHXG_CAS_SERVICE = f"{NLZHXG_ORIGIN}/?app=home&cas=1&weCom=2"
_BJ_TZ = dt.timezone(dt.timedelta(hours=8))


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def _fmt_ts(sec: Any) -> str:
    if sec in (None, "", 0):
        return ""
    try:
        return dt.datetime.fromtimestamp(float(sec), tz=_BJ_TZ).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OSError):
        return str(sec)


def parse_art_event_item(item: dict[str, Any]) -> dict[str, Any]:
    room = item.get("room") if isinstance(item.get("room"), dict) else {}
    bldg = room.get("building") if isinstance(room.get("building"), dict) else {}
    t_info = item.get("time") if isinstance(item.get("time"), dict) else {}
    s_info = item.get("signUpTime") if isinstance(item.get("signUpTime"), dict) else {}
    now_ts = time.time()
    su_start = float(s_info.get("start") or 0)
    su_end = float(s_info.get("end") or 0)
    ev_end = float(t_info.get("end") or 0)
    if su_start and su_end and su_start <= now_ts <= su_end:
        stage = "可预约"
    elif su_start and now_ts < su_start:
        stage = "未开始报名"
    elif ev_end and now_ts < ev_end:
        stage = "报名已截止"
    else:
        stage = "已结束"
    return {
        "eventId": int(item.get("id") or 0),
        "title": str(item.get("theme") or "").strip(),
        "summary": str(item.get("summary") or "").strip(),
        "venue": "-".join(p for p in (str(bldg.get("detail") or bldg.get("name") or "").strip(), str(room.get("name") or "").strip()) if p),
        "capacity": int(room.get("capacity") or 0),
        "startTime": _fmt_ts(t_info.get("start")),
        "endTime": _fmt_ts(t_info.get("end")),
        "signUpStart": _fmt_ts(su_start),
        "signUpEnd": _fmt_ts(su_end),
        "stage": stage,
        "bookable": stage == "可预约",
    }


def parse_art_seat_availability(detail: dict[str, Any], attendees: dict[str, Any]) -> dict[str, Any]:
    """合并活动座位布局与占座记录，提取我的已选座位与剩余可选座位。"""
    act = detail.get("activity") if isinstance(detail.get("activity"), dict) else {}
    room = act.get("room") if isinstance(act.get("room"), dict) else (detail.get("room") if isinstance(detail.get("room"), dict) else {})
    capacity = int(room.get("capacity") or 0)

    seats_raw = detail.get("seats") if isinstance(detail.get("seats"), list) else []
    if not seats_raw and isinstance(room.get("seats"), list):
        seats_raw = room["seats"]

    others_map = attendees.get("others") if isinstance(attendees.get("others"), dict) else {}
    mine_raw = (
        detail.get("myAttendees")
        or attendees.get("mine")
        or attendees.get("self")
        or attendees.get("mySeats")
        or []
    )
    occupied_ids: set[int] = set()
    for k, v in others_map.items():
        if v:
            try:
                occupied_ids.add(int(k))
            except (ValueError, TypeError):
                pass

    my_seats: list[dict[str, Any]] = []
    if isinstance(mine_raw, list):
        for m in mine_raw:
            if not isinstance(m, dict):
                continue
            s = m.get("seat") if isinstance(m.get("seat"), dict) else m
            sid = s.get("id")
            if sid is not None:
                try:
                    occupied_ids.add(int(sid))
                except (ValueError, TypeError):
                    pass
            my_seats.append({"seatId": sid, "seatName": str(s.get("name") or "").strip()})
    elif isinstance(mine_raw, dict):
        for k, v in mine_raw.items():
            try:
                occupied_ids.add(int(k))
            except (ValueError, TypeError):
                pass
            if isinstance(v, list) and v and isinstance(v[0], dict):
                s = v[0].get("seat") if isinstance(v[0].get("seat"), dict) else {}
                my_seats.append({"seatId": s.get("id") or k, "seatName": str(s.get("name") or "").strip()})

    available: list[dict[str, Any]] = []
    total_seats = 0
    for s in seats_raw:
        if not isinstance(s, dict):
            continue
        sid = s.get("id")
        if sid is None:
            continue
        total_seats += 1
        try:
            sid_int = int(sid)
        except (ValueError, TypeError):
            continue
        if s.get("status") == 0 or sid_int in occupied_ids:
            continue
        available.append({"seatId": sid_int, "seatName": str(s.get("name") or "").strip()})

    effective_total = total_seats or capacity
    effective_avail = len(available) if total_seats else max(0, capacity - len(occupied_ids))
    return {
        "seatLimit": int(attendees.get("seatLimit") or 1),
        "mySeats": my_seats,
        "occupiedCount": len(occupied_ids),
        "totalSeats": effective_total,
        "availableCount": effective_avail,
        "availableSeats": available,
    }


class ArtAdapter(CampusAdapter):
    """艺术演出 / 室内活动预约适配器（支持查询演出列表、场次详情与余座、选座预约与退座）。"""

    system_id = "art"
    origin = NLZHXG_ORIGIN
    domain = "nlzhxg.njfu.edu.cn"
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, opener_factory=None) -> None:
        super().__init__(auth, origin=NLZHXG_ORIGIN, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token_cookie: str = ""
        self._token_exp: float = 0.0

    def _clear_token(self) -> None:
        self._token_cookie = ""
        self._token_exp = 0.0

    def _ensure_login(self, jar: http.cookiejar.CookieJar) -> str:
        if self._token_cookie and (self._token_exp - 120.0) > time.time():
            return self._token_cookie
        op_no = self._opener_factory(jar, follow_redirects=False)
        cas_url = "https://uia.njfu.edu.cn/authserver/login?service=" + urllib.parse.quote(NLZHXG_CAS_SERVICE, safe="")
        r_st = fetch_url(op_no, cas_url, timeout=HTTP_TIMEOUT, system="art", allow_redirect_codes=True, check_maintenance=False)
        loc = r_st.headers.get("location") or ""
        ticket = (urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("ticket") or [""])[0]
        if not ticket:
            raise AuthExpiredError("艺术演出预约系统统一认证未签发 CAS 票据", system="art")

        op = self._opener_factory(jar, follow_redirects=True)
        req = urllib.request.Request(
            f"{NLZHXG_ORIGIN}/oauth/cas/1",
            data=urllib.parse.urlencode({"ticket": ticket}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "Referer": NLZHXG_CAS_SERVICE,
            },
            method="POST",
        )
        rv = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="art", check_maintenance=False)
        try:
            vd = json.loads(_decode_body(rv.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("艺术演出系统 CAS 登录未返回合法 JSON", system="art") from e
        tok_obj = vd.get("token") if isinstance(vd.get("token"), dict) else {}
        tname = str(tok_obj.get("name") or "cas").strip()
        tval = str(tok_obj.get("value") or "").strip()
        if not tval:
            raise AuthExpiredError("艺术演出预约系统未返回访问令牌", system="art")
        self._token_cookie = f"token-{tname}={tval}"
        self._token_exp = time.time() + 3600.0
        return self._token_cookie

    def _api(
        self,
        jar: http.cookiejar.CookieJar,
        path: str,
        *,
        method: str = "GET",
        form_data: Optional[list[tuple[str, Any]]] = None,
    ) -> Any:
        ck = self._ensure_login(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        hdrs = {
            "Cookie": ck,
            "Accept": "application/json",
            "Referer": NLZHXG_CAS_SERVICE,
        }
        data = None
        if method.upper() == "POST":
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode(form_data or []).encode("utf-8")
        req = urllib.request.Request(f"{NLZHXG_ORIGIN}/{path.lstrip('/')}", data=data, headers=hdrs, method=method.upper())
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="art", check_maintenance=False)
        if res.status == 401:
            self._clear_token()
            raise AuthExpiredError("艺术演出预约系统登录态已失效", system="art")
        txt = _decode_body(res.body).strip()
        if not txt:
            return {}
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            return {"raw": txt}

    def query_events(
        self,
        *,
        event_id: int = 0,
        page: int = 1,
        limit: int = 20,
        only_bookable: bool = False,
    ) -> dict[str, Any]:
        """只读查询艺术演出列表（不传 event_id）或单场演出详情与余座/本人预约情况（传 event_id）。"""
        pg = max(1, int(page or 1))
        ps = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            if event_id and int(event_id) > 0:
                eid = int(event_id)
                det = self._api(jar, f"semiOpen/activities/indoorDetail/{eid}", method="GET")
                time.sleep(0.15)
                atd = self._api(jar, f"ucenter/activities/indoorAttendees/{eid}", method="GET")
                act = det.get("activity") if isinstance(det, dict) and isinstance(det.get("activity"), dict) else {}
                ev_info = parse_art_event_item({**act, "id": eid})
                seat_info = parse_art_seat_availability(det if isinstance(det, dict) else {}, atd if isinstance(atd, dict) else {})
                return self.envelope(
                    scope="detail",
                    event=ev_info,
                    seatLimit=seat_info["seatLimit"],
                    mySeats=seat_info["mySeats"],
                    totalSeats=seat_info["totalSeats"],
                    occupiedCount=seat_info["occupiedCount"],
                    availableCount=seat_info["availableCount"],
                    availableSeatsSample=seat_info["availableSeats"][:60],
                )

            raw = self._api(
                jar,
                "semiOpen/activities/indoorList",
                method="POST",
                form_data=[("page", pg), ("pageSize", ps)],
            )
            lst = raw.get("list") if isinstance(raw, dict) and isinstance(raw.get("list"), list) else []
            events = [parse_art_event_item(it) for it in lst if isinstance(it, dict)]
            if only_bookable:
                events = [e for e in events if e["bookable"]]
            return self.envelope(
                scope="list",
                total=int(raw.get("total") or len(events)) if isinstance(raw, dict) else len(events),
                count=len(events),
                events=events,
            )

        return self.authenticated(action)

    def seat_action(
        self,
        *,
        action: str,
        event_id: int,
        seat_ids: Optional[list[int]] = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """艺术演出选座预约（book）或退座取消（cancel），默认 dryRun=True。"""
        if action not in ("book", "cancel"):
            raise InvalidArgumentError("action 仅支持 book / cancel")
        eid = int(event_id or 0)
        if eid <= 0:
            raise InvalidArgumentError("必须提供有效的 eventId（演出活动 ID）")

        clean_seats: list[int] = []
        if action == "book":
            if not seat_ids:
                raise InvalidArgumentError("预约座位（action=book）时必须提供 seatIds 列表")
            for s in seat_ids:
                try:
                    si = int(s)
                    if si > 0:
                        clean_seats.append(si)
                except (ValueError, TypeError) as e:
                    raise InvalidArgumentError(f"非法座位 ID：{s!r}") from e
            if not clean_seats:
                raise InvalidArgumentError("seatIds 不能为空")

        def op_fn(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            det = self._api(jar, f"semiOpen/activities/indoorDetail/{eid}", method="GET")
            time.sleep(0.15)
            atd = self._api(jar, f"ucenter/activities/indoorAttendees/{eid}", method="GET")
            act = det.get("activity") if isinstance(det, dict) and isinstance(det.get("activity"), dict) else {}
            ev_info = parse_art_event_item({**act, "id": eid})
            seat_info = parse_art_seat_availability(det if isinstance(det, dict) else {}, atd if isinstance(atd, dict) else {})

            if action == "book":
                if len(clean_seats) > seat_info["seatLimit"]:
                    raise InvalidArgumentError(f"本场演出限选 {seat_info['seatLimit']} 个座位，当前传入 {len(clean_seats)} 个")
                if dry_run:
                    return self.envelope(
                        action="book",
                        dryRun=True,
                        submitted=False,
                        event=ev_info,
                        seatIds=clean_seats,
                        seatLimit=seat_info["seatLimit"],
                        mySeats=seat_info["mySeats"],
                        message="未实际提交，请向用户确认演出场次与座位后再预约。",
                    )
                form_pairs: list[tuple[str, Any]] = [("seats[]", sid) for sid in clean_seats]
                resp = self._api(jar, f"ucenter/activities/bookSeats/{eid}", method="POST", form_data=form_pairs)
                return self.envelope(
                    action="book",
                    dryRun=False,
                    submitted=True,
                    event=ev_info,
                    seatIds=clean_seats,
                    response=resp,
                )

            # action == "cancel"
            if dry_run:
                return self.envelope(
                    action="cancel",
                    dryRun=True,
                    submitted=False,
                    event=ev_info,
                    mySeats=seat_info["mySeats"],
                    message="未实际提交，请向用户确认后将退掉本场已选座位。",
                )
            resp = self._api(jar, f"ucenter/activities/giveupSeats/{eid}", method="POST", form_data=[])
            return self.envelope(
                action="cancel",
                dryRun=False,
                submitted=True,
                event=ev_info,
                response=resp,
            )

        return self.authenticated(op_fn)
