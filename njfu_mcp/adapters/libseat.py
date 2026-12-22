"""图书馆余座与个人学习统计。仅允许余座、本人预约列表和对应操作明细的只读查询。"""

from __future__ import annotations

import datetime
from contextlib import nullcontext
import html as htmllib
import http.cookiejar
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..study_cache import account_key, study_cache
from ..study_sync import checkpoint
from ..study_db import local_details, local_stats
from .seat_history import BEIJING, History
from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, NjfuError, RateLimitedError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, LOGIN_TIMEOUT, build_opener, fetch_url
from ..webvpn import (
    WEBVPN_ORIGIN,
    rewrite_url_to_webvpn,
    unwrap_uia_cas_redirect,
)
from .base import CampusAdapter
from .seat_webvpn import has_seat_ticket, resolve_seat_base

LIBSEAT_HOST = "libseat.njfu.edu.cn"
LIBSEAT_ORIGIN = f"https://{LIBSEAT_HOST}"
LIBSEAT_API_PREFIX = "/ic-web"
OPERATIONS = "/reserve/operate/rec"


class LibseatAdapter(CampusAdapter):
    """个人学习统计及余座查询。"""

    system_id = "libseat"
    origin = LIBSEAT_ORIGIN
    domain = ""
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager) -> None:
        super().__init__(auth, origin=LIBSEAT_ORIGIN, service_url=EHALL_SERVICE)
        self._vpn_base: str = ""
        self._token: str = ""
        self._query_lock = Lock()
        self._owner = None
        self.browser_mode = ""

    def authenticated(self, action):
        # 仅复用 MCP 会话。过期后交给用户处理，避免自动输密或重放整批预约。
        return action(self.auth.load_jar())

    def _accept_user(self, info):
        owner = account_key(info.get("accNo"))
        if self._owner is not None and owner != self._owner:
            raise AuthExpiredError("座位会话账号发生变化，已停止查询", system="libseat")
        self._owner = owner
        self._token = str(info.get("token") or "")

    def _online(self, query):
        # 同一次翻页可复用认证结果，不跨查询或并发请求保留座位令牌。
        def run(jar):
            with self._query_lock:
                try:
                    return query(jar)
                finally:
                    self._token = self._vpn_base = ""
                    self._owner = None

        try:
            return self.authenticated(run)
        except (sqlite3.Error, OSError):
            raise NjfuError("学习缓存不可用，请检查本机配置目录及文件权限",
                            kind="study_cache_error", system="libseat") from None
        except NjfuError as error:
            # 通用 HTTP 层可能携带响应正文，不转交给模型。
            error.detail = None
            if error.http_status == 429 or error.kind == "rate_limited":
                raise _limited() from None
            if error.kind == "auth_expired":
                error.retryable = False
                error.hint = "请本人重新登录，确认后再主动续查。"
            if error.kind == "network_error":
                error.message = "图书馆查询网络连接失败"
                error.retryable = False
                error.hint = "请检查网络，恢复后再主动续查。"
            raise
        except Exception:
            raise SchemaChangedError("座位查询失败，请检查登录状态或页面变化", system="libseat") from None

    def _ensure_session(self, jar: http.cookiejar.CookieJar) -> str:
        checkpoint()
        if self._vpn_base and not has_seat_ticket(jar):
            raise AuthExpiredError("WebVPN 会话已失效，请重新登录", system="libseat")
        if not self._vpn_base:
            # 只在首次连接门户时允许一次正常换票，不重放列表或操作明细。
            self._vpn_base = resolve_seat_base(self.auth, jar, LIBSEAT_ORIGIN)

        if self._token or self._owner is not None:
            return self._vpn_base

        # 检查是否已有有效 libseat 会话
        checkpoint()
        op = build_opener(jar, follow_redirects=True)
        r_check = fetch_url(op, f"{self._vpn_base}{LIBSEAT_API_PREFIX}/auth/userInfo", timeout=HTTP_TIMEOUT, system="libseat", check_maintenance=False)
        _check_status(r_check.status)
        try:
            j_check = json.loads(r_check.text)
        except json.JSONDecodeError:
            raise AuthExpiredError("无法确认座位会话，已停止查询", system="libseat") from None
        if not isinstance(j_check, dict):
            raise SchemaChangedError("座位会话检查返回异常，已停止查询", system="libseat")
        if j_check.get("code") == 0 and isinstance(j_check.get("data"), dict):
            self._accept_user(j_check["data"])
            return self._vpn_base
        if j_check.get("code") not in (300, "300"):
            _check_status(j_check.get("code"))
            raise SchemaChangedError("座位会话检查返回异常，已停止查询", system="libseat")

        # 首次进入座位系统时可能还没有子系统会话。只在列表查询前完成一次单点登录。
        checkpoint()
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
        if isinstance(d_addr, dict):
            _check_status(d_addr.get("code"))
        if not isinstance(login_url, str) or not login_url:
            raise SchemaChangedError("图书馆座位认证入口返回异常", system="libseat")

        cur = rewrite_url_to_webvpn(login_url, LIBSEAT_HOST, self._vpn_base)
        op_nr = build_opener(jar, follow_redirects=False)
        last_res = None
        for _ in range(10):
            checkpoint()
            r = fetch_url(op_nr, cur, timeout=LOGIN_TIMEOUT, system="libseat", allow_redirect_codes=True, check_maintenance=False)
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
                raise AuthExpiredError("统一认证 TGC 已过期，需续期", system="libseat")
            raise SchemaChangedError("图书馆座位认证页未返回 uniToken 回调", system="libseat")

        tok_url = rewrite_url_to_webvpn(m_tok.group(0), LIBSEAT_HOST, self._vpn_base)
        checkpoint()
        callback = fetch_url(op, tok_url, timeout=LOGIN_TIMEOUT, system="libseat", check_maintenance=False)
        _check_status(callback.status)

        checkpoint()
        r_me = fetch_url(op, f"{self._vpn_base}{LIBSEAT_API_PREFIX}/auth/userInfo", timeout=HTTP_TIMEOUT, system="libseat", check_maintenance=False)
        _check_status(r_me.status)
        try:
            j_me = json.loads(r_me.text)
        except json.JSONDecodeError as e:
            raise SchemaChangedError("图书馆座位用户信息未返回 JSON", system="libseat") from e
        if isinstance(j_me, dict):
            _check_status(j_me.get("code"))
        if not isinstance(j_me, dict) or j_me.get("code") != 0 or not isinstance(j_me.get("data"), dict):
            raise AuthExpiredError("图书馆座位登录后仍未获得有效会话", system="libseat")
        self._accept_user(j_me["data"])
        return self._vpn_base

    def _api_json(
        self,
        jar: http.cookiejar.CookieJar,
        subpath: str,
        *,
        params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if subpath not in ("/seatMenu", "/reserve/resvInfo", OPERATIONS):
            raise InvalidArgumentError("仅支持余座和本人历史统计查询")
        vpn_base = self._ensure_session(jar)
        url = f"{vpn_base}{LIBSEAT_API_PREFIX}{subpath}"
        if params:
            q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
            if q:
                url = f"{url}?{q}"

        headers = {
            "Accept": "application/json, text/plain, */*",
            "lan": "1",
            "Referer": f"{vpn_base}/",
            "Origin": WEBVPN_ORIGIN,
        }
        if self._token:
            headers["token"] = self._token

        req = urllib.request.Request(url, headers=headers, method="GET")
        op = build_opener(jar, follow_redirects=False)
        checkpoint()
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="libseat", check_maintenance=False,
                        allow_redirect_codes=True)

        # 读列表或操作明细期间，不续期、不重发被拒绝的请求。
        _check_status(res.status)
        if res.status in (301, 302, 303, 307, 308):
            raise AuthExpiredError("座位会话发生跳转，已停止查询", system="libseat")
        if res.status != 200:
            raise SchemaChangedError("座位服务响应异常", system="libseat", http_status=res.status)
        try:
            payload = json.loads(res.text)
        except json.JSONDecodeError:
            raise SchemaChangedError("座位服务未返回合法 JSON", system="libseat") from None
        if not isinstance(payload, dict):
            raise SchemaChangedError("座位服务返回格式异常", system="libseat")
        _check_status(payload.get("code"))
        return payload

    def get_status(self, *, date_from="", date_to="", source="", refresh=False, resume=False, recheck=False):
        if refresh and (resume or recheck):
            raise InvalidArgumentError("刷新不能同时指定续传或异常复核")
        if resume and (date_from or date_to):
            raise InvalidArgumentError("续传使用已保存的起止日期，请勿同时指定日期")
        if (resume or refresh or recheck) and source not in ("", "online"):
            raise InvalidArgumentError("只有 online 支持刷新、续传和异常复核")
        try:
            last = datetime.date.fromisoformat(date_to) if date_to else datetime.datetime.now(BEIJING).date()
            first = datetime.date.fromisoformat(date_from) if date_from else last - datetime.timedelta(days=89)
            if first > last or last == datetime.date.max:
                raise ValueError
        except (ValueError, OverflowError):
            raise InvalidArgumentError("请检查起止日期及其先后顺序") from None

        path_setting = os.environ.get("NJFU_STUDY_DB", "")
        if not source and (refresh or resume or recheck):
            source = "online"
        if not source:
            source = "local" if path_setting else "online"
        details = None
        if source in ("local", "matched"):
            path = Path(path_setting)
            if not path.is_absolute():
                raise InvalidArgumentError("本地统计需由部署者设置 NJFU_STUDY_DB 绝对路径")
            try:
                if source == "local":
                    return self.envelope(dataSource="local", studyStats=local_stats(path, first, last))
                details = local_details(path, first, last)
            except (sqlite3.Error, ValueError, OSError, RuntimeError):
                raise InvalidArgumentError("无法只读查询，请核对本地学习数据库及版本") from None
        if source == "browser":
            if not self.browser_mode:
                raise InvalidArgumentError("请在本机 STDIO 启动时指定 --study-browser campus 或 webvpn")
            try:
                from .seat_browser import browser_stats, PageProblem
            except ImportError:
                raise InvalidArgumentError("请安装 njfu-mcp 的 browser 可选依赖") from None
            try:
                stats = browser_stats(first, last, self.browser_mode)
            except PageProblem as error:
                raise InvalidArgumentError(str(error)) from None
            except Exception:
                raise SchemaChangedError("请核对本机 Edge、Tk、校园网与登录状态", system="libseat") from None
            return self.envelope(dataSource="browser", studyStats=stats)
        if source not in ("online", "list", "matched"):
            raise InvalidArgumentError("不支持的数据来源")

        def read_range(jar, first, last, cache):
            history = History()
            page_size, max_pages = 50, 10
            expected = None
            for page in range(1, max_pages + 1):
                checkpoint(f"核对预约列表第 {page} 页", delay=1 if page > 1 else 0)
                response = self._api_json(jar, "/reserve/resvInfo", params={
                    "beginDate": first.isoformat(), "endDate": last.isoformat(),
                    "page": page, "pageNum": page_size, "orderKey": "gmt_create", "orderModel": "desc",
                })
                checkpoint()
                rows = _items(response)
                if cache and any(isinstance(row, dict) and account_key(row.get("appAccNo")) != self._owner
                                 for row in rows):
                    raise AuthExpiredError("预约列表与当前账号不符，已停止查询", system="libseat")
                count = response.get("count")
                if type(count) is int and count >= 0:
                    if expected is not None and expected != count:
                        raise SchemaChangedError("预约总数变化，请重新查询", system="libseat")
                    expected = count
                added = history.extend(rows)
                # 接口总数可能跨页含重复行。不能用收到的原始行数代替已核对的编号数。
                if expected is not None and len(history.records) > expected:
                    raise SchemaChangedError("预约条数与返回总数矛盾", system="libseat")
                truncated = len(history.records) < expected if expected is not None else len(rows) >= page_size
                if not truncated or not added:
                    break

            def fetch_page(number, index):
                # 只从同次本人列表取编号。明细分页里 pageNum 为页码，和列表含义不同。
                checkpoint(delay=1)
                payload = self._api_json(jar, OPERATIONS, params={
                    "resvId": number, "pageNum": index, "pageSize": 10,
                    "orderKey": "createTime", "orderModel": "desc",
                })
                checkpoint()
                return _items(payload), payload.get("count")

            stats = history.result(first, last, page, truncated, details,
                                   fetch_page=fetch_page if source == "online" else None,
                                   total=expected, cache=cache, recheck=recheck)
            if cache and stats["detailsComplete"]:
                cache.finish(first, last)
            checkpoint(stats["coverageSummary"])
            return self.envelope(dataSource=source, studyStats=stats)

        def query(jar):
            start, end = first, last
            if source == "online":
                self._ensure_session(jar)
            enabled = source == "online" and self._owner is not None
            context = study_cache(self.auth.paths.root, self._owner) if enabled else nullcontext()
            with context as cache:
                if resume:
                    saved = cache.pending() if cache else None
                    if not saved:
                        raise InvalidArgumentError("当前账号没有可续传的查询")
                    start, end = map(datetime.date.fromisoformat, saved)
                if cache:
                    cache.begin(start, end, refresh)
                return read_range(jar, start, end, cache)

        return self._online(query)

    def get_rooms(self, *, floor="", room_name=""):
        def query(jar):
            floors = []
            for item in _items(self._api_json(jar, "/seatMenu")):
                level = _counts(item, "floorName")
                if floor.strip() not in level["floorName"]:
                    continue
                children = item.get("children") or []
                if not isinstance(children, list):
                    raise SchemaChangedError("阅览区列表格式异常", system="libseat")
                rooms = [_counts(room, "roomName") for room in children]
                if room_name.strip():
                    rooms = [r for r in rooms if room_name.strip() in r["roomName"]]
                    if not rooms:
                        continue
                    for field in ("totalCount", "remainCount"):
                        level[field] = sum(room[field] for room in rooms)
                floors.append({**level, "rooms": rooms})
            return self.envelope(
                floors=floors, floorCount=len(floors),
                totalSeats=sum(f["totalCount"] for f in floors),
                remainSeats=sum(f["remainCount"] for f in floors),
            )

        return self._online(query)


def _limited():
    return RateLimitedError("座位查询受限，已停止同步", retryable=False, system="libseat",
                            hint="请遵守学校访问限制，勿自动重试。")


def _check_status(code):
    if code in (429, "429"):
        raise _limited()
    if code in (300, 401, 403, "300", "401", "403"):
        raise AuthExpiredError("座位会话失效或访问被拒绝，已停止查询", system="libseat")


def _items(payload):
    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), list):
        raise SchemaChangedError("座位查询未返回有效列表，请检查登录状态和服务响应", system="libseat")
    return payload["data"]


def _counts(item, label):
    try:
        total, remain = int(item["totalCount"]), int(item["remainCount"])
        name = item["name"]
        if not isinstance(name, str) or not name.strip() or not 0 <= remain <= total:
            raise ValueError
        return {label: name.strip(), "totalCount": total, "remainCount": remain}
    except (KeyError, ValueError, TypeError, OverflowError):
        raise SchemaChangedError("楼层或区域余座数据异常", system="libseat") from None
