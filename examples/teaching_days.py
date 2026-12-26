"""按学校通知展开实际授课日期。输入原始课表中的单个日期，勿用于考试。"""

from datetime import date
from typing import Iterable, Mapping


def teaching_days(original: date, *, closed: Iterable[date],
                  makeup: Mapping[date, date]) -> list[date]:
    """makeup 的键为补课日，值为原授课日。仅复制原课，不递归调课。"""
    days = {actual for actual, source in makeup.items() if source == original}
    if original not in closed:
        days.add(original)
    return sorted(days)
