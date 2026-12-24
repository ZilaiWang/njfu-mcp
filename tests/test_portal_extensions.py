"""新增 6 项校园集成（教师主页、研修间、新庄羽毛球、青林实践、一站式报修、门户任务与日程）全离线单元测试。"""

from __future__ import annotations

import datetime
import gzip
import json
import unittest

from njfu_mcp.adapters.art import parse_art_event_item, parse_art_seat_availability
from njfu_mcp.adapters.chaoxing import (
    parse_chaoxing_courses_html,
    parse_chaoxing_notices_payload,
    parse_chaoxing_works_html,
)
from njfu_mcp.adapters.ehall import (
    parse_calendar_categories_payload,
    parse_calendar_events_payload,
    parse_taskcenter_payload,
)
from njfu_mcp.adapters.icard import (
    _building_matches,
    parse_charge_orders,
    parse_electricity_reading,
)
from njfu_mcp.adapters.libseat import parse_libic_spaces_payload
from njfu_mcp.adapters.pay import open_pay_v2_response, seal_pay_v2_request, verify_pay_pubkey
from njfu_mcp.adapters.pingjia import build_save_jdp_payload, parse_rubric_tree
from njfu_mcp.adapters.repair import _build_multipart_file
from njfu_mcp.adapters.sjjx import parse_kyxl_grid_html, parse_xkjs_list_html
from njfu_mcp.adapters.sjyr import (
    parse_sjyr_activity_detail,
    parse_sjyr_activity_item,
    parse_sjyr_user_detail,
)
from njfu_mcp.adapters.sports import (
    next_week_dates,
    parse_sports_grid_payload,
    parse_sports_messages_payload,
    parse_sports_reservations_payload,
)
from njfu_mcp.adapters.teacher import (
    TeacherAdapter,
    parse_teacher_profile_html,
    parse_teacher_search_payload,
)
from njfu_mcp.adapters.zzdy import parse_zzdy_page
from njfu_mcp.errors import InvalidArgumentError, SchemaChangedError, redact_secrets
from njfu_mcp.http_client import HttpResponse
from njfu_mcp.smcrypto import hmac_sm3, sm2_encrypt_c1c3c2, sm3_hash, sm4_cbc_decrypt, sm4_cbc_encrypt


class TestTeacherAdapter(unittest.TestCase):
    def test_parse_search_and_profile(self) -> None:
        raw = {
            "total": 2,
            "data": [
                {
                    "title": "张教授",
                    "career": "教授",
                    "degree": "博士",
                    "department": "信息科学技术学院",
                    "organization": "计算机系",
                    "post": "副院长",
                    "exField6": "0812计算机科学与技术",
                    "visitCount": 321,
                    "cnUrl": "http://teacher.njfu.edu.cn/it/zjs/main.htm",
                }
            ],
        }
        parsed = parse_teacher_search_payload(raw)
        self.assertEqual(parsed["total"], 2)
        self.assertEqual(parsed["count"], 1)
        self.assertEqual(parsed["items"][0]["profileUrl"], "https://teacher.njfu.edu.cn/it/zjs/main.htm")
        self.assertEqual(parsed["items"][0]["title"], "教授")

        html = """
        <html><body>
        <div>最新更新</div>
        <div class="wzbox">张教授</div>
        <div>所在单位：信息科学技术学院</div>
        <div>招生专业：计算机科学与技术</div>
        <div>电子邮件：zjs@njfu.edu.cn</div>
        <div>最后更新时间：2026-10-01</div>
        <div>研究方向：人工智能与机器学习。</div>
        <div>总访问量</div>
        </body></html>
        """
        prof = parse_teacher_profile_html(html, profile_url="https://teacher.njfu.edu.cn/it/zjs/main.htm")
        self.assertEqual(prof["name"], "张教授")
        self.assertEqual(prof["department"], "信息科学技术学院")
        self.assertEqual(prof["email"], "zjs@njfu.edu.cn")
        self.assertIn("人工智能", prof["content"])
        self.assertNotIn("总访问量", prof["content"])

    def test_reject_external_profile_url(self) -> None:
        ta = TeacherAdapter()
        with self.assertRaises(InvalidArgumentError):
            ta.search_teachers(profile_url="https://evil.example.com/teacher")


