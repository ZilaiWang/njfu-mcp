---
name: njfu-mcp
description: >-
  南京林业大学（南林 / NJFU）校园服务 MCP 使用指南。当用户提到或询问与大学校园生活、学习事务相关的任何请求时应主动启用，即使用户未显式提及“南林”或“MCP”：
  包括查课表、今天/明天/本周有什么课、校历与当前教学周、班级/教师/课程课表、空教室与自习室、课程成绩/绩点/四六级/形势与政策/发展加分、考试安排与考场座位、学籍信息、培养方案与学分完成度、选课结果、在读证明/成绩单；
  智慧学工请假/续假申请、查请假进度与审批通知、返校销假、撤回或撤销请假；
  校园一卡通/饭卡余额、食堂或校内消费与充值账单明细、收支统计；
  学院通知公告、学校新闻与南林要闻；
  图书馆借阅记录、到期提醒、馆藏搜书与在架位置、在线续借或取消预约；
  淮安校区羽毛球馆空场查询、预约、候补与取消；
  白马校区常规班车或周五免费班车时刻表、选座预约与取消；
  以及南林统一身份认证登录、短信验证码双因子绑定与会话排障。
---

# 南京林业大学 MCP (`njfu-mcp`) 使用指南

本机已接入 `njfu-mcp` 服务（共 36 个工具），覆盖南京林业大学 7 大校园系统。遇到任何校园查询或事务办理请求时，**直接调用对应 MCP 工具获取实时数据**，不要凭空猜测或让用户自己去网页翻找。

## 一、何时调用（场景 → 首选工具路由）

| 用户意图 / 常见问法 | 首选工具 | 关键说明 |
| :--- | :--- | :--- |
| 今天/明天/这周有什么课、早八在哪上 | `njfu_jw_calendar` → `njfu_jw_schedule` | **先查周历拿 `currentWeek`**，再按周次查课表，切勿自行推算教学周 |
| 某班/某老师/某门课的课表 | `njfu_jw_lookup_schedule` | `kind` 选 `class` / `teacher` / `course` |
| 哪有空教室 / 明天下午去哪自习 | `njfu_jw_calendar` → `njfu_jw_classrooms` | 同时传 `week` + `weekday` + `slot` 才返回空闲教室列表 |
| 查成绩、绩点、挂科、四六级、形势与政策、发展加分 | `njfu_jw_grades` | `kind` 支持 `course` / `level` / `recognition` / `policy` / `bonus` |
| 考试时间、考场、座位号 | `njfu_jw_exams` | 自动拉取该学期全部考试批次 |
| 毕业学分够不够、培养方案、执行计划、学籍、选课结果、可信证明 | `njfu_jw_plan` / `njfu_jw_profile` / `njfu_jw_selection` / `njfu_jw_certificates` | 教务类工具全部严格只读 |
| **请假 / 续假** | `njfu_zhxg_leave_apply` | **必须先 `dryRun=true` 预演校验**，展示结果经用户确认后再 `dryRun=false` 提交 |
| 查请假进度、辅导员批了没、请假通知 | `njfu_zhxg_leave_list` / `njfu_zhxg_leave_detail` / `njfu_zhxg_leave_notifications` | 审批意见、销假状态与系统通知一并返回 |
| **返校销假 / 撤回 / 撤销 / 删草稿** | `njfu_zhxg_leave_list` → `njfu_zhxg_leave_action` | 先查 `leaveId`，再按 `dryRun=true` → 用户确认 → `dryRun=false` 执行 |
| 饭卡/一卡通还有多少钱 | `njfu_ehall_card` 或 `njfu_icard_summary` | 仅查余额用 `njfu_ehall_card`；需看卡片状态与收支汇总用 `njfu_icard_summary` |
| 一卡通消费/充值明细、最近花了多少 | `njfu_icard_bills` | 可按 `dateFrom` / `dateTo` / `type` 筛选，返回每笔商户、金额、余额与时间 |
| 学院通知、学校公告、南林要闻 | `njfu_ehall_notices` | 默认 `scope="dept"` 自动匹配用户所属学院；`scope="school"` 查南林要闻 |
| 借了什么书、快到期没、欠费/违章、搜书、看书在哪个书库 | `njfu_lib_profile` / `njfu_lib_loans` / `njfu_lib_search` → `njfu_lib_book_detail` | 搜书拿到 `recordId` 后调 `njfu_lib_book_detail` 查分馆位置与索书号 |
| **图书在线续借 / 取消预约** | `njfu_lib_loans` → `njfu_lib_action` | 先 `dryRun=true` 预演，确认后再 `dryRun=false` |
| 淮安羽毛球馆查空场 / 配额 / **预约与取消** | `njfu_badminton_status` + `njfu_badminton_grid` → `njfu_badminton_action` | 预约/取消/候补均须先 `dryRun=true` 预演再确认提交 |
| 白马班车查时刻表、周五免费班车查座位 / **预约与取消** | `njfu_bus_schedules` / `njfu_bus_records` → `njfu_bus_action` | 预约/取消均须先 `dryRun=true` 预演再确认提交 |
| 登录、绑定短信、排查报错 | `njfu_status` / `njfu_login_begin` / `njfu_login_verify` / `njfu_refresh_login` | 排障优先调 `njfu_status`（离线安全自检） |

