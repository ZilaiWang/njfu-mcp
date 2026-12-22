"""合成明细。未使用任何学校接口路径、真实预约或个人信息。"""

from datetime import date, datetime, timedelta
import unittest

from njfu_mcp.adapters.seat_events import complete_session, status_exclusion
from njfu_mcp.duration import Event, RecordError
from njfu_mcp.study_stats import summarize


def event(minute, action, source="闸机"):
    return Event(datetime(2000, 1, 1, 8) + timedelta(minutes=minute), source, action)


class OperationTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            event(0, "已签到"), event(10, "暂离"), event(25, "返回"),
            event(35, "暂离"), event(40, "返回"), event(60, "已结束", "手机端"),
        ]

    def test_browser_exemptions_without_playwright(self):
        cases = {"已取消": "cancelled", "违约": "violation", "未开始": "unfinished",
                 "进行中": "unfinished", "已签到": "unfinished", " 已结束 ": None,
                 "状态未知": "otherStatus", "取消申请中": "otherStatus"}
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertEqual(status_exclusion(label), expected)

    def test_out_of_order_multiple_breaks(self):
        session = complete_session(self.rows[::-1], total=6)
        stats = summarize([session], date(2000, 1, 1), date(2000, 1, 1))
        self.assertEqual(stats["recorded"]["minutes"], 40)
        self.assertEqual(stats["recorded"]["awayMinutes"], 20)

    def test_missing_pair_or_page_overlap(self):
        # 如果整对暂离与返回丢失，首尾和配对逻辑仍然成立，必须同时核对总数。
        partial = self.rows[:1] + self.rows[3:]
        with self.assertRaises(RecordError):
            complete_session(partial, total=6)
        with self.assertRaises(RecordError):
            complete_session(partial + self.rows[3:5], total=6)

    def test_unmatched_break_unknown_source_or_violation(self):
        for rows in (self.rows[:4] + self.rows[5:],
                     self.rows[:-1] + [event(60, "已结束", "未知")],
                     self.rows + [event(50, "暂离违约", "系统")]):
            with self.subTest(size=len(rows)), self.assertRaises(RecordError):
                complete_session(rows, total=len(rows))

    def test_system_end_is_estimated(self):
        rows = self.rows[:-1] + [event(60, "已结束", "系统")]
        self.assertEqual(complete_session(rows, total=6).basis, "estimated")
