"""验证单条预约下的全部操作。输入仅限已经规范化的时间、来源和动作。"""

from collections.abc import Iterable

from ..duration import Event, RecordError, study_intervals
from ..study_stats import Session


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
