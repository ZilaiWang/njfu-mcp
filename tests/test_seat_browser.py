"""只在显式启用后启动临时 Edge，所有页面由本地合成表格响应。"""

from datetime import date
import os
from pathlib import Path
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.environ.get("NJFU_TEST_EDGE") == "1", "可选的本地 Edge 测试")
class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(channel="msedge", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        from njfu_mcp.adapters import seat_browser
        self.module = seat_browser
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        html = Path(__file__).with_name("seat_fixture.html").read_text(encoding="utf8")
        self.context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
        address = "https://example.invalid/#/ic/userinfo"
        url = patch.object(seat_browser, "PERSONAL_URL", address)
        url.start()
        self.addCleanup(url.stop)
        self.page.goto(address)
        self.reader = seat_browser.SeatReader(self.page, "campus")
        self.days = (date(2000, 1, 1), date(2000, 1, 2))

    def test_pages_and_breaks(self):
        result = self.reader.collect(*self.days)
        self.assertEqual(result["detailsRead"], 2)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["coveragePercent"], 100)
        self.assertEqual(result["recorded"]["minutes"], 90)
        self.assertEqual(result["recorded"]["awayMinutes"], 30)
        self.assertNotIn("身份占位", str(result))

    def test_browser_status_coverage(self):
        # 第二页只改变状态，已取消的预约不再打开操作明细。
        self.page.locator(".el-pagination .btn-next").first.evaluate(
            """btn => btn.addEventListener('click', () => {
                document.querySelector('#number').nextElementSibling.textContent = '已取消';
            })""")
        stats = self.reader.collect(*self.days)
        self.assertEqual(stats["excluded"], {"cancelled": 1})
        self.assertEqual(stats["detailsRead"], 1)
        self.assertEqual(stats["coveragePercent"], 100)
        self.assertEqual(stats["missingReservations"], 0)
        self.assertTrue(stats["detailsComplete"])

    def test_limit_and_incomplete_dialog(self):
        result = self.reader.collect(*self.days, limit=1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["missingReservations"], 1)
        self.assertEqual(result["coveragePercent"], 50)
        self.assertFalse(result["detailsComplete"])
        self.page.get_by_text("测试缺页").click()
        with self.assertRaisesRegex(self.module.PageProblem, "条数不符"):
            self.reader.collect(*self.days)

    def test_reject_unrelated_origin(self):
        self.page.goto("https://unrelated.invalid/#/ic/userinfo")
        for mode in ("campus", "webvpn"):
            with self.assertRaises(self.module.PageProblem):
                self.module.SeatReader(self.page, mode).collect(*self.days)

    def test_retry_dialog(self):
        with patch("tkinter.messagebox.askretrycancel", return_value=False):
            self.assertFalse(self.module.retry_page("测试"))
