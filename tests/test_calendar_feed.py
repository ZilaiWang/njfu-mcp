import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from examples.calendar_feed import refresh


class FeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.client = Mock()
        self.term = "2030-2031-1"
        self.client.calendar.return_value = dict(semester=self.term, weeks=[
            dict(week=1, startDate="2030-09-02", endDate="2030-09-08")])
        self.course = dict(courseName="测试" * 20 + ",;\r\nEND:VEVENT", weekday=1,
                           classPeriod="01-02", classWeek=[1], classroom="A")
        self.client.schedule.return_value = dict(courses=[self.course])

    def test_refresh(self):
        def update():
            refresh(self.client, self.term, "courses", self.folder)
            raw = (self.folder / "courses.ics").read_bytes()
            self.assertTrue(all(len(line) <= 75 for line in raw.split(b"\r\n")))
            text = raw.decode().replace("\r\n ", "")
            self.assertIn("DTSTART:20300902T000000Z", text)
            self.assertIn("DTEND:20300902T014000Z", text)
            self.assertEqual(text.count("\r\nEND:VEVENT"), 1)
            self.assertIn(r"\,\;", text)
            return next(line for line in text.splitlines() if line.startswith("UID:"))
        uid = update()
        self.course["classroom"] = "B"
        self.assertEqual(uid, update())
        self.assertIn(b"LOCATION:B", (self.folder / "courses.ics").read_bytes())

    def test_move_course(self):
        from datetime import timedelta
        refresh(self.client, self.term, "courses", self.folder,
                teaching_days=lambda day: [day + timedelta(days=5)])
        raw = (self.folder / "courses.ics").read_bytes()
        self.assertIn(b"DTSTART:20300907T000000Z", raw)
        self.assertNotIn(b"DTSTART:20300902", raw)

    def test_exams_and_failed_updates(self):
        row = {"课程名称": "模拟", "考试时间": "2030-12-1 9:00-11:00", "考场": "B"}
        data = self.client.exams.return_value = dict(items=[row, row], sessionCount=1)
        refresh(self.client, self.term, "exams", self.folder)
        path = self.folder / "exams.ics"
        previous = path.read_bytes()
        self.assertEqual(previous.count(b"BEGIN:VEVENT"), 1)
        self.assertIn(b"DTSTART:20301201T010000Z", previous)
        for items in ([], [row, dict(row, 考试时间="待定")]):
            data["items"] = items
            with self.assertRaises(ValueError):
                refresh(self.client, self.term, "exams", self.folder)
            self.assertEqual(previous, path.read_bytes())
