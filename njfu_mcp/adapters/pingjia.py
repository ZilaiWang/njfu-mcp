"""南京林业大学本科教学质量评价系统适配器（pingjia.njfu.edu.cn，支持只读查询、区间规则校验与批量/单门评教提交）。"""

from __future__ import annotations

import datetime as dt
import http.cookiejar
import json
import math
import re
import time
from typing import Any, Optional, Sequence
import urllib.parse
import urllib.request

from ..auth import EHALL_SERVICE, UiaAuthManager
from ..errors import AuthExpiredError, InvalidArgumentError, NjfuError, SchemaChangedError
from ..http_client import HTTP_TIMEOUT, fetch_url
from .base import CampusAdapter, decode_http_body as _decode_body

PINGJIA_ORIGIN = "https://pingjia.njfu.edu.cn"
PINGJIA_CAS_SERVICE = f"{PINGJIA_ORIGIN}/caslogin"
_BJ_TZ = dt.timezone(dt.timedelta(hours=8))

# 评分档位预设（匹配 leveljson 中的选项顺序）
SCORE_PRESET_TARGETS: dict[str, int] = {
    "excellent": 0,   # 最高档（如 很符合 / 非常满意）
    "good": 1,        # 次高档（如 较符合 / 比较满意）
    "average": 2,     # 中等档（如 一般）
    "poor": 3,        # 较低档（如 不符合）
}

_ATTENDANCE_POS_KW = ("上课", "授课", "任教", "参与")
_ATTENDANCE_NEG_KW = ("未上课", "缺课", "旷课", "违纪")
_AFFIRMATIVE_OPTS = ("是", "上课", "正常上课", "有", "参与", "符合")
_NEGATIVE_OPTS = ("否", "无", "未", "没有")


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


def _fmt_score_num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _safe_float(v: Any) -> Optional[float]:
    if v in (None, ""):
        return None
    try:
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (ValueError, TypeError):
        return None


def parse_score_rules(raw_rules: Any) -> list[dict[str, Any]]:
    """解析 findPjTaskMydgz/{taskId} 返回的动态分数段名额规则。"""
    if not isinstance(raw_rules, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_rules):
        if not isinstance(item, dict):
            continue
        label = str(item.get("qdmc") or item.get("label") or f"分数段 {idx + 1}").strip()
        min_score = _safe_float(item.get("fs1"))
        if min_score is None:
            min_score = _safe_float(item.get("minScore"))
        if min_score is None:
            min_score = 0.0
        max_score = _safe_float(item.get("fs2"))
        if max_score is None:
            max_score = _safe_float(item.get("maxScore"))
        if max_score is None:
            max_score = 100.0
        min_op = str(item.get("fs1gz") or item.get("minOp") or ">=").strip()
        max_op = str(item.get("fs2gz") or item.get("maxOp") or "<=").strip()
        min_pct = _safe_float(item.get("mebl1"))
        if min_pct is None:
            min_pct = _safe_float(item.get("minPercent"))
        if min_pct is None:
            min_pct = 0.0
        max_pct = _safe_float(item.get("mebl2"))
        if max_pct is None:
            max_pct = _safe_float(item.get("maxPercent"))
        if max_pct is None:
            max_pct = 100.0
        type1 = item.get("mebltype1")
        unlimited = (str(type1) == "1") if type1 is not None else bool(item.get("unlimited"))
        out.append(
            {
                "label": label,
                "minScore": min_score,
                "minOp": min_op,
                "maxScore": max_score,
                "maxOp": max_op,
                "minPercent": min_pct,
                "maxPercent": max_pct,
                "unlimited": unlimited,
                "rangeText": f"{_fmt_score_num(min_score)}–{_fmt_score_num(max_score)}分",
            }
        )
    return out


def score_matches_rule(score: float, rule: dict[str, Any]) -> bool:
    """判断单个分值是否落入指定分数段规则区间（浮点容差 1e-6）。"""
    eps = 1e-6
    lo = float(rule.get("minScore") or 0.0)
    hi = float(rule.get("maxScore") or 100.0)
    lo_op = str(rule.get("minOp") or ">=")
    hi_op = str(rule.get("maxOp") or "<=")

    if lo_op == ">":
        pass_lo = score > lo + eps
    elif lo_op == ">=":
        pass_lo = score >= lo - eps
    elif lo_op == "<":
        pass_lo = score < lo - eps
    elif lo_op == "<=":
        pass_lo = score <= lo + eps
    elif lo_op in ("==", "="):
        pass_lo = abs(score - lo) <= eps
    else:
        pass_lo = score >= lo - eps

    if hi_op == "<":
        pass_hi = score < hi - eps
    elif hi_op == "<=":
        pass_hi = score <= hi + eps
    elif hi_op == ">":
        pass_hi = score > hi + eps
    elif hi_op == ">=":
        pass_hi = score >= hi - eps
    elif hi_op in ("==", "="):
        pass_hi = abs(score - hi) <= eps
    else:
        pass_hi = score <= hi + eps

    return pass_lo and pass_hi


