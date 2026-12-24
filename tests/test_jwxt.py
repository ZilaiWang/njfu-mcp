"""强智教务解析器、敏感字段脱敏与只读路径安全校验测试。"""

from __future__ import annotations

import datetime
import unittest

from njfu_mcp.adapters.jwxt import (
    JwxtAdapter,
    format_schedule_text,
    parse_academic_warning_main_html,
    parse_audit_compare_index_html,
    parse_calendar_html,
    parse_certificates_html,
    parse_classroom_grid,
    parse_datalist_table,
    parse_exam_affair_html,
    parse_exact_period,
    parse_modules_html,
    parse_plan_completion_html,
    parse_profile_html,
    parse_schedule_extras_html,
    parse_schedule_html,
    parse_study_audit_html,
    parse_timetable_grid,
    parse_weeks,
    validate_safe_jwxt_path,
)
from njfu_mcp.errors import InvalidArgumentError, RateLimitedError, SchemaChangedError
from njfu_mcp.http_client import HttpResponse


class TestJwxtParsers(unittest.TestCase):
    def test_parse_weeks_variants(self) -> None:
        self.assertEqual(parse_weeks("6(周)"), [6])
        self.assertEqual(parse_weeks("1-4(周)"), [1, 2, 3, 4])
        self.assertEqual(parse_weeks("1-7(单周)"), [1, 3, 5, 7])
        self.assertEqual(parse_weeks("2-8(双周)"), [2, 4, 6, 8])
        self.assertEqual(parse_weeks("1-3,5,7-8(周)"), [1, 2, 3, 5, 7, 8])

    def test_parse_schedule_merges_adjacent_slots_and_splits_multi_course(self) -> None:
        html = """
        <table>
          <tr><th>节次</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th></tr>
          <tr>
            <th>第一大节 01-02</th>
            <td><div class="kbcontent">高等数学<br><font title="老师">张老师</font><br><font title="周次(节次)">1-16(周)</font><br><font title="教室">教五楼201</font></div></td>
            <td></td><td></td><td></td><td></td><td></td><td></td>
          </tr>
          <tr>
            <th>第二大节 03-04</th>
            <td><div class="kbcontent">高等数学<br><font title="老师">张老师</font><br><font title="周次(节次)">1-16(周)</font><br><font title="教室">教五楼201</font>
            ---------------------<br>大学物理实验<br><font title="老师">李老师</font><br><font title="周次(节次)">2-10(双周)</font><br><font title="教室">实验楼A102</font></div></td>
            <td></td><td></td><td></td><td></td><td></td><td></td>
          </tr>
        </table>
        """
        courses = parse_schedule_html(html)
        self.assertEqual(len(courses), 2)
        math_course = next(c for c in courses if c["courseName"] == "高等数学")
        self.assertEqual(math_course["classPeriod"], "01-04")
        self.assertEqual(math_course["weekday"], 1)
        self.assertEqual(math_course["classroom"], "教五楼201")
        phys_course = next(c for c in courses if c["courseName"] == "大学物理实验")
        self.assertEqual(phys_course["classPeriod"], "03-04")
        self.assertEqual(phys_course["classWeek"], [2, 4, 6, 8, 10])

        txt = format_schedule_text(courses, [2])
        self.assertIn("高等数学", txt)
        self.assertIn("01-04", txt)

    def test_parse_schedule_missing_grid_raises_schema_changed(self) -> None:
        with self.assertRaises(SchemaChangedError):
            parse_schedule_html("<html><body>空白改版页</body></html>")

    def test_parse_datalist_handles_normal_and_empty_and_missing(self) -> None:
        html_ok = """
        <table id="dataList">
          <tr><th>开课学期</th><th>课程名称</th><th>成绩</th><th>学分</th></tr>
          <tr><td>2026-2027-1</td><td>线性代数</td><td>92</td><td>3.0</td></tr>
        </table>
        """
        cols, items = parse_datalist_table(html_ok)
        self.assertEqual(cols, ["开课学期", "课程名称", "成绩", "学分"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["成绩"], "92")

        html_empty = '<table id="dataList"><tr><th>课程名称</th></tr><tr><td>未查询到数据</td></tr></table>'
        _, empty_items = parse_datalist_table(html_empty)
        self.assertEqual(empty_items, [])

        with self.assertRaises(SchemaChangedError):
            parse_datalist_table("<html><body>没有 dataList</body></html>")

    def test_parse_profile_masks_sensitive_fields(self) -> None:
        html = """
        <table id="xjkpTable">
          <tr><td>姓名</td><td>&nbsp;张三</td><td>学号</td><td>&nbsp;20250001</td></tr>
          <tr><td>院系：信息科学技术学院</td><td>专业：计算机科学与技术</td></tr>
          <tr><td>身份证号</td><td>&nbsp;320102200501011234</td><td>手机号码</td><td>&nbsp;13800138000</td></tr>
          <tr><td>家庭地址</td><td>&nbsp;江苏省南京市玄武区龙蟠路159号</td><td>邮箱</td><td>&nbsp;student@njfu.edu.cn</td></tr>
        </table>
        """
        prof = parse_profile_html(html)
        self.assertEqual(prof["姓名"], "张三")
        self.assertEqual(prof["院系"], "信息科学技术学院")
        self.assertNotIn("20050101", prof["身份证号"])
        self.assertIn("****", prof["身份证号"])
        self.assertEqual(prof["手机号码"], "138****8000")
        self.assertNotIn("龙蟠路", prof["家庭地址"])

    def test_parse_classroom_grid(self) -> None:
        tds = ["<td>教五101</td>"] + ["<td>高数</td>" if i == 0 else "<td></td>" for i in range(35)]
        html = f"<table><tr>{''.join(tds)}</tr></table>"
        rooms = parse_classroom_grid(html)
        self.assertEqual(len(rooms), 1)
        self.assertEqual(rooms[0]["classroom"], "教五101")
        self.assertEqual(rooms[0]["freeSlots"], 34)
        self.assertEqual(rooms[0]["busy"][0]["day"], 1)
        self.assertEqual(rooms[0]["busy"][0]["slot"], "0102")

    def test_parse_schedule_handles_nested_item_box_divs_and_exact_periods(self) -> None:
        # 回归测试：南林真实课表 HTML 内嵌 item-box，且 Python 等 3 节连排课跨两行应精确解析为 01-03 而非 01-04
        html = """
        <table>
          <tr><th></th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th></tr>
          <tr>
            <th>第一大节</th>
            <td>
              <div class="kbcontent"><div class='item-box'><img src='/x'/></div><font>Python程序语言</font><br/><font title='教师'>陈老师</font><br/><font title='周次(节次)'>1-16(周)[01-02-03节]</font><br/><font title='教室'>教五201</font></div>
            </td>
            <td></td><td></td><td></td><td></td><td></td><td></td>
          </tr>
          <tr>
            <th>第二大节</th>
            <td>
              <div class="kbcontent"><div class='item-box'><img src='/x'/></div><font>Python程序语言</font><br/><font title='教师'>陈老师</font><br/><font title='周次(节次)'>1-16(周)[01-02-03节]</font><br/><font title='教室'>教五201</font></div>
            </td>
            <td></td><td></td><td></td><td></td><td></td><td></td>
          </tr>
          <tr>
            <th>第三大节</th>
            <td>
              <div class="kbcontent"><font>体育(5)</font><br/>(羽毛球1)<br/><font title='教师'>林老师</font><br/><font title='周次(节次)'>1-5,10-12(周)[05-06节]</font></div>
            </td>
            <td></td><td></td><td></td><td></td><td></td><td></td>
          </tr>
        </table>
        """
        self.assertEqual(parse_exact_period("1-16(周)[01-02-03节]"), "01-03")
        self.assertEqual(parse_exact_period("13-14(周)[05-06-07-08节]"), "05-08")
        courses = parse_schedule_html(html)
        self.assertEqual(len(courses), 2)
        py = next(c for c in courses if "Python" in c["courseName"])
        self.assertEqual(py["classPeriod"], "01-03")
        self.assertEqual(py["classroom"], "教五201")
        pe = next(c for c in courses if "体育" in c["courseName"])
        self.assertEqual(pe["courseName"], "体育(5) (羽毛球1)")
        self.assertEqual(pe["classPeriod"], "05-06")

    def test_parse_calendar_plan_completion_grid_and_certificates(self) -> None:
        cal_html = """
        <select><option selected>2026-2027-1</option></select>
        <table id="kbtable">
          <tr><th>周</th><th>一</th><th>二</th><th>三</th><th>四</th><th>五</th><th>六</th><th>日</th><th>备注</th></tr>
          <tr><td>1</td><td title='2026年08月31'>31</td><td title='2026年09月01'>01</td><td title='2026年09月02'>02</td><td title='2026年09月03'>03</td><td title='2026年09月04'>04</td><td title='2026年09月05'>05</td><td title='2026年09月06'>06</td><td>开学</td></tr>
        </table>
        """
        cal = parse_calendar_html(cal_html, today=datetime.date(2026, 9, 2))
        self.assertEqual(cal["semester"], "2026-2027-1")
        self.assertEqual(cal["termStartDate"], "2026-08-31")
        self.assertEqual(cal["currentWeek"], 1)

        comp_html = """
        <table id="dataList">
          <tr><td>通识教育课 (应修 31 / 已修 17.5)</td><td></td><td>2201003</td><td>就业指导</td><td></td><td>通识教育课</td><td>必修</td><td>0.5</td><td>8</td></tr>
          <tr><td></td><td>2101004</td><td>体育(4)</td><td>已修( 81 )</td><td>通识教育课</td><td>必修</td><td>1</td><td>32</td></tr>
        </table>
        """
        comp = parse_plan_completion_html(comp_html)
        self.assertEqual(comp["categoryCount"], 1)
        self.assertEqual(comp["totalCourses"], 2)
        self.assertEqual(comp["completedCourses"], 1)
        self.assertEqual(comp["categories"][0]["requiredCredits"], 31.0)

        # 37 列班级课表（含第 37 列实践课备注）
        tds37 = ["<td>20250101</td>"] + ["<td>计算机网络</td>" if i == 0 else "<td></td>" for i in range(35)] + ["<td>课程设计 18周</td>"]
        grid = parse_timetable_grid(f"<table><tr>{''.join(tds37)}</tr></table>", entity_label="班级")
        self.assertEqual(len(grid), 1)
        self.assertEqual(grid[0]["name"], "20250101")
        self.assertEqual(grid[0]["remark"], "课程设计 18周")

        cert_html = """
        <table>
          <tr><td>1</td><td>中文成绩单</td><td>2026-12-09</td><td></td><td></td>
              <td><a onclick="JsMod('/jsxsd/kxzm/kxzmView?generationid=ABC',1000,750)">预览</a>
                  <a onclick="operate('/kxzm/kxzmDownload?generationid=ABC')">下载</a></td></tr>
        </table>
        """
        certs = parse_certificates_html(cert_html, mode="history")
        self.assertEqual(len(certs), 1)
        self.assertEqual(certs[0]["type"], "中文成绩单")
        self.assertEqual(certs[0]["downloadPath"], "/jsxsd/kxzm/kxzmDownload?generationid=ABC")

    def test_parse_modules(self) -> None:
        html = """
        <li onclick="checkPerson(this,'学期理论课表','NEW_XSD_PYGL','CODE1','/xskb/xskb_list.do')"></li>
        <a href="/kscj/cjcx_query">课程成绩查询</a>
        <a href="/Logon.do?method=logout">退出</a>
        <a href="https://evil.example.com/x">外链</a>
        """
        mods = parse_modules_html(html)
        self.assertEqual(len(mods), 2)
        self.assertEqual(mods[0]["path"], "/jsxsd/xskb/xskb_list.do")
        self.assertEqual(mods[0]["group"], "NEW_XSD_PYGL")

    def test_validate_safe_jwxt_path_blocks_writes_and_traversal(self) -> None:
        self.assertEqual(validate_safe_jwxt_path("/jsxsd/kscj/cjcx_query"), "/jsxsd/kscj/cjcx_query")
        bad_paths = [
            "http://evil.com/x",
            "//evil.com/x",
            "relative/path",
            "/kscj/cjcx_query",
            "/jsxsd/kscj/../secret",
            "/jsxsd/kscj/a b",
            "/jsxsd/xsxk/xsxk_index",
            "/jsxsd/xk/LoginToXk?method=exit",
            "/jsxsd/xspj/xspj_list",
            "/jsxsd/grsz/grsz_xgmm",
            "/jsxsd/grsz/grsz_xggrxx.do",
            "/jsxsd/zxwd/zxwd_opt",
            "/jsxsd/Logon.do?method=logout",
            "/jsxsd/kscj/submitForm",
        ]
        for bad in bad_paths:
            with self.assertRaises(InvalidArgumentError, msg=bad):
                validate_safe_jwxt_path(bad)

    def test_parse_study_audit_html_and_compare_index(self) -> None:
        audit_html = """
        <table><tr><td>2024 计算机科学与技术 &nbsp;专业修读情况审核报告</td></tr></table>
        <table class="layui-table">
          <tr><th>课程属性</th><!-- <th>要求学分</th> --><th>应修学分</th><th>已修学分</th><th>正修读学分</th><!-- <th>还需学分</th> --></tr>
          <tr><td>必修</td><!-- <td>0</td> --><td>0.0</td><td>90.5</td><td>17.5</td></tr>
          <tr><td>总计</td><td>0.0</td><td>118.0</td><td>42.0</td></tr>
        </table>
        <table class="layui-table">
          <tr><th>课程编号</th><th>课程名称</th><th>学分</th><th>课程类别</th><th>课程属性</th><th>总成绩</th><th>备注</th></tr>
          <tr><td colspan="7">必修</td></tr>
          <tr><td>0801142</td><td>数据结构</td><td>3.5</td><td>专业基础课</td><td>必修</td><td>92</td><td>&nbsp;</td></tr>
          <tr><td>&nbsp;</td><td>&nbsp;</td><td>&nbsp;</td><td>&nbsp;</td><td>&nbsp;</td><td>&nbsp;</td><td>&nbsp;</td></tr>
        </table>
        """
        parsed = parse_study_audit_html(audit_html)
        self.assertIn("计算机科学与技术", parsed["reportTitle"])
        self.assertEqual(parsed["summaryColumns"], ["课程属性", "应修学分", "已修学分", "正修读学分"])
        self.assertEqual(parsed["summaryCount"], 2)
        self.assertEqual(parsed["summary"][0]["已修学分"], "90.5")
        self.assertEqual(parsed["summary"][0]["正修读学分"], "17.5")
        self.assertEqual(parsed["courseCount"], 1)
        self.assertEqual(parsed["courses"][0]["课程名称"], "数据结构")
        self.assertEqual(parsed["courses"][0]["分组"], "必修")

        idx_html = """
        <form id="Form1">
          <td>修读方案：</td><td>2024 计算机科学与技术</td>
          <input type="hidden" name="ndzydm" value="PLAN_ID_1"/>
        </form>
        <form id="Form2">
          <select id="nj" name="nj"><option value="">-请选择-</option><option value="2025">2025</option><option value="2024">2024</option></select>
          <select id="yxdm" name="yxdm"><option value="">-请选择-</option><option value="08">信息科学技术学院、人工智能学院</option></select>
        </form>
        """
        meta = parse_audit_compare_index_html(idx_html)
        self.assertEqual(meta["ownMajorId"], "PLAN_ID_1")
        self.assertEqual(meta["ownPlan"], "2024 计算机科学与技术")
        self.assertEqual(meta["grades"], ["2025", "2024"])
        self.assertEqual(meta["colleges"], [{"code": "08", "name": "信息科学技术学院、人工智能学院"}])

    def test_gbk_response_and_jwxt_rate_limit_logout_detection(self) -> None:
        gbk_body = (
            "<script language='javascript'>alert('温馨提示：由于您访问系统过于频繁，已被注销登录，请正常使用，勿频繁点击！');"
            "top.location.href='https://uia.njfu.edu.cn/authserver/logout?service=https%3A%2F%2Fjwxt.njfu.edu.cn%2Fjsxsd'</script>"
        ).encode("gbk")
        resp = HttpResponse(
            status=200,
            url="https://jwxt.njfu.edu.cn/jsxsd/xsks/xsksap_list",
            headers={"content-type": "text/html;charset=GBK"},
            body=gbk_body,
        )
        self.assertIn("访问系统过于频繁", resp.text)

        import http.cookiejar
        from pathlib import Path
        import tempfile
        from unittest import mock
        from njfu_mcp.auth import UiaAuthManager
        from njfu_mcp.config import get_paths

        with tempfile.TemporaryDirectory() as td:
            jw = JwxtAdapter(UiaAuthManager(get_paths(Path(td))))
            jar = http.cookiejar.CookieJar()
            with mock.patch.object(jw, "request_raw", return_value=resp):
                with self.assertRaises(RateLimitedError) as ctx:
                    jw._raw_request(jar, "/jsxsd/xsks/xsksap_list", method="POST", form_data={})
            self.assertFalse(ctx.exception.retryable)
            self.assertIn("过于频繁", ctx.exception.message)

    def test_schedule_extras_academic_warning_and_exam_affairs_parsers(self) -> None:
        kb_html = """
        <table id="timetable">
          <tr><td>备注:</td><td colspan="7">网络工程与组网课程设计 张三 18周;</td></tr>
        </table>
        <table id="dataTables">
          <tr><td colspan="9">无课表课程</td></tr>
          <tr><td>序号</td><td>上课班级</td><td>课程编号</td><td>课程名称</td><td>授课教师</td><td>排课人数</td><td>选课人数</td><td>课程性质</td><td>课程属性</td></tr>
          <tr><td>1</td><td>24508015班</td><td>S0801065</td><td>网络工程与组网课程设计</td><td>张三</td><td>25</td><td>28</td><td>集中实践课</td><td>必修</td></tr>
        </table>
        <table id="dataTables2">
          <tr><td colspan="9">有课表课程</td></tr>
          <tr><td>序号</td><td>上课班级</td><td>课程编号</td><td>课程名称</td><td>授课教师</td><td>排课人数</td><td>选课人数</td><td>课程性质</td><td>课程属性</td></tr>
          <tr><td>1</td><td>24508015班</td><td>0801145</td><td>计算机网络</td><td>李四</td><td>95</td><td>94</td><td>专业基础课</td><td>必修</td></tr>
        </table>
        """
        extras = parse_schedule_extras_html(kb_html)
        self.assertEqual(extras["remarks"], ["网络工程与组网课程设计 张三 18周;"])
        self.assertEqual(len(extras["unscheduledCourses"]), 1)
        self.assertEqual(extras["unscheduledCourses"][0]["课程名称"], "网络工程与组网课程设计")
        self.assertEqual(len(extras["courseRoster"]), 1)
        txt = format_schedule_text([], None, unscheduled=extras["unscheduledCourses"], remarks=extras["remarks"])
        self.assertIn("未排课 / 集中实践课程", txt)
        self.assertIn("网络工程与组网课程设计", txt)

        # 学业预警：无预警 & 有预警
        clean_main = '<div id="light"><p><b>学业预警结果通知</b></p><p></p></div><script>function ckyjxx(xjyj04id){}</script>'
        w0 = parse_academic_warning_main_html(clean_main)
        self.assertFalse(w0["hasWarning"])
        self.assertEqual(w0["warningIds"], [])

        warn_main = '<div id="light"><p><b>学业预警结果通知</b></p><p>您有1门预警课程</p></div><a onclick="ckyjxx(\'YJ2026001\')">查看</a>'
        w1 = parse_academic_warning_main_html(warn_main)
        self.assertTrue(w1["hasWarning"])
        self.assertEqual(w1["warningIds"], ["YJ2026001"])

        # 考试事务：重修页面（含报名时间窗口与数据表）& 补考未开放页
        retake_html = """
        <div>可报课程列表 [ 报名时间 2026-11-06 12:00:00 至 2026-12-08 17:00:00 ]</div>
        <table><tr><th>序号</th><th>课程名称</th><th>是否报名</th></tr><tr><td>1</td><td>高等数学A(1)</td><td>是</td></tr></table>
        """
        rt = parse_exam_affair_html(retake_html, kind="retake")
        self.assertTrue(rt["open"])
        self.assertIn("2026-11-06", rt["window"])
        self.assertEqual(rt["count"], 1)
        self.assertEqual(rt["items"][0]["课程名称"], "高等数学A(1)")

        makeup_closed = "<div>补考报名 当前不在报名时间范围内或未启用报名！</div>"
        mk = parse_exam_affair_html(makeup_closed, kind="makeup")
        self.assertFalse(mk["open"])
        self.assertEqual(mk["count"], 0)


if __name__ == "__main__":
    unittest.main()
