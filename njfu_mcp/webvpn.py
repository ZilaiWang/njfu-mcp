"""南京林业大学官方 WebVPN（webvpn.njfu.edu.cn）纯 HTTP 代理会话管理。"""

from __future__ import annotations

import html as htmllib
import http.cookiejar
import urllib.parse

from .auth import UiaAuthManager
from .errors import AuthExpiredError, SchemaChangedError
from .http_client import LOGIN_TIMEOUT, build_opener, fetch_url

WEBVPN_ORIGIN = "https://webvpn.njfu.edu.cn"
WEBVPN_CAS_SERVICE = f"{WEBVPN_ORIGIN}/rump_frontend/loginFromCas/"
WEBVPN_CONNECT_URL = f"{WEBVPN_ORIGIN}/rump_frontend/connect/"
WEBVPN_TICKET_COOKIE = "my_client_ticket"


def checked_redirect(url: str, *, allow_uia: bool = False) -> str:
    """只接受学校门户或指定的统一认证站点。异常时不回显跳转地址。"""
    parsed = urllib.parse.urlsplit(url)
    allowed = {"webvpn.njfu.edu.cn", "webvpn.njfu.edu.cn:443"}
    if allow_uia:
        allowed.update({"uia.njfu.edu.cn", "uia.njfu.edu.cn:443"})
    if parsed.scheme != "https" or parsed.netloc.lower() not in allowed:
        raise SchemaChangedError("登录跳转地址异常，已停止访问", system="webvpn")
    return url


def has_webvpn_ticket(jar: http.cookiejar.CookieJar) -> bool:
    return any(c.name == WEBVPN_TICKET_COOKIE and c.value for c in jar)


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
    loc = res_st.headers.get("location") or ""
    if res_st.status not in (301, 302, 303) or "ticket=" not in loc:
        raise AuthExpiredError("CAS 未签发 WebVPN 票据（TGC 已过期）", system="webvpn")

    res_cb = fetch_url(
        op_nr,
        checked_redirect(loc),
        timeout=LOGIN_TIMEOUT,
        system="webvpn",
        allow_redirect_codes=True,
        check_maintenance=False,
    )
    if res_cb.status not in (200, 301, 302, 303) or not has_webvpn_ticket(jar):
        raise AuthExpiredError("WebVPN 登录回调未下发会话 Cookie", system="webvpn", http_status=res_cb.status)


def resolve_webvpn_base(
    auth: UiaAuthManager,
    jar: http.cookiejar.CookieJar,
    target_origin: str,
    *, retry_login: bool = True,
) -> str:
    """向 WebVPN 请求目标校内源站的代理前缀（https://webvpn.njfu.edu.cn:443/webvpn/...）。"""
    clean_origin = target_origin.rstrip("/") + "/"
    scheme = urllib.parse.urlsplit(clean_origin).scheme or "https"
    connect_url = f"{WEBVPN_CONNECT_URL}?target={urllib.parse.quote(scheme, safe='')}&id={urllib.parse.quote(clean_origin, safe='')}"

    for attempt in range(2 if retry_login else 1):
        ensure_webvpn_session(auth, jar, force=(attempt > 0))
        op_nr = build_opener(jar, follow_redirects=False)
        res = fetch_url(
            op_nr,
            connect_url,
            timeout=LOGIN_TIMEOUT,
            system="webvpn",
            allow_redirect_codes=True,
            check_maintenance=False,
        )
        loc = htmllib.unescape(res.headers.get("location") or "")
        if res.status in (301, 302, 303) and "/webvpn/" in loc:
            base = checked_redirect(urllib.parse.urljoin(WEBVPN_ORIGIN, loc))
            parts = urllib.parse.urlsplit(base)
            if parts.path.startswith("/webvpn/") and not parts.query and not parts.fragment:
                return base.rstrip("/")
            raise SchemaChangedError("WebVPN 跳转路径格式异常", system="webvpn")
        if res.status in (301, 302, 303) and ("/rump_frontend/login" in loc or "/frontend_static/frontend/login" in loc):
            continue
        raise SchemaChangedError(
            f"WebVPN 无法解析目标站点前缀（HTTP {res.status}）",
            system="webvpn",
            http_status=res.status,
        )
    raise AuthExpiredError("WebVPN 会话已失效，请重新登录", system="webvpn")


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
    if "webvpn.njfu.edu.cn" in clean and "/authserver/login" in clean:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(clean).query)
        svc = (qs.get("service") or [""])[0]
        if svc:
            return f"{uia_login_url}?service={urllib.parse.quote(svc, safe='')}"
    return clean
