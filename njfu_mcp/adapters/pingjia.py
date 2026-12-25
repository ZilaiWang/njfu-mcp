"""南京林业大学本科教学质量评价系统适配器（pingjia.njfu.edu.cn，支持只读查询与评教提交）。"""

from __future__ import annotations

import datetime as dt
import gzip
import http.cookiejar
import json
import random
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from .base import CampusAdapter

PINGJIA_ORIGIN = "https://pingjia.njfu.edu.cn"
PINGJIA_CAS_SERVICE = f"{PINGJIA_ORIGIN}/caslogin"
_BJ_TZ = dt.timezone(dt.timedelta(hours=8))

# 评分档位预设（匹配 leveljson 中的选项权重/文案）
SCORE_PRESET_TARGETS: dict[str, int] = {
    "excellent": 0,   # 最高档（如 很符合 / 非常满意）
    "good": 1,        # 次高档（如 较符合 / 比较满意）
    "average": 2,     # 中等档（如 一般）
    "poor": 3,        # 较低档（如 不符合）
}


def _decode_body(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            pass
    return body.decode("utf-8", "replace")


def _fmt_ts_ms(ms: Any) -> str:
    if ms in (None, "", 0):
        return ""
    try:
        v = float(ms)
        if v > 1e11:
            v /= 1000.0
        return dt.datetime.fromtimestamp(v, tz=_BJ_TZ).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OSError):
        return str(ms)


def parse_rubric_tree(payload: Any) -> dict[str, Any]:
    """解析 queryEvalTargetTreeForEval 返回的评教指标树。"""
    if not isinstance(payload, dict):
        return {"maxScore": 100.0, "items": []}
    raw_list = payload.get("list") if isinstance(payload.get("list"), list) else []
    items: list[dict[str, Any]] = []
    for it in raw_list:
        if not isinstance(it, dict):
            continue
        levels: list[dict[str, Any]] = []
        lj = it.get("leveljson")
        if isinstance(lj, str) and lj.strip():
            try:
                parsed_lv = json.loads(lj)
                if isinstance(parsed_lv, list):
                    levels = [lv for lv in parsed_lv if isinstance(lv, dict)]
            except json.JSONDecodeError:
                pass
        elif isinstance(lj, list):
            levels = [lv for lv in lj if isinstance(lv, dict)]
        items.append(
            {
                "zbid": str(it.get("zbid") or ""),
                "title": str(it.get("zbmc") or "").strip(),
                "hint": str(it.get("pjyq") or "").strip(),
                "evalType": int(it.get("evaltype") or 0),  # 1=选择题/打分项, 2=主观题/文字评语
                "maxScore": float(it.get("fz") or 0.0),
                "weight": float(it.get("weight") or 0.0),
                "required": bool(it.get("sfbt") == 1),
                "multiSelect": bool(it.get("sfdx") == 1),
                "options": [
                    {
                        "level": str(lv.get("level") or "").strip(),
                        "weight": lv.get("weight"),
                        "score": lv.get("djfz"),
                    }
                    for lv in levels
                ],
                "raw": it,
            }
        )
    return {
        "maxScore": float(payload.get("zbkzf") or 100.0),
        "hasConstraint": payload.get("hasyzzb") == "1",
        "items": items,
    }


def _option_numeric_score(max_score: float, opt: dict[str, Any]) -> float:
    if max_score <= 0:
        return 0.0
    w = float(opt.get("weight") or 0.0)
    djfz = float(opt.get("score") or 0.0)
    if w > 0:
        return round(max_score * (w / 100.0), 4)
    if djfz > 0:
        return round(djfz, 4)
    return 0.0


