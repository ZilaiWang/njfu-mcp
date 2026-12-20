"""融合门户（ehall）一卡通、通知公告与连通性维护检测测试。"""

from __future__ import annotations

import unittest

from njfu_mcp.adapters.ehall import parse_articles_payload, parse_card_info_payload
from njfu_mcp.errors import SchemaChangedError
from njfu_mcp.http_client import match_maintenance


class TestEhall(unittest.TestCase):
    def test_parse_card_info_and_articles(self) -> None:
        card = parse_card_info_payload(
            {"result": "1", "data": {"url": "https://icard.njfu.edu.cn/x", "data": {"balance": 1.32}, "msg": ""}}
        )
        self.assertEqual(card["balance"], 1.32)
        self.assertEqual(card["currency"], "CNY")
        with self.assertRaises(SchemaChangedError):
            parse_card_info_payload({"result": "0", "data": {}})

        arts = parse_articles_payload(
            {
                "result": "1",
                "data": {
                    "count": 37,
                    "columnLinkUrl": "http://it.njfu.edu.cn/tzgg/list.htm",
                    "articles": [
                        {
                            "id": 1,
                            "title": "院领导接待日通知",
                            "publishTimestamp": "1796000699000",
                            "articleUrl": "http://it.njfu.edu.cn/1.html",
                        }
                    ],
                },
            },
            site_name="信息科学技术学院",
            column_name="通知公告",
        )
        self.assertEqual(arts["total"], 37)
        self.assertEqual(arts["count"], 1)
        self.assertEqual(arts["items"][0]["title"], "院领导接待日通知")
        self.assertRegex(arts["items"][0]["publishedAt"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

    def test_maintenance_detection_avoids_news_false_positive(self) -> None:
        big_portal = (
            "<html><head><title>南京林业大学图书馆</title></head><body>"
            + ("<p>馆藏检索与借阅服务</p>" * 400)
            + '<a href="/n.html">关于座位预约管理系统升级维护的通知</a></body></html>'
        )
        self.assertIsNone(match_maintenance(big_portal))

        real_maint = "<html><head><title>通知</title></head><body><h1>系统维护中，请稍后再试</h1></body></html>"
        self.assertIsNotNone(match_maintenance(real_maint))
        title_maint = (
            "<html><head><title>503 Service Temporarily Unavailable</title></head><body>"
            + ("x" * 20000)
            + "</body></html>"
        )
        self.assertIsNotNone(match_maintenance(title_maint))


if __name__ == "__main__":
    unittest.main()
