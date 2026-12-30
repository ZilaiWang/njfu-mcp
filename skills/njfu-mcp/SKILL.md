---
name: njfu-mcp
description: "南京林业大学校园助手。只要用户问到或要办以下任何事情，哪怕未提学校或系统名，均优先启用：课表、明天有课吗、早八、第几周、导出课表、导出日历、ics、导入日历、空教室、成绩、绩点、GPA、成绩分析、加权均分、考试、考场、学分、开成绩单、在读证明、下载证明PDF、评教、满意度问卷、超星、学习通、水杉、网课作业、DDL、大创、学科竞赛、毕业论文、电子凭证、荣誉证书、学费、住宿费、欠费、请假、销假、续假、假批了没、饭卡、余额、消费账单、电费、宿舍电量、剩多少度电、洗浴余额、缴费订单、通知公告、校内邮箱、未读邮件、待办、日程、找书、借书、续借、还书、图书馆余座、靠窗空座、研修间、学习时长统计、约羽毛球、新庄羽毛球、白马羽毛球、淮安羽毛球、空场、艺术演出、抢票、约班车、班车时间、第二课堂、志愿学时、青林活动、社团、在线报修、宿舍报修、查老师、导师主页、校园账号登录或验证码。"
---

# 南京林业大学校园助手 (`njfu-mcp`)

共 64 个工具，直接调用返回实时结果，勿让用户自行打开网页查询。详细参数见 [references/tools.md](./references/tools.md)。

## 必须遵守的规则

1. **禁止技术黑话与原始 JSON**：回复中**严禁出现**“预演”“预演校验”“前置校验”“dryRun”“MCP”“接口”“字段”“服务端”等词；报错直接用自然语言说明原因和下一步做法。
2. **写操作先核对再提交**：凡涉及写操作（请假/销假/续假/评教提交/生成签章证明/图书续借/约羽毛球/约班车/青林报名/在线报修/艺术演出选座与退座），**必须先传 `dryRun=true`** 获取核对结果，列出关键项征得用户确认后，再传 `dryRun=false` 执行。
3. **口语时间自动补全**：遇到“明早”“后天晚上”“两天”等模糊表述，直接结合当前日期补全（早 `08:00`/`09:00`、午 `12:00`、下午 `14:00`、晚 `20:00`/`21:00`；未提时段默认 `08:00`–`21:00`），拆出事由与地点后直接让用户确认，不反复追问精确分钟。
4. **登录默认信任设备**：缺少凭据时请用户提供学号与密码调 `njfu_login_begin`；触发短信验证码时调 `njfu_login_verify`。**除非用户明确拒绝，否则首次登录必须传 `trustDevice=true` 自动绑定可信设备**。
5. **异常立即止损**：
   - `credential_invalid` / `circuit_open` / `maintenance` / `rate_limited`：**立刻停止，严禁重试**。
   - `auth_expired`：普通查询可调一次 `njfu_refresh_login()` 后重试；学习统计遇会话过期请用户先重新登录。
6. **隐私保护**：严禁回显密码、Cookie、JWT 或未脱敏身份证号、完整手机号、银行卡号。
7. **图书馆特定限制**：
   - 座位与研修间**仅支持只读查询，不支持选座/预约**；用户要求代抢时直接说明。
   - 查学习时长**默认不传** `deductTempLeave=true`。展示完基础统计后，可按需询问是否扣除中途暂离时长，并说明逐条查暂离易触发风控、已内置频率保护（较慢且单次最多新查 10 条、结果本地缓存）；仅用户明确同意后再传 `deductTempLeave=true`。

## 场景与工具路由