def evaluate_score_rules(
    rules: Sequence[dict[str, Any]],
    scores: Sequence[float],
    total_courses: int,
) -> list[dict[str, Any]]:
    """严格复刻南林评教前端 setteacherRulelists 名额换算与互斥归类算法。"""
    if not rules or total_courses <= 0:
        return []
    used_indices: set[int] = set()
    allocated_min = 0
    results: list[dict[str, Any]] = []
    for rule in rules:
        matched = 0
        for idx, sc in enumerate(scores):
            if idx in used_indices:
                continue
            if score_matches_rule(float(sc), rule):
                used_indices.add(idx)
                matched += 1

        unlimited = bool(rule.get("unlimited"))
        min_c = 0
        max_c = total_courses
        if not unlimited:
            raw_min = float(total_courses) * float(rule.get("minPercent") or 0.0) / 100.0
            raw_max = float(total_courses) * float(rule.get("maxPercent") or 100.0) / 100.0
            min_c = 1 if (0.0 < raw_min < 1.0) else int(raw_min)
            max_c = 1 if (0.0 < raw_max < 1.0) else int(raw_max)
            if total_courses - allocated_min < min_c:
                min_c = max(0, total_courses - allocated_min)
            allocated_min += min_c

        deficit = 0 if unlimited else max(0, min_c - matched)
        excess = 0 if unlimited else max(0, matched - max_c)
        satisfied = unlimited or (min_c <= matched <= max_c)
        quota_text = "不限" if unlimited else (f"{min_c} 门" if min_c == max_c else f"{min_c}–{max_c} 门")

        label = str(rule.get("label") or "")
        range_text = str(rule.get("rangeText") or "")
        threshold = _fmt_score_num(float(rule.get("minScore") or 0.0))
        if satisfied:
            violation = ""
        elif excess > 0:
            violation = f"「{label}」({range_text}) 需 {quota_text}，当前 {matched} 门（超额 {excess} 门），请将 {excess} 门调至 {threshold} 分以下"
        else:
            violation = f"「{label}」({range_text}) 需 {quota_text}，当前 {matched} 门（还差 {deficit} 门），请将 {deficit} 门调至 {threshold} 分及以上"

        results.append(
            {
                "label": label,
                "rangeText": range_text,
                "minPercent": float(rule.get("minPercent") or 0.0),
                "maxPercent": float(rule.get("maxPercent") or 100.0),
                "unlimited": unlimited,
                "minCount": min_c,
                "maxCount": max_c,
                "quotaRangeText": quota_text,
                "matchedCount": matched,
                "deficit": deficit,
                "excess": excess,
                "satisfied": satisfied,
                "violationDetail": violation,
            }
        )
    return results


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


def _deterministic_shuffle(indices: Sequence[int], seed: str) -> list[int]:
    """按课程 ID + 目标分确定性打散指标顺序（FNV-1a + LCG），使不同课程自然分散在各题上。"""
    arr = list(indices)
    if len(arr) <= 1:
        return arr
    mask = 0xFFFFFFFFFFFFFFFF
    state = 14695981039346656037
    for b in seed.encode("utf-8"):
        state ^= b
        state = (state * 1099511628211) & mask
    for i in range(len(arr) - 1, 0, -1):
        state = (state * 6364136223846793005 + 1442695040888963407) & mask
        j = state % (i + 1)
        arr[i], arr[j] = arr[j], arr[i]
    return arr


