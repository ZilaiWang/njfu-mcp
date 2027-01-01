"""校园子系统适配器基类与公共工具：统一会话续期、请求封装、gzip 解码、脱敏与校验。"""

from __future__ import annotations

import base64
import datetime
import gzip
import http.cookiejar
import json
import os
import re
import time
from typing import Any, Callable, Optional, TypeVar
import urllib.parse
import urllib.request

from ..auth import UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError
from ..http_client import HTTP_TIMEOUT, HttpResponse, build_opener, fetch_url
from ..webvpn import resolve_webvpn_base, rewrite_url_to_webvpn

T = TypeVar("T")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def utc_local_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def decode_http_body(body: bytes) -> str:
    """自动解压 gzip 响应体并按 UTF-8 解码。"""
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def mask_phone(val: Any) -> str:
    """手机号脱敏（11 位按 3+4 保留，已含星号原样返回）。"""
    s = re.sub(r"\s+", "", str(val or ""))
    if "*" in s:
        return s
    if re.fullmatch(r"1\d{10}", s):
        return s[:3] + "****" + s[-4:]
    if len(s) >= 7:
        return s[:3] + "****" + s[-2:]
    return s


def validate_iso_date(val: str, field: str = "date") -> str:
    """校验 YYYY-MM-DD 合法日期字符串。"""
    s = (val or "").strip()
    if not _ISO_DATE_RE.match(s):
        raise InvalidArgumentError(f"{field} 格式须为 YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(s)
    except ValueError as e:
        raise InvalidArgumentError(f"{field} 不是合法日期：{s}") from e
    return s


def decode_jwt_exp(token: str, default_ttl: float = 1800.0) -> float:
    """解析 JWT 过期时间戳（不输出明文 token，解析失败回退默认 TTL）。"""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return time.time() + default_ttl
    pad = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        obj = json.loads(base64.urlsafe_b64decode(pad.encode("ascii")).decode("utf-8", "replace"))
        if isinstance(obj, dict) and obj.get("exp"):
            return float(obj["exp"])
    except Exception:
        pass
    return time.time() + default_ttl


class CampusAdapter:
    """所有南林校园子系统适配器的统一抽象基类。"""

    system_id: str = "campus"
    origin: str = ""
    domain: str = ""
    service_url: str = ""
    requires_intranet: bool = False

    def __init__(
        self,
        auth: UiaAuthManager,
        *,
        origin: Optional[str] = None,
        service_url: Optional[str] = None,
        opener_factory=None,
    ) -> None:
        self.auth = auth
        if origin is not None:
            self.origin = origin.rstrip("/")
        if service_url is not None:
            self.service_url = service_url
        self._opener_factory = opener_factory or build_opener

    def _vpn_origin(self, jar) -> str:
        # 校外直连 *.njfu.edu.cn 每请求约 11s，经 WebVPN 代理约 1s；校内直连很快。
        # NJFU_WEBVPN=auto（默认，先探测直连延迟，快则直连）/always/never
        if not getattr(self, "_vpn_base", None):
            mode = os.environ.get("NJFU_WEBVPN", "auto").lower()
            if mode == "never":
                self._vpn_base = ""
            elif mode == "auto" and self._direct_fast(jar):
                self._vpn_base = ""
            else:
                try:
                    self._vpn_base = resolve_webvpn_base(self.auth, jar, self.origin).rstrip("/")
                except Exception:
                    self._vpn_base = ""
        return self._vpn_base or self.origin

    def _direct_fast(self, jar) -> bool:
        """探测直连延迟：3 秒内有响应视为校内/直连快，不走 WebVPN。"""
        try:
            op = self._opener_factory(jar, follow_redirects=False)
            t0 = time.time()
            fetch_url(op, self.origin + "/", timeout=3, system=self.system_id,
                      allow_redirect_codes=True, check_maintenance=False)
            return time.time() - t0 < 3.0
        except Exception:
            return False

    def reset_session(self) -> None:
        """清理适配器内缓存的令牌/用户态（切号、重登或主动清会话时调用）。"""
        return None

    def envelope(self, **fields: Any) -> dict[str, Any]:
        """所有适配器对外返回的标准成功信封。"""
        out: dict[str, Any] = {
            "ok": True,
            "source": self.system_id,
            "fetchedAt": utc_local_now_iso(),
        }
        out.update(fields)
        return out

    def is_unauthenticated(self, res: HttpResponse) -> bool:
        """子类可覆写以补充本系统特有的未登录页特征。"""
        if res.status in (401, 403):
            return True
        if "uia.njfu.edu.cn/authserver/login" in res.url:
            return True
        return False

    def request_raw(
        self,
        jar: http.cookiejar.CookieJar,
        path_or_url: str,
        *,
        method: str = "GET",
        form_data: Optional[dict[str, str]] = None,
        headers: Optional[dict[str, str]] = None,
        referer: Optional[str] = None,
        timeout: int = HTTP_TIMEOUT,
        check_maintenance: bool = True,
    ) -> HttpResponse:
        url = path_or_url if path_or_url.startswith(("http://", "https://")) else (self.origin + path_or_url)
        # 已验证可经 WebVPN 加速的系统（jwxt/ehall/sports 经 WebVPN 会失败，保持直连）
        _host = urllib.parse.urlsplit(self.origin).hostname or ""
        if _host.endswith(".njfu.edu.cn") and "webvpn" not in self.origin and self.system_id in ("bus", "sjyr", "pingjia"):
            vpn = self._vpn_origin(jar)
            if "webvpn" in vpn:
                url = rewrite_url_to_webvpn(url, _host, vpn)
                if referer and referer.startswith(("http://", "https://")):
                    referer = rewrite_url_to_webvpn(referer, _host, vpn)
        body = urllib.parse.urlencode(form_data).encode("utf-8") if form_data is not None else None
        req_headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if referer:
            req_headers["Referer"] = referer if referer.startswith(("http://", "https://")) else (self.origin + referer)
        if body is not None:
            req_headers["Content-Type"] = "application/x-www-form-urlencoded"
        if headers:
            req_headers.update(headers)

        req = urllib.request.Request(url, data=body, headers=req_headers, method=method.upper())
        op = self._opener_factory(jar, follow_redirects=True)
        res = fetch_url(
            op,
            req,
            timeout=timeout,
            system=self.system_id,
            check_maintenance=check_maintenance,
            intranet_hint=self.requires_intranet,
        )
        if self.is_unauthenticated(res):
            raise AuthExpiredError(f"{self.system_id} 会话失效，需续期", http_status=res.status, system=self.system_id)
        return res

    def authenticated(self, action: Callable[[http.cookiejar.CookieJar], T]) -> T:
        return self.auth.run_authenticated(
            service_url=self.service_url,
            system=self.system_id,
            action=action,
            domain_hint=self.domain or None,
        )  # type: ignore[return-value]
