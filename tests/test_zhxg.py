"""智慧学工（zhxgxt.njfu.edu.cn）请假全流程编码、解析、通知关联与安全校验测试。"""

from __future__ import annotations

import json
import unittest

from njfu_mcp.adapters.zhxg import (
    LEAVE_APP_ID,
    ZhxgAdapter,
    _safe_leave_summary,
    correlate_leave_notifications,
    mask_phone,
    parse_audit_log,
    parse_leave_form_html,
    parse_leave_notifications,
    parse_leave_table,
    parse_notification_detail_html,
    swms_base64_decode,
    swms_base64_encode,
    swms_encode_params,
)
from njfu_mcp.auth import UiaAuthManager
from njfu_mcp.errors import InvalidArgumentError
from njfu_mcp.http_client import HttpResponse


class TestZhxgLeaveWorkflow(unittest.TestCase):
    def test_swms_base64_roundtrip_and_idempotency(self) -> None:
        samples = [
            "2025000001",
            "2026-12-25 09:00",
            "事假",
            "回家看望父母，地点：江苏南京",
            "a",
            "ab",
            "abc",
        ]
        for s in samples:
            enc = swms_base64_encode(s, suffix="1")
            self.assertTrue(enc.startswith("swms121"), s)
            self.assertNotIn("=", enc)
            # 防止重复编码
            self.assertEqual(swms_base64_encode(enc), enc)
            self.assertEqual(swms_base64_decode(enc), s)

        self.assertEqual(swms_base64_encode(""), "")
        params = swms_encode_params({"qjkssj": "2026-12-25 09:00", "empty": "", "arr": ["1", "2"]})
        self.assertTrue(params["qjkssj"].startswith("swms121"))
        self.assertEqual(params["empty"], "")
        self.assertEqual(len(params["arr"]), 2)
        self.assertEqual(swms_base64_decode(params["arr"][0]), "1")

    def test_parse_leave_and_report_back_tables(self) -> None:
        leave_html = """
        <table id="contentTable">
          <tr><th></th><th>操作</th><th>学号</th><th>姓名</th><th>学院</th><th>班级</th><th>专业</th><th>年级</th>
              <th>请假类型</th><th>辅导员</th><th>班主任</th><th>申请的类型</th><th>请假类别</th><th>联系电话</th>
              <th>申请出校时间</th><th>预计返校时间</th><th>申请日期</th><th>审核状态</th><th>销假时间</th><th>销假状态</th></tr>
          <tr>
            <td><input type="checkbox" name="chk" value="LEAVE000000000000000000000000001"></td>
            <td><a href="/swms/a/qjgl/qjlx/qjmxmyform?wid=LEAVE000000000000000000000000001">详情</a>
                <a onclick="xjsq('LEAVE000000000000000000000000001')">续假</a></td>
            <td>2025000001</td><td>测试生</td><td>信息学院</td><td>20250101</td><td>计科</td><td>2025</td>
            <td>1天以上-3天以内</td><td>王老师</td><td>张老师</td><td>学生申请</td><td>事假</td><td>13800138000</td>
            <td>2026-12-10 12:13</td><td>2026-12-11 22:22</td><td>2026-12-10 12:19:24</td><td>结束通过</td>
            <td>2026-12-11 22:22</td><td>已销假</td>
          </tr>
        </table>
        <div class="pagination">共 6 条</div>
        """
        leaves, total = parse_leave_table(leave_html, table_kind="leave")
        self.assertEqual(total, 6)
        self.assertEqual(len(leaves), 1)
        lv = leaves[0]
        self.assertEqual(lv["leaveId"], "LEAVE000000000000000000000000001")
        self.assertEqual(lv["phone"], "138****8000")
        self.assertTrue(lv["canExtend"])
        self.assertEqual(lv["reportBackStatus"], "已销假")

        # 销假列表列顺序不同（辅导员/班主任在请假类型之前），按表头动态解析应同样准确
        rb_html = """
        <table id="contentTable">
          <tr><th></th><th>操作</th><th>学号</th><th>姓名</th><th>辅导员</th><th>请假类型</th>
              <th>申请出校时间</th><th>预计返校时间</th><th>申请日期</th><th>审核状态</th><th>销假状态</th></tr>
          <tr>
            <td><input type="checkbox" name="chk" value="REPORTBACK0000000000000000000001"></td>
            <td><a href="/swms/a/qjgl/xsxj/xsxjxqForm?wid=REPORTBACK0000000000000000000001">详情</a></td>
            <td>2025000001</td><td>测试生</td><td>王老师</td><td>1天以上-3天以内</td>
            <td>2026-12-10 12:13</td><td>2026-12-11 22:22</td><td>2026-12-10 12:19:24</td><td>结束通过</td><td>已销假</td>
          </tr>
        </table>
        """
        rbs, _ = parse_leave_table(rb_html, table_kind="report_back")
        self.assertEqual(len(rbs), 1)
        self.assertEqual(rbs[0]["reportBackId"], "REPORTBACK0000000000000000000001")
        self.assertEqual(rbs[0]["leaveType"], "1天以上-3天以内")

    def test_parse_form_never_exposes_id_card_and_masks_phone(self) -> None:
        html = """
        <form id="inputForm" action="/swms/a/qjgl/qjlx/qjmxmysave" method="post">
          <input id="wid" name="wid" type="hidden" value="W1234567890"/>
          <input id="sfzjh" name="sfzjh" type="hidden" value="32010120050101999X"/>
          <input id="sjh" name="sjh" value="13812345678"/>
          <input id="qjkssj" name="qjkssj" value="2026-12-10 12:13"/>
          <input id="qjjssj" name="qjjssj" value="2026-12-11 22:22"/>
          <input id="xxdq" name="xxdq" value="南京"/>
          <input id="jzsfzx" name="jzsfzx" type="hidden" value="1"/>
          <input id="shzt" name="shzt" type="hidden" value="99"/>
          <label id="shzt_show">结束通过</label>
          <textarea name="sqly">回家</textarea>
        </form>
        <input type="button" onclick="tijiao();" value="提交"/>
        <script>var correctTime = '2026-12-10 12:19:24';</script>
        """
        parsed = parse_leave_form_html(html)
        self.assertIn("submit", parsed["availableActions"])
        summary = _safe_leave_summary(parsed["fields"], parsed["labels"])
        dumped = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn("32010120050101999X", dumped)
        self.assertNotIn("13812345678", dumped)
        self.assertEqual(summary["phone"], "138****5678")
        self.assertEqual(summary["reason"], "回家")
        self.assertEqual(summary["appliedAt"], "2026-12-10 12:19:24")
        self.assertTrue(summary["parentNotified"])

    def test_audit_log_and_workflow_notifications_correlation(self) -> None:
        audit = parse_audit_log(
            [
                {
                    "ywzlmc": "请假登记",
                    "lcztmc": "待辅导员审核",
                    "shzt": "01",
                    "shztmc": "通过",
                    "shrxm": "王老师",
                    "shsj": "2026-12-11 09:44:49",
                    "czrq": "2026-12-11 09:44:33",
                    "shyj": "通过",
                    "shpx": 46174,
                },
                {
                    "ywzlmc": "请假登记",
                    "lcztmc": "待辅导员审核",
                    "shzt": "00",
                    "shztmc": "提交",
                    "shrxm": "测试生",
                    "shsj": "2026-12-10 12:19:24",
                    "czrq": "2026-12-10 12:19:10",
                    "shyj": "学生申请",
                    "shpx": 45687,
                },
            ]
        )
        self.assertEqual([s["action"] for s in audit], ["提交", "通过"])

        notifs = parse_leave_notifications(
            {
                "page": {
                    "list": [
                        {
                            "wid": "N1",
                            "appid": LEAVE_APP_ID,
                            "source": "请假登记",
                            "content": "您的1天以上-3天以内在 待辅导员审核 环节提交",
                            "formtime": "2026-12-10 12:19:10",
                            "sendertime": 1796876350000,
                            "status": "0",
                            "sender": "系统自动",
                        },
                        {
                            "wid": "N2",
                            "appid": LEAVE_APP_ID,
                            "source": "请假登记",
                            "content": "您的1天以上-3天以内在 待辅导员审核 环节通过",
                            "formtime": "2026-12-11 09:44:33",
                            "sendertime": 1796953473000,
                            "status": "0",
                            "sender": "系统自动",
                        },
                        {
                            "wid": "N3",
                            "appid": "",
                            "source": "",
                            "content": "2026-12-10 12:13至2026-12-11 22:22的请假已结束请及时进行销假",
                            "formtime": "2026-12-12 07:56:52",
                            "sendertime": 1797033412000,
                            "status": "0",
                            "sender": "系统自动",
                        },
                        {
                            "wid": "N4",
                            "appid": LEAVE_APP_ID,
                            "source": "销假登记",
                            "content": "您的在 待辅导员审核 环节提交",
                            "formtime": "2026-12-12 14:11:25",
                            "sendertime": 1797055885000,
                            "status": "1",
                            "sender": "系统自动",
                        },
                        {
                            "wid": "N5",
                            "appid": LEAVE_APP_ID,
                            "source": "学生销假登记",
                            "content": "您的1天以上-3天以内在 待辅导员审核 环节通过",
                            "formtime": "2026-12-12 18:36:35",
                            "sendertime": 1797071795000,
                            "status": "1",
                            "sender": "系统自动",
                        },
                        {
                            "wid": "OTHER",
                            "appid": "other-app",
                            "source": "资助通知",
                            "content": "奖学金公示",
                            "formtime": "2026-12-12 19:00:00",
                            "sendertime": 1797073200000,
                            "status": "0",
                        },
                    ]
                }
            },
            only_leave=True,
        )
        # 过滤掉无关通知，按时间倒序保留全部 5 条请假/销假全流程通知
        self.assertEqual([n["id"] for n in notifs], ["N5", "N4", "N3", "N2", "N1"])
        self.assertEqual(
            [n["stage"] for n in notifs],
            [
                "report_back_approved",
                "report_back_submitted",
                "report_back_reminder",
                "leave_approved",
                "leave_submitted",
            ],
        )

        correlated = correlate_leave_notifications(
            notifs,
            start_time="2026-12-10 12:13",
            end_time="2026-12-11 22:22",
            applied_at="2026-12-10 12:19:24",
            leave_type="1天以上-3天以内",
            report_back_time="2026-12-11 22:22",
            audit_trail=audit,
        )
        # 关联后按时间正序呈现全流程
        self.assertEqual([n["id"] for n in correlated], ["N1", "N2", "N3", "N4", "N5"])

        detail = parse_notification_detail_html(
            '<h2 id="notice_title">销假提醒</h2><li id="li_ctdate">2026-12-12 07:56:52</li>'
            '<li id="notice_desc">2026-12-10 12:13至2026-12-11 22:22的请假已结束请及时进行销假</li>',
            "N3",
        )
        self.assertEqual(detail["title"], "销假提醒")
        self.assertEqual(detail["stage"], "report_back_reminder")

    def test_validation_and_nouser_detection(self) -> None:
        adapter = ZhxgAdapter(UiaAuthManager())
        res = HttpResponse(
            status=200,
            url="https://zhxgxt.njfu.edu.cn/swms/a/ehall/userAuth",
            headers={},
            body=b'{"loginName":"NoUser"}',
        )
        self.assertTrue(adapter.is_unauthenticated(res))
        home_redirect = HttpResponse(
            status=200,
            url="https://zhxgxt.njfu.edu.cn/swms/ehall/home/home.html",
            headers={},
            body=b"<html><title>\xe9\xa6\x96\xe9\xa1\xb5</title></html>",
        )
        self.assertTrue(adapter.is_unauthenticated(home_redirect))
        self.assertEqual(mask_phone("13800138000"), "138****8000")

        with self.assertRaises(InvalidArgumentError):
            adapter.apply_leave(
                start_time="2026-12-26 10:00",
                end_time="2026-12-25 10:00",
                reason="回家",
                destination="南京",
            )
        with self.assertRaises(InvalidArgumentError):
            adapter.apply_leave(
                start_time="2026-12-25 09:00",
                end_time="2026-12-26 10:00",
                reason="回家",
                destination="南京",
                parent_notified=False,
            )


if __name__ == "__main__":
    unittest.main()