def _solve_exact_dp_choices(
    items: Sequence[dict[str, Any]],
    target_score: float,
    *,
    seed_key: str = "",
    avoid_identical: bool = True,
    score_rules: Sequence[dict[str, Any]] = (),
) -> dict[str, dict[str, Any]]:
    """精确动态规划求离散选项最优组合：最贴近目标分、防全同且严格不跨越得分区间边界。"""
    scored_indices = [
        i for i, it in enumerate(items)
        if it["evalType"] == 1 and it["maxScore"] > 0 and it["options"]
    ]
    if not scored_indices:
        return {}

    ordered = _deterministic_shuffle(scored_indices, f"{seed_key}_{round(float(target_score) * 10)}")

    # 每题选项预计算（分值 * 100 取整避免浮点漂移）
    step_opts: list[list[tuple[int, str, dict[str, Any]]]] = []
    for idx in ordered:
        it = items[idx]
        opts_info = []
        for opt in it["options"]:
            sc = _option_numeric_score(it["maxScore"], opt)
            opts_info.append((int(round(sc * 100)), str(opt["level"]), opt))
        step_opts.append(opts_info)

    # 状态 = (sum_cents, mono_level)；mono_level 非空代表目前全选同一档，"" 代表已出现至少两档
    layers: list[dict[tuple[int, str], tuple[tuple[int, str], int]]] = []
    first_layer: dict[tuple[int, str], tuple[tuple[int, str], int]] = {}
    for oi, (cents, lvl, _) in enumerate(step_opts[0]):
        st = (cents, lvl)
        if st not in first_layer:
            first_layer[st] = ((0, ""), oi)
    layers.append(first_layer)
    cur_states = list(first_layer.keys())

    for step in range(1, len(ordered)):
        next_layer: dict[tuple[int, str], tuple[tuple[int, str], int]] = {}
        for prev_sum, prev_mono in cur_states:
            prev_st = (prev_sum, prev_mono)
            for oi, (cents, lvl, _) in enumerate(step_opts[step]):
                next_mono = prev_mono if (prev_mono and prev_mono == lvl) else ""
                nst = (prev_sum + cents, next_mono)
                if nst not in next_layer:
                    next_layer[nst] = (prev_st, oi)
        layers.append(next_layer)
        cur_states = list(next_layer.keys())

    require_distinct = avoid_identical and len(ordered) >= 2
    valid_distinct = [st for st in cur_states if (not require_distinct) or st[1] == ""]
    cand_pool = valid_distinct if valid_distinct else cur_states

    def _same_buckets(cand_score: float) -> bool:
        for rule in score_rules:
            if score_matches_rule(cand_score, rule) != score_matches_rule(target_score, rule):
                return False
        return True

    if score_rules:
        same_bucket = [st for st in cand_pool if _same_buckets(st[0] / 100.0)]
        final_pool = same_bucket if same_bucket else cand_pool
    else:
        final_pool = cand_pool

    if not final_pool:
        raise SchemaChangedError("无法求解符合分值的细则组合", system="pingjia")

    target_cents = int(round(float(target_score) * 100.0))
    best_final = min(final_pool, key=lambda st: (abs(st[0] - target_cents), -st[0]))

    picked: dict[str, dict[str, Any]] = {}
    cursor = best_final
    for step in range(len(ordered) - 1, -1, -1):
        entry_idx = ordered[step]
        prev_st, opt_idx = layers[step][cursor]
        picked[items[entry_idx]["zbid"]] = step_opts[step][opt_idx][2]
        cursor = prev_st
    return picked