class TestLibicSpaces(unittest.TestCase):
    def test_parse_study_rooms_and_time_filter(self) -> None:
        payload = {
            "ret": 1,
            "data": [
                {
                    "name": "8A505（6人）",
                    "kindName": "研修间",
                    "labName": "5F-研修间",
                    "minUser": 4,
                    "maxUser": 8,
                    "min": 60,
                    "max": 240,
                    "open": ["07:30", "22:00"],
                    "ts": [{"start": "2026-12-24 14:30", "end": "2026-12-24 18:00"}],
                },
                {
                    "name": "8A506（6人）",
                    "kindName": "研修间",
                    "labName": "5F-研修间",
                    "minUser": 4,
                    "maxUser": 8,
                    "min": 60,
                    "max": 240,
                    "open": ["07:30", "22:00"],
                    "ts": [{"start": "2026-12-24 07:30", "end": "2026-12-24 22:00"}],
                },
            ],
        }
        all_spaces = parse_libic_spaces_payload(payload, date="2026-12-24")
        self.assertEqual(all_spaces["count"], 2)
        self.assertTrue(all_spaces["spaces"][0]["available"])
        self.assertFalse(all_spaces["spaces"][1]["available"])

        only_avail = parse_libic_spaces_payload(
            payload,
            date="2026-12-24",
            start_time="09:00",
            end_time="11:00",
            only_available=True,
        )
        self.assertEqual(only_avail["count"], 1)
        self.assertEqual(only_avail["spaces"][0]["name"], "8A505（6人）")


class TestSportsAdapter(unittest.TestCase):
    def test_next_week_dates_and_parsers(self) -> None:
        # 2026-12-24 is Thursday -> next Monday is 2026-12-28
        dates = next_week_dates(datetime.date(2026, 12, 24))
        self.assertEqual(len(dates), 7)
        self.assertEqual(dates[0], {"date": "2026-12-28", "weekday": "星期一"})
        self.assertEqual(dates[-1], {"date": "2027-01-03", "weekday": "星期日"})

        grid_payload = {
            "code": "1000",
            "date": [
                {
                    "ssk": "17:15",
                    "esk": "18:15",
                    "data": [
                        {"sitenum": "1", "status": "0", "tname": "已预订", "cgid": "V1", "siteid": "S1", "id": "101", "setmoneys": "20"},
                        {"sitenum": "10", "status": "1", "tname": "", "cgid": "V1", "siteid": "S10", "id": "110", "setmoneys": "25"},
                    ],
                }
            ],
        }
        grid = parse_sports_grid_payload(grid_payload, date_str="2026-12-28", only_available=True)
        self.assertEqual(grid["availableCourtSlots"], 1)
        self.assertEqual(grid["slots"][0]["courts"][0]["venue"], "综合羽毛球馆")
        self.assertEqual(grid["slots"][0]["courts"][0]["courtNo"], "10")

        res_payload = {
            "code": "1000",
            "data": [
                {"id": "R1", "cdbh": "3", "yydate": "2026-12-28", "sdatetime": "17:15", "edatetime": "18:15", "yyjg": "20", "yyuse": "0"},
                {"id": "R2", "cdbh": "12", "yydate": "2026-12-29", "sdatetime": "18:15", "edatetime": "19:15", "yyjg": "25", "yyuse": "9"},
            ],
        }
        recs = parse_sports_reservations_payload(res_payload)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["venue"], "羽毛球馆")
        self.assertTrue(recs[0]["cancelable"])
        self.assertEqual(recs[1]["venue"], "综合羽毛球馆")
        self.assertEqual(recs[1]["useStatus"], "已取消")
        self.assertFalse(recs[1]["cancelable"])

        msgs = parse_sports_messages_payload({"code": "1000", "data": [{"title": "T1", "content": "C1", "createdate": "2026-12-20"}]})
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["title"], "T1")


