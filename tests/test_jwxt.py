"""强智教务解析器、敏感字段脱敏与只读路径安全校验测试。"""

from __future__ import annotations

import datetime
import unittest

from njfu_mcp.adapters.jwxt import (
    format_schedule_text,
    parse_calendar_html,
    parse_certificates_html,
    parse_classroom_grid,
    parse_datalist_table,
    parse_exact_period,
    parse_modules_html,
    parse_plan_completion_html,
    parse_profile_html,
    parse_schedule_html,
    parse_timetable_grid,
    parse_weeks,
    validate_safe_jwxt_path,
)
from njfu_mcp.errors import InvalidArgumentError, SchemaChangedError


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


if __name__ == "__main__":
    unittest.main()
