"""核心校园子系统解析器与安全边界精简回归测试（纯离线、跨平台）。"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import tempfile
import unittest

from njfu_mcp.adapters.art import parse_art_event_item, parse_art_seat_availability
from njfu_mcp.adapters.chaoxing import (
    parse_chaoxing_courses_html,
    parse_chaoxing_notices_payload,
    parse_chaoxing_works_html,
)
from njfu_mcp.adapters.ehall import (
    parse_calendar_events_payload,
    parse_email_summary_payload,
    parse_taskcenter_payload,
)
from njfu_mcp.adapters.icard import _building_matches, parse_charge_orders, parse_electricity_reading
from njfu_mcp.adapters.jwxt import (
    analyze_grades,
    parse_certificates_html,
    parse_datalist_table,
    parse_profile_html,
    score_to_njfu_gpa45,
    validate_safe_jwxt_path,
)
from njfu_mcp.adapters.libseat import parse_libic_spaces_payload
from njfu_mcp.adapters.pingjia import build_save_jdp_payload, evaluate_score_rules, parse_score_rules
from njfu_mcp.adapters.repair import _build_multipart_file
from njfu_mcp.adapters.sjjx import parse_kyxl_grid_html, parse_xkjs_list_html
from njfu_mcp.adapters.sjyr import parse_sjyr_user_detail
from njfu_mcp.adapters.sports import SPORTS_CAMPUS_CONFIG, next_week_dates, parse_sports_grid_payload
from njfu_mcp.adapters.teacher import parse_teacher_search_payload
from njfu_mcp.adapters.zhxg import parse_leave_table
from njfu_mcp.adapters.zzdy import parse_zzdy_page
from njfu_mcp.errors import InvalidArgumentError, SchemaChangedError, NjfuError
from njfu_mcp.ics import export_campus_ics, resolve_campus


class TestCoreAdapters(unittest.TestCase):
    def test_jwxt_guard_and_parsers(self) -> None:
        self.assertEqual(validate_safe_jwxt_path("/jsxsd/kscj/cjcx_query"), "/jsxsd/kscj/cjcx_query")
        for bad in ("https://evil.com/x", "/jsxsd/xsxk/xsxk_list", "/jsxsd/grsz/grsz_xgmm", "/jsxsd/../etc"):
            with self.assertRaises(InvalidArgumentError):
                validate_safe_jwxt_path(bad)

        html = '<table id="dataList"><tr><th>课程</th><th>成绩</th></tr><tr><td>数据结构</td><td>95</td></tr></table>'
        headers, rows = parse_datalist_table(html)
        self.assertEqual(headers, ["课程", "成绩"])
        self.assertEqual(rows, [{"课程": "数据结构", "成绩": "95"}])

        prof = parse_profile_html('<table id="xjkpTable"><tr><td>学号：20250001</td><td>身份证号：320102200001011234</td></tr></table>')
        self.assertIn("****", str(prof))

        # 教务可信证明历史解析（提取 generationId / manageId 并脱敏邮箱）
        cert_html = (
            "<table><tr><td>1</td><td>中文成绩单</td><td>2026-12-25 17:45:00</td><td>alice@njfu.edu.cn</td><td></td>"
            "<td><a onclick=\"JsMod('/jsxsd/kxzm/kxzmView?generationid=GEN123')\">预览</a>"
            "<a onclick=\"operate('/kxzm/kxzmDownload?generationid=GEN123&manageid=01&sqlx_mc=中文成绩单')\">下载</a></td></tr></table>"
        )
        certs = parse_certificates_html(cert_html, mode="history")
        self.assertEqual(certs[0]["generationId"], "GEN123")
        self.assertEqual(certs[0]["manageId"], "01")
        self.assertEqual(certs[0]["email"], "al***@njfu.edu.cn")

        # 南林 4.5 制与本地成绩分析
        self.assertEqual(score_to_njfu_gpa45(96), 4.5)
        self.assertEqual(score_to_njfu_gpa45(91), 4.0)
        self.assertEqual(score_to_njfu_gpa45(86), 3.5)
        self.assertEqual(score_to_njfu_gpa45(59), 0.0)
        sample_grades = [
            {"开课学期": "2025-2026-1", "课程编号": "C1", "课程名称": "数据结构", "成绩": "96", "学分": "4", "绩点": "4.5", "课程属性": "必修", "课程性质": "专业基础课"},
            {"开课学期": "2025-2026-1", "课程编号": "C2", "课程名称": "大学英语", "成绩": "86", "学分": "2", "绩点": "3.5", "课程属性": "必修", "课程性质": "通识教育课"},
            {"开课学期": "2025-2026-2", "课程编号": "C3", "课程名称": "音乐鉴赏", "成绩": "优", "学分": "1", "绩点": "4.5", "课程属性": "公选", "课程性质": "公共选修课"},
        ]
        ana = analyze_grades(sample_grades, course_attrs=["必修"])
        # 仅统计必修：(4.5*4 + 3.5*2) / 6 = 25/6 = 4.1667
        self.assertAlmostEqual(ana["summary"]["njfuGpa45"], 4.1667, places=4)
        self.assertAlmostEqual(ana["summary"]["weightedAvgAll"], 92.67, places=2)
        self.assertEqual(ana["summary"]["totalCredits"], 6.0)
        self.assertEqual(len(ana["bySemester"]), 1)
        self.assertNotIn("standardGpa40", ana["summary"])
        self.assertNotIn("presets", ana)

        # 标准 .ics 日历导出（校区解析含 Python 3.8 兼容与非法值报错、自动识别白马作息、备注小字整周课设全天日程、停课调休、考场保留与无敏感字段、75B UTF-8 折行、空结果护旧文件）
        self.assertEqual(resolve_campus("新庄校区"), ("xinzhuang", "新庄校区"))
        self.assertEqual(resolve_campus("白马校区"), ("baima", "白马校区"))
        with self.assertRaises(InvalidArgumentError):
            resolve_campus("invalid_campus")
        cal = {"semester": "2026-2027-1", "weeks": [
            {"week": 1, "startDate": "2026-08-31", "endDate": "2026-09-06"},
            {"week": 2, "startDate": "2026-09-07", "endDate": "2026-09-13"},
        ]}
        sched = {
            "courses": [
                {"courseName": "超长课程名" * 8 + ",;测试", "weekday": 1, "classPeriod": "01-03", "classWeek": [1, 2], "weekRaw": "1-2(周)[01-02-03节]", "classroom": "白马教学楼A101", "teacherName": "张老师"},
            ],
            "remarks": ["网络工程课程设计 高德民,高振 2周;"],
            "unscheduledCourses": [{"课程名称": "网络工程课程设计"}, {"课程名称": "纯线上课"}],
        }
        exams = {
            "items": [
                {"课程名称": "编译原理", "考试时间": "2026-12-24 08:00~10:00", "考场": "50217", "座位号": "12", "授课教师": "薛老师", "准考证号": "SECRET999", "考试批次": "期末"},
                {"课程名称": "体育", "考试时间": "待定", "考场": ""},
            ]
        }
        with tempfile.TemporaryDirectory() as td:
            out_all = export_campus_ics(
                calendar_data=cal, schedule_data=sched, exams_data=exams, kind="all",
                campus="auto", closed_dates=["2026-08-31"], makeup_dates={"2026-09-05": "2026-08-31"},
                save_dir=td,
            )
            self.assertTrue(out_all["exported"])
            self.assertEqual(out_all["campus"], "白马校区")
            self.assertEqual(out_all["eventCount"], 4)  # 2 节课 + 1 整周课设全天日程 + 1 场考试
            self.assertEqual(out_all["skippedCount"], 2)  # 纯线上课 + 体育待定（课设已导出不再算 skipped）
            raw = Path(out_all["savePath"]).read_bytes()
            self.assertTrue(all(len(ln) <= 75 for ln in raw.split(b"\r\n")))
            txt = raw.decode("utf-8").replace("\r\n ", "")
            # 自动识别白马第1节 08:30 (UTC 00:30) ~ 第3节下课 11:10 (UTC 03:10)，原 8/31 停课调到 9/5
            self.assertIn("DTSTART:20260905T003000Z", txt)
            self.assertIn("DTEND:20260905T031000Z", txt)
            self.assertNotIn("DTSTART:20260831", txt)
            # 备注小字课设导出为第2周周一~周五全天日程
            self.assertIn("DTSTART;VALUE=DATE:20260907", txt)
            self.assertIn("DTEND;VALUE=DATE:20260912", txt)
            self.assertIn("SUMMARY:[实践] 网络工程课程设计", txt)
            # 考试保留考场、座位，绝不泄露准考证号
            self.assertIn("SUMMARY:[考试] 编译原理", txt)
            self.assertIn("LOCATION:50217", txt)
            self.assertNotIn("SECRET999", txt)
            # 空结果不覆写已有文件
            keep_path = Path(td) / "keep.ics"
            keep_path.write_bytes(b"KEEP_OLD")
            empty_res = export_campus_ics(exams_data={"items": []}, kind="exams", save_path=str(keep_path))
            self.assertFalse(empty_res["exported"])
            self.assertEqual(keep_path.read_bytes(), b"KEEP_OLD")

    def test_icard_electricity_and_charges(self) -> None:
        self.assertTrue(_building_matches("9栋", "09栋空调"))
        self.assertFalse(_building_matches("1栋", "11栋空调"))
        self.assertFalse(_building_matches("9栋", "09栋空调", meter="light"))

        # 新庄（度）与淮安（元）两种电表格式
        r_xz = parse_electricity_reading({"code": 200, "map": {"showData": {"信息": "您的房间电量为 27.52 度！"}}})
        self.assertTrue(r_xz["found"])
        self.assertAlmostEqual(r_xz["remainingKwh"], 27.52)

        r_ha = parse_electricity_reading({"code": 200, "map": {"showData": {"信息": "当前余额：27.80元"}}})
        self.assertTrue(r_ha["found"])
        self.assertAlmostEqual(r_ha["remainingFee"], 27.80)

        ords = parse_charge_orders(
            {"code": 200, "orderList": [{"orderid": "O1", "tranamt": 10, "status": 1, "orderDetailList": [{"feeitemid": 509, "tranamt": 10}]}]},
            feeitem_names={"509": "本部公寓洗浴"},
        )
        self.assertEqual(ords["orders"][0]["items"][0]["feeitemName"], "本部公寓洗浴")

    def test_ehall_libseat_sports_sjyr_repair_teacher(self) -> None:
        tc = parse_taskcenter_payload({"resultCode": 0, "result": {"total": 1, "data": [{"taskId": "T1", "title": "请假审批"}]}})
        self.assertEqual(tc["items"][0]["title"], "请假审批")

        evts = parse_calendar_events_payload([{"date": "2026-12-25", "events": [{"schedule": {"id": 1, "title": "组会"}}]}])
        self.assertEqual(evts[0]["title"], "组会")

        mail_unbound = parse_email_summary_payload(
            {"result": "1", "data": {}},
            {"result": "1", "data": []},
            {"result": "0", "reason": "未绑定邮箱！", "data": []},
        )
        self.assertFalse(mail_unbound["bound"])
        self.assertEqual(mail_unbound["unreadCount"], 0)
        self.assertIn("未绑定", mail_unbound["hint"])

        mail_bound = parse_email_summary_payload(
            {"result": "1", "data": {"unreadCount": 2}},
            {"result": "1", "data": [{"id": "m1", "subject": "选课提醒", "sender": "教务处", "isRead": 0}]},
            {"result": "1", "data": []},
            profile_email="u@njfu.edu.cn",
        )
        self.assertTrue(mail_bound["bound"])
        self.assertEqual(mail_bound["unreadCount"], 2)
        self.assertEqual(mail_bound["messages"][0]["subject"], "选课提醒")

        sp = parse_libic_spaces_payload(
            {"ret": 1, "data": [{"name": "8A505", "open": ["07:30", "22:00"], "ts": [{"start": "2026-12-24 14:00", "end": "2026-12-24 16:00"}]}]},
            date="2026-12-24", start_time="09:00", end_time="11:00", only_available=True,
        )
        self.assertEqual(sp["count"], 1)

        self.assertEqual(next_week_dates(datetime.date(2026, 12, 24))[0]["date"], "2026-12-28")
        grid = parse_sports_grid_payload(
            {"code": "1000", "date": [{"ssk": "17:15", "esk": "18:15", "data": [{"sitenum": "10", "status": "1", "setmoneys": "25"}]}]},
            date_str="2026-12-28", only_available=True,
        )
        self.assertEqual(grid["slots"][0]["courts"][0]["venue"], "综合羽毛球馆")
        self.assertEqual(SPORTS_CAMPUS_CONFIG["baima"]["prefix"], "/mj_njfu_bm")
        self.assertFalse(SPORTS_CAMPUS_CONFIG["baima"]["require_password"])
        bm_grid = parse_sports_grid_payload(
            {"code": "1000", "date": [{"ssk": "18:00", "esk": "19:00", "data": [{"sitenum": "10", "status": "1", "setmoneys": "0"}]}]},
            date_str="2026-12-28", campus_label="白马校区",
        )
        self.assertEqual(bm_grid["campus"], "白马校区")
        self.assertEqual(bm_grid["slots"][0]["courts"][0]["venue"], "羽毛球馆")

        self.assertEqual(parse_sjyr_user_detail({"data": {"phone": "13812345678"}})["phone"], "138****5678")
        with self.assertRaises(NjfuError) as zctx:
            parse_leave_table("<div>抱歉，您没有权限访问该页面</div>")
        self.assertEqual(zctx.exception.kind, "access_denied")
        body, hdr = _build_multipart_file("file", "a.jpg", b"\xff\xd8", "image/jpeg")
        self.assertIn("multipart/form-data", hdr)
        self.assertIn(b'filename="a.jpg"', body)
        self.assertEqual(
            parse_teacher_search_payload({"total": 1, "data": [{"title": "张教授", "cnUrl": "http://teacher.njfu.edu.cn/a"}]})["items"][0]["profileUrl"],
            "https://teacher.njfu.edu.cn/a",
        )

    def test_chaoxing_zzdy_pingjia_sjjx_art(self) -> None:
        cx_html = '<div class="course clearfix"><div class="course-cover"><a href="https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=1&clazzid=2&cpi=3"></a></div><span class="course-name" title="计算方法">计算方法</span></div>'
        self.assertEqual(parse_chaoxing_courses_html(cx_html)[0]["name"], "计算方法")
        self.assertTrue(parse_chaoxing_works_html('<li onclick="goTask(this);"><p class="overHidden2">作业1</p><p class="status">未交</p></li>')[0]["pending"])
        self.assertEqual(len(parse_chaoxing_notices_payload({"notices": {"list": [{"title": "通知"}]}})), 1)
        self.assertEqual(parse_zzdy_page({"code": 0, "data": {"total": 1, "records": [{"id": "1"}]}})["total"], 1)

        lv5 = json.dumps([
            {"level": "很符合", "djfz": 0, "weight": 100},
            {"level": "较符合", "djfz": 0, "weight": 80},
            {"level": "一般", "djfz": 0, "weight": 60},
            {"level": "不符合", "djfz": 0, "weight": 40},
            {"level": "极不符合", "djfz": 0, "weight": 20},
        ], ensure_ascii=False)
        lv_yn = json.dumps([{"level": "是", "djfz": 0, "weight": 0}, {"level": "否", "djfz": 0, "weight": 0}], ensure_ascii=False)
        rubric14 = {
            "zbkzf": 100.0,
            "list": (
                [{"zbid": "PRE", "zbmc": "老师是否上课", "pjyq": "老师参与上课请继续评价", "evaltype": 1, "fz": 0.0, "sfbt": 1, "leveljson": lv_yn}]
                + [{"zbid": f"A{i}", "zbmc": f"核心指标{i}", "evaltype": 1, "fz": 10.0, "sfbt": 1, "leveljson": lv5} for i in range(2)]
                + [{"zbid": f"B{i}", "zbmc": f"常规指标{i}", "evaltype": 1, "fz": 8.0, "sfbt": 1, "leveljson": lv5} for i in range(10)]
                + [{"zbid": "SUBJ", "zbmc": "建议或意见", "evaltype": 2, "fz": 0.0, "sfbt": 1, "leveljson": ""}]
            ),
        }
        rules = parse_score_rules([{"qdmc": "90分以上", "fs1": 90, "fs1gz": ">=", "fs2": 100, "fs2gz": "<=", "mebl1": 40, "mebl2": 60, "mebltype1": 0}])
        # 16 门课 40%-60% 换算为 6-9 门；验证不足、达标、超额三种状态
        chk_low = evaluate_score_rules(rules, [95.0] * 5 + [88.0] * 11, 16)[0]
        self.assertEqual((chk_low["minCount"], chk_low["maxCount"], chk_low["satisfied"], chk_low["deficit"]), (6, 9, False, 1))
        chk_ok = evaluate_score_rules(rules, [95.0] * 7 + [88.0] * 9, 16)[0]
        self.assertTrue(chk_ok["satisfied"])
        chk_hi = evaluate_score_rules(rules, [95.0] * 10 + [88.0] * 6, 16)[0]
        self.assertEqual((chk_hi["satisfied"], chk_hi["excess"]), (False, 1))

        # 精确 DP：89.9 严防跨进 90.0（落 89.6），100 防全同（落 98.4），老师是否上课恒锁「是」
        b89 = build_save_jdp_payload(
            course_row={"xspjid": "E1"},
            task_meta={"taskid": "T1", "libid": "L1", "xnxqid": "2026-2027-1"},
            rubric_payload=rubric14,
            target_score=89.9,
            score_rules=rules,
            final_submit_directly=False,
        )
        self.assertAlmostEqual(b89["totalScore"], 89.6)
        self.assertTrue(b89["premiseVerified"])
        self.assertEqual(b89["payload"]["resultList"][0]["dfdj"], "是")
        self.assertEqual(b89["payload"]["task"]["issubmit"], "1")
        self.assertTrue(bool(b89["payload"]["resultList"][-1]["subjectContent"]))

        b100 = build_save_jdp_payload(
            course_row={"xspjid": "E2"},
            task_meta={"taskid": "T1", "libid": "L1", "xnxqid": "2026-2027-1"},
            rubric_payload=rubric14,
            target_score=100.0,
            avoid_identical=True,
            score_rules=rules,
            final_submit_directly=True,
        )
        self.assertAlmostEqual(b100["totalScore"], 98.4)
        self.assertEqual(b100["payload"]["task"]["issubmit"], "0")

        b55 = build_save_jdp_payload(
            course_row={"xspjid": "E3"},
            task_meta={"taskid": "T1", "libid": "L1", "xnxqid": "2026-2027-1"},
            rubric_payload=rubric14,
            target_score=55.0,
            score_rules=rules,
        )
        self.assertLess(b55["totalScore"], 60.0)
        self.assertTrue(bool(b55["payload"]["task"]["dfyy"]))

        # 前提题找不到肯定项时必须中止报错，绝不误填「否」
        bad_rubric = {
            "zbkzf": 100.0,
            "list": [
                {"zbid": "PRE", "zbmc": "老师是否上课", "evaltype": 1, "fz": 0.0, "sfbt": 1, "leveljson": json.dumps([{"level": "否", "djfz": 0, "weight": 0}], ensure_ascii=False)},
                {"zbid": "A1", "zbmc": "指标", "evaltype": 1, "fz": 100.0, "sfbt": 1, "leveljson": lv5},
            ],
        }
        with self.assertRaises(SchemaChangedError):
            build_save_jdp_payload(course_row={"xspjid": "E4"}, task_meta={"taskid": "T1"}, rubric_payload=bad_rubric, target_score=95.0)

        self.assertEqual(parse_kyxl_grid_html("<table><tr><th>项目</th><th>状态</th></tr><tr><td>林木AI</td><td>立项</td></tr></table>")[0]["项目"], "林木AI")
        self.assertEqual(parse_xkjs_list_html('<table><tbody><tr><td>1</td><td><a href="/js/n/1">竞赛通知</a></td><td>2026-10-15</td></tr></tbody></table>')[0]["date"], "2026-10-15")
        self.assertEqual(parse_art_event_item({"id": 8, "theme": "牡丹亭"})["eventId"], 8)
        avail = parse_art_seat_availability(
            {"activity": {"room": {"capacity": 500}}, "myAttendees": [{"seat": {"id": 9, "name": "A1-09"}}]},
            {"seatLimit": 2, "others": {"1": [{"id": 10}]}},
        )
        self.assertEqual(avail["availableCount"], 498)


if __name__ == "__main__":
    unittest.main()