def _solve_target_score_choices(
    items: list[dict[str, Any]],
    target_score: float,
    *,
    seed_key: str = "",
) -> dict[str, dict[str, Any]]:
    """根据用户填写的目标总分，在各客观打分项之间随机自然组合选项以逼近目标分（前提题仍走默认上课）。"""
    scored_items = [it for it in items if it["evalType"] == 1 and it["maxScore"] > 0 and it["options"]]
    if not scored_items:
        return {}
    rng = random.Random(f"{seed_key}:{target_score}:{time.time_ns()}")
    max_sum = sum(max(_option_numeric_score(it["maxScore"], o) for o in it["options"]) for it in scored_items)
    ratio = max(0.0, min(1.0, float(target_score) / max_sum)) if max_sum > 0 else 1.0

    # 初始随机分布在目标比例附近
    picked_idx: list[int] = []
    for it in scored_items:
        opts = it["options"]
        ideal = it["maxScore"] * ratio
        best_i = min(range(len(opts)), key=lambda i: abs(_option_numeric_score(it["maxScore"], opts[i]) - ideal))
        picked_idx.append(best_i)

    def cur_total() -> float:
        return sum(_option_numeric_score(scored_items[k]["maxScore"], scored_items[k]["options"][picked_idx[k]]) for k in range(len(scored_items)))

    # 乱序坐标下降逼近用户目标分数
    indices = list(range(len(scored_items)))
    for _ in range(8):
        rng.shuffle(indices)
        improved = False
        for k in indices:
            opts = scored_items[k]["options"]
            base_diff = abs(cur_total() - target_score)
            cur_i = picked_idx[k]
            cand_order = list(range(len(opts)))
            rng.shuffle(cand_order)
            for cand_i in cand_order:
                if cand_i == cur_i:
                    continue
                picked_idx[k] = cand_i
                new_diff = abs(cur_total() - target_score)
                if new_diff + 1e-6 < base_diff:
                    base_diff = new_diff
                    cur_i = cand_i
                    improved = True
                else:
                    picked_idx[k] = cur_i
        if not improved:
            break

    return {scored_items[k]["zbid"]: scored_items[k]["options"][picked_idx[k]] for k in range(len(scored_items))}


