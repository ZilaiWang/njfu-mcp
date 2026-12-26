import unittest
from unittest.mock import Mock, call, patch

from examples.grade_changes import GradeTracker
from njfu_mcp import NjfuClient


class GradeChangesTest(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=NjfuClient)
        self.tracker = GradeTracker()
        self.term = "2025-2026-1"

    def check(self, *pairs):
        self.client.grades.return_value = {
            "ok": True, "kind": "course", "count": len(pairs),
            "columns": ["开课学期", "课程编号", "成绩"],
            "items": [{"开课学期": self.term, "课程编号": k, "成绩": v} for k, v in pairs],
        }
        self.tracker.check(self.client, self.term)
        self.client.grades.assert_called_with(semester=self.term)

    @patch("builtins.print")
    def test_silent_baseline_changes_and_replays(self, notify):
        self.check(("A", "80"), ("B", ""))
        notify.assert_not_called()
        self.check(("B", "优"), ("B", "优"), ("A", "85"))
        self.check(("A", "85"), ("B", "优"))
        self.check(("A", "80"))
        self.assertEqual(notify.call_args_list, [call("模拟通知：新增 1 条，更正 1 条")])

    @patch("builtins.print")
    def test_empty_baseline_and_term_isolation(self, notify):
        self.check()
        self.term = "2025-2026-2"
        self.check(("A", "0"))
        notify.assert_not_called()
        self.term = "2025-2026-1"
        self.check(("A", "0"))
        notify.assert_called_once_with("模拟通知：新增 1 条，更正 0 条")

    @patch("builtins.print")
    def test_failures_do_not_reset_or_partially_update(self, notify):
        self.check(("A", "80"))
        self.client.grades.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.tracker.check(self.client, self.term)
        self.client.grades.side_effect = None
        self.client.grades.return_value = {"ok": False}
        with self.assertRaises(ValueError):
            self.tracker.check(self.client, self.term)
        with self.assertRaises(ValueError):
            self.check(("B", "优"), ("", "80"))
        self.check()
        self.check(("A", "80"), ("B", "优"))
        notify.assert_called_once_with("模拟通知：新增 1 条，更正 0 条")
