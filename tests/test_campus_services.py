"""一卡通账单、淮安羽毛球场馆预约、白马班车预约与 Streamable HTTP MCP 传输层测试。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from njfu_mcp.adapters.badminton import normalize_slots, parse_badminton_grid
from njfu_mcp.adapters.bus import parse_bus_record_row, parse_workflow_rows, weekday_zh
from njfu_mcp.adapters.icard import parse_icard_account, parse_icard_bills, parse_icard_stats
from njfu_mcp.config import get_paths
from njfu_mcp.errors import InvalidArgumentError, redact_secrets
from njfu_mcp.http_server import build_streamable_http_server
from njfu_mcp.server import NjfuMcpServer
from njfu_mcp.service import CampusService


class TestCampusServices(unittest.TestCase):
    def test_icard_parsers_convert_fen_to_yuan_and_mask_bank_card(self) -> None:
        acc = parse_icard_account(
            {
                "code": 200,
                "data": {
                    "card": [
                        {
                            "cardname": "正式卡",
                            "elec_accamt": 132,
                            "unsettle_amount": 0,
                            "db_balance": 0,
                            "lostflag": 0,
                            "freezeflag": 0,
                            "autotrans_flag": 1,
                            "autotrans_amt": 5000,
                            "singlelimit": 0,
                            "daycostlimit": 0,
                            "bankacc": "6217000000000001234",
                            "voucher": "SHOULD_NOT_APPEAR",
                            "createdate": "20250823",
                        }
                    ]
                },
            }
        )
        dumped = json.dumps(acc, ensure_ascii=False)
        self.assertNotIn("6217000000000001234", dumped)
        self.assertNotIn("SHOULD_NOT_APPEAR", dumped)
        self.assertEqual(acc["balance"], 1.32)
        self.assertEqual(acc["autoTransferAmount"], 50.0)
        self.assertEqual(acc["bankCard"], "6217****1234")

        bills = parse_icard_bills(
            {
                "success": True,
                "data": {
                    "total": 2,
                    "current": 1,
                    "size": 20,
                    "pages": 1,
                    "records": [
                        {
                            "orderId": "O1",
                            "fromJnNumber": 100,
                            "jndatetimeStr": "2026-12-20 19:52:10",
                            "effectdateStr": "2026-12-20 19:51:57",
                            "tranamt": 2100,
                            "feeAmt": 0,
                            "cardBalance": 132,
                            "toMerchant": "二中心二餐厅",
                            "resume": "二中心二餐厅-聚合支付消费",
                            "turnoverType": "二维码支付",
                            "payName": "聚合支付消费",
                            "typeId": "4",
                            "locationName": "4-097",
                        },
                        {
                            "orderId": "O2",
                            "fromJnNumber": 101,
                            "jndatetimeStr": "2026-12-19 10:00:00",
                            "tranamt": 5000,
                            "cardBalance": 5132,
                            "toMerchant": "银行圈存",
                            "resume": "银行卡充值",
                            "turnoverType": "充值",
                            "typeId": "2",
                        },
                    ],
                },
            }
        )
        self.assertEqual(bills["items"][0]["amount"], 21.0)
        self.assertEqual(bills["items"][0]["direction"], "expense")
        self.assertEqual(bills["items"][0]["balanceAfter"], 1.32)
        self.assertEqual(bills["items"][1]["direction"], "income")
        self.assertEqual(bills["items"][1]["amount"], 50.0)

        stats = parse_icard_stats({"data": {"income": 501.0, "expenses": 43242.0}})
        self.assertEqual(stats, {"income": 5.01, "expenses": 432.42})

    def test_badminton_grid_and_slot_normalization(self) -> None:
        slots = normalize_slots(["18:15-19:15", {"startTime": "19:15", "endTime": "20:15"}])
        self.assertEqual(slots, [{"startTime": "18:15", "endTime": "19:15"}, {"startTime": "19:15", "endTime": "20:15"}])
        with self.assertRaises(InvalidArgumentError):
            normalize_slots(["20:00-19:00"])

        grid = parse_badminton_grid(
            {
                "date": "2026-12-21",
                "waitlistEnabled": False,
                "courts": [
                    {
                        "courtId": 1,
                        "code": "1号",
                        "name": "学生专属",
                        "status": "OPEN",
                        "identityLimit": "STUDENT_ONLY",
                        "closed": False,
                        "slots": [
                            {"startTime": "11:50", "endTime": "12:50", "status": "AVAILABLE"},
                            {"startTime": "12:50", "endTime": "13:50", "status": "BOOKED"},
                        ],
                    },
                    {
                        "courtId": 2,
                        "code": "2号",
                        "name": "教工专属",
                        "status": "OPEN",
                        "identityLimit": "STAFF_ONLY",
                        "closed": False,
                        "slots": [{"startTime": "11:50", "endTime": "12:50", "status": "AVAILABLE"}],
                    },
                ],
            },
            only_available=True,
            student_only=True,
        )
        self.assertEqual(grid["courtCount"], 1)
        self.assertEqual(grid["courts"][0]["code"], "1号")
        self.assertEqual(len(grid["courts"][0]["slots"]), 1)

    def test_bus_parsers_and_weekday(self) -> None:
        self.assertEqual(weekday_zh("2026-12-21"), "星期一")
        self.assertEqual(weekday_zh("2026-12-25"), "星期五")
        rec = parse_bus_record_row(
            {
                "id": "DOC1",
                "singlemember_1722577935053": {"id": "100001", "name": "测试生"},
                "input_1722577944279": "2025000001",
                "singledepartment_1765178215466": {"id": "502", "name": "信息学院"},
                "input_1765178311208": "13800138000",
                "date_1722578006192": "2026-12-25",
                "input_1733709239987": "星期五",
                "radio_1722578263236": "新庄到白马",
                "select_1722578319690": "16:30",
                "select_1790148076785": "08",
                "input_1725242108921": "参加课程",
            },
            mode="friday_free",
        )
        self.assertEqual(rec["phone"], "138****8000")
        self.assertEqual(rec["seatNo"], "08")
        self.assertEqual(rec["direction"], "新庄到白马")

        wf = parse_workflow_rows({"data": {"totalRows": 1, "rows": [{"instanceId": "I1", "formTitle": "白马班车", "nodeName": "辅导员审批"}]}})
        self.assertEqual(wf["total"], 1)
        self.assertEqual(wf["items"][0]["instanceId"], "I1")

        self.assertNotIn("secretval", redact_secrets("synjones-auth=secretval satoken=secretval"))

    def test_streamable_http_server_auth_and_mcp_lifecycle(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            svc = CampusService(paths=get_paths(Path(tmp.name) / "cfg"))
            mcp = NjfuMcpServer(service=svc)

            # 非回环地址无 token 必须拒绝启动
            with self.assertRaises(ValueError):
                build_streamable_http_server(mcp, host="0.0.0.0", port=0, token="")

            httpd = build_streamable_http_server(mcp, host="127.0.0.1", port=0, token="TOP_SECRET_TOKEN")
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # 1. /healthz
                with urllib.request.urlopen(f"{base}/healthz", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    h = json.loads(r.read().decode())
                    self.assertTrue(h["ok"])
                    self.assertEqual(h["transport"], "streamable-http")

                # 2. 无 Bearer token 必须 401
                req_noauth = urllib.request.Request(
                    f"{base}/mcp",
                    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_noauth, timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                # 3. 带正确 Bearer token 完成 initialize + tools/list + tools/call(njfu_status) + notification(202)
                def post_mcp(body, sid=None):
                    hdrs = {"Content-Type": "application/json", "Authorization": "Bearer TOP_SECRET_TOKEN"}
                    if sid:
                        hdrs["Mcp-Session-Id"] = sid
                    req = urllib.request.Request(f"{base}/mcp", data=json.dumps(body).encode(), headers=hdrs, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as r:
                        raw = r.read().decode()
                        return r.status, r.headers.get("Mcp-Session-Id"), (json.loads(raw) if raw else None)

                st, sid, init_res = post_mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
                self.assertEqual(st, 200)
                self.assertTrue(sid)
                self.assertEqual(init_res["result"]["serverInfo"]["name"], "njfu-mcp")

                st2, _, notif_res = post_mcp({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid=sid)
                self.assertEqual(st2, 202)
                self.assertIsNone(notif_res)

                st3, _, status_res = post_mcp(
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "njfu_status", "arguments": {}}},
                    sid=sid,
                )
                self.assertEqual(st3, 200)
                self.assertFalse(status_res["result"]["isError"])
            finally:
                httpd.shutdown()
                httpd.server_close()
                t.join(timeout=5)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