def build_save_jdp_payload(
    *,
    course_row: dict[str, Any],
    task_meta: dict[str, Any],
    rubric_payload: dict[str, Any],
    preset: str = "excellent",
    target_score: Optional[float] = None,
    comment: str = "",
    item_choices: Optional[dict[str, str]] = None,
    avoid_identical: bool = True,
    submit_mode: int = 1,
) -> dict[str, Any]:
    """依据评教指标树和目标策略（或用户填的目标分数），构造与前端 saveJdp 完全一致的提交 JSON。"""
    parsed = parse_rubric_tree(rubric_payload)
    items = parsed["items"]
    if not items:
        raise SchemaChangedError("评教指标树为空，无法构造评教提交载荷", system="pingjia")

    preset_idx = SCORE_PRESET_TARGETS.get(preset, 0)
    custom_map = item_choices or {}
    xspjid = str(course_row.get("xspjid") or "")
    target_opt_map: dict[str, dict[str, Any]] = {}
    if target_score is not None and not custom_map:
        target_opt_map = _solve_target_score_choices(items, float(target_score), seed_key=xspjid)
    lib_task_id = str(task_meta.get("taskid") or course_row.get("taskid") or "")
    libid = str(course_row.get("libid") or task_meta.get("libid") or "")
    xnxqid = str(course_row.get("xnxqid") or task_meta.get("xnxqid") or "")
    pjsjid = str(course_row.get("pjsjid") or "")
    dwid = str(course_row.get("dwid") or "")
    kkdwid = str(course_row.get("kkdwid") or "")
    cpztcode = str(course_row.get("cpztcode") or "1")

    scored_indices: list[int] = []
    built_results: list[dict[str, Any]] = []
    total_score = 0.0
    chosen_summary: list[dict[str, Any]] = []

    for idx, item in enumerate(items):
        raw = item["raw"]
        zbid = item["zbid"]
        eval_type = item["evalType"]
        opts = item["options"]

        dfdj = ""
        subj = ""
        score_val = 0.0

        if eval_type == 2:
            # 主观评语题
            subj = str(custom_map.get(zbid) or comment or "").strip()
            if item["required"] and not subj:
                subj = "老师授课认真负责，课程内容充实清晰。"
        elif eval_type == 1 and opts:
            # 选择打分题 / 是否上课前提题
            override = str(custom_map.get(zbid) or "").strip()
            selected_opt: Optional[dict[str, Any]] = None
            if override:
                selected_opt = next((o for o in opts if o["level"] == override), None)
                if selected_opt is None:
                    raise InvalidArgumentError(
                        f"指标【{item['title']}】不支持选项 {override!r}，可选：{[o['level'] for o in opts]}"
                    )
            else:
                if item["maxScore"] <= 0 and any(o["level"] in ("是", "上课", "正常上课") for o in opts):
                    # 前提题（如“老师是否上课”）：默认选“是 / 上课”
                    selected_opt = next(o for o in opts if o["level"] in ("是", "上课", "正常上课"))
                elif zbid in target_opt_map:
                    selected_opt = target_opt_map[zbid]
                    if item["maxScore"] > 0:
                        scored_indices.append(len(built_results))
                else:
                    pick = min(preset_idx, len(opts) - 1)
                    selected_opt = opts[pick]
                    if item["maxScore"] > 0:
                        scored_indices.append(len(built_results))

            dfdj = selected_opt["level"]
            if item["maxScore"] > 0:
                w = float(selected_opt.get("weight") or 0.0)
                djfz = float(selected_opt.get("score") or 0.0)
                if w > 0:
                    score_val = round(item["maxScore"] * (w / 100.0), 4)
                elif djfz > 0:
                    score_val = round(djfz, 4)

        total_score += score_val
        entry = {
            "id": str(raw.get("resultid") or ""),
            "taskid": xspjid,
            "zbid": zbid,
            "dfdj": dfdj,
            "subjectContent": subj,
            "xnxqid": xnxqid,
            "zblx": str(raw.get("zblx") or ""),
            "rwid": lib_task_id,
            "kkdwid": kkdwid,
            "dwid": dwid,
            "libid": libid,
            "score": score_val,
            "evaltype": eval_type,
            "mlid": str(raw.get("ts1id") or ""),
            "mlmc": str(raw.get("systemname1") or ""),
            "pjsjid": pjsjid,
            "cpztcode": cpztcode,
            "issubmit": 1 if submit_mode == 0 else 0,
            "isgrading": raw.get("isgrading"),
            "yzbdid": raw.get("yzbdid"),
            "cyfz": raw.get("cyfz"),
            "cydj": raw.get("cydj"),
            "kqyzzb": raw.get("kqyzzb"),
            "sfjzf": raw.get("sfjzf"),
            "dbfs": raw.get("dbfs"),
        }
        built_results.append(entry)
        chosen_summary.append(
            {
                "zbid": zbid,
                "title": item["title"][:40],
                "choice": dfdj or subj,
                "score": score_val,
                "maxScore": item["maxScore"],
            }
        )

    # 规避部分任务“评价选项不能全部相同”的校验：仅在用户未显式逐项指定且所有打分项档位完全一致时，将最后一项微调一档
    if avoid_identical and not custom_map and len(scored_indices) >= 2:
        levels_used = {built_results[i]["dfdj"] for i in scored_indices}
        if len(levels_used) == 1:
            last_res_idx = scored_indices[-1]
            # 找到对应指标的下一档
            last_zbid = built_results[last_res_idx]["zbid"]
            item_match = next((it for it in items if it["zbid"] == last_zbid), None)
            if item_match and len(item_match["options"]) >= 2:
                alt_idx = 1 if preset_idx == 0 else max(0, preset_idx - 1)
                alt_opt = item_match["options"][min(alt_idx, len(item_match["options"]) - 1)]
                old_score = float(built_results[last_res_idx]["score"] or 0.0)
                w = float(alt_opt.get("weight") or 0.0)
                new_score = round(item_match["maxScore"] * (w / 100.0), 4) if w > 0 else float(alt_opt.get("score") or 0.0)
                built_results[last_res_idx]["dfdj"] = alt_opt["level"]
                built_results[last_res_idx]["score"] = new_score
                total_score = round(total_score - old_score + new_score, 4)
                chosen_summary[last_res_idx]["choice"] = alt_opt["level"]
                chosen_summary[last_res_idx]["score"] = new_score

    total_score = round(total_score, 2)
    payload = {
        "resultList": built_results,
        "task": {
            "id": xspjid,
            "zpf": total_score,
            "issave": "0",
            "issubmit": "1",
            "isyztjpd": "1",
            "libid": libid,
            "dfyy": "",
            "pjsc": 35,
        },
    }
    return {
        "payload": payload,
        "totalScore": total_score,
        "chosenSummary": chosen_summary,
    }


