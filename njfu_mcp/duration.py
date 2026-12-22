"""按一次预约的操作时间线计算净在馆时长。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

Basis = Literal["recorded", "estimated"]
Intervals = tuple[tuple[datetime, datetime], ...]


@dataclass(frozen=True)
class Event:
    at: datetime
    source: str
    action: str


@dataclass(frozen=True)
class Duration:
    elapsed_minutes: int
    away_minutes: int
    basis: Basis

    @property
    def net_minutes(self) -> int:
        return self.elapsed_minutes - self.away_minutes


class RecordError(ValueError):
    """数据不足或存在冲突，调用方须跳过本次统计。"""


def study_intervals(events: Iterable[Event]) -> tuple[Intervals, Basis]:
    """输入为同一预约的本地时间，精确到分钟。异常时不猜测缺失区间。"""
    # 页面可能倒序展示。只去除三个字段完全相同的重复行。
    timeline = sorted(set(events), key=lambda event: event.at)
    started = ended = away_since = None
    spans = []
    since = None
    previous_time = None

    for event in timeline:
        at, action = event.at, event.action
        if action in {"预约成功", "已生效"}:
            continue
        if "违约" in action:
            raise RecordError("包含违约操作，需人工核对，不计入完整在馆时长")
        if at.second or at.microsecond:
            raise RecordError("当前只支持分钟精度")
        if at == previous_time:
            raise RecordError("同一分钟有多条计时操作，无法确定先后")
        previous_time = at
        if ended is not None:
            raise RecordError("结束后还有操作，请检查是否混入其他预约")

        if action == "已签到":
            if started is not None:
                raise RecordError("重复签到，请按单次预约分开处理")
            started = at
            since = at
        elif action not in {"暂离", "返回", "已结束"}:
            raise RecordError("存在未识别的操作类型，请核对原记录")
        elif started is None:
            raise RecordError("缺少在先的签到记录")
        elif action == "暂离":
            if away_since is not None:
                raise RecordError("连续暂离，缺少返回记录")
            spans.append((since, at))
            away_since = at
        elif action == "返回":
            if away_since is None:
                raise RecordError("返回前缺少暂离记录")
            since = at
            away_since = None
        elif action == "已结束":
            if away_since is not None:
                raise RecordError("暂离后未见返回，无法确定完整时长")
            spans.append((since, at))
            ended = event

    if started is None:
        raise RecordError("缺少签到记录")
    if ended is None:
        raise RecordError("缺少结束记录")

    # 系统释放座位的时刻可能与本人离馆时间不同。
    return tuple(spans), "estimated" if ended.source == "系统" else "recorded"


def calculate_duration(events: Iterable[Event]) -> Duration:
    spans, basis = study_intervals(events)
    minute = timedelta(minutes=1)
    elapsed = (spans[-1][1] - spans[0][0]) // minute
    net = sum((end - start) // minute for start, end in spans)
    return Duration(elapsed, elapsed - net, basis)
