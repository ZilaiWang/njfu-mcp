"""离线回放一个房间的 SDK 查询结果。历史和提醒状态仅保留在本次运行中。"""
from __future__ import annotations

import math
from statistics import mean
from typing import Optional


class MeterHistory:
    """按采集顺序传入同一房间、同一缴费项目的查询结果。"""

    def __init__(self, feeitem_id: str, building: str, threshold: float):
        self.feeitem_id = feeitem_id
        self.building = building
        self.threshold = threshold
        self.samples: list[tuple[str, float]] = []

    def observe(self, result: dict) -> Optional[str]:
        """返回模拟提醒。失败、未命中或匹配多块表时保留上次状态。"""
        if not result.get("ok") or result.get("mode") != "reading":
            return None
        matches = [
            row for row in result.get("readings", [])
            if row.get("found")
            and row.get("feeitemid") == self.feeitem_id
            and row.get("building") == self.building
        ]
        if len(matches) != 1:
            return None
        value = matches[0].get("remainingKwh")
        if type(value) not in (float, int) or not math.isfinite(value):
            return None

        was_low = bool(self.samples) and self.samples[-1][1] <= self.threshold
        self.samples.append((result["fetchedAt"], value))
        if value <= self.threshold and not was_low:
            return f'模拟提醒 {result["fetchedAt"]} 剩余 {value:g} 度'
        return None

    def summary(self) -> str:
        if not self.samples:
            return "暂无有效读数"
        values = [value for _, value in self.samples]
        return (f"{len(values)} 次有效采集，最低余量 {min(values):g} 度，"
                f"平均余量 {mean(values):.2f} 度，最近余量 {values[-1]:g} 度")


if __name__ == "__main__":
    history = MeterHistory("demo", "示例楼", threshold=10)
    for hour, kwh in enumerate([15, 10, None, 8, 25, 9], start=8):
        result = {
            "ok": kwh is not None,
            "mode": "reading",
            "fetchedAt": f"2026-01-01T{hour:02}:00:00+08:00",
            "readings": [{"feeitemid": "demo", "building": "示例楼", "found": True, "remainingKwh": kwh}],
        }
        message = history.observe(result)
        if message:
            print(message)
    print(history.summary())
