"""座位查询专用的 WebVPN 会话检查。仅在查询开始前通过既有 CAS 流程恢复一次。"""

from __future__ import annotations

import html
import http.cookiejar
import re
import urllib.parse

from .. import webvpn as portal
from ..errors import (AuthExpiredError, IntranetRequiredError, MaintenanceError, NjfuError,
                      RateLimitedError, SchemaChangedError)
from ..http_client import LOGIN_TIMEOUT, build_opener, fetch_url, match_maintenance
from ..study_sync import checkpoint


def _portal_ticket(cookie):
    domain = cookie.domain.lower().lstrip(".")
    return cookie.name == portal.WEBVPN_TICKET_COOKIE and (
        domain == "webvpn.njfu.edu.cn" or (domain == "njfu.edu.cn" and cookie.domain_specified)
    )


def has_seat_ticket(jar: http.cookiejar.CookieJar) -> bool:
    # 共享登录文件加载时保留了过期条目，存在同名条目不表示当前会话有效。
    return any(_portal_ticket(c) and c.value and not c.is_expired() for c in jar)


def _expired(status):
    return AuthExpiredError("WebVPN 会话已失效，请本人重新登录", system="webvpn",
                            http_status=status, retryable=False, hint="完成统一认证后再主动查询。")


def _check_service(status, text=""):
    # 维护和限流优先于登录提示。门户自身域名不应触发通用的校外访问拦截。
    if status == 429 or re.search(r"请求过于频繁|访问过于频繁|too many requests", text, re.I):
        raise RateLimitedError("WebVPN 查询受限，请停止访问", system="webvpn", retryable=False,
                               http_status=status, hint="请遵守学校访问限制，勿自动重试。")
    if status == 403:
        raise NjfuError("WebVPN 拒绝访问，请核对访问权限", kind="access_denied",
                        system="webvpn", http_status=status)
    if status >= 500 or match_maintenance(text):
        raise MaintenanceError("WebVPN 正在维护或暂不可用", system="webvpn", http_status=status)


def _login_page(text):
    # 普通页面也可能含有登录链接，不能仅凭 login 字样判断。
    return bool(re.search(
        r"请重新登[录陆]|(?:会话|登录|登录状态)(?:已)?(?:过期|失效|超时)|"
        r"<title[^>]*>[^<]*(?:统一身份认证|WebVPN\s*[-–— ]*登录|登录\s*[-–— ]*WebVPN)|"
        r'''<form\b[^>]*(?:id\s*=\s*["']fm1["']|action\s*=\s*["'][^"']*/authserver/login)''',
        html.unescape(text), re.I))


def _connect(jar, url):
    """只识别明确的失效信号。返回 None 表示需要本人会话，其他异常直接停止。"""
    checkpoint()
    try:
        res = fetch_url(build_opener(jar, follow_redirects=False), url, timeout=LOGIN_TIMEOUT,
                        system="webvpn", allow_redirect_codes=True, check_maintenance=False)
    except (IntranetRequiredError, MaintenanceError) as error:
        # 公共层把含门户链接的错误页归为内网限制，把 429 归为维护。仅在此入口按状态码纠正。
        if error.http_status == 401:
            return None
        if error.http_status in (403, 429):
            _check_service(error.http_status)
        raise
    _check_service(res.status, res.text if res.status == 200 else "")
    if res.status == 401:
        return None
    if res.status == 200 and (not has_seat_ticket(jar) or _login_page(res.text)):
        return None
    if res.status in (301, 302, 303, 307, 308):
        location = html.unescape(res.headers.get("location") or "")
        base = portal.checked_redirect(urllib.parse.urljoin(portal.WEBVPN_ORIGIN, location), allow_uia=True)
        parts = urllib.parse.urlsplit(base)
        path = parts.path.rstrip("/")
        if parts.hostname == "webvpn.njfu.edu.cn":
            if path.startswith("/webvpn/") and not parts.query and not parts.fragment:
                return base.rstrip("/") if has_seat_ticket(jar) else None
            if path in ("/rump_frontend/login", "/frontend_static/frontend/login"):
                return None
        elif path == "/authserver/login":
            return None
    raise SchemaChangedError(f"WebVPN 无法识别座位系统入口（HTTP {res.status}）",
                             system="webvpn", http_status=res.status)


def resolve_seat_base(auth, jar, target_origin):
    """有有效票据时先直查。首次无票据或明确失效，至多换票一次，再核验一次。"""
    target = target_origin.rstrip("/") + "/"
    query = urllib.parse.urlencode({"target": urllib.parse.urlsplit(target).scheme, "id": target})
    url = portal.WEBVPN_CONNECT_URL + "?" + query
    if has_seat_ticket(jar):
        base = _connect(jar, url)
        if base:
            return base

    checkpoint()
    # 只清理本次调用独立加载的内存票据。保留 CAS 和其他站点，不写共享登录目录。
    for cookie in list(jar):
        if _portal_ticket(cookie):
            jar.clear(cookie.domain, cookie.path, cookie.name)
    try:
        portal.ensure_webvpn_session(auth, jar, force=True)
    except AuthExpiredError as error:
        raise _expired(error.http_status) from None
    if not has_seat_ticket(jar):
        raise _expired(None)
    base = _connect(jar, url)
    if not base:
        raise _expired(None)
    return base