class PingjiaAdapter(CampusAdapter):
    """本科教学质量评价系统适配器（支持查看评教任务、课程列表、评分指标、调查问卷，以及提交单门评教或最终总提交）。"""

    system_id = "pingjia"
    origin = PINGJIA_ORIGIN
    domain = "pingjia.njfu.edu.cn"
    service_url = EHALL_SERVICE
    requires_intranet = False

    def __init__(self, auth: UiaAuthManager, *, opener_factory=None) -> None:
        super().__init__(auth, origin=PINGJIA_ORIGIN, service_url=EHALL_SERVICE, opener_factory=opener_factory)
        self._token: str = ""
        self._token_exp: float = 0.0

    def _clear_token(self) -> None:
        self._token = ""
        self._token_exp = 0.0

    def _ensure_token(self, jar: http.cookiejar.CookieJar) -> str:
        if self._token and (self._token_exp - 120.0) > time.time():
            return self._token
        op_no = self._opener_factory(jar, follow_redirects=False)
        cas_url = "https://uia.njfu.edu.cn/authserver/login?service=" + urllib.parse.quote(PINGJIA_CAS_SERVICE, safe="")
        r_st = fetch_url(op_no, cas_url, timeout=HTTP_TIMEOUT, system="pingjia", allow_redirect_codes=True, check_maintenance=False)
        loc = r_st.headers.get("location") or ""
        ticket = (urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("ticket") or [""])[0]
        if not ticket:
            raise AuthExpiredError("教学质量评价系统统一认证未签发 CAS 票据", system="pingjia")

        op = self._opener_factory(jar, follow_redirects=True)
        rv = fetch_url(
            op,
            f"{PINGJIA_ORIGIN}/api/cas_ticket_verify?ticket={urllib.parse.quote(ticket, safe='')}",
            timeout=HTTP_TIMEOUT,
            system="pingjia",
            check_maintenance=False,
        )
        try:
            vd = json.loads(_decode_body(rv.body))
        except json.JSONDecodeError as e:
            raise SchemaChangedError("教学质量评价系统 CAS 换票未返回合法 JSON", system="pingjia") from e
        tok = str(vd.get("accessToken") or vd.get("token") or "").strip()
        if not tok:
            raise AuthExpiredError("教学质量评价系统未返回访问令牌", system="pingjia")
        self._token = tok
        self._token_exp = time.time() + 1800.0
        return tok

    def _api(
        self,
        jar: http.cookiejar.CookieJar,
        path: str,
        *,
        method: str = "POST",
        json_body: Any = None,
        params: Optional[dict[str, Any]] = None,
    ) -> Any:
        tok = self._ensure_token(jar)
        op = self._opener_factory(jar, follow_redirects=True)
        url = f"{PINGJIA_ORIGIN}{path}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(clean)
        data = None
        hdrs = {
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json",
        }
        if method.upper() == "POST":
            hdrs["Content-Type"] = "application/json;charset=UTF-8"
            data = json.dumps(json_body if json_body is not None else {}, ensure_ascii=False).encode("utf-8") if json_body is not None else b""
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
        res = fetch_url(op, req, timeout=HTTP_TIMEOUT, system="pingjia", check_maintenance=False)
        if res.status in (401, 403):
            self._clear_token()
            raise AuthExpiredError("教学质量评价系统令牌已失效或无权限", system="pingjia")
        txt = _decode_body(res.body).strip()
        if not txt:
            return None
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            return txt

    def _get_cycles(self, jar: http.cookiejar.CookieJar) -> list[dict[str, Any]]:
        raw = self._api(jar, "/api/qsmart/datacenter/TSysCycleController/tSysCycle/findCycle", json_body={})
        return raw if isinstance(raw, list) else []

    def _get_tasks(self, jar: http.cookiejar.CookieJar) -> list[dict[str, Any]]:
        raw = self._api(
            jar,
            "/api/TSysDdJxapController/tSysDdJxap/findJdpXqByTaskidHZ",
            json_body={"page": {"pageNum": 1, "pageSize": 50}},
        )
        items = raw.get("items") if isinstance(raw, dict) and isinstance(raw.get("items"), list) else []
        out: list[dict[str, Any]] = []
        for t in items:
            if not isinstance(t, dict):
                continue
            status_code = t.get("status")
            out.append(
                {
                    "taskId": str(t.get("taskid") or ""),
                    "taskName": str(t.get("taskname") or "").strip(),
                    "totalCount": int(t.get("count") or 0),
                    "evaluatedCount": int(t.get("ypcount") or 0),
                    "pendingCount": int(t.get("wpcount") or 0),
                    "status": "进行中" if status_code == 1 else ("已结束" if status_code == 2 else str(status_code)),
                    "active": status_code == 1,
                    "pjfs": str(t.get("pjfs") or ""),
                }
            )
        return out

    def _resolve_task_meta(
        self,
        jar: http.cookiejar.CookieJar,
        *,
        task_id: str = "",
        semester: str = "",
    ) -> tuple[dict[str, Any], str]:
        tasks = self._get_tasks(jar)
        target: Optional[dict[str, Any]] = None
        if task_id:
            target = next((t for t in tasks if t["taskId"] == task_id), None)
        if target is None and semester:
            target = next((t for t in tasks if semester in t["taskName"]), None)
        if target is None:
            target = next((t for t in tasks if t["active"]), tasks[0] if tasks else None)
        if target is None:
            raise SchemaChangedError("当前无可用的学生评教任务", system="pingjia")

        xnxq = semester
        if not xnxq:
            m = re.search(r"(20\d{2}-20\d{2}-[12])", target["taskName"])
            if m:
                xnxq = m.group(1)
            else:
                cycles = self._get_cycles(jar)
                d_cyc = next((c for c in cycles if c.get("isdefault") == 1), cycles[0] if cycles else {})
                xnxq = str(d_cyc.get("value") or "")

        hxpj = self._api(
            jar,
            "/api/TSysDdJxapController/findJdpHxpj",
            json_body={
                "page": {
                    "conditions": "",
                    "orderBy": "",
                    "pageIndex": 1,
                    "pageSize": 20,
                    "paginationEnable": True,
                    "custom": {"xnxqid": xnxq, "taskid": target["taskId"]},
                }
            },
        )
        meta_row = (hxpj.get("items") or [{}])[0] if isinstance(hxpj, dict) and hxpj.get("items") else {}
        meta = {
            "taskid": target["taskId"],
            "taskName": target["taskName"],
            "xnxqid": xnxq,
            "libid": str(meta_row.get("libid") or ""),
            "libName": str(meta_row.get("libname") or ""),
            "beginDate": _fmt_ts_ms(meta_row.get("begindate")),
            "endDate": _fmt_ts_ms(meta_row.get("enddate")),
            "issubmit": str(meta_row.get("issubmit") or ""),
            "active": target["active"],
            "totalCount": target["totalCount"],
            "evaluatedCount": target["evaluatedCount"],
            "pendingCount": target["pendingCount"],
        }
        return meta, xnxq

    def _get_task_courses(self, jar: http.cookiejar.CookieJar, task_id: str) -> list[dict[str, Any]]:
        raw = self._api(jar, "/api/TSysDdJxapController/findPjDxqk", json_body={"taskid": task_id})
        return raw if isinstance(raw, list) else []

    def _get_rubric(
        self,
        jar: http.cookiejar.CookieJar,
        *,
        course_row: dict[str, Any],
        task_meta: dict[str, Any],
    ) -> dict[str, Any]:
        params = {
            "libid": str(course_row.get("libid") or task_meta.get("libid") or ""),
            "tkid": "",
            "taskid": str(course_row.get("xspjid") or ""),
            "xnxqid": str(course_row.get("xnxqid") or task_meta.get("xnxqid") or ""),
            "type": "student_jdp",
            "jxapid": str(course_row.get("jxapid") or "") if course_row.get("dtzblx") == "2" else "",
            "jg0101id": str(course_row.get("jg0101id") or "") if course_row.get("dtzblx") == "2" else "",
            "libtaskid": str(task_meta.get("taskid") or ""),
            "kkdwid": str(course_row.get("kkdwid") or "") if course_row.get("dtzblx") == "1" else "",
            "kclbcode": str(course_row.get("kcsxcode") or "") if course_row.get("dtzblx") == "1" else "",
        }
        raw = self._api(jar, "/api/TSysDdEvalTargetController/queryEvalTargetTreeForEval", params=params, json_body=None)
        if not isinstance(raw, dict):
            raise SchemaChangedError("评教指标接口未返回合法 JSON 对象", system="pingjia")
        return raw

    def list_evaluations(
        self,
        *,
        scope: str = "courses",
        task_id: str = "",
        semester: str = "",
        course_eval_id: str = "",
        only_pending: bool = False,
    ) -> dict[str, Any]:
        """只读查询评教系统：tasks=历次评教任务 / courses=某任务待评与已评课程 / rubric=单门课的指标与打分项 / questionnaires=调查问卷。"""
        valid = ("tasks", "courses", "rubric", "questionnaires")
        if scope not in valid:
            raise InvalidArgumentError("scope 仅支持 " + " / ".join(valid))

        def action(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            if scope == "tasks":
                tasks = self._get_tasks(jar)
                cycles = self._get_cycles(jar)
                return self.envelope(
                    scope="tasks",
                    count=len(tasks),
                    tasks=tasks,
                    semesters=[c.get("value") for c in cycles if isinstance(c, dict) and c.get("value")],
                )

            if scope == "questionnaires":
                raw = self._api(
                    jar,
                    "/api/qsmart/appcenter/TSysQsEvaluationController/tSysQsEvaluation/myQuestionList",
                    json_body={"page": {"pageNum": 1, "pageSize": 20}, "sfwc": ""},
                )
                items = raw.get("items") if isinstance(raw, dict) and isinstance(raw.get("items"), list) else []
                qlist = [
                    {
                        "questionId": str(q.get("questionid") or ""),
                        "title": str(q.get("questionname") or "").strip(),
                        "completed": bool(q.get("iswrite") == 1),
                        "startTime": _fmt_ts_ms(q.get("starttime")),
                        "endTime": _fmt_ts_ms(q.get("endtime")),
                        "expired": str(q.get("timeexpire") or "") == "1",
                    }
                    for q in items
                    if isinstance(q, dict)
                ]
                return self.envelope(scope="questionnaires", count=len(qlist), items=qlist)

            meta, xnxq = self._resolve_task_meta(jar, task_id=task_id, semester=semester)
            raw_courses = self._get_task_courses(jar, meta["taskid"])

            if scope == "courses":
                courses = []
                for c in raw_courses:
                    if not isinstance(c, dict):
                        continue
                    saved = str(c.get("issave") or "") == "0"
                    if only_pending and saved:
                        continue
                    courses.append(
                        {
                            "courseEvalId": str(c.get("xspjid") or ""),
                            "pjsjId": str(c.get("pjsjid") or ""),
                            "courseName": str(c.get("kcmc") or "").strip(),
                            "teacher": str(c.get("jgxm") or "").strip(),
                            "saved": saved,
                            "score": c.get("zpf"),
                            "lowScoreReason": c.get("dfyy"),
                        }
                    )
                return self.envelope(
                    scope="courses",
                    task=meta,
                    count=len(courses),
                    courses=courses,
                )

            # scope == "rubric"
            target_course = None
            if course_eval_id:
                target_course = next((c for c in raw_courses if str(c.get("xspjid") or "") == course_eval_id), None)
            if target_course is None and raw_courses:
                target_course = raw_courses[0]
            if target_course is None:
                raise InvalidArgumentError("未找到该评教任务对应的课程，请检查 taskId 或 courseEvalId")
            raw_rubric = self._get_rubric(jar, course_row=target_course, task_meta=meta)
            parsed = parse_rubric_tree(raw_rubric)
            return self.envelope(
                scope="rubric",
                task=meta,
                course={
                    "courseEvalId": str(target_course.get("xspjid") or ""),
                    "courseName": str(target_course.get("kcmc") or "").strip(),
                    "teacher": str(target_course.get("jgxm") or "").strip(),
                },
                maxScore=parsed["maxScore"],
                itemCount=len(parsed["items"]),
                items=[
                    {k: v for k, v in it.items() if k != "raw"}
                    for it in parsed["items"]
                ],
            )

        return self.authenticated(action)

    def submit_evaluation(
        self,
        *,
        action: str = "evaluate_course",
        task_id: str = "",
        semester: str = "",
        course_eval_id: str = "",
        course_name: str = "",
        preset: str = "excellent",
        target_score: Optional[float] = None,
        comment: str = "",
        item_choices: Optional[dict[str, str]] = None,
        avoid_identical: bool = True,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """提交评教：evaluate_course=保存单门课程评教 / finalize_task=确认总提交整个评教任务（提交后不可修改）。默认 dryRun=True。"""
        valid_actions = ("evaluate_course", "finalize_task")
        if action not in valid_actions:
            raise InvalidArgumentError("action 仅支持 evaluate_course / finalize_task")
        if preset not in SCORE_PRESET_TARGETS:
            raise InvalidArgumentError("preset 仅支持 " + " / ".join(SCORE_PRESET_TARGETS.keys()))

        def op_fn(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            meta, xnxq = self._resolve_task_meta(jar, task_id=task_id, semester=semester)
            if not meta["active"]:
                raise InvalidArgumentError(f"评教任务【{meta['taskName']}】已结束，无法提交评价")
            raw_courses = self._get_task_courses(jar, meta["taskid"])

            if action == "finalize_task":
                unsaved = [str(c.get("kcmc") or "") for c in raw_courses if str(c.get("issave") or "") != "0"]
                if unsaved:
                    raise InvalidArgumentError(
                        f"仍有 {len(unsaved)} 门课程未完成评教保存，不能总提交：{', '.join(unsaved[:5])}"
                    )
                final_payload = {
                    "ismydtz": 1,
                    "pjsjxs": [
                        {
                            **c,
                            "xnxqid": xnxq,
                            "id": c.get("xspjid"),
                            "issubmit": "0",
                        }
                        for c in raw_courses
                        if isinstance(c, dict)
                    ],
                }
                if dry_run:
                    return self.envelope(
                        action="finalize_task",
                        dryRun=True,
                        submitted=False,
                        task=meta,
                        courseCount=len(raw_courses),
                        message="所有课程已评教保存，确认后将执行最终总提交（提交后不可修改）。",
                    )
                resp = self._api(jar, "/api/TSysDdJxapController/saveJdpjg", json_body=final_payload)
                return self.envelope(
                    action="finalize_task",
                    dryRun=False,
                    submitted=True,
                    task=meta,
                    courseCount=len(raw_courses),
                    response=resp,
                )

            # action == "evaluate_course"
            target_course: Optional[dict[str, Any]] = None
            if course_eval_id:
                target_course = next((c for c in raw_courses if str(c.get("xspjid") or "") == course_eval_id), None)
            elif course_name:
                kw = course_name.strip().lower()
                matches = [
                    c for c in raw_courses
                    if kw in str(c.get("kcmc") or "").lower() or kw in str(c.get("jgxm") or "").lower()
                ]
                if len(matches) == 1:
                    target_course = matches[0]
                elif len(matches) > 1:
                    raise InvalidArgumentError(
                        "courseName 匹配到多门课程，请传入精确 courseEvalId："
                        + "、".join(f"{c.get('kcmc')}({c.get('jgxm')})={c.get('xspjid')}" for c in matches[:5])
                    )
            if target_course is None:
                raise InvalidArgumentError("未找到目标待评课程，请先查询评教课程列表并传入 courseEvalId 或精确 courseName")

            raw_rubric = self._get_rubric(jar, course_row=target_course, task_meta=meta)
            built = build_save_jdp_payload(
                course_row=target_course,
                task_meta=meta,
                rubric_payload=raw_rubric,
                preset=preset,
                target_score=target_score,
                comment=comment,
                item_choices=item_choices,
                avoid_identical=avoid_identical,
                submit_mode=1,
            )

            course_info = {
                "courseEvalId": str(target_course.get("xspjid") or ""),
                "courseName": str(target_course.get("kcmc") or "").strip(),
                "teacher": str(target_course.get("jgxm") or "").strip(),
            }

            if dry_run:
                return self.envelope(
                    action="evaluate_course",
                    dryRun=True,
                    submitted=False,
                    task=meta,
                    course=course_info,
                    preset=preset,
                    totalScore=built["totalScore"],
                    chosenCount=len(built["chosenSummary"]),
                    chosenItems=built["chosenSummary"],
                    message="未实际提交，请向用户展示课程、预计总分与各项选项确认后再写入。",
                )

            resp = self._api(
                jar,
                "/api/TSysDdEvalResultJdpController/tSysDdEvalResultJdp/saveJdp",
                json_body=built["payload"],
            )
            return self.envelope(
                action="evaluate_course",
                dryRun=False,
                submitted=True,
                task=meta,
                course=course_info,
                preset=preset,
                totalScore=built["totalScore"],
                chosenCount=len(built["chosenSummary"]),
                response=resp,
            )

        return self.authenticated(op_fn)