def _pick_premise_option(item: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """对「老师是否上课」等 0 分前提题执行强校验，绝不误选「否」。"""
    opts = item["options"]
    text = f"{item['title']} {item['hint']}"
    is_neg_q = any(k in text for k in _ATTENDANCE_NEG_KW)
    is_att_q = any(k in text for k in _ATTENDANCE_POS_KW)

    if is_att_q and not is_neg_q:
        yes_opt = next(
            (
                o for o in opts
                if o["level"] in _AFFIRMATIVE_OPTS
                or o["level"].startswith("是")
                or "正常上课" in o["level"]
            ),
            None,
        )
        if yes_opt is None:
            raise SchemaChangedError(
                f"前提题【{item['title']}】未识别到“是/上课”选项，已中止提交以防填错",
                system="pingjia",
            )
        return yes_opt, True

    if is_neg_q:
        no_opt = next((o for o in opts if o["level"] in _NEGATIVE_OPTS), None)
        if no_opt is not None:
            return no_opt, False

    yes_opt = next((o for o in opts if o["level"] in _AFFIRMATIVE_OPTS), None)
    if yes_opt is not None:
        return yes_opt, False
    return opts[0], False


def _default_comment_for_score(score: float) -> str:
    if score >= 80.0:
        return "老师授课认真负责，课程内容充实清晰。"
    if score >= 60.0:
        return "教学内容完整，希望进一步加强课堂互动与案例讲解。"
    return "希望进一步优化教学节奏并加强课后答疑辅导。"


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
    score_rules: Sequence[dict[str, Any]] = (),
    final_submit_directly: Optional[bool] = None,
) -> dict[str, Any]:
    """依据评教指标树和目标分数/档位，构造与官方前端 saveJdp 完全一致的提交 JSON。

    - 强锁「老师是否上课」等前提题恒选肯定项，识别失败直接报错中止；
    - 传入 target_score 时使用精确动态规划（防全同 + 严格保得分区间边界）；
    - 内置零分熔断保护、自动补齐必填评语及低分说明。
    """
    parsed = parse_rubric_tree(rubric_payload)
    items = parsed["items"]
    if not items:
        raise SchemaChangedError("未能读取该课程的评教指标项，已拦截以防提交错误分数", system="pingjia")

    has_scored = any(it["evalType"] == 1 and it["maxScore"] > 0 and it["options"] for it in items)
    if not has_scored:
        raise SchemaChangedError("该课程未解析出有效打分指标，已拦截提交以防提交 0 分", system="pingjia")

    direct_final = (submit_mode == 0) if final_submit_directly is None else bool(final_submit_directly)
    preset_idx = SCORE_PRESET_TARGETS.get(preset, 0)
    custom_map = item_choices or {}
    xspjid = str(course_row.get("xspjid") or "")

    target_opt_map: dict[str, dict[str, Any]] = {}
    if target_score is not None and not custom_map:
        target_opt_map = _solve_exact_dp_choices(
            items,
            float(target_score),
            seed_key=xspjid,
            avoid_identical=avoid_identical,
            score_rules=score_rules,
        )

    lib_task_id = str(task_meta.get("taskid") or course_row.get("taskid") or "")
    libid = str(course_row.get("libid") or task_meta.get("libid") or "")
    xnxqid = str(course_row.get("xnxqid") or task_meta.get("xnxqid") or "")
    pjsjid = str(course_row.get("pjsjid") or "")
    dwid = str(course_row.get("dwid") or "")
    kkdwid = str(course_row.get("kkdwid") or "")
    cpztcode = str(course_row.get("cpztcode") or "1")

    scored_indices: list[int] = []
    subj_indices: list[int] = []
    built_results: list[dict[str, Any]] = []
    chosen_summary: list[dict[str, Any]] = []
    total_score = 0.0
    premise_verified = False

    for item in items:
        raw = item["raw"]
        zbid = item["zbid"]
        eval_type = item["evalType"]
        opts = item["options"]

        dfdj = ""
        subj = ""
        score_val = 0.0

        if eval_type == 2:
            subj = str(custom_map.get(zbid) or comment or "").strip()
            subj_indices.append(len(built_results))
        elif eval_type == 1 and opts:
            override = str(custom_map.get(zbid) or "").strip()
            if override:
                selected_opt = next((o for o in opts if o["level"] == override), None)
                if selected_opt is None:
                    raise InvalidArgumentError(
                        f"指标【{item['title']}】不支持选项 {override!r}，可选：{[o['level'] for o in opts]}"
                    )
            elif item["maxScore"] <= 0:
                selected_opt, verified = _pick_premise_option(item)
                if verified:
                    premise_verified = True
            elif zbid in target_opt_map:
                selected_opt = target_opt_map[zbid]
                scored_indices.append(len(built_results))
            else:
                pick = min(preset_idx, len(opts) - 1)
                selected_opt = opts[pick]
                scored_indices.append(len(built_results))

            dfdj = selected_opt["level"]
            if item["maxScore"] > 0:
                score_val = _option_numeric_score(item["maxScore"], selected_opt)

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
            "issubmit": 1 if direct_final else 0,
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

    # preset 模式下（未走 Exact DP 且未显式逐项指定）若全部客观项完全同档，微调末项规避全同校验
    if avoid_identical and not custom_map and not target_opt_map and len(scored_indices) >= 2:
        levels_used = {built_results[i]["dfdj"] for i in scored_indices}
        if len(levels_used) == 1:
            last_res_idx = scored_indices[-1]
            last_zbid = built_results[last_res_idx]["zbid"]
            item_match = next((it for it in items if it["zbid"] == last_zbid), None)
            if item_match and len(item_match["options"]) >= 2:
                alt_idx = 1 if preset_idx == 0 else max(0, preset_idx - 1)
                alt_opt = item_match["options"][min(alt_idx, len(item_match["options"]) - 1)]
                old_score = float(built_results[last_res_idx]["score"] or 0.0)
                new_score = _option_numeric_score(item_match["maxScore"], alt_opt)
                built_results[last_res_idx]["dfdj"] = alt_opt["level"]
                built_results[last_res_idx]["score"] = new_score
                total_score = round(total_score - old_score + new_score, 4)
                chosen_summary[last_res_idx]["choice"] = alt_opt["level"]
                chosen_summary[last_res_idx]["score"] = new_score

    total_score = round(total_score, 2)

    # 零分熔断保护：防误提交 0 分
    if (target_score is None or float(target_score) > 0) and total_score <= 0:
        raise SchemaChangedError("预计总分计算异常（0 分），已自动中止提交", system="pingjia")

    # 依据最终实际总分补齐必填主观评语
    for res_idx in subj_indices:
        item_obj = items[res_idx]
        if item_obj["required"] and not built_results[res_idx]["subjectContent"]:
            auto_c = _default_comment_for_score(total_score)
            built_results[res_idx]["subjectContent"] = auto_c
            chosen_summary[res_idx]["choice"] = auto_c

    low_reason = "课程教学效果有待进一步提升，希望加强课堂讲解与课后答疑。" if total_score < 60.0 else ""
    payload = {
        "resultList": built_results,
        "task": {
            "id": xspjid,
            "zpf": total_score,
            "issave": "0",
            "issubmit": "0" if direct_final else "1",
            "isyztjpd": "1",
            "libid": libid,
            "dfyy": low_reason,
            "pjsc": 38,
        },
    }
    return {
        "payload": payload,
        "totalScore": total_score,
        "premiseVerified": premise_verified,
        "chosenSummary": chosen_summary,
    }


def _strip_course_code(name: str) -> str:
    return re.sub(r"\([A-Za-z0-9-]+\)$", "", name or "").strip()


