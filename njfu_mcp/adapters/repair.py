"""南京林业大学一站式在线报修（apaas.njfu.edu.cn/app/152）与全校 aPaaS 流程查询适配器。"""

from __future__ import annotations

import http.cookiejar
import json
import mimetypes
import os
import urllib.parse
import urllib.request
import uuid
from typing import Any, Optional

from ..errors import InvalidArgumentError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from .bus import (
    APAAS_ORIGIN,
    BusAdapter,
    _mask_phone,
    parse_workflow_rows,
)

REPAIR_APP_ID = "152"
REPAIR_FORM = {
    "formId": "1046",
    "formCode": "e63f350355144516bce27030ce9da5b0",
    "title": "校园报修（一站式）",
    "hasFlow": True,
}


def _build_multipart_file(field_name: str, filename: str, content: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = "----njfumcp" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\n".encode("ascii"),
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {content_type}\r\n\r\n".encode("ascii"),
        content,
        f"\r\n--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class RepairAdapter(BusAdapter):
    """一站式在线报修（新庄校区）与全校 aPaaS 统一流程适配器。"""

    system_id = "repair"
    app_id = REPAIR_APP_ID

    def _upload_image(self, jar: http.cookiejar.CookieJar, image_path: str) -> dict[str, Any]:
        p = os.path.abspath(os.path.expanduser(image_path))
        if not os.path.isfile(p):
            raise InvalidArgumentError(f"报修图片文件不存在：{image_path}")
        size = os.path.getsize(p)
        if size <= 0 or size > 15 * 1024 * 1024:
            raise InvalidArgumentError("报修图片大小须在 1B–15MB 之间")
        with open(p, "rb") as f:
            raw = f.read()
        fname = os.path.basename(p)
        ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        body, mp_header = _build_multipart_file("file", fname, raw, ctype)

        self._ensure_token(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        req = urllib.request.Request(
            f"{self.origin}/api/file/upload",
            data=body,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                "Content-Type": mp_header,
                "Referer": f"{self.origin}/app/{REPAIR_APP_ID}/flow/todo",
            },
            method="POST",
        )
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system=self.system_id, check_maintenance=False)
        try:
            obj = json.loads(res.text)
        except json.JSONDecodeError as e:
            raise SchemaChangedError("aPaaS 图片上传接口未返回合法 JSON", system=self.system_id) from e
        if not obj.get("success") or not obj.get("data"):
            raise InvalidArgumentError(f"报修图片上传失败：{obj.get('message') or obj.get('code')}")
        d = obj["data"]
        return d if isinstance(d, dict) else {"url": str(d), "name": fname}

    def get_repair_records(
        self,
        *,
        scope: str = "all",
        page: int = 1,
        limit: int = 20,
        instance_id: str = "",
    ) -> dict[str, Any]:
        """查询一站式在线报修记录（我发起的、待办、已办、抄送或单条流程审批日志）。"""
        valid = ("all", "start", "todo", "handle", "cc")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))

        pg = max(1, int(page or 1))
        ps = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            if (instance_id or "").strip():
                iid = instance_id.strip()
                logs_raw = self._api(
                    jar,
                    f"/workflow/instance/log/{urllib.parse.quote(iid)}",
                    method="GET",
                    allow_fail=True,
                )
                return self.envelope(instanceId=iid, logs=logs_raw.get("data") or [])

            payload: dict[str, Any] = {
                "appId": REPAIR_APP_ID,
                "formTitle": REPAIR_FORM["title"],
                "campusNote": "仅限新庄校区",
                "scope": scope,
                "page": pg,
                "limit": ps,
            }
            if scope in ("all", "start"):
                st = self._api(
                    jar,
                    "/workflow/process/instance/query_start",
                    payload={"appId": REPAIR_APP_ID, "page": pg, "pageSize": ps},
                    allow_fail=True,
                )
                parsed = parse_workflow_rows(st)
                payload["startedTotal"] = parsed["total"]
                payload["started"] = parsed["items"]
            if scope in ("all", "todo"):
                cnt = self._api(jar, "/workflow/task/count_todo", payload={"appId": REPAIR_APP_ID}, allow_fail=True)
                td = self._api(
                    jar,
                    "/workflow/task/query_todo",
                    payload={"appId": REPAIR_APP_ID, "page": pg, "pageSize": ps},
                    allow_fail=True,
                )
                payload["todoCount"] = int(cnt.get("data") or 0)
                payload["todo"] = parse_workflow_rows(td)["items"]
            if scope in ("all", "handle"):
                hd = self._api(
                    jar,
                    "/workflow/process/instance/query_handle",
                    payload={"appId": REPAIR_APP_ID, "page": pg, "pageSize": ps},
                    allow_fail=True,
                )
                parsed = parse_workflow_rows(hd)
                payload["handledTotal"] = parsed["total"]
                payload["handled"] = parsed["items"]
            if scope in ("all", "cc"):
                cc = self._api(
                    jar,
                    "/workflow/task/query_cc",
                    payload={"appId": REPAIR_APP_ID, "page": pg, "pageSize": ps},
                    allow_fail=True,
                )
                parsed = parse_workflow_rows(cc)
                payload["ccTotal"] = parsed["total"]
                payload["cc"] = parsed["items"]

            return self.envelope(**payload)

        return self.authenticated(action)

    def submit_repair(
        self,
        *,
        location: str,
        description: str,
        phone: str = "",
        image_path: str = "",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """提交一站式在线报修（仅限新庄校区，默认 dryRun=true）。"""
        loc = (location or "").strip()
        desc = (description or "").strip()
        if not loc:
            raise InvalidArgumentError("location（报修地点，仅限新庄校区）不能为空")
        if not desc:
            raise InvalidArgumentError("description（需维修问题描述）不能为空")

        def run(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            form_data = self._api(jar, f"/app/{REPAIR_APP_ID}/form/{REPAIR_FORM['formCode']}", payload={}).get("data") or {}
            ui_raw = self._api(jar, "/profile/userinfo", payload={}).get("data") or {}
            u = ui_raw.get("userInfo") or {}
            departs = u.get("departs") or []
            first_dept = departs[0] if departs and isinstance(departs[0], dict) else {}

            actual_phone = (phone or "").strip() or str(u.get("mobile") or u.get("phone") or "").strip()
            if not actual_phone:
                raise InvalidArgumentError("未能自动获取联系电话，请显式传入 phone 参数")

            img_p = (image_path or "").strip()
            if img_p and not os.path.isfile(os.path.abspath(os.path.expanduser(img_p))):
                raise InvalidArgumentError(f"报修图片文件不存在：{img_p}")

            pg_submit = next(
                (str(p["id"]) for p in (form_data.get("dataPermissions") or []) if isinstance(p, dict) and p.get("type") == 1 and p.get("id")),
                "935",
            )

            preview = {
                "action": "submit_repair",
                "formTitle": form_data.get("title") or REPAIR_FORM["title"],
                "campusNote": "仅限新庄校区",
                "reporter": u.get("name"),
                "studentNo": u.get("account"),
                "department": first_dept.get("name"),
                "phone": _mask_phone(actual_phone),
                "location": loc,
                "description": desc,
                "imagePath": img_p or None,
                "imageRequiredByForm": True,
            }
            if dry_run:
                hint = "已核对报修表单信息（尚未提交）。"
                if not img_p:
                    hint += "注意：学校报修表单将现场故障图片标为必填项，建议补充 imagePath（本机图片路径）后再传 dryRun=false 提交。"
                else:
                    hint += "待用户确认后传 dryRun=false 上传图片并提交报修流程。"
                return self.envelope(dryRun=True, executed=False, preview=preview, hint=hint)

            attachments: list[dict[str, Any]] = []
            if img_p:
                attachments.append(self._upload_image(jar, img_p))

            form_payload_data: dict[str, Any] = {
                "singlemember_1728524424281": {"id": str(u.get("id") or ""), "name": str(u.get("name") or "")},
                "input_1728524521070": str(u.get("account") or ""),
                "singledepartment_1732881055819": {"id": str(first_dept.get("id") or ""), "name": str(first_dept.get("name") or "")},
                "input_1732881103421": str(first_dept.get("name") or ""),
                "input_1729221712455": actual_phone,
                "input_1728524554756": loc,
                "textarea_1728524564385": desc,
                "imgupload_1728524608701": attachments,
            }
            create_body = {
                "appId": REPAIR_APP_ID,
                "formId": REPAIR_FORM["formId"],
                "formCode": REPAIR_FORM["formCode"],
                "permissionGroupId": pg_submit,
                "needFlow": True,
                "flowAction": "submit",
                "data": form_payload_data,
            }
            res = self._api(jar, "/data/create", payload=create_body)
            return self.envelope(
                dryRun=False,
                executed=True,
                action="submit_repair",
                serverMessage=str(res.get("message") or "校园报修已提交"),
                result=res.get("data"),
            )

        return self.authenticated(run)

    def get_global_workflow_tasks(self, *, page: int = 1, limit: int = 20) -> dict[str, Any]:
        """查询全校 aPaaS 流程平台（不限应用）的统一待办、我发起的、已办与抄送。"""
        pg = max(1, int(page or 1))
        ps = max(1, min(50, int(limit or 20)))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            cnt = self._api(jar, "/workflow/task/count_todo", payload={}, allow_fail=True)
            td = self._api(jar, "/workflow/task/query_todo", payload={"page": pg, "pageSize": ps}, allow_fail=True)
            st = self._api(jar, "/workflow/process/instance/query_start", payload={"page": pg, "pageSize": ps}, allow_fail=True)
            hd = self._api(jar, "/workflow/process/instance/query_handle", payload={"page": pg, "pageSize": ps}, allow_fail=True)
            cc = self._api(jar, "/workflow/task/query_cc", payload={"page": pg, "pageSize": ps}, allow_fail=True)
            return {
                "todoCount": int(cnt.get("data") or 0),
                "todo": parse_workflow_rows(td)["items"],
                "startedTotal": parse_workflow_rows(st)["total"],
                "started": parse_workflow_rows(st)["items"],
                "handledTotal": parse_workflow_rows(hd)["total"],
                "handled": parse_workflow_rows(hd)["items"],
                "ccTotal": parse_workflow_rows(cc)["total"],
                "cc": parse_workflow_rows(cc)["items"],
            }

        return self.authenticated(action)