class TestSjyrAndRepairAndEhall(unittest.TestCase):
    def test_sjyr_parsers_mask_phone(self) -> None:
        u = parse_sjyr_user_detail(
            {
                "data": {
                    "studentNo": "20260001",
                    "name": "测试同学",
                    "phone": "13812345678",
                    "collegeName": "信息学院",
                    "currentCampusName": "新庄校区",
                },
                "roles": ["student"],
            }
        )
        self.assertEqual(u["phone"], "138****5678")
        self.assertEqual(u["campus"], "新庄校区")

        item = parse_sjyr_activity_item({"id": 1167, "activityName": "志愿活动", "activityCategoryName": "志愿服务类", "status": 4, "statusName": "报名中"})
        self.assertEqual(item["activityId"], 1167)
        self.assertEqual(item["category"], "志愿服务类")

        det = parse_sjyr_activity_detail({"id": 1167, "activityName": "志愿活动", "activityInformation": "<p>说明<b>内容</b></p>", "canRegister": True})
        self.assertEqual(det["information"], "说明 内容")
        self.assertTrue(det["canRegister"])

    def test_repair_multipart_builder(self) -> None:
        body, header = _build_multipart_file("file", "broken.jpg", b"\xff\xd8\xff", "image/jpeg")
        self.assertIn("multipart/form-data; boundary=", header)
        self.assertIn(b'filename="broken.jpg"', body)
        self.assertIn(b"\xff\xd8\xff", body)

    def test_ehall_taskcenter_and_schedule_parsers(self) -> None:
        tc = parse_taskcenter_payload(
            {
                "resultCode": 0,
                "result": {
                    "total": 1,
                    "data": [
                        {
                            "taskId": "T99",
                            "title": "请假审批",
                            "appName": "智慧学工",
                            "startUserName": "测试",
                            "statusName": "待审批",
                            "createTime": "2026-12-24 10:00",
                        }
                    ],
                },
            }
        )
        self.assertEqual(tc["total"], 1)
        self.assertEqual(tc["items"][0]["title"], "请假审批")

        evts = parse_calendar_events_payload(
            [
                {
                    "date": "2026-12-25",
                    "events": [
                        {
                            "schedule": {
                                "id": 42,
                                "title": "组会",
                                "location": "教五楼501",
                                "startDate": "2026-12-25 14:00",
                                "endDate": "2026-12-25 15:30",
                                "cateGory": {"name": "个人日程"},
                            }
                        }
                    ],
                }
            ]
        )
        self.assertEqual(len(evts), 1)
        self.assertEqual(evts[0]["title"], "组会")
        self.assertEqual(evts[0]["category"], "个人日程")

        cats = parse_calendar_categories_payload(
            {"result": {"data": [{"id": 0, "name": "个人日程", "teamCategoryVOS": [{"calendarCateId": 1, "calendarCateName": "默认", "allowEdit": 1}]}]}}
        )
        self.assertEqual(cats[0]["categories"][0]["name"], "默认")

        with self.assertRaises(SchemaChangedError):
            parse_taskcenter_payload({"bad": True})

    def test_new_secret_patterns_redacted(self) -> None:
        raw = "choosoft=abcdef123456; logintoken=xyz987654; use_token=tok112233"
        red = redact_secrets(raw)
        self.assertNotIn("abcdef123456", red)
        self.assertNotIn("xyz987654", red)
        self.assertNotIn("tok112233", red)

    def test_icard_electricity_and_charge_parsers(self) -> None:
        self.assertTrue(_building_matches("9栋", "学生公寓9幢"))
        self.assertTrue(_building_matches("9栋", "09栋空调"))
        self.assertTrue(_building_matches("9栋", "九栋照明"))
        self.assertFalse(_building_matches("1栋", "11栋空调"))
        self.assertFalse(_building_matches("9栋", "09栋空调", meter="light"))
        self.assertTrue(_building_matches("9栋", "09栋空调", meter="ac"))

        r1 = parse_electricity_reading(
            {
                "code": 200,
                "map": {
                    "showData": {"信息": "房间号:9301，剩余电量10.94度"},
                    "data": {"areaName": "主校区", "buildingName": "学生公寓9幢", "room": "9301"},
                },
            }
        )
        self.assertTrue(r1["found"])
        self.assertAlmostEqual(r1["remainingKwh"], 10.94)
        self.assertEqual(r1["meterInfo"]["room"], "9301")

        r1b = parse_electricity_reading({"code": 200, "map": {"showData": {"信息": "您的房间电量为 27.52 度！"}}})
        self.assertTrue(r1b["found"])
        self.assertAlmostEqual(r1b["remainingKwh"], 27.52)

        r1c = parse_electricity_reading({"code": 200, "map": {"showData": {"信息": "当前余额：27.80元"}}})
        self.assertTrue(r1c["found"])
        self.assertIsNone(r1c["remainingKwh"])
        self.assertAlmostEqual(r1c["remainingFee"], 27.80)

        r2 = parse_electricity_reading(
            {"code": 200, "map": {"tipinfo": "无法获取房间信息", "feeFlag": 0, "dataType": "IEC"}}
        )
        self.assertFalse(r2["found"])
        self.assertEqual(r2["tip"], "无法获取房间信息")

        ords = parse_charge_orders(
            {
                "code": 200,
                "orderList": [
                    {
                        "orderid": "ORD123",
                        "tranamt": 10,
                        "actulamt": 10,
                        "status": 1,
                        "commitdate": "2026-12-23 12:13:37",
                        "successdate": "2026-12-23 12:13:44",
                        "source": "app",
                        "orderDetailList": [{"feeitemid": 509, "tranamt": 10}],
                    }
                ],
            },
            feeitem_names={"509": "本部公寓洗浴"},
        )
        self.assertEqual(ords["count"], 1)
        self.assertEqual(ords["orders"][0]["status"], "已完成")
        self.assertEqual(ords["orders"][0]["items"][0]["feeitemName"], "本部公寓洗浴")


