"""南京林业大学官方 WebVPN 代理层（webvpn.njfu.edu.cn，纯 HTTPS + Cookie，无需系统 VPN 客户端）。"""

from __future__ import annotations

import html as htmllib
import http.cookiejar
import re
import urllib.parse

from .auth import UiaAuthManager
from .errors import (
    AuthExpiredError,
    IntranetRequiredError,
    MaintenanceError,
    NjfuError,
    RateLimitedError,
    SchemaChangedError,
)
from .http_client import LOGIN_TIMEOUT, build_opener, fetch_url, match_maintenance

WEBVPN_HOST = "webvpn.njfu.edu.cn"
WEBVPN_ORIGIN = f"https://{WEBVPN_HOST}"
WEBVPN_CAS_SERVICE = f"{WEBVPN_ORIGIN}/rump_frontend/loginFromCas/"
WEBVPN_CONNECT_URL = f"{WEBVPN_ORIGIN}/rump_frontend/connect/"
WEBVPN_TICKET_COOKIE = "my_client_ticket"

_LOGIN_PAGE_RE = re.compile(
    r"请重新登[录陆]|(?:会话|登录|登录状态)(?:已)?(?:过期|失效|超时)|"
    r"<title[^>]*>[^<]*(?:统一身份认证|WebVPN\s*[-–— ]*登录|登录\s*[-–— ]*WebVPN)|"
    r'''<form\b[^>]*(?:id\s*=\s*["']fm1["']|action\s*=\s*["'][^"']*/authserver/login)''',
    re.I,
)
_RATE_LIMIT_RE = re.compile(r"请求过于频繁|访问过于频繁|too many requests", re.I)


def checked_redirect(url: str, *, allow_uia: bool = False) -> str:
    """只接受校方 WebVPN 门户或指定统一身份认证站点跳转。"""
    parsed = urllib.parse.urlsplit(url)
    allowed = {WEBVPN_HOST, f"{WEBVPN_HOST}:443"}
    if allow_uia:
        allowed.update({"uia.njfu.edu.cn", "uia.njfu.edu.cn:443"})
    if parsed.scheme != "https" or parsed.netloc.lower() not in allowed:
        raise SchemaChangedError("WebVPN 登录跳转地址异常，已停止访问", system="webvpn")
    return url


def _is_portal_ticket(cookie: http.cookiejar.Cookie) -> bool:
    domain = cookie.domain.lower().lstrip(".")
    return cookie.name == WEBVPN_TICKET_COOKIE and (
        domain == WEBVPN_HOST or (domain == "njfu.edu.cn" and cookie.domain_specified)
    )


def has_webvpn_ticket(jar: http.cookiejar.CookieJar) -> bool:
    """检查当前会话中是否存在域名匹配且未过期的 WebVPN 票据 Cookie。"""
    return any(_is_portal_ticket(c) and c.value and not c.is_expired() for c in jar)


def _clear_portal_tickets(jar: http.cookiejar.CookieJar) -> None:
    for cookie in list(jar):
        if _is_portal_ticket(cookie):
            jar.clear(cookie.domain, cookie.path, cookie.name)


def _check_portal_response(status: int, text: str = "") -> None:
    if status == 429 or _RATE_LIMIT_RE.search(text):
        raise RateLimitedError(
            "WebVPN 查询受限，请稍后再试",
            system="webvpn",
            retryable=False,
            http_status=status,
        )
    if status == 403:
        raise NjfuError("WebVPN 拒绝访问，请核对账号权限", kind="access_denied", system="webvpn", http_status=status)
    if status >= 500 or match_maintenance(text):
        raise MaintenanceError("WebVPN 正在维护或暂不可用", system="webvpn", http_status=status)


def ensure_webvpn_session(
    auth: UiaAuthManager,
    jar: http.cookiejar.CookieJar,
    *,
    force: bool = False,
) -> None:
    """复用统一身份认证 TGC 换取 WebVPN 会话 Cookie（my_client_ticket）。"""
    if not force and has_webvpn_ticket(jar):
        return
    cas_url = f"{auth.login_url}?service={urllib.parse.quote(WEBVPN_CAS_SERVICE, safe='')}"
    op_nr = build_opener(jar, follow_redirects=False)
    res_st = fetch_url(op_nr, cas_url, timeout=LOGIN_TIMEOUT, system="uia", allow_redirect_codes=True)
    loc = htmllib.unescape(res_st.headers.get("location") or "")
    if res_st.status not in (301, 302, 303) or "ticket=" not in loc:
        raise AuthExpiredError("CAS 未签发 WebVPN 票据（统一认证会话已过期）", system="webvpn")

    res_cb = fetch_url(
        op_nr,
        checked_redirect(loc),
        timeout=LOGIN_TIMEOUT,
        system="webvpn",
        allow_redirect_codes=True,
        check_maintenance=False,
    )
    _check_portal_response(res_cb.status, res_cb.text if res_cb.status == 200 else "")
    if res_cb.status not in (200, 301, 302, 303) or not has_webvpn_ticket(jar):
        raise AuthExpiredError("WebVPN 登录回调未下发有效会话", system="webvpn", http_status=res_cb.status)