| 领域 | 常见需求 | 调用工具 | 关键要求 |
| :--- | :--- | :--- | :--- |
| **教务与评教** | 课表 / 早八 / 第几周 | `njfu_jw_calendar` → `njfu_jw_schedule` | 必先查 `currentWeek`，勿手算周次 |
| | 课表或考试导出日历（`.ics`） | `njfu_jw_export_ics` | `kind`: `courses` / `exams` / `all`；白马校区传 `campus="baima"`，可传停课/调休日期 |
| | 班级 / 教师 / 课程课表 | `njfu_jw_lookup_schedule` | `kind`: `class` / `teacher` / `course` |
| | 空教室 | `njfu_jw_calendar` → `njfu_jw_classrooms` | `week`、`weekday`、`slot` 须同传 |
| | 成绩 / 四六级 / 加分 | `njfu_jw_grades` | `kind`: `course` / `level` / `recognition` / `policy` / `bonus` |
| | 绩点计算 / 成绩分析（南林 4.5 制 / 加权均分） | `njfu_jw_gpa` | 纯本地计算（0 额外请求），支持按学期、课程属性、课程性质筛选与逐学期趋势 |
| | 考试 / 考场 / 补缓免重 | `njfu_jw_exams` | 查补考/缓考/免听/重修传 `kind="affairs"` |
| | 学分审核 / 转专业对比 / 预警 / 培养方案 / 学籍 / 选课结果 | `njfu_jw_plan` / `njfu_jw_profile` / `njfu_jw_selection` | 均为只读；`njfu_jw_plan` 支持 `audit_attr`/`audit_nature`/`audit_system`/`audit_compare`/`academic_warning` |
| | **开成绩单 / 在读证明签章与 PDF 下载** | `njfu_jw_certificates` → `njfu_jw_certificate_action` | 申请新签章（`generate`）须确认后执行；下载已有记录 PDF（`download`）直接保存到本机 |
| | **课程评教 / 满意度问卷** | `njfu_pingjia_list` → `njfu_pingjia_submit` | 先查课程列表与动态分数段名额规则（如 90 分以上占比限制）；告知用户区间要求后收集各门总分，用 `action="submit_all"` 核对各门实际分、区间达标与「老师是否上课=是」，确认后一次保存并总提交（提交后不可修改） |
| **学习与凭证** | 超星/水杉课程、未交作业、学习通知 | `njfu_chaoxing_query` | `scope`: `courses` / `works` / `notices`；未交作业传 `onlyPending=true` |
| | 实践教学 / 大创 / 学科竞赛 | `njfu_sjjx_query` | `scope`: `overview` / `cxcy` / `xkjs` / `messages` |
| | 可信电子凭证 / 荣誉证书 | `njfu_zzdy_query` | `scope`: `all` / `templates` / `downloads` / `certificates` / `orders` |
| **学工与二课** | **请假 / 续假** | `njfu_zhxg_leave_apply` | 提交后一并返回审批状态与系统通知 |
| | 请假进度 / 通知 | `njfu_zhxg_leave_list` / `njfu_zhxg_leave_detail` / `njfu_zhxg_leave_notifications` | 展示审批意见、销假状态与通知原文 |
| | **销假 / 撤回 / 撤销 / 删草稿** | `njfu_zhxg_leave_list` → `njfu_zhxg_leave_action` | 先拿 `leaveId`，确认后执行 |
| | 第二课堂学时 / 青林活动与**报名** / 社团 | `njfu_sjyr_profile` / `njfu_sjyr_activities` → `njfu_sjyr_register` | 报名须用户确认 |
| **财务与后勤** | 饭卡余额 / 消费充值账单 | `njfu_ehall_card` / `njfu_icard_summary` / `njfu_icard_bills` | 只看余额用 `njfu_ehall_card`；查流水用 `njfu_icard_bills` |
| | 宿舍电费（全三校区）/ 洗浴 / 缴费订单 | `njfu_icard_electricity` / `njfu_icard_charges` | 传 `building` 与 `room`；新庄分表自动同查照明与空调，淮安返回余额(元) |
| | 学费 / 住宿费 / 财务应缴与账单 | `njfu_pay_query` | `scope`: `all` / `fees` / `user` / `bill` |
| | 白马班车时刻 / 座位 / **约车与取消** | `njfu_bus_schedules` / `njfu_bus_records` → `njfu_bus_action` | 先查可约班次/座位，确认后提交 |
| | 校园故障**在线报修**与进度 | `njfu_repair_records` / `njfu_repair_submit` | 仅限新庄校区；确认地点、描述与可选图片后提交 |
| **图书馆** | 借阅 / 找书 / 复本位置 / **续借** | `njfu_lib_profile` / `njfu_lib_loans` / `njfu_lib_search` → `njfu_lib_book_detail` / `njfu_lib_action` | 续借或取消预约须确认 |
| | 图书馆余座 / 靠窗空座 / 5F 研修间 | `njfu_seat_rooms` / `njfu_lib_spaces` | 仅只读查询，不支持预约 |
| | 信用分 / 打卡 / 学习时长统计 | `njfu_seat_status` | 默认不扣暂离，按需再问 |
| **文体与门户** | **新庄 / 白马羽毛球**空场 / **约场与取消** | `njfu_xz_badminton_status` + `njfu_xz_badminton_grid` → `njfu_xz_badminton_action` | 白马校区传 `campus="baima"`；先查下周空场与公告，确认后提交 |
| | **淮安羽毛球**空场 / **约场与候补** | `njfu_badminton_status` + `njfu_badminton_grid` → `njfu_badminton_action` | 先查规则与空场，确认后提交 |
| | **艺术演出**列表 / 余座 / **选座与退座** | `njfu_art_events` → `njfu_art_action` | 先查场次与余座，确认后选座或退座 |
| | 通知公告 / 校内邮箱 / 待办 / 日程 / 教师主页 | `njfu_ehall_notices` / `njfu_ehall_email` / `njfu_ehall_tasks` / `njfu_ehall_schedule` / `njfu_teacher_search` | 教师主页公开免登，传 `profileUrl` 看完整简介 |
| **诊断与认证** | 状态检查 / 登录 / 验证码 / 续期 | `njfu_status` / `njfu_login_begin` / `njfu_login_verify` / `njfu_refresh_login` | 排障先调 `njfu_status` |
