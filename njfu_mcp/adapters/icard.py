"""校园一卡通管理系统适配器（icard.njfu.edu.cn）：卡账户、收支统计与账单明细。"""

from __future__ import annotations

import base64
import datetime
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

ICARD_ORIGIN = "https://icard.njfu.edu.cn"
ICARD_DOMAIN = "icard.njfu.edu.cn"
ICARD_SSO_URL = (
    "https://icard.njfu.edu.cn/berserker-auth/cas/login/wisedu?"
    "targetUrl=https%3A%2F%2Ficard.njfu.edu.cn%2Fberserker-base%2Fredirect"
    "%3Furl%3Dhttps%253A%252F%252Ficard.njfu.edu.cn%252Fcampus-card-pc%252FcampusCard"
    "%253Fname%253DcampusCard%2526visitor%253D0%2526appId%253D14%2526synAccessSource%253Dpc"
    "%2526source%253Dpc%2526type%253Dapp%26type%3Durl"
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_BILL_TYPE_MAP = {
    "all": "",
    "consume": "1",
    "recharge": "2",
    "refund": "3",
    "qr": "4",
}

DORM_ELECTRICITY_GROUPS: tuple[dict[str, str], ...] = (
    {"feeitemid": "528", "campus": "新庄校区", "group": "其他公寓", "description": "新庄本部大部分学生公寓（空调与照明分表）"},
    {"feeitemid": "489", "campus": "新庄校区", "group": "研究生楼及9-13幢照明", "description": "研究生A/B幢、学生公寓9-13幢照明及工培中心"},
    {"feeitemid": "429", "campus": "新庄校区", "group": "玄武公寓", "description": "玄武公寓19-21栋及部分照明"},
    {"feeitemid": "490", "campus": "白马校区", "group": "杉苑1-5幢、竹苑1幢", "description": "白马校区杉苑1-5幢、竹苑1幢电费"},
    {"feeitemid": "608", "campus": "白马校区", "group": "竹苑2-6幢", "description": "白马校区竹苑2-6幢电费"},
    {"feeitemid": "548", "campus": "淮安校区", "group": "学生公寓", "description": "淮安校区学生公寓1-12号楼电费"},
)

_CN_NUM_MAP = {
    "十三": "13",
    "十二": "12",
    "十一": "11",
    "十": "10",
    "九": "9",
    "八": "8",
    "七": "7",
    "六": "6",
    "五": "5",
    "四": "4",
    "三": "3",
    "二": "2",
    "一": "1",
}


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def _mask_phone(val: Any) -> str:
    s = re.sub(r"\s+", "", str(val or ""))
    if re.fullmatch(r"1\d{10}", s):
        return s[:3] + "****" + s[-4:]
    return s


def _normalize_building_text(text: str) -> str:
    """将楼栋名称标准化便于匹配（如 '09栋空调' / '学生公寓9幢' / '九栋照明' -> '9栋...'）。"""
    s = re.sub(r"\s+", "", (text or "").strip())
    for cn, num in _CN_NUM_MAP.items():
        s = s.replace(cn, num)
    s = s.replace("幢", "栋").replace("号楼", "栋").replace("楼", "栋")
    s = re.sub(r"0+(\d+)", r"\1", s)
    return s.lower()


def _building_matches(query: str, candidate: str, *, meter: str = "all") -> bool:
    if meter == "ac" and "照明" in candidate:
        return False
    if meter == "light" and "空调" in candidate:
        return False
    q = _normalize_building_text(query)
    c = _normalize_building_text(candidate)
    if not q:
        return False
    if q == c:
        return True
    # 去掉“学生公寓”前缀后比对，并避免 '1栋' 误匹配 '11栋' 或 '21栋'
    c_short = c.replace("学生公寓", "")
    q_short = q.replace("学生公寓", "")
    m_q = re.match(r"^(\d+)栋", q_short)
    m_c = re.match(r"^(\d+)栋", c_short)
    if m_q and m_c:
        if m_q.group(1) != m_c.group(1):
            return False
        # 如用户额外指定了“空调”或“照明”，需一并匹配
        if "空调" in q_short and "空调" not in c_short:
            return False
        if "照明" in q_short and "照明" not in c_short:
            return False
        return True
    return bool(q_short and (q_short == c_short or q_short in c_short))


def parse_electricity_reading(payload: Any) -> dict[str, Any]:
    """解析 /charge/feeitem/getThirdData (type=IEC) 返回的房间电表读数。"""
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise SchemaChangedError("电费查询接口返回异常结构", system="icard", detail=str(payload)[:200])
    mp = payload.get("map") if isinstance(payload.get("map"), dict) else {}
    show_data = mp.get("showData") if isinstance(mp.get("showData"), dict) else None
    raw_data = mp.get("data") if isinstance(mp.get("data"), dict) else {}
    tipinfo = str(mp.get("tipinfo") or "").strip()

    if not show_data:
        return {
            "found": False,
            "tip": tipinfo or "未查到该房间电表信息",
            "remainingKwh": None,
            "remainingFee": None,
            "showData": None,
        }

    joined = " ".join(f"{k}:{v}" for k, v in show_data.items())
    norm = re.sub(r"\s+", "", joined)
    m_kwh = re.search(
        r"(?:房间当前剩余电量|剩余总电量|当前剩余电量|剩余电量|可用电量|剩余度数|房间电量|电量)(?:为|是)?[:：]?(-?\d+(?:\.\d+)?)\s*(?:千瓦时|度|kWh)",
        norm,
        re.I,
    )
    m_fee = re.search(r"(?:剩余电费|电费余额|余额)(?:为|是)?[:：]?[¥￥]?(-?\d+(?:\.\d+)?)\s*元", norm)
    return {
        "found": True,
        "remainingKwh": float(m_kwh.group(1)) if m_kwh else None,
        "remainingFee": float(m_fee.group(1)) if m_fee else None,
        "showData": show_data,
        "meterInfo": {
            "area": str(raw_data.get("areaName") or raw_data.get("area") or "").strip(),
            "building": str(raw_data.get("buildingName") or raw_data.get("building") or "").strip(),
            "floor": str(raw_data.get("floorName") or raw_data.get("floor") or "").strip(),
            "room": str(raw_data.get("roomName") or raw_data.get("room") or "").strip(),
        },
        "tip": tipinfo,
    }


def parse_charge_orders(payload: Any, feeitem_names: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """解析 /charge/order/personal_data 返回的校园缴费订单列表。"""
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise SchemaChangedError("一卡通缴费订单接口返回异常结构", system="icard", detail=str(payload)[:200])
    names = feeitem_names or {}
    raw_list = payload.get("orderList") if isinstance(payload.get("orderList"), list) else []
    status_map = {0: "待支付", 1: "已完成", 2: "已取消", 3: "已退款", 4: "支付失败"}
    items: list[dict[str, Any]] = []
    for o in raw_list:
        if not isinstance(o, dict):
            continue
        dets = []
        for d in o.get("orderDetailList") or []:
            if not isinstance(d, dict):
                continue
            fid = str(d.get("feeitemid") or "")
            dets.append(
                {
                    "feeitemId": fid,
                    "feeitemName": str(d.get("feeitemname") or names.get(fid) or "").strip(),
                    "amount": d.get("tranamt"),
                    "remark": str(d.get("remark") or "").strip(),
                }
            )
        st = o.get("status")
        items.append(
            {
                "orderId": str(o.get("orderid") or "").strip(),
                "amount": o.get("tranamt"),
                "actualAmount": o.get("actulamt"),
                "currency": "CNY",
                "status": status_map.get(st, str(st)),
                "statusCode": st,
                "commitTime": str(o.get("commitdate") or "").strip(),
                "successTime": str(o.get("successdate") or "").strip(),
                "source": str(o.get("source") or "").strip(),
                "items": dets,
            }
        )
    return {"count": len(items), "orders": items}


def _decode_jwt_exp(token: str) -> float:
    parts = (token or "").split(".")
    if len(parts) != 3:
        return time.time() + 1800
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        obj = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8", "replace"))
        if isinstance(obj, dict) and obj.get("exp"):
            return float(obj["exp"])
    except Exception:
        pass
    return time.time() + 1800


def _fen_to_yuan(val: Any) -> float:
    try:
        return round(float(val or 0) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


def _mask_bank_card(val: Any) -> str:
    s = re.sub(r"\s+", "", str(val or ""))
    if len(s) >= 10:
        return s[:4] + "****" + s[-4:]
    return s


def parse_icard_account(payload: Any) -> dict[str, Any]:
    """解析 /berserker-app/ykt/tsm/queryCurrentCard，金额统一换算为元并脱敏银行卡与凭证。"""
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise SchemaChangedError("一卡通账户接口返回异常", system="icard", detail=str(payload)[:200])
    cards = (payload.get("data") or {}).get("card") if isinstance(payload.get("data"), dict) else None
    if not isinstance(cards, list) or not cards:
        raise SchemaChangedError("一卡通账户接口未返回卡片信息", system="icard")
    c = cards[0] if isinstance(cards[0], dict) else {}
    lost = int(c.get("lostflag") or 0) == 1
    frozen = int(c.get("freezeflag") or 0) == 1
    status = "已挂失" if lost else ("已冻结" if frozen else "正常")
    return {
        "cardName": str(c.get("cardname") or "").strip(),
        "status": status,
        "lost": lost,
        "frozen": frozen,
        "balance": _fen_to_yuan(c.get("elec_accamt")),
        "unsettledAmount": _fen_to_yuan(c.get("unsettle_amount")),
        "dbBalance": _fen_to_yuan(c.get("db_balance")),
        "currency": "CNY",
        "autoTransferEnabled": int(c.get("autotrans_flag") or 0) == 1,
        "autoTransferAmount": _fen_to_yuan(c.get("autotrans_amt")),
        "singleLimit": _fen_to_yuan(c.get("singlelimit")),
        "dailyLimit": _fen_to_yuan(c.get("daycostlimit")),
        "bankCard": _mask_bank_card(c.get("bankacc")),
        "createdDate": str(c.get("createdate") or "").strip(),
    }


def parse_icard_bills(payload: Any) -> dict[str, Any]:
    """解析 /berserker-search/search/personal/turnover 账单流水（所有金额换算为元）。"""
    if not isinstance(payload, dict) or not payload.get("success"):
        raise SchemaChangedError("一卡通账单接口返回异常", system="icard", detail=str(payload)[:200])
    d = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    records = d.get("records") if isinstance(d.get("records"), list) else []
    items: list[dict[str, Any]] = []
    for r in records:
        if not isinstance(r, dict):
            continue
        tran_code = str(r.get("tranCode") or "").strip()
        type_id = str(r.get("typeId") or "").strip()
        turnover_type = str(r.get("turnoverType") or "").strip()
        pay_name = str(r.get("payName") or "").strip()
        resume = str(r.get("resume") or "").strip()
        is_income = (
            type_id in ("2", "3")
            or any(k in (turnover_type + pay_name + resume) for k in ("充值", "补助", "退款", "圈存", "转入"))
        )
        items.append(
            {
                "orderId": str(r.get("orderId") or "").strip(),
                "serialNo": r.get("fromJnNumber"),
                "time": str(r.get("jndatetimeStr") or r.get("effectdateStr") or "").strip(),
                "effectTime": str(r.get("effectdateStr") or "").strip(),
                "direction": "income" if is_income else "expense",
                "amount": _fen_to_yuan(r.get("tranamt")),
                "fee": _fen_to_yuan(r.get("feeAmt")),
                "balanceAfter": _fen_to_yuan(r.get("cardBalance") if r.get("cardBalance") is not None else r.get("ebagamt")),
                "currency": "CNY",
                "merchant": str(r.get("toMerchant") or "").strip(),
                "summary": resume,
                "category": turnover_type or pay_name,
                "payMethod": pay_name,
                "typeId": type_id,
                "tranCode": tran_code,
                "location": str(r.get("locationName") or "").strip(),
                "posCode": r.get("posCode"),
                "remark": str(r.get("remark") or "").strip(),
            }
        )
    return {
        "total": int(d.get("total") or len(items)),
        "page": int(d.get("current") or 1),
        "pageSize": int(d.get("size") or len(items)),
        "pages": int(d.get("pages") or 1),
        "count": len(items),
        "items": items,
    }


def parse_icard_stats(payload: Any) -> dict[str, float]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return {"income": 0.0, "expenses": 0.0}
    d = payload["data"]
    return {
        "income": _fen_to_yuan(d.get("income")),
        "expenses": _fen_to_yuan(d.get("expenses")),
    }


def _validate_date(val: str, name: str) -> str:
    s = (val or "").strip()
    if not _DATE_RE.match(s):
        raise InvalidArgumentError(f"{name} 格式须为 YYYY-MM-DD（例如 2026-12-01）")
    try:
        datetime.date.fromisoformat(s)
    except ValueError as e:
        raise InvalidArgumentError(f"{name} 不是合法日期：{s}") from e
    return s


class IcardAdapter(CampusAdapter):
    """南京林业大学一卡通管理系统（icard.njfu.edu.cn）只读适配器。"""

    system_id = "icard"
    origin = ICARD_ORIGIN
    domain = ICARD_DOMAIN
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, origin: str = ICARD_ORIGIN, opener_factory=None) -> None:
        super().__init__(auth, origin=origin, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token: str = ""
        self._token_exp: float = 0.0
        # 进程内 10 分钟电费分组与楼栋清单缓存，减少新庄/全校区重复拉目录耗时
        self._dorm_groups_cache: tuple[float, list[dict[str, str]]] = (0.0, [])
        self._buildings_cache: dict[str, tuple[float, dict[str, str], list[dict[str, str]]]] = {}

    def _clear_token(self) -> None:
        self._token = ""
        self._token_exp = 0.0

    def _ensure_token(self, jar: http.cookiejar.CookieJar) -> None:
        if self._token and (self._token_exp - 120.0) > time.time():
            return
        op = self._opener_factory(jar, follow_redirects=False)
        u = ICARD_SSO_URL
        last = None
        for _ in range(14):
            r = fetch_url(op, u, timeout=HTTP_TIMEOUT, system="icard", allow_redirect_codes=True, check_maintenance=False)
            last = r
            loc = r.headers.get("location") or ""
            if "synjones-auth=" in loc:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
                tok = (qs.get("synjones-auth") or [""])[0]
                if tok:
                    self._token = tok
                    self._token_exp = _decode_jwt_exp(tok)
                    return
            if r.status in (301, 302, 303, 307, 308) and loc:
                u = urllib.parse.urljoin(u, loc)
            else:
                break
        if last and ("uia.njfu.edu.cn/authserver/login" in last.url or 'id="fm1"' in last.text):
            raise AuthExpiredError("一卡通统一认证会话失效", system="icard")
        raise AuthExpiredError("一卡通系统未签发访问令牌（synjones-auth）", system="icard")

    def _get_json(self, jar: http.cookiejar.CookieJar, path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        self._ensure_token(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        full = self.origin.rstrip("/") + path
        if params:
            clean_p = {k: v for k, v in params.items() if v not in (None, "")}
            if clean_p:
                full += "?" + urllib.parse.urlencode(clean_p)
        req = urllib.request.Request(
            full,
            headers={
                "synjones-auth": f"bearer {self._token}",
                "Accept": "application/json, text/plain, */*",
                "Referer": f"{self.origin}/campus-card-pc/campusCard",
            },
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="icard", check_maintenance=False)
        if res.status == 401:
            self._clear_token()
            raise AuthExpiredError("一卡通访问令牌已过期（HTTP 401）", system="icard")
        try:
            obj = json.loads(_decode_body(res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError(f"一卡通接口 {path} 未返回合法 JSON", system="icard", detail=res.text[:200]) from e
        if isinstance(obj, dict) and obj.get("code") == 401:
            self._clear_token()
            raise AuthExpiredError("一卡通会话过期（code=401）", system="icard")
        return obj

    def _post_form_json(self, jar: http.cookiejar.CookieJar, path: str, form: dict[str, Any]) -> dict[str, Any]:
        self._ensure_token(jar)
        op = self._opener_factory(jar, follow_redirects=False)
        full = self.origin.rstrip("/") + path
        body = urllib.parse.urlencode({k: v for k, v in form.items() if v is not None}).encode("utf-8")
        req = urllib.request.Request(
            full,
            data=body,
            headers={
                "synjones-auth": f"bearer {self._token}",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Accept": "application/json, text/plain, */*",
                "Referer": f"{self.origin}/charge-pc/pays/{form.get('feeitemid', '')}",
            },
            method="POST",
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="icard", allow_redirect_codes=True, check_maintenance=False)
        if res.status == 401:
            self._clear_token()
            raise AuthExpiredError("一卡通访问令牌已过期（HTTP 401）", system="icard")
        try:
            obj = json.loads(_decode_body(res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError(f"一卡通接口 {path} 未返回合法 JSON", system="icard", detail=res.text[:200]) from e
        if isinstance(obj, dict) and obj.get("code") == 401:
            self._clear_token()
            raise AuthExpiredError("一卡通会话过期（code=401）", system="icard")
        return obj

    def get_summary(self, *, date_from: str = "", date_to: str = "") -> dict[str, Any]:
        today = datetime.date.today()
        d_to = _validate_date(date_to, "dateTo") if date_to else today.isoformat()
        d_from = _validate_date(date_from, "dateFrom") if date_from else today.replace(day=1).isoformat()

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            card_raw = self._get_json(jar, "/berserker-app/ykt/tsm/queryCurrentCard")
            account = parse_icard_account(card_raw)
            stats_raw = self._get_json(
                jar,
                "/berserker-search/statistics/turnover/count",
                {"timeFrom": d_from, "timeTo": d_to},
            )
            stats = parse_icard_stats(stats_raw)
            types_raw = self._get_json(jar, "/berserker-search/search/turnoverType")
            types = [
                {"id": str(t.get("id") or ""), "name": str(t.get("name") or "").strip()}
                for t in (types_raw.get("data") or [])
                if isinstance(t, dict) and t.get("name")
            ]
            return self.envelope(
                account=account,
                period={"dateFrom": d_from, "dateTo": d_to},
                statistics={"currency": "CNY", **stats},
                billTypes=types,
            )

        return self.authenticated(action)

    def get_bills(
        self,
        *,
        date_from: str = "",
        date_to: str = "",
        bill_type: str = "all",
        page: int = 1,
        limit: int = 20,
    ) -> dict[str, Any]:
        today = datetime.date.today()
        d_to = _validate_date(date_to, "dateTo") if date_to else today.isoformat()
        d_from = _validate_date(date_from, "dateFrom") if date_from else (today - datetime.timedelta(days=30)).isoformat()
        if d_from > d_to:
            raise InvalidArgumentError("dateFrom 不能晚于 dateTo")
        type_id = _BILL_TYPE_MAP.get(bill_type, bill_type if bill_type.isdigit() else None)
        if type_id is None:
            raise InvalidArgumentError("type 仅支持 all / consume / recharge / refund / qr 或数字类型 ID")

        pg = max(1, page)
        ps = max(1, min(100, limit))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            params: dict[str, Any] = {"timeFrom": d_from, "timeTo": d_to, "current": pg, "size": ps}
            if type_id:
                params["typeId"] = type_id
            raw = self._get_json(jar, "/berserker-search/search/personal/turnover", params)
            parsed = parse_icard_bills(raw)
            stats_raw = self._get_json(
                jar,
                "/berserker-search/statistics/turnover/count",
                {"timeFrom": d_from, "timeTo": d_to},
            )
            stats = parse_icard_stats(stats_raw)
            return self.envelope(
                period={"dateFrom": d_from, "dateTo": d_to},
                typeFilter=bill_type,
                statistics={"currency": "CNY", **stats},
                **parsed,
            )

        return self.authenticated(action)

    def _load_dorm_groups(self, jar: http.cookiejar.CookieJar) -> list[dict[str, str]]:
        """优先从官方 /config/campus_data.json 读取实时电费分组（10 分钟内存缓存），失败时回退内置清单。"""
        now = time.monotonic()
        cached_at, cached_groups = self._dorm_groups_cache
        if cached_groups and (now - cached_at) < 600.0:
            return [dict(g) for g in cached_groups]
        op = self._opener_factory(jar, follow_redirects=True)
        try:
            res = fetch_url(op, f"{self.origin}/config/campus_data.json", timeout=HTTP_TIMEOUT, system="icard", check_maintenance=False)
            raw = json.loads(_decode_body(res.body))
            groups: list[dict[str, str]] = []
            for c in raw.get("data") or []:
                if not isinstance(c, dict):
                    continue
                cname = str(c.get("name") or "").strip()
                cdesc = str(c.get("description") or "").strip()
                for app in c.get("apps") or []:
                    if not isinstance(app, dict):
                        continue
                    url = str(app.get("url") or "")
                    m = re.search(r"feeitemid=(\d+)", url)
                    if m:
                        groups.append(
                            {
                                "feeitemid": m.group(1),
                                "campus": cname,
                                "group": str(app.get("name") or "").strip(),
                                "description": cdesc,
                            }
                        )
            if groups:
                self._dorm_groups_cache = (now, groups)
                return [dict(g) for g in groups]
        except Exception:
            pass
        return [dict(g) for g in DORM_ELECTRICITY_GROUPS]

    def _fetch_group_buildings(self, jar: http.cookiejar.CookieJar, feeitemid: str) -> tuple[dict[str, str], list[dict[str, str]]]:
        now = time.monotonic()
        cached = self._buildings_cache.get(feeitemid)
        if cached and (now - cached[0]) < 600.0:
            return cached[1], cached[2]
        d0 = self._post_form_json(jar, "/charge/feeitem/getThirdData", {"feeitemid": feeitemid, "type": "select", "level": "0"})
        campuses = (d0.get("map") or {}).get("data") or []
        if not campuses or not isinstance(campuses[0], dict):
            return {}, []
        c0 = campuses[0]
        d1 = self._post_form_json(
            jar,
            "/charge/feeitem/getThirdData",
            {"feeitemid": feeitemid, "type": "select", "level": "1", "campus": c0.get("value", "")},
        )
        blds = [b for b in ((d1.get("map") or {}).get("data") or []) if isinstance(b, dict)]
        if blds:
            self._buildings_cache[feeitemid] = (now, c0, blds)
        return c0, blds

    def get_electricity(
        self,
        *,
        campus: str = "",
        group: str = "",
        feeitem_id: str = "",
        building: str = "",
        room: str = "",
        meter: str = "all",
    ) -> dict[str, Any]:
        """只读查询全三校区学生公寓电费实时余额；不传 building/room 时列出校区电费分组与楼栋列表。"""
        if meter not in ("all", "ac", "light"):
            raise InvalidArgumentError("meter 仅支持 all / ac（空调）/ light（照明）")

        c_kw = (campus or "").strip()
        g_kw = (group or "").strip()
        fid_kw = (feeitem_id or "").strip()
        b_kw = (building or "").strip()
        r_kw = (room or "").strip()

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            all_groups = self._load_dorm_groups(jar)
            selected = all_groups
            if fid_kw:
                selected = [g for g in selected if g["feeitemid"] == fid_kw]
            if c_kw:
                selected = [g for g in selected if c_kw in g["campus"] or g["campus"] in c_kw]
            if g_kw:
                selected = [g for g in selected if g_kw in g["group"] or g["group"] in g_kw]
            if not selected:
                raise InvalidArgumentError("未匹配到对应的校区或公寓电费分组，请不传筛选参数先查看全部可用分组")

            # 未传 room 时，返回分组清单与楼栋列表供选择
            if not r_kw:
                out_groups: list[dict[str, Any]] = []
                # 仅在用户指定了 campus/group/feeitemId/building 或总共 <= 6 组时拉取楼栋列表
                fetch_blds = bool(c_kw or g_kw or fid_kw or b_kw)
                for idx, g in enumerate(selected):
                    item: dict[str, Any] = dict(g)
                    if fetch_blds:
                        if idx > 0:
                            time.sleep(0.15)
                        _, blds = self._fetch_group_buildings(jar, g["feeitemid"])
                        names = [str(b.get("name") or "") for b in blds]
                        if b_kw:
                            names = [n for n in names if _building_matches(b_kw, n, meter=meter)]
                        item["buildingCount"] = len(names)
                        item["buildings"] = names
                    out_groups.append(item)
                return self.envelope(
                    mode="list",
                    groupCount=len(out_groups),
                    groups=out_groups,
                    hint="传 building（楼栋名）与 room（房间号，如 9301）即可实时查询电表剩余电量。",
                )

            if not b_kw:
                raise InvalidArgumentError("查询房间电费时必须同时提供 building（楼栋名）与 room（房间号）")

            # 匹配候选楼栋（自动支持同一楼栋同时查询照明与空调两个分表）
            matches: list[tuple[dict[str, str], dict[str, str], dict[str, str]]] = []
            for idx, g in enumerate(selected):
                if idx > 0:
                    time.sleep(0.15)
                c0, blds = self._fetch_group_buildings(jar, g["feeitemid"])
                if not c0:
                    continue
                for b in blds:
                    if _building_matches(b_kw, str(b.get("name") or ""), meter=meter):
                        matches.append((g, c0, b))

            if not matches:
                raise InvalidArgumentError(
                    f"未在当前校区范围内找到楼栋「{b_kw}」，可先不传 room 查看该校区完整楼栋名称"
                )

            # 防止宽泛关键词一次触发过多请求
            if len(matches) > 6:
                return self.envelope(
                    mode="ambiguous",
                    query={"campus": c_kw, "building": b_kw, "room": r_kw},
                    candidateCount=len(matches),
                    candidates=[
                        {"feeitemid": g["feeitemid"], "campus": g["campus"], "group": g["group"], "building": b.get("name")}
                        for g, _, b in matches[:20]
                    ],
                    hint="匹配到过多楼栋，请补充更精确的楼栋名称、校区或 feeitemId。",
                )

            readings: list[dict[str, Any]] = []
            for idx, (g, c0, b) in enumerate(matches):
                if idx > 0:
                    time.sleep(0.2)
                b_name = str(b.get("name") or "")
                queried_room = r_kw
                raw = self._post_form_json(
                    jar,
                    "/charge/feeitem/getThirdData",
                    {
                        "feeitemid": g["feeitemid"],
                        "type": "IEC",
                        "level": "3",
                        "campus": c0.get("value", ""),
                        "building": b.get("value", ""),
                        "room": queried_room,
                    },
                )
                parsed = parse_electricity_reading(raw)
                # 部分公寓（如淮安 1号楼 1202、新庄 9幢 9301）房间号带楼栋数字前缀；若 3 位短房号未命中则温和回退一次
                if not parsed["found"] and re.fullmatch(r"\d{3}", r_kw):
                    m_b = re.match(r"^(\d+)栋", _normalize_building_text(b_name).replace("学生公寓", ""))
                    if m_b:
                        prefixed = m_b.group(1) + r_kw
                        time.sleep(0.15)
                        raw2 = self._post_form_json(
                            jar,
                            "/charge/feeitem/getThirdData",
                            {
                                "feeitemid": g["feeitemid"],
                                "type": "IEC",
                                "level": "3",
                                "campus": c0.get("value", ""),
                                "building": b.get("value", ""),
                                "room": prefixed,
                            },
                        )
                        parsed2 = parse_electricity_reading(raw2)
                        if parsed2["found"]:
                            parsed = parsed2
                            queried_room = prefixed
                readings.append(
                    {
                        "feeitemid": g["feeitemid"],
                        "campus": g["campus"],
                        "group": g["group"],
                        "building": b_name,
                        "room": queried_room,
                        **parsed,
                    }
                )

            found_readings = [x for x in readings if x["found"]]
            return self.envelope(
                mode="reading",
                query={"campus": c_kw, "building": b_kw, "room": r_kw, "meter": meter},
                foundCount=len(found_readings),
                readings=found_readings if found_readings else readings,
                allAttemptsCount=len(readings),
            )

        return self.authenticated(action)

    def get_charges(
        self,
        *,
        page: int = 1,
        limit: int = 20,
        include_items: bool = False,
        shower_phone: str = "",
    ) -> dict[str, Any]:
        """查询一卡通缴费平台个人订单记录（电费/洗浴/充值等）、应缴费用、缴费项目及可选洗浴余额。"""
        pg = max(1, int(page or 1))
        ps = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            fi_raw = self._get_json(jar, "/charge/feeitem")
            fee_list = fi_raw.get("feeitemList") if isinstance(fi_raw.get("feeitemList"), list) else []
            fee_names = {
                str(f.get("feeitemid")): str(f.get("name") or f.get("feeitemname") or "").strip()
                for f in fee_list
                if isinstance(f, dict) and f.get("feeitemid") is not None
            }

            ord_raw = self._get_json(jar, "/charge/order/personal_data", {"page": pg, "size": ps})
            orders = parse_charge_orders(ord_raw, feeitem_names=fee_names)

            rec_raw = self._get_json(jar, "/charge/receivable/personal_data", {"page": 1, "size": 50})
            receivables = rec_raw.get("receivableList") if isinstance(rec_raw.get("receivableList"), list) else []

            out: dict[str, Any] = {
                "page": pg,
                "limit": ps,
                "orderCount": orders["count"],
                "orders": orders["orders"],
                "receivableCount": len(receivables),
                "receivables": receivables,
            }
            if include_items:
                out["feeItems"] = [
                    {
                        "feeitemid": str(f.get("feeitemid")),
                        "name": str(f.get("name") or f.get("feeitemname") or "").strip(),
                        "status": f.get("status"),
                    }
                    for f in fee_list
                    if isinstance(f, dict) and f.get("status") == 1
                ]
            phone = (shower_phone or "").strip()
            if phone:
                sh_raw = self._post_form_json(
                    jar,
                    "/charge/feeitem/getThirdData",
                    {"feeitemid": "509", "type": "IEC", "level": "1", "telPhone": phone},
                )
                mp = sh_raw.get("map") if isinstance(sh_raw.get("map"), dict) else {}
                out["shower"] = {
                    "phone": _mask_phone(phone),
                    "showData": mp.get("showData"),
                    "tip": str(mp.get("tipinfo") or "").strip(),
                    "data": mp.get("data"),
                }
            return self.envelope(**out)

        return self.authenticated(action)