def _connect_target(jar: http.cookiejar.CookieJar, connect_url: str) -> str | None:
    """向 WebVPN connect 入口换取目标站点代理前缀；返回 None 表示票据失效需换票。"""
    try:
        res = fetch_url(
            build_opener(jar, follow_redirects=False),
            connect_url,
            timeout=LOGIN_TIMEOUT,
            system="webvpn",
            allow_redirect_codes=True,
            check_maintenance=False,
        )
    except (IntranetRequiredError, MaintenanceError) as err:
        if err.http_status == 401:
            return None
        if err.http_status in (403, 429):
            _check_portal_response(err.http_status)
        raise

    _check_portal_response(res.status, res.text if res.status == 200 else "")
    if res.status == 401:
        return None
    if res.status == 200 and (not has_webvpn_ticket(jar) or bool(_LOGIN_PAGE_RE.search(htmllib.unescape(res.text)))):
        return None
    if res.status in (301, 302, 303, 307, 308):
        loc = htmllib.unescape(res.headers.get("location") or "")
        base = checked_redirect(urllib.parse.urljoin(WEBVPN_ORIGIN, loc), allow_uia=True)
        parts = urllib.parse.urlsplit(base)
        path = parts.path.rstrip("/")
        if parts.hostname == WEBVPN_HOST:
            if path.startswith("/webvpn/") and not parts.query and not parts.fragment:
                return base.rstrip("/") if has_webvpn_ticket(jar) else None
            if path in ("/rump_frontend/login", "/frontend_static/frontend/login"):
                return None
        elif path == "/authserver/login":
            return None
    raise SchemaChangedError(
        f"WebVPN 无法识别目标站点入口（HTTP {res.status}）",
        system="webvpn",
        http_status=res.status,
    )


def resolve_webvpn_base(
    auth: UiaAuthManager,
    jar: http.cookiejar.CookieJar,
    target_origin: str,
    *,
    retry_login: bool = True,
) -> str:
    """获取目标校内源站的 WebVPN 代理前缀；票据缺失或失效时至多通过现有 CAS 换票一次。"""
    clean_origin = target_origin.rstrip("/") + "/"
    scheme = urllib.parse.urlsplit(clean_origin).scheme or "https"
    connect_url = (
        f"{WEBVPN_CONNECT_URL}?target={urllib.parse.quote(scheme, safe='')}"
        f"&id={urllib.parse.quote(clean_origin, safe='')}"
    )

    if has_webvpn_ticket(jar):
        base = _connect_target(jar, connect_url)
        if base:
            return base
        if not retry_login:
            raise AuthExpiredError("WebVPN 会话已失效，请重新登录", system="webvpn", retryable=False)

    _clear_portal_tickets(jar)
    ensure_webvpn_session(auth, jar, force=True)
    if not has_webvpn_ticket(jar):
        raise AuthExpiredError("WebVPN 会话已失效，请重新登录", system="webvpn", retryable=False)
    base = _connect_target(jar, connect_url)
    if not base:
        raise AuthExpiredError("WebVPN 会话已失效，请重新登录", system="webvpn", retryable=False)
    return base


def rewrite_url_to_webvpn(raw_url: str, target_host: str, vpn_base: str) -> str:
    """将目标校内站点的直连 URL 重写为对应的 WebVPN 代理 URL。"""
    u = htmllib.unescape(raw_url or "").strip()
    for scheme in ("https", "http"):
        prefix = f"{scheme}://{target_host}"
        if u.startswith(prefix + "/"):
            return checked_redirect(vpn_base.rstrip("/") + u[len(prefix) :])
    return checked_redirect(u, allow_uia=True)


def unwrap_uia_cas_redirect(url: str, uia_login_url: str) -> str:
    """将 WebVPN 改写后的统一认证跳转链接还原为直连 uia.njfu.edu.cn，以便复用 TGC。"""
    clean = htmllib.unescape(url or "")
    if WEBVPN_HOST in clean and "/authserver/login" in clean:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(clean).query)
        svc = (qs.get("service") or [""])[0]
        if svc:
            return f"{uia_login_url}?service={urllib.parse.quote(svc, safe='')}"
    return clean
