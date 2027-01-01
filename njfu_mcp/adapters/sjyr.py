"""南京林业大学实践育人平台「青林」适配器（sjyr.njfu.edu.cn）。"""

from __future__ import annotations

import html as htmllib
import http.cookiejar
import json
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, NjfuError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from .base import CampusAdapter, decode_http_body as _decode_body, mask_phone as _mask_phone

SJYR_ORIGIN = "https://sjyr.njfu.edu.cn"
SJYR_DOMAIN = "sjyr.njfu.edu.cn"


def _clean_html(raw: Any) -> str:
    if not raw:
        return ""
    txt = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", str(raw), flags=re.I)
    txt = htmllib.unescape(re.sub(r"<[^>]+>", " ", txt)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def parse_sjyr_user_detail(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    return {
        "studentNo": str(inner.get("studentNo") or ""),
        "name": str(inner.get("name") or ""),
        "gender": str(inner.get("genderName") or ""),
        "grade": str(inner.get("gradeYear") or ""),
        "college": str(inner.get("collegeName") or ""),
        "major": str(inner.get("majorName") or ""),
        "className": str(inner.get("className") or ""),
        "campus": str(inner.get("currentCampusName") or inner.get("campusName") or ""),
        "counselor": str(inner.get("counselorName") or ""),
        "headTeacher": str(inner.get("headTeacherName") or ""),
        "phone": _mask_phone(inner.get("phone")),
        "status": str(inner.get("statusName") or ""),
        "positions": data.get("positions") if isinstance(data.get("positions"), list) else [],
        "roles": data.get("roles") if isinstance(data.get("roles"), list) else [],
    }


def parse_sjyr_activity_item(r: Any) -> dict[str, Any]:
    if not isinstance(r, dict):
        return {}
    return {
        "activityId": r.get("id") or r.get("activityId"),
        "name": str(r.get("activityName") or r.get("name") or "").strip(),
        "category": str(r.get("activityCategoryName") or r.get("activityCategory") or "").strip(),
        "subCategory": str(r.get("activityTypeName") or "").strip(),
        "level": str(r.get("activityLevelName") or "").strip(),
        "status": str(r.get("statusName") or r.get("status") or "").strip(),
        "statusCode": r.get("status"),
        "campus": str(r.get("campusName") or "").strip(),
        "department": str(r.get("departmentName") or "").strip(),
        "place": str(r.get("placeName") or "").strip(),
        "registerStartTime": r.get("registerStartTime"),
        "registerEndTime": r.get("registerEndTime"),
        "startTime": r.get("startTime"),
        "endTime": r.get("endTime"),
        "registeredCount": r.get("registeredCount"),
        "maxLimitation": r.get("maxLimitation"),
        "hours": r.get("activityHours") if r.get("activityHours") is not None else r.get("hours"),
        "registrationStatus": r.get("registerStatusName") or r.get("auditStatusName"),
    }


def parse_sjyr_activity_detail(d: Any) -> dict[str, Any]:
    if not isinstance(d, dict):
        raise SchemaChangedError("青林活动详情返回异常格式", system="sjyr")
    base = parse_sjyr_activity_item(d)
    base.update(
        {
            "principal": str(d.get("principalName") or "").strip(),
            "information": _clean_html(d.get("activityInformation")),
            "registerNotice": _clean_html(d.get("registerNotice") or d.get("remark")),
            "needAudit": d.get("needAudit"),
            "isRegistered": d.get("isRegistered"),
            "canRegister": d.get("canRegister"),
            "registerFormFields": d.get("registerFormFields") or d.get("formFields") or [],
            "raw": {
                k: v
                for k, v in d.items()
                if k not in ("activityInformation", "activityPosterUrl", "placePicUrl") and v not in (None, "")
            },
        }
    )
    return base


class SjyrAdapter(CampusAdapter):
    """南京林业大学实践育人平台「青林」适配器（第二课堂学时、活动、荣誉与社团）。"""

    system_id = "sjyr"
    origin = SJYR_ORIGIN
    domain = SJYR_DOMAIN
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, origin: str = SJYR_ORIGIN, opener_factory=None) -> None:
        super().__init__(auth, origin=origin, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token: str = ""
        self._token_at: float = 0.0

    def _clear_token(self) -> None:
        self._token = ""
        self._token_at = 0.0

    def reset_session(self) -> None:
        self._clear_token()

    def _ensure_token(self, jar: http.cookiejar.CookieJar) -> None:
        if self._token and (time.time() - self._token_at) < 1800.0:
            return
        op_no = self._opener_factory(jar, follow_redirects=False)
        svc = f"{self.origin}/pc/"
        cas_url = "https://uia.njfu.edu.cn/authserver/login?service=" + urllib.parse.quote(svc, safe="")
        r = fetch_url(op_no, cas_url, timeout=HTTP_TIMEOUT, system="sjyr", allow_redirect_codes=True, check_maintenance=False)
        loc = r.headers.get("location") or ""
        ticket = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("ticket", [""])[0]
        if not ticket:
            raise AuthExpiredError("实践育人平台统一认证未签发 CAS 票据", system="sjyr")

        op = self._opener_factory(jar, follow_redirects=True)
        ex_url = (
            f"{self.origin}/wps/login/cas-ticket?"
            + urllib.parse.urlencode({"ticket": ticket, "server": svc})
        )
        r_ex = fetch_url(op, ex_url, timeout=HTTP_TIMEOUT, system="sjyr", check_maintenance=False)
        try:
            d = json.loads(_decode_body(r_ex.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("实践育人平台 CAS 换票未返回合法 JSON", system="sjyr") from e
        tok = (d.get("data") or {}).get("token") if isinstance(d.get("data"), dict) else ""
        if not d.get("success") or not tok:
            msg = str(d.get("message") or d.get("code") or "未知原因")
            if any(k in msg for k in ("未在本地系统绑定", "无权", "未开通", "不存在")):
                raise NjfuError(
                    f"实践育人平台（青林）登录受限：{msg}（该平台主要面向本科生第二课堂，研究生账号通常未开通）",
                    kind="access_denied",
                    system="sjyr",
                )
            raise AuthExpiredError(f"实践育人平台换票失败：{msg}", system="sjyr")
        self._token = str(tok)
        self._token_at = time.time()

    def _api(
        self,
        jar: http.cookiejar.CookieJar,
        path: str,
        *,
        method: str = "GET",
        params: Optional[dict[str, Any]] = None,
        payload: Optional[dict[str, Any]] = None,
        allow_fail: bool = False,
    ) -> dict[str, Any]:
        self._ensure_token(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        url = f"{self._vpn_origin(jar)}/wps{path}"
        if params:
            clean_p = {k: v for k, v in params.items() if v not in (None, "")}
            if clean_p:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean_p)
        hdrs = {
            "choosoft": self._token,
            "Accept": "application/json",
            "Referer": f"{self.origin}/pc/",
        }
        body: Optional[bytes] = None
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            hdrs["Content-Type"] = "application/json;charset=UTF-8"
            body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")

        res = fetch_url(
            op,
            urllib.request.Request(url, data=body, headers=hdrs, method=method),
            timeout=HTTP_TIMEOUT,
            system="sjyr",
            check_maintenance=False,
        )
        if res.status in (401, 403):
            self._clear_token()
            raise AuthExpiredError("实践育人平台令牌已过期", system="sjyr")
        try:
            obj = json.loads(_decode_body(res.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError(f"实践育人平台接口 {path} 未返回合法 JSON", system="sjyr") from e
        if obj.get("code") in (302, 401):
            self._clear_token()
            raise AuthExpiredError("实践育人平台登录态已失效", system="sjyr")
        if not obj.get("success") and not allow_fail:
            raise InvalidArgumentError(f"实践育人平台提示：{obj.get('message') or obj.get('code')}")
        return obj

    def get_profile(self, *, include_rules: bool = False) -> dict[str, Any]:
        """查询第二课堂个人档案、各模块学时进度、学时明细、荣誉证书与我的社团。"""

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            user_raw = self._api(jar, "/app/current-user-detail", allow_fail=True)
            prog_raw = self._api(jar, "/app/my-hour-progress", allow_fail=True)
            hours_raw = self._api(jar, "/app/my-hours", params={"pageNumber": 1, "pageSize": 50}, allow_fail=True)
            honors_raw = self._api(jar, "/app/my-honors", params={"pageNumber": 1, "pageSize": 50}, allow_fail=True)
            clubs_raw = self._api(jar, "/app/club/my", method="POST", payload={"pageNum": 1, "pageSize": 50}, allow_fail=True)
            unread_raw = self._api(jar, "/messages/unread-count", allow_fail=True)

            hours_data = hours_raw.get("data") if isinstance(hours_raw.get("data"), dict) else {}
            honors_data = honors_raw.get("data") if isinstance(honors_raw.get("data"), dict) else {}
            clubs_data = clubs_raw.get("data") if isinstance(clubs_raw.get("data"), dict) else {}

            out: dict[str, Any] = {
                "profile": parse_sjyr_user_detail(user_raw.get("data")),
                "hourProgress": prog_raw.get("data") if isinstance(prog_raw.get("data"), list) else [],
                "hourRecordTotal": max(0, int(hours_data.get("totalRow") or 0)),
                "hourRecords": hours_data.get("records") if isinstance(hours_data.get("records"), list) else [],
                "honorTotal": max(0, int(honors_data.get("totalRow") or 0)),
                "honors": honors_data.get("records") if isinstance(honors_data.get("records"), list) else [],
                "myClubCount": len(clubs_data.get("records") or []) if isinstance(clubs_data.get("records"), list) else 0,
                "myClubs": clubs_data.get("records") if isinstance(clubs_data.get("records"), list) else [],
                "unreadMessages": int(unread_raw.get("data") or 0) if isinstance(unread_raw.get("data"), (int, float)) else 0,
            }
            if include_rules:
                rule_raw = self._api(jar, "/app/credit-rule", allow_fail=True)
                cfg_raw = self._api(jar, "/app/self-study-hour-category-configs/full-config", allow_fail=True)
                out["creditRules"] = rule_raw.get("data")
                out["categoryConfigs"] = cfg_raw.get("data")
            return self.envelope(**out)

        return self.authenticated(action)

    def get_activities(
        self,
        *,
        scope: str = "all",
        keyword: str = "",
        category: str = "",
        campus: str = "",
        status: str = "",
        activity_id: str = "",
        page: int = 1,
        limit: int = 12,
    ) -> dict[str, Any]:
        """查询青林第二课堂活动大厅、我的活动、活动详情、社团列表或平台公告。"""
        valid = ("all", "my", "detail", "clubs", "notices")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))

        pg = max(1, int(page or 1))
        ps = max(1, min(int(limit or 12), 50))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            aid = str(activity_id or "").strip()
            if scope == "detail" or aid:
                if not aid:
                    raise InvalidArgumentError("scope=detail 时必须提供 activityId")
                d_raw = self._api(jar, f"/app/activity-detail/{urllib.parse.quote(aid)}")
                detail = parse_sjyr_activity_detail(d_raw.get("data"))
                return self.envelope(scope="detail", activity=detail)

            if scope == "notices":
                n_raw = self._api(jar, "/app/notice-list", allow_fail=True)
                items = n_raw.get("data") if isinstance(n_raw.get("data"), list) else []
                return self.envelope(scope="notices", count=len(items), items=items)

            if scope == "clubs":
                body: dict[str, Any] = {"pageNum": pg, "pageSize": ps}
                if (keyword or "").strip():
                    body["clubName"] = keyword.strip()
                c_raw = self._api(jar, "/app/club/list", method="POST", payload=body, allow_fail=True)
                cd = c_raw.get("data") if isinstance(c_raw.get("data"), dict) else {}
                recs = cd.get("records") if isinstance(cd.get("records"), list) else []
                return self.envelope(
                    scope="clubs",
                    page=pg,
                    limit=ps,
                    total=max(0, int(cd.get("totalRow") or len(recs))),
                    count=len(recs),
                    items=recs,
                )

            if scope == "my":
                body = {"pageNum": pg, "pageSize": ps}
                if (keyword or "").strip():
                    body["activityName"] = keyword.strip()
                if (status or "").strip():
                    body["status"] = status.strip()
                m_raw = self._api(jar, "/app/my-activities", method="POST", payload=body, allow_fail=True)
                md = m_raw.get("data") if isinstance(m_raw.get("data"), dict) else {}
                recs = [parse_sjyr_activity_item(r) for r in (md.get("records") or [])]
                return self.envelope(
                    scope="my",
                    page=pg,
                    limit=ps,
                    total=max(0, int(md.get("totalRow") or len(recs))),
                    count=len(recs),
                    items=recs,
                )

            # scope == "all"
            cats = (self._api(jar, "/app/activity-category-list", allow_fail=True).get("data") or [])
            campuses = (self._api(jar, "/app/campus-list", allow_fail=True).get("data") or [])
            params: dict[str, Any] = {"pageNum": pg, "pageSize": ps}
            if (keyword or "").strip():
                params["activityName"] = keyword.strip()
            if (category or "").strip():
                ck = category.strip()
                if ck.isdigit():
                    params["activityCategory"] = ck
                else:
                    hit = next((c for c in cats if isinstance(c, dict) and ck in str(c.get("value") or "")), None)
                    if hit and hit.get("code") is not None:
                        params["activityCategory"] = str(hit["code"])
            if (campus or "").strip():
                cp = campus.strip()
                if cp.isdigit():
                    params["campusId"] = cp
                else:
                    hit = next((c for c in campuses if isinstance(c, dict) and cp in str(c.get("name") or "")), None)
                    if hit and hit.get("id") is not None:
                        params["campusId"] = str(hit["id"])
            if (status or "").strip():
                params["status"] = status.strip()

            a_raw = self._api(jar, "/app/activity-list", params=params)
            ad = a_raw.get("data") if isinstance(a_raw.get("data"), dict) else {}
            recs = [parse_sjyr_activity_item(r) for r in (ad.get("records") or [])]
            return self.envelope(
                scope="all",
                page=pg,
                limit=ps,
                total=max(0, int(ad.get("totalRow") or len(recs))),
                count=len(recs),
                categories=cats,
                campuses=campuses,
                items=recs,
            )

        return self.authenticated(action)

    def register_activity(
        self,
        *,
        activity_id: str,
        form_data: Optional[dict[str, Any]] = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """报名青林实践育人平台活动（默认 dryRun=true）。"""
        aid = str(activity_id or "").strip()
        if not aid:
            raise InvalidArgumentError("activityId 不能为空")

        def run(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            d_raw = self._api(jar, f"/app/activity-detail/{urllib.parse.quote(aid)}")
            detail = parse_sjyr_activity_detail(d_raw.get("data"))
            preview = {
                "action": "register",
                "activityId": aid,
                "name": detail["name"],
                "category": detail["category"],
                "campus": detail["campus"],
                "status": detail["status"],
                "registerStartTime": detail["registerStartTime"],
                "registerEndTime": detail["registerEndTime"],
                "startTime": detail["startTime"],
                "endTime": detail["endTime"],
                "registeredCount": detail["registeredCount"],
                "maxLimitation": detail["maxLimitation"],
                "isRegistered": detail["isRegistered"],
                "canRegister": detail["canRegister"],
                "registerFormFields": detail["registerFormFields"],
            }
            if dry_run:
                return self.envelope(
                    dryRun=True,
                    executed=False,
                    preview=preview,
                    hint="已核对活动详情与报名条件（尚未提交）。待用户确认后传 dryRun=false 提交报名。",
                )
            res = self._api(
                jar,
                f"/app/activity-register/{urllib.parse.quote(aid)}",
                method="POST",
                payload={"registerFormData": form_data or {}},
            )
            return self.envelope(
                dryRun=False,
                executed=True,
                action="register",
                activityId=aid,
                serverMessage=str(res.get("message") or "活动报名已提交"),
                result=res.get("data"),
            )

        return self.authenticated(run)