> 需要查阅全部 36 个工具的完整参数名与枚举值时，按需阅读 [references/tools.md](./references/tools.md)。

---

## 二、标准工作流（按步骤执行）

### 1. 首次登录与短信双因子认证
当工具返回 `missing_credential` 或 `challenge_required` 时：
1. 若缺少凭据，向用户索取**学号/工号**与**统一身份认证密码**，调用 `njfu_login_begin(studentNo=..., password=...)`（凭据仅存本机 `0600` 文件，回复中绝不复述明文密码）。
2. 若返回 `status="sms_sent"`，告知用户已向绑定手机发送短信验证码，请用户提供 6 位验证码。
3. 收到验证码后调用 `njfu_login_verify(code="...", trustDevice=true)` 完成登录并绑定可信设备，随后继续原任务。

### 2. 写操作两阶段安全协议（强制）
以下 5 个写工具：**`njfu_zhxg_leave_apply`、`njfu_zhxg_leave_action`、`njfu_lib_action`、`njfu_badminton_action`、`njfu_bus_action`**，均默认 `dryRun=true`：
1. **口语意图自动补全，少追问、快预演**：
   - 用户使用口语相对时间（如“明早九点”“后天晚上八点”）或模糊时间（如“明早”“明天下午”“后天晚上”“明天请两天假”）时，**非必要不必追问精确时分**，直接结合当前日期换算并按常识补全合理的 `YYYY-MM-DD HH:MM`（如早上 `08:00`/`09:00`、中午 `12:00`、下午 `14:00`、晚上 `20:00`/`21:00`；未说时段默认 `08:00` 起、`21:00` 止）。
   - 从自然语句（如“回南京的家”）直接拆出 `reason`（回家）与 `destination`（南京），无需反复确认细节，直接进入 `dryRun=true` 预演让用户在确认卡片里一次性核对或微调。
   - 仅当核心条件完全缺失且无法合理推断（如未说明请哪天、未说明约哪天场地/哪趟班车方向）时，才简短追问。
2. **第一阶段（预演校验）**：先传 `dryRun=true` 调用，检查服务端前置规则（如请假天数校验、有无未销假记录、配额是否足够、班次/座位是否可约）。
3. **展示摘要并等待明确确认**：将预演返回的关键参数（含自动补全的起止时间、请假类型、事由/地点或场地/班次等）清晰列出，请用户确认或微调。
4. **第二阶段（正式执行）**：获得用户明确确认后，再传 `dryRun=false` 提交，并将服务端返回的最新状态、单号与**系统通知**（如智慧学工请假/销假通知）完整反馈给用户。

### 3. 常见组合查询技巧
- **问“今天/明天有什么课”**：先调用 `njfu_jw_calendar()` 获取 `currentWeek` 和日期映射，再调用 `njfu_jw_schedule(weeks=[周次], format="json")`，按星期几过滤并按节次排序输出（标注课程名、节次、教室、教师）。
- **问“找本某主题的书现在能不能借”**：调用 `njfu_lib_search(mode="search", query=..., onlyOnShelf=true)`；用户选中具体书目后，用 `recordId` 调用 `njfu_lib_book_detail` 告知确切馆藏分馆、书库与索书号。
- **问“查一下最近请假批了没 / 要不要销假”**：调用 `njfu_zhxg_leave_list(includeNotifications=true)`，必要时针对最新一条 `leaveId` 调 `njfu_zhxg_leave_detail` 展示完整审批节点日志与对应系统通知。

---

## 三、错误处理与安全红线

- **绝不死循环重试**：
  - `credential_invalid`（密码错）或 `circuit_open`（防锁号熔断）：**立即停止**，提示用户核对账号密码后重调 `njfu_login_begin`。
  - `maintenance`（学校系统维护/5xx）：**立即停止**，告知用户学校系统暂时不可用，不要刷新登录或重试。
  - `rate_limited`（本地限流保护）：等待提示的冷却时间后再试。
  - `auth_expired`（会话过期）：可调用一次 `njfu_refresh_login()` 后重试原只读查询。
  - `schema_changed`（学校页面改版）：如实向用户反馈接口结构异常，绝不编造空结果或假数据。
- **隐私保护**：严禁在对话中打印用户密码、Cookie、JWT 或未脱敏的身份证号/完整手机号/银行卡号。
- **教务只读边界**：`njfu_jw_page` 仅限用于用户要求的 `/jsxsd/` 站内只读页面查询，严禁尝试任何写路径。