class PingjiaAdapter(CampusAdapter):
    """本科教学质量评价系统适配器（支持查看评教任务、课程与动态分数段规则、评分指标、调查问卷，以及一键批量/单门提交）。"""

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

    def reset_session(self) -> None:
        self._clear_token()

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
        url = f"{self._vpn_origin(jar)}{path}"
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
        if res.status >= 400:
            raise NjfuError(
                f"教学质量评价服务返回异常（HTTP {res.status}）",
                kind="server_error",
                http_status=res.status,
                system="pingjia",
                retryable=res.status >= 500,
            )
        txt = _decode_body(res.body).strip()
        if not txt:
            return None
        try:
            parsed = json.loads(txt)
        except json.JSONDecodeError:
            return txt

        if isinstance(parsed, dict):
            code = parsed.get("code")
            if isinstance(code, int) and code not in (0, 200):
                if code in (401, 403):
                    self._clear_token()
                    raise AuthExpiredError("教学质量评价系统令牌已过期", system="pingjia")
                msg = str(parsed.get("msg") or parsed.get("message") or parsed.get("error") or f"评教接口返回错误（{code}）")
                raise NjfuError(msg, kind="server_error", system="pingjia", retryable=False)
            if parsed.get("success") is False:
                msg = str(parsed.get("msg") or parsed.get("message") or parsed.get("error") or "评教操作未通过校验")
                raise NjfuError(msg, kind="server_error", system="pingjia", retryable=False)
        return parsed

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

    def _fetch_task_state_and_rules(
        self,
        jar: http.cookiejar.CookieJar,
        *,
        task_id: str,
        xnxq: str,
    ) -> dict[str, Any]:
        """拉取学校实时任务状态（是否统一总提交/已总提交）与动态得分区间名额规则。"""
        state_raw = self._api(
            jar,
            "/api/TSysDdJxapController/findPjTaskState",
            json_body={"taskid": task_id, "xnxqid": xnxq},
        )
        rules_raw = self._api(
            jar,
            f"/api/TSysDdJxapController/findPjTaskMydgz/{urllib.parse.quote(task_id, safe='')}",
            method="GET",
            json_body=None,
        )
        st = state_raw if isinstance(state_raw, dict) else {}
        rules = parse_score_rules(rules_raw)
        requires_batch = str(st.get("ismydtz") or "") == "1" or bool(rules)
        strict_rules = str(st.get("bmzgzbyxtj") or "") == "1" or requires_batch
        is_final_submitted = str(st.get("issubmit") or "") == "0"
        return {
            "isFinalSubmitted": is_final_submitted,
            "requiresBatchSubmit": requires_batch,
            "strictRules": strict_rules,
            "scoreRules": rules,
            "issubmit": str(st.get("issubmit") or ""),
        }

    def _resolve_task_meta(
        self,
        jar: http.cookiejar.CookieJar,
        *,
        task_id: str = "",
        semester: str = "",
        include_state: bool = True,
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
        meta: dict[str, Any] = {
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
        if include_state:
            state_info = self._fetch_task_state_and_rules(jar, task_id=target["taskId"], xnxq=xnxq)
            meta["isFinalSubmitted"] = state_info["isFinalSubmitted"]
            meta["requiresBatchSubmit"] = state_info["requiresBatchSubmit"]
            meta["strictRules"] = state_info["strictRules"]
            meta["scoreRules"] = state_info["scoreRules"]
            if state_info["issubmit"]:
                meta["issubmit"] = state_info["issubmit"]
            if state_info["isFinalSubmitted"]:
                meta["evaluatedCount"] = meta["totalCount"]
                meta["pendingCount"] = 0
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
        """只读查询评教系统：tasks=历次评教任务 / courses=某任务课程列表与动态分数段名额规则 / rubric=单门指标树 / questionnaires=调查问卷。"""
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

            meta, _ = self._resolve_task_meta(
                jar,
                task_id=task_id,
                semester=semester,
                include_state=(scope == "courses"),
            )
            raw_courses = self._get_task_courses(jar, meta["taskid"])

            if scope == "courses":
                is_final = bool(meta.get("isFinalSubmitted"))
                all_courses = []
                saved_scores: list[float] = []
                for c in raw_courses:
                    if not isinstance(c, dict):
                        continue
                    submitted = is_final or str(c.get("issubmit") or "") == "0"
                    saved = submitted or str(c.get("issave") or "") == "0"
                    sc_val = _safe_float(c.get("zpf"))
                    if saved and sc_val is not None:
                        saved_scores.append(sc_val)
                    all_courses.append(
                        {
                            "courseEvalId": str(c.get("xspjid") or ""),
                            "pjsjId": str(c.get("pjsjid") or ""),
                            "courseName": str(c.get("kcmc") or "").strip(),
                            "teacher": str(c.get("jgxm") or "").strip(),
                            "saved": saved,
                            "submitted": submitted,
                            "score": sc_val if sc_val is not None else c.get("zpf"),
                            "lowScoreReason": c.get("dfyy"),
                        }
                    )
                meta["savedCount"] = sum(1 for c in all_courses if c["saved"])
                meta["totalCount"] = len(all_courses) or meta["totalCount"]
                rule_checks = evaluate_score_rules(
                    meta.get("scoreRules") or [],
                    saved_scores,
                    len(all_courses),
                )
                courses = [c for c in all_courses if not c["saved"]] if only_pending else all_courses
                return self.envelope(
                    scope="courses",
                    task=meta,
                    ruleChecks=rule_checks,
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

    def _map_batch_scores(
        self,
        raw_courses: Sequence[dict[str, Any]],
        scores: dict[str, Any],
    ) -> dict[str, float]:
        """将用户传入的 scores 映射表（支持 courseEvalId 或课程名）解析为 {courseEvalId: float}。"""
        id_set = {str(c.get("xspjid") or "") for c in raw_courses if isinstance(c, dict)}
        resolved: dict[str, float] = {}

        for raw_key, raw_val in scores.items():
            key = str(raw_key or "").strip()
            val = _safe_float(raw_val)
            if val is None:
                raise InvalidArgumentError(f"课程【{key}】的分值 {raw_val!r} 不是合法数字")
            if key in id_set:
                resolved[key] = val
                continue
            kw = key.lower()
            exact = [
                c for c in raw_courses
                if isinstance(c, dict)
                and (str(c.get("kcmc") or "").strip().lower() == kw or _strip_course_code(str(c.get("kcmc") or "")).lower() == kw)
            ]
            matches = exact or [
                c for c in raw_courses
                if isinstance(c, dict)
                and (kw in str(c.get("kcmc") or "").lower() or kw in f"{c.get('kcmc') or ''}({c.get('jgxm') or ''})".lower())
            ]
            if len(matches) == 1:
                resolved[str(matches[0].get("xspjid") or "")] = val
            elif len(matches) > 1:
                raise InvalidArgumentError(
                    f"scores 键名 {key!r} 匹配到多门课程，请改用精确 courseEvalId："
                    + "、".join(f"{c.get('kcmc')}({c.get('jgxm')})={c.get('xspjid')}" for c in matches[:5])
                )
            else:
                raise InvalidArgumentError(f"scores 中未找到对应课程：{key!r}")

        missing: list[str] = []
        out_of_range: list[str] = []
        for c in raw_courses:
            if not isinstance(c, dict):
                continue
            eid = str(c.get("xspjid") or "")
            cname = _strip_course_code(str(c.get("kcmc") or ""))
            fallback = _safe_float(c.get("zpf")) if str(c.get("issave") or "") == "0" else None
            val = resolved.get(eid) if eid in resolved else fallback
            if val is None:
                missing.append(cname or eid)
            elif val < 20.0 or val > 100.0:
                out_of_range.append(f"{cname}({val:.1f})")
            else:
                resolved[eid] = val

        if missing:
            preview = "、".join(missing[:3])
            tail = f" 等 {len(missing)} 门课程" if len(missing) > 3 else ""
            raise InvalidArgumentError(f"还有课程未填写分数：{preview}{tail}，请全部填写后再提交")
        if out_of_range:
            raise InvalidArgumentError(f"每门课程评分需在 20–100 分之间，请调整：{'、'.join(out_of_range[:3])}")
        return resolved

    def submit_evaluation(
        self,
        *,
        action: str = "evaluate_course",
        task_id: str = "",
        semester: str = "",
        course_eval_id: str = "",
        course_name: str = "",
        scores: Optional[dict[str, Any]] = None,
        preset: str = "excellent",
        target_score: Optional[float] = None,
        comment: str = "",
        item_choices: Optional[dict[str, str]] = None,
        avoid_identical: bool = True,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """提交评教：
        - submit_all（推荐）：按每门课总分自动编排细则、校验动态分数段名额，确认后批量保存并执行最终总提交；
        - evaluate_course：保存单门课程评教草稿（不强制区间，若任务要求总提交仍需再执行 finalize_task）；
        - finalize_task：校验全部已保存草稿满足区间名额后执行最终总提交（提交后不可修改）。
        默认 dryRun=True。
        """
        valid_actions = ("submit_all", "evaluate_course", "finalize_task")
        if action not in valid_actions:
            raise InvalidArgumentError("action 仅支持 submit_all / evaluate_course / finalize_task")
        if preset not in SCORE_PRESET_TARGETS:
            raise InvalidArgumentError("preset 仅支持 " + " / ".join(SCORE_PRESET_TARGETS.keys()))

        def op_fn(jar: http.cookiejar.CookieJar) -> dict[str, Any]:
            meta, xnxq = self._resolve_task_meta(jar, task_id=task_id, semester=semester, include_state=True)
            if not meta["active"]:
                raise InvalidArgumentError(f"评教任务【{meta['taskName']}】已结束，无法提交评价")
            if meta.get("isFinalSubmitted"):
                raise InvalidArgumentError("本期评教已完成最终总提交，无法再修改或重复提交")

            raw_courses = [c for c in self._get_task_courses(jar, meta["taskid"]) if isinstance(c, dict)]
            score_rules: list[dict[str, Any]] = list(meta.get("scoreRules") or [])
            requires_batch = bool(meta.get("requiresBatchSubmit"))
            strict_rules = bool(meta.get("strictRules"))

            if action == "submit_all":
                if not raw_courses:
                    raise InvalidArgumentError("当前评教任务下没有待评课程")
                score_map = self._map_batch_scores(raw_courses, scores or {})

                template_cache: dict[str, dict[str, Any]] = {}
                prepared: list[dict[str, Any]] = []
                for c in raw_courses:
                    eid = str(c.get("xspjid") or "")
                    libid = str(c.get("libid") or meta.get("libid") or "")
                    dtzblx = str(c.get("dtzblx") or "")
                    target_val = score_map[eid]
                    already_saved = str(c.get("issave") or "") == "0"
                    existing_zpf = _safe_float(c.get("zpf"))

                    cache_key = (
                        f"{libid}|{dtzblx}|"
                        f"{c.get('kcsxcode') if dtzblx == '1' else ''}|"
                        f"{c.get('kkdwid') if dtzblx == '1' else ''}|"
                        f"{c.get('jxapid') if dtzblx == '2' else ''}|"
                        f"{c.get('jg0101id') if dtzblx == '2' else ''}"
                    )
                    if already_saved:
                        rubric = self._get_rubric(jar, course_row=c, task_meta=meta)
                    elif cache_key in template_cache:
                        rubric = template_cache[cache_key]
                    else:
                        rubric = self._get_rubric(jar, course_row=c, task_meta=meta)
                        template_cache[cache_key] = rubric

                    built = build_save_jdp_payload(
                        course_row=c,
                        task_meta=meta,
                        rubric_payload=rubric,
                        preset=preset,
                        target_score=target_val,
                        comment=comment,
                        avoid_identical=avoid_identical,
                        score_rules=score_rules,
                        final_submit_directly=(not requires_batch),
                    )
                    same_saved = already_saved and existing_zpf is not None and abs(existing_zpf - built["totalScore"]) < 0.05
                    prepared.append(
                        {
                            "course": c,
                            "courseEvalId": eid,
                            "courseName": str(c.get("kcmc") or "").strip(),
                            "teacher": str(c.get("jgxm") or "").strip(),
                            "targetScore": target_val,
                            "actualScore": built["totalScore"],
                            "premiseVerified": built["premiseVerified"],
                            "payload": built["payload"],
                            "needsSave": not same_saved,
                        }
                    )

                solved_scores = [p["actualScore"] for p in prepared]
                rule_checks = evaluate_score_rules(score_rules, solved_scores, len(prepared))
                failed_rules = [r for r in rule_checks if not r["satisfied"]]
                if strict_rules and failed_rules:
                    raise InvalidArgumentError(
                        "不满足评教得分区间要求：" + "；".join(r["violationDetail"] for r in failed_rules)
                    )

                if rule_checks:
                    parts = [f"{r['label']} {r['matchedCount']} 门（要求 {r['quotaRangeText']}）" for r in rule_checks]
                    other_n = max(0, len(prepared) - sum(r["matchedCount"] for r in rule_checks))
                    dist_text = "｜".join(parts + ([f"其余 {other_n} 门"] if other_n > 0 else []))
                else:
                    dist_text = f"共 {len(prepared)} 门课程"
                premise_all = all(p["premiseVerified"] for p in prepared)
                premise_text = "全部「老师是否上课」均已设为「是」" if premise_all else "已核对全部前提题"

                course_preview = [
                    {
                        "courseEvalId": p["courseEvalId"],
                        "courseName": p["courseName"],
                        "teacher": p["teacher"],
                        "targetScore": p["targetScore"],
                        "actualScore": p["actualScore"],
                        "needsSave": p["needsSave"],
                    }
                    for p in prepared
                ]

                if dry_run:
                    return self.envelope(
                        action="submit_all",
                        dryRun=True,
                        submitted=False,
                        task=meta,
                        courseCount=len(prepared),
                        scoreRange=f"{min(solved_scores):.1f} – {max(solved_scores):.1f} 分",
                        distribution=dist_text,
                        ruleChecks=rule_checks,
                        premiseVerified=premise_all,
                        premiseCheck=premise_text,
                        courses=course_preview,
                        message=(
                            "确认后将依次保存全部评分并执行最终总提交（提交后不可修改）。"
                            if requires_batch
                            else "确认后将依次提交全部课程评教。"
                        ),
                    )

                # 正式执行：先依次保存有变更的课程
                saved_now = 0
                for p in prepared:
                    if not p["needsSave"]:
                        continue
                    if saved_now > 0:
                        time.sleep(0.15)
                    self._api(
                        jar,
                        "/api/TSysDdEvalResultJdpController/tSysDdEvalResultJdp/saveJdp",
                        json_body=p["payload"],
                    )
                    saved_now += 1

                # 若任务要求统一总提交，回查服务端实存状态复核后再调用 saveJdpjg
                final_resp: Any = None
                if requires_batch:
                    fresh_courses = [c for c in self._get_task_courses(jar, meta["taskid"]) if isinstance(c, dict)]
                    unsaved = [str(c.get("kcmc") or "") for c in fresh_courses if str(c.get("issave") or "") != "0"]
                    if unsaved:
                        raise NjfuError(
                            f"仍有 {len(unsaved)} 门课程未保存成功（{'、'.join(unsaved[:3])}），已暂停最终总提交，请重试",
                            kind="server_error",
                            system="pingjia",
                            retryable=True,
                        )
                    server_scores = [sc for c in fresh_courses for sc in (_safe_float(c.get("zpf")),) if sc is not None]
                    server_fails = [
                        r for r in evaluate_score_rules(score_rules, server_scores, len(fresh_courses))
                        if not r["satisfied"]
                    ]
                    if strict_rules and server_fails:
                        raise InvalidArgumentError(
                            "保存后复核未满足区间要求：" + "；".join(r["violationDetail"] for r in server_fails)
                        )
                    final_payload = {
                        "ismydtz": 1,
                        "pjsjxs": [
                            {**c, "xnxqid": xnxq, "id": c.get("xspjid"), "issubmit": "0"}
                            for c in fresh_courses
                        ],
                    }
                    final_resp = self._api(jar, "/api/TSysDdJxapController/saveJdpjg", json_body=final_payload)

                return self.envelope(
                    action="submit_all",
                    dryRun=False,
                    submitted=True,
                    task=meta,
                    courseCount=len(prepared),
                    savedThisRun=saved_now,
                    finalSubmitted=requires_batch,
                    distribution=dist_text,
                    ruleChecks=rule_checks,
                    premiseCheck=premise_text,
                    courses=course_preview,
                    response=final_resp,
                )

            if action == "finalize_task":
                unsaved = [str(c.get("kcmc") or "") for c in raw_courses if str(c.get("issave") or "") != "0"]
                if unsaved:
                    raise InvalidArgumentError(
                        f"仍有 {len(unsaved)} 门课程未完成评教保存，不能总提交：{', '.join(unsaved[:5])}"
                    )
                saved_scores = [sc for c in raw_courses for sc in (_safe_float(c.get("zpf")),) if sc is not None]
                rule_checks = evaluate_score_rules(score_rules, saved_scores, len(raw_courses))
                failed_rules = [r for r in rule_checks if not r["satisfied"]]
                if strict_rules and failed_rules:
                    raise InvalidArgumentError(
                        "不满足评教得分区间要求：" + "；".join(r["violationDetail"] for r in failed_rules)
                    )
                final_payload = {
                    "ismydtz": 1,
                    "pjsjxs": [
                        {**c, "xnxqid": xnxq, "id": c.get("xspjid"), "issubmit": "0"}
                        for c in raw_courses
                    ],
                }
                if dry_run:
                    return self.envelope(
                        action="finalize_task",
                        dryRun=True,
                        submitted=False,
                        task=meta,
                        courseCount=len(raw_courses),
                        ruleChecks=rule_checks,
                        message="所有课程已评教保存且满足区间名额要求，确认后将执行最终总提交（提交后不可修改）。",
                    )
                resp = self._api(jar, "/api/TSysDdJxapController/saveJdpjg", json_body=final_payload)
                return self.envelope(
                    action="finalize_task",
                    dryRun=False,
                    submitted=True,
                    task=meta,
                    courseCount=len(raw_courses),
                    ruleChecks=rule_checks,
                    response=resp,
                )

            # action == "evaluate_course"（单门草稿保存）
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

            if target_score is not None and (float(target_score) < 20.0 or float(target_score) > 100.0):
                raise InvalidArgumentError("targetScore 需在 20–100 分之间")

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
                score_rules=score_rules,
                final_submit_directly=(not requires_batch),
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
                    premiseVerified=built["premiseVerified"],
                    requiresBatchSubmit=requires_batch,
                    chosenCount=len(built["chosenSummary"]),
                    chosenItems=built["chosenSummary"],
                    message=(
                        "未实际提交；本任务要求所有课程保存且满足区间名额后统一总提交（推荐使用 action=submit_all 一次性完成）。"
                        if requires_batch
                        else "未实际提交，请向用户展示课程、预计总分与各项选项确认后再写入。"
                    ),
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
                premiseVerified=built["premiseVerified"],
                requiresBatchSubmit=requires_batch,
                chosenCount=len(built["chosenSummary"]),
                response=resp,
            )

        return self.authenticated(op_fn)
