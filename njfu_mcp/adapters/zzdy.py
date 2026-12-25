"""南京林业大学可信电子凭证平台适配器（zzdy.njfu.edu.cn，经官方 WebVPN 校内外通用）。"""

from __future__ import annotations

import gzip
import http.cookiejar
import json
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import (
    AuthExpiredError,
    InvalidArgumentError,
    MaintenanceError,
    NetworkError,
    NjfuError,
    RateLimitedError,
    SchemaChangedError,
)
from ..http_client import HTTP_TIMEOUT, fetch_url
from ..webvpn import resolve_webvpn_base
from .base import CampusAdapter

ZZDY_ORIGIN = "https://zzdy.njfu.edu.cn"
ZZDY_DOMAIN = "zzdy.njfu.edu.cn"
ZZDY_CAS_SERVICE = "https://zzdy.njfu.edu.cn/front/#/pcCas"


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def parse_zzdy_page(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("code") not in (0, 200):
        return {"total": 0, "count": 0, "records": []}
    d = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    recs = d.get("records") if isinstance(d.get("records"), list) else []
    return {
        "total": int(d.get("total") or len(recs)),
        "count": len(recs),
        "records": recs,
    }


class ZzdyAdapter(CampusAdapter):
    """可信电子凭证平台（成绩单、在读证明、荣誉证书与打印/下载记录）只读适配器。"""

    system_id = "zzdy"
    origin = ZZDY_ORIGIN
    domain = ZZDY_DOMAIN
    service_url = EHALL_SERVICE
    requires_intranet = True

    def __init__(self, auth: UiaAuthManager, *, opener_factory=None) -> None:
        super().__init__(auth, origin=ZZDY_ORIGIN, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token: str = ""
        self._token_exp: float = 0.0
        self._vpn_base: str = ""
        self._job_no: str = ""

    def _clear_token(self) -> None:
        self._token = ""
        self._token_exp = 0.0

    def _ensure_login(self, jar: http.cookiejar.CookieJar) -> str:
        if self._token and self._vpn_base and (self._token_exp - 120.0) > time.time():
            return self._vpn_base

        vpn = resolve_webvpn_base(self.auth, jar, ZZDY_ORIGIN)
        op_no = self._opener_factory(jar, follow_redirects=False)
        cas_url = "https://uia.njfu.edu.cn/authserver/login?service=" + urllib.parse.quote(ZZDY_CAS_SERVICE, safe="")
        r_st = fetch_url(op_no, cas_url, timeout=HTTP_TIMEOUT, system="zzdy", allow_redirect_codes=True, check_maintenance=False)
        loc = r_st.headers.get("location") or ""
        ticket = (urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("ticket") or [""])[0]
        if not ticket:
            raise AuthExpiredError("可信电子凭证平台统一认证未签发 CAS 票据", system="zzdy")

        op = self._opener_factory(jar, follow_redirects=True)
        rl_res = fetch_url(
            op,
            urllib.request.Request(
                f"{vpn}/admin/cas/login?" + urllib.parse.urlencode({"ticket": ticket, "clientType": "pc"}),
                headers={"CLIENT-TOC": "Y", "Accept": "application/json"},
            ),
            timeout=HTTP_TIMEOUT,
            system="zzdy",
            check_maintenance=False,
        )
        try:
            rl = json.loads(_decode_body(rl_res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("可信电子凭证 CAS 登录未返回合法 JSON", system="zzdy") from e
        udata = rl.get("data") if isinstance(rl.get("data"), dict) else {}
        uid = str(udata.get("uid") or "").strip()
        cn = udata.get("cn")
        if not uid:
            raise AuthExpiredError("可信电子凭证平台未返回用户学号", system="zzdy")

        req_lm = urllib.request.Request(
            f"{vpn}/admin/cas/loginManage",
            data=json.dumps({"jobno": uid, "name": cn}).encode("utf-8"),
            headers={"CLIENT-TOC": "Y", "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        rlm_res = fetch_url(op, req_lm, timeout=HTTP_TIMEOUT, system="zzdy", check_maintenance=False)
        try:
            rlm = json.loads(_decode_body(rlm_res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("可信电子凭证平台换票未返回合法 JSON", system="zzdy") from e
        tok = str(rlm.get("access_token") or ((rlm.get("data") or {}).get("access_token") if isinstance(rlm.get("data"), dict) else "") or "")
        if not tok:
            raise AuthExpiredError("可信电子凭证平台未签发访问令牌", system="zzdy")

        exp_in = float(rlm.get("expires_in") or 3600)
        self._token = tok
        self._token_exp = time.time() + exp_in
        self._vpn_base = vpn
        self._job_no = uid
        return vpn

    def _api_get(self, jar: http.cookiejar.CookieJar, path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        vpn = self._ensure_login(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        url = f"{vpn}{path}"
        if params:
            clean_p = {k: v for k, v in params.items() if v not in (None, "")}
            if clean_p:
                url += "?" + urllib.parse.urlencode(clean_p)
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "CLIENT-TOC": "Y",
                "Accept": "application/json",
            },
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="zzdy", check_maintenance=False)
        if res.status == 401:
            self._clear_token()
            raise AuthExpiredError("可信电子凭证平台令牌已过期", system="zzdy")
        if res.status == 403:
            raise NjfuError("当前账号无权访问该可信电子凭证接口", kind="access_denied", system="zzdy", http_status=403)
        try:
            return json.loads(_decode_body(res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError(f"可信电子凭证接口 {path} 未返回合法 JSON", system="zzdy") from e

    def query(
        self,
        *,
        scope: str = "all",
        page: int = 1,
        limit: int = 20,
    ) -> dict[str, Any]:
        """只读查询可信电子凭证平台：all=总览 / templates=可办理证明模板 / downloads=电子证明下载记录 / certificates=荣誉证书 / orders=自助打印订单。"""
        valid = ("all", "templates", "downloads", "certificates", "orders")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))

        pg = max(1, int(page or 1))
        ps = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            self._ensure_login(jar)
            out: dict[str, Any] = {"viaWebVpn": True, "scope": scope, "page": pg, "limit": ps}
            section_errors: dict[str, str] = {}

            def _handle_section_err(sec: str, err: Exception) -> None:
                # 认证失效、网络故障或限流必须向上抛出，绝不伪装成空列表
                if isinstance(err, (AuthExpiredError, NetworkError, RateLimitedError)):
                    raise err
                if scope != "all":
                    raise err
                section_errors[sec] = str(err)

            if scope in ("all", "templates"):
                try:
                    raw = self._api_get(
                        jar,
                        "/admin/jimuReport/page",
                        {"current": pg, "size": ps, "classifyList": "1,2,3,4,5,6,7,8,9,10"},
                    )
                    parsed = parse_zzdy_page(raw)
                    out["templateTotal"] = parsed["total"]
                    out["templates"] = [
                        {
                            "id": r.get("id") or r.get("code"),
                            "name": str(r.get("name") or r.get("title") or "").strip(),
                            "type": r.get("type"),
                            "remark": str(r.get("remark") or r.get("note") or "").strip(),
                        }
                        for r in parsed["records"]
                        if isinstance(r, dict)
                    ]
                except Exception as e:
                    _handle_section_err("templates", e)
                    out["templateTotal"] = 0
                    out["templates"] = []

            if scope in ("all", "downloads"):
                try:
                    raw = self._api_get(jar, "/admin/PdfDownloadRecord/page", {"current": pg, "size": ps, "jobNo": self._job_no})
                    parsed = parse_zzdy_page(raw)
                    out["downloadTotal"] = parsed["total"]
                    out["downloads"] = parsed["records"]
                except Exception as e:
                    _handle_section_err("downloads", e)
                    out["downloadTotal"] = 0
                    out["downloads"] = []

            if scope in ("all", "certificates"):
                try:
                    raw = self._api_get(jar, "/admin/certificate/page", {"current": pg, "size": ps, "jobNo": self._job_no})
                    parsed = parse_zzdy_page(raw)
                    # 仅保留本人学号匹配或全部归属记录
                    mine = [
                        {
                            "id": r.get("id"),
                            "certificateId": r.get("certificateId"),
                            "name": str(r.get("name") or "").strip(),
                            "college": str(r.get("college") or "").strip(),
                            "date": str(r.get("yearLower") or r.get("yearUpper") or "").strip(),
                            "level": str(r.get("level") or "").strip(),
                            "content": str(r.get("content") or "").strip(),
                        }
                        for r in parsed["records"]
                        if isinstance(r, dict) and (not self._job_no or self._job_no in str(r.get("jobNo") or ""))
                    ]
                    out["certificateCount"] = len(mine)
                    out["certificates"] = mine
                except Exception as e:
                    _handle_section_err("certificates", e)
                    out["certificateCount"] = 0
                    out["certificates"] = []

            if scope in ("all", "orders"):
                try:
                    raw = self._api_get(jar, "/admin/printerOrder/page", {"current": pg, "size": ps, "jobNo": self._job_no})
                    parsed = parse_zzdy_page(raw)
                    out["orderTotal"] = parsed["total"]
                    out["orders"] = parsed["records"]
                except Exception as e:
                    _handle_section_err("orders", e)
                    out["orderTotal"] = 0
                    out["orders"] = []

            if section_errors:
                out["sectionErrors"] = section_errors
            return self.envelope(**out)

        return self.authenticated(action)
