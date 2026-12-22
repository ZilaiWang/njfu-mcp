"""验证单条预约下的全部操作。输入仅限已经规范化的时间、来源和动作。"""

from collections.abc import Iterable

from ..duration import Event, RecordError, study_intervals
from ..study_stats import Session


def status_exclusion(status):
    """只豁免明确状态，未知文案保留在覆盖率分母中。"""
    status = status.strip()
    if status == "已结束":
        return None
    if "违约" in status:
        return "violation"
    if status in {"已取消", "取消成功", "已撤销"}:
        return "cancelled"
    if status in {"未开始", "待生效", "已生效", "待签到", "已签到", "进行中", "使用中", "暂离", "暂离中"}:
        return "unfinished"
    return "otherStatus"


def complete_session(events: Iterable[Event], *, total: int, floor: str = "", room: str = "") -> Session:
    """total 必须来自未筛选的明细总数，不能用本次收集到的行数代替。"""
    rows = list(events)
    if type(total) is not int or total <= 0 or len(rows) != total:
        raise RecordError("操作明细条数不符")
    # 分页重叠可能掩盖整对缺失的暂离和返回。此处不允许静默去重。
    if len(set(rows)) != total:
        raise RecordError("操作明细存在重复行，无法确认是否漏读")
    if any(e.source not in {"闸机", "手机端", "系统"} for e in rows):
        raise RecordError("未知操作端")
    spans, basis = study_intervals(rows)
    return Session(spans, basis, floor, room)
