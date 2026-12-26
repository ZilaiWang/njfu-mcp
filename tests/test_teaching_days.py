import unittest
from datetime import date

from examples.teaching_days import teaching_days


class TeachingDaysTests(unittest.TestCase):
    def test_move_before_and_after_break(self):
        a, b, c, d = [date(2030, 5, i) for i in range(1, 5)]
        rules = dict(closed={b, c}, makeup={a: b, d: b})
        self.assertEqual(teaching_days(b, **rules), [a, d])
        self.assertEqual(teaching_days(c, **rules), [])
        self.assertEqual(teaching_days(a, **rules), [a])

    def test_extra_and_no_chain(self):
        a, b, c = [date(2030, 5, i) for i in range(1, 4)]
        self.assertEqual(teaching_days(a, closed=[], makeup={b: a, c: b}), [a, b])
        rules = dict(closed={a, b}, makeup={b: a})
        self.assertEqual(teaching_days(a, **rules), [b])
        self.assertEqual(teaching_days(b, **rules), [])
