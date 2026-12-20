"""图书借阅系统（findnjfu.libsp.cn）解析、脱敏、JWT 声明解码与参数校验测试。"""

from __future__ import annotations

import base64
import json
import unittest

from njfu_mcp.adapters.library import (
    decode_jwt_claims,
    parse_hot_books,
    parse_loan_items,
    parse_loan_rules,
    parse_new_books,
    parse_physical_holdings,
    parse_reader_profile,
    parse_request_items,
    parse_search_results,
)
from njfu_mcp.errors import redact_secrets


class TestLibrary(unittest.TestCase):
    def test_decode_jwt_claims_and_redact(self) -> None:
        payload = base64.urlsafe_b64encode(
            json.dumps({"sub": "100001", "exp": 1797867303, "groupCode": "201427", "mappingPath": "njfu"}).encode()
        ).decode().rstrip("=")
        fake_jwt = f"eyJhbGciOiJIUzUxMiJ9.{payload}.signaturetoken1234567890"
        claims = decode_jwt_claims(fake_jwt)
        self.assertEqual(claims["groupCode"], "201427")
        self.assertEqual(claims["sub"], "100001")
        redacted = redact_secrets(f"jwtOpacAuth={fake_jwt}")
        self.assertNotIn("100001", redacted)
        self.assertNotIn("signaturetoken", redacted)

    def test_parse_reader_profile_masks_pii_and_rules(self) -> None:
        profile = parse_reader_profile(
            {
                "success": True,
                "data": {
                    "user": {
                        "userId": 100001,
                        "primaryId": "2025000001",
                        "name": "测试读者",
                        "collegeDept": "信息学院",
                        "collegeClass": "20250101",
                        "collegeYear": "2025",
                        "libCode": "20142700001",
                        "cardStatus": "1",
                        "endDate": "2029-09-03",
                        "prepayment": 0.0,
                        "phone": "13800138000",
                        "email": "student@njfu.edu.cn",
                        "emailEncryptStr": "SECRET_HEX",
                    }
                },
            }
        )
        dumped = json.dumps(profile, ensure_ascii=False)
        self.assertNotIn("13800138000", dumped)
        self.assertNotIn("student@njfu.edu.cn", dumped)
        self.assertNotIn("SECRET_HEX", dumped)
        self.assertEqual(profile["phone"], "138****8000")
        self.assertEqual(profile["email"], "s***t@njfu.edu.cn")
        self.assertEqual(profile["cardStatus"], "正常")

        rules = parse_loan_rules(
            {
                "success": True,
                "data": [
                    {
                        "ruleName": "T003",
                        "ruleType": "借阅规则",
                        "maxBorrowingNumber": "30",
                        "normalLoanPeriod": "30天",
                        "maxRenewalTime": "1",
                        "applicableLocation": "新庄校区-中文、淮安校区-中文",
                    }
                ],
            }
        )
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["maxBooks"], "30")
        self.assertEqual(rules[0]["maxRenewals"], "1")

    def test_parse_loans_requests_search_holdings_and_lists(self) -> None:
        cur = parse_loan_items(
            {
                "data": {
                    "loanNum": 30,
                    "numFound": 1,
                    "searchResult": [
                        {
                            "loanId": 1001,
                            "recordId": 318014,
                            "title": "叫魂",
                            "author": "孔飞力",
                            "barcode": "215033547",
                            "loanDate": "2026-12-01",
                            "normReturnDate": "2026-12-31",
                            "curLocationName": "新庄校区-中文",
                        }
                    ],
                }
            },
            is_history=False,
        )
        self.assertEqual(cur["maxLoanQuota"], 30)
        self.assertEqual(cur["items"][0]["loanId"], 1001)
        self.assertIn("daysRemaining", cur["items"][0])

        req = parse_request_items(
            {
                "data": {
                    "total": 1,
                    "list": [
                        {
                            "requestId": 1007,
                            "recordId": 318014,
                            "title": "叫魂",
                            "takeAddress": "淮安分馆",
                            "requestStatus": "2",
                            "requestDate": "2024-11-18 23:05:32",
                            "reqestEndDate": "2024-12-02",
                        }
                    ],
                }
            }
        )
        self.assertEqual(req["items"][0]["status"], "已完成")
        self.assertEqual(req["items"][0]["pickupLocation"], "淮安分馆")

        sr = parse_search_results(
            {
                "data": {
                    "numFound": 2386,
                    "searchResult": [
                        {
                            "recordId": 539437,
                            "title": "Python编程",
                            "callNoOne": "TP311.56/11/1HA",
                            "onShelfCountI": 6,
                            "physicalCount": 6,
                        }
                    ],
                }
            }
        )
        self.assertEqual(sr["total"], 2386)
        self.assertEqual(sr["items"][0]["onShelfCount"], 6)

        holdings = parse_physical_holdings(
            {
                "data": [
                    {
                        "itemId": 1586499,
                        "barcode": "2014016899NF",
                        "callNo": "TP311.56/11/1HA",
                        "libName": "南京林业大学",
                        "curLocationName": "淮安校区-中文",
                        "processType": "在架",
                    },
                    {
                        "itemId": 1586500,
                        "barcode": "2014016900NF",
                        "callNo": "TP311.56/11/1HA",
                        "libName": "南京林业大学",
                        "curLocationName": "新庄校区-中文",
                        "processType": "借出",
                        "dueDate": "2027-01-10",
                    },
                ]
            }
        )
        self.assertTrue(holdings[0]["onShelf"])
        self.assertFalse(holdings[1]["onShelf"])
        self.assertEqual(holdings[1]["dueDate"], "2027-01-10")

        hot = parse_hot_books({"data": {"result": [{"recordId": 1, "title": "额尔古纳河右岸", "loanCount": 5, "canLoanCount": 1, "itemCount": 10}]}})
        self.assertEqual(hot[0]["loanCount"], 5)

        nb = parse_new_books({"data": {"numFound": 100, "searchResult": [{"recordId": 2, "title": "新书示例", "publishYear": "2026"}]}})
        self.assertEqual(nb["total"], 100)


if __name__ == "__main__":
    unittest.main()