class TestBatch3Integrations(unittest.TestCase):
    def test_smcrypto_and_pay_v2_envelope(self) -> None:
        # GM/T 0004-2012 SM3 官方标准向量
        self.assertEqual(
            sm3_hash(b"abc").hex(),
            "66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0",
        )
        key = bytes.fromhex("0123456789abcdeffedcba9876543210")
        iv = bytes.fromhex("00112233445566778899aabbccddeeff")
        pt = b'{"code":200,"data":[]}'
        ct = sm4_cbc_encrypt(pt, key, iv)
        self.assertEqual(sm4_cbc_decrypt(ct, key, iv), pt)
        self.assertEqual(len(hmac_sm3(key, ct)), 32)

        # SM2 公钥加密（使用标准基点 G 作为测试公钥）
        g_pub = (
            "04"
            "32c4ae2c1f1981195f9904466a39c9948fe30bbff2660be1715a4589334c74c7"
            "bc3736a2f4f6779c59bdcee36b692153d0a9877cc62a474002df32e52139f0a0"
        )
        c1c3c2 = sm2_encrypt_c1c3c2(b"session-key-32-bytes-0123456789!", g_pub)
        self.assertEqual(c1c3c2[0], 0x04)
        self.assertEqual(len(c1c3c2), 1 + 64 + 32 + 32)

        # paygateway 公钥签名校验与 v2 封包解包回环
        sign = sm3_hash((g_pub + "paygateway-sm2-pk-salt-2026").encode("utf-8")).hex()
        self.assertTrue(verify_pay_pubkey(g_pub, sign))
        self.assertFalse(verify_pay_pubkey(g_pub, "0" * 64))

        sk = key + iv
        sealed = seal_pay_v2_request({"code": 200, "msg": "ok"}, sk)
        opened = open_pay_v2_response(sealed, sk)
        self.assertEqual(opened, {"code": 200, "msg": "ok"})
        # 篡改密文应触发 HMAC 校验失败
        tampered = sealed[:-4] + ("AAAA" if not sealed.endswith("AAAA") else "BBBB")
        with self.assertRaises(SchemaChangedError):
            open_pay_v2_response(tampered, sk)

    def test_chaoxing_and_zzdy_parsers(self) -> None:
        html = """
        <div class="course clearfix learnCourse" id="c_101">
          <div class="course-cover">
            <a href="https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=101&amp;clazzid=202&amp;cpi=303"></a>
          </div>
          <div class="course-info">
            <span class="course-name overHidden2" title="计算方法">计算方法</span>
            <p class="line2 color3" title="张老师">张老师</p>
          </div>
        </div>
        """
        courses = parse_chaoxing_courses_html(html)
        self.assertEqual(len(courses), 1)
        self.assertEqual(courses[0]["name"], "计算方法")
        self.assertEqual(courses[0]["teacher"], "张老师")
        self.assertEqual(courses[0]["courseId"], "101")

        w_html = """
        <li onclick="goTask(this);" data="https://mooc1.chaoxing.com/mooc2/work/dowork?workId=W99">
          <p class="overHidden2">第一次作业</p>
          <p class="status">未交</p>
          <div class="time">剩余 2 天</div>
        </li>
        """
        works = parse_chaoxing_works_html(w_html)
        self.assertEqual(len(works), 1)
        self.assertTrue(works[0]["pending"])
        self.assertEqual(works[0]["workId"], "W99")

        notices = parse_chaoxing_notices_payload(
            {"notices": {"list": [{"idCode": "N1", "title": "作业通知", "content": "请按时提交", "isread": 0}]}}
        )
        self.assertEqual(len(notices), 1)
        self.assertTrue(notices[0]["unread"])

        zz = parse_zzdy_page({"code": 0, "data": {"total": 1, "records": [{"id": "1", "name": "荣誉证书"}]}})
        self.assertEqual(zz["total"], 1)
        self.assertEqual(zz["records"][0]["name"], "荣誉证书")

    def test_pingjia_rubric_and_save_payload(self) -> None:
        levels = json.dumps(
            [
                {"level": "很符合", "djfz": 0, "weight": 100},
                {"level": "较符合", "djfz": 0, "weight": 80},
            ],
            ensure_ascii=False,
        )
        yn_levels = json.dumps([{"level": "是", "djfz": 0, "weight": 0}, {"level": "否", "djfz": 0, "weight": 0}], ensure_ascii=False)
        rubric = {
            "zbkzf": 100.0,
            "list": [
                {"zbid": "Z0", "zbmc": "老师是否上课", "evaltype": 1, "fz": 0.0, "sfbt": 0, "leveljson": yn_levels},
                {"zbid": "Z1", "zbmc": "教学态度", "evaltype": 1, "fz": 50.0, "sfbt": 1, "leveljson": levels},
                {"zbid": "Z2", "zbmc": "课堂互动", "evaltype": 1, "fz": 50.0, "sfbt": 1, "leveljson": levels},
                {"zbid": "Z3", "zbmc": "建议", "evaltype": 2, "fz": 0.0, "sfbt": 1, "leveljson": None},
            ],
        }
        parsed = parse_rubric_tree(rubric)
        self.assertEqual(len(parsed["items"]), 4)

        built = build_save_jdp_payload(
            course_row={"xspjid": "E1", "pjsjid": "P1", "dwid": "08", "kkdwid": "08"},
            task_meta={"taskid": "T1", "libid": "L1", "xnxqid": "2026-2027-1"},
            rubric_payload=rubric,
            preset="excellent",
            avoid_identical=True,
        )
        # Z1=50(100%), Z2=40(80%, 防全同微调一档) -> 90.0
        self.assertAlmostEqual(built["totalScore"], 90.0)
        res_map = {r["zbid"]: r for r in built["payload"]["resultList"]}
        self.assertEqual(res_map["Z0"]["dfdj"], "是")
        self.assertEqual(res_map["Z1"]["dfdj"], "很符合")
        self.assertEqual(res_map["Z2"]["dfdj"], "较符合")
        self.assertTrue(len(res_map["Z3"]["subjectContent"]) > 0)

    def test_sjjx_and_art_parsers_and_redaction(self) -> None:
        kyxl_html = """
        <table>
          <tr><th>序号</th><th>项目名称</th><th>状态</th><th>操作</th></tr>
          <tr><td>1</td><td>林木智能识别</td><td>立项通过</td><td>查看</td></tr>
        </table>
        """
        rows = parse_kyxl_grid_html(kyxl_html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["项目名称"], "林木智能识别")
        self.assertNotIn("操作", rows[0])

        xkjs_html = """
        <table><tbody>
          <tr><td>1</td><td><a href="/js/Notice/1">2026年数学建模竞赛报名通知</a></td><td>2026-10-15</td></tr>
        </tbody></table>
        """
        notices = parse_xkjs_list_html(xkjs_html)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["date"], "2026-10-15")

        ev = parse_art_event_item(
            {
                "id": 8,
                "theme": "青春版《牡丹亭》",
                "room": {"name": "兔宝宝剧场", "capacity": 500, "building": {"detail": "新庄校区学生活动中心"}},
                "time": {"start": 1700000000, "end": 1700003600},
                "signUpTime": {"start": 1699900000, "end": 1699950000},
            }
        )
        self.assertEqual(ev["eventId"], 8)
        self.assertEqual(ev["stage"], "已结束")

        avail = parse_art_seat_availability(
            {"activity": {"room": {"capacity": 500}}, "myAttendees": [{"seat": {"id": 9, "name": "A1-09"}}]},
            {"seatLimit": 2, "others": {"1": [{"id": 10}], "2": [{"id": 11}]}},
        )
        self.assertEqual(avail["totalSeats"], 500)
        self.assertEqual(avail["occupiedCount"], 3)
        self.assertEqual(avail["availableCount"], 497)
        self.assertEqual(avail["mySeats"][0]["seatName"], "A1-09")

        red = redact_secrets("token-cas=abc123456; accessToken=tok999888; ssoUuid=uuid777666; vc3=cx555444")
        for s in ("abc123456", "tok999888", "uuid777666", "cx555444"):
            self.assertNotIn(s, red)


if __name__ == "__main__":
    unittest.main()
