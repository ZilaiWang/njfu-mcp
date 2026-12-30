# `njfu-mcp` 全部 64 个工具参数速查（按 7 大领域归类）

标 `*` 表示必填参数；所有日期格式为 `YYYY-MM-DD`，日期时间格式为 `YYYY-MM-DD HH:MM`，学年学期格式为 `YYYY-YYYY-[1|2|3]`（例如 `2026-2027-1`）。

## 1. 诊断与认证（4 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_status` | `probe(bool)` | 离线检查本机凭据权限与熔断状态；`probe=true` 顺带探测公开入口连通性 |
| `njfu_login_begin` | `studentNo(str)`, `password(str)`, `service(jwxt\|ehall\|zhxg)`, `sendSms(bool)` | 登录统一认证（可选写入本机 `0600` 凭据）；新设备触发双因子时自动发短信 |
| `njfu_login_verify` | `code*(str)`, `trustDevice(bool)` | 提交 6 位短信验证码，默认自动绑定可信设备 |
| `njfu_refresh_login` | `force(bool)`, `service(jwxt\|ehall\|zhxg)` | 复用 TGC 换票续期；`force=true` 强制重登 |

## 2. 教务与教学评价（17 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_jw_calendar` | `semester(str)` | 教学周历：开学日期、各教学周 ISO 日期及当前教学周 `currentWeek` |
| `njfu_jw_schedule` | `weeks(int[])`, `semester(str)`, `format(text\|json)` | 个人学期理论课表（含精确节次与单双周），同时返回未排课/集中实践课程、备注与课程名册 |
| `njfu_jw_export_ics` | `kind(courses\|exams\|all)`, `semester(str)`, `campus(auto\|xinzhuang\|baima\|huaian\|tangshan)`, `closedDates(str[])`, `makeupDates(object)`, `alarmMinutes(int=15)`, `saveDir(str)`, `savePath(str)` | 按全校区真实作息将课表（含备注小字课设/实习全天日程）和/或考试导出为本地 `.ics` 日历（默认 `~/Downloads`） |
| `njfu_jw_lookup_schedule` | `kind*(class\|teacher\|course)`, `query*(str)`, `semester(str)`, `week(int)` | 班级 / 教师 / 课程课表查询 |
| `njfu_jw_classrooms` | `week*(int)`, `semester(str)`, `campus(str)`, `match(str)`, `weekday(1-7)`, `slot(0102\|0304\|0506\|0708\|091011)` | 教室占用与空闲教室查询（同时传 `weekday` 和 `slot` 返回空闲列表） |
| `njfu_jw_grades` | `kind(course\|level\|recognition\|policy\|bonus)`, `semester(str)`, `course(str)`, `displayMode(all\|max)`, `onlyFailed(bool)`, `includeMakeup(bool)` | 课程成绩（附带本地 4.5 制 GPA 摘要）/ 等级考试 / 成绩认定 / 形势与政策 / 发展因素加分 |
| `njfu_jw_gpa` | `semester(str)`, `courseAttrs(str[])`, `courseNatures(str[])`, `excludePE(bool)`, `excludePractice(bool)`, `displayMode(max\|all)`, `includeMakeup(bool)`, `includeCourses(bool)` | 纯本地成绩与南林 4.5 制绩点/加权均分分析（分学期、按属性/性质统计与分数段分布） |
| `njfu_jw_exams` | `kind(schedule\|makeup\|defer\|exempt\|retake\|affairs)`, `semester(str)`, `examName(str)`, `termType(期初\|期中\|期末\|1\|2\|3)` | 考试安排（考场与座位号）及补考/缓考/免听/重修事务状态汇总 |
| `njfu_jw_profile` | 无 | 学籍卡片（敏感信息自动脱敏） |
| `njfu_jw_plan` | `kind(execution\|completion\|progress\|audit_attr\|audit_nature\|audit_system\|audit_compare\|academic_warning)`, `semester(str)`, `years(int)`, `startYear(int)`, `detail(bool)`, `grade(YYYY)`, `college(str)`, `major(str)`, `majorId(str)` | 执行计划 / 培养方案 / 教学进程 / 学习完成情况审核报告（按属性·性质·体系及跨专业对比）/ 学业预警查询 |
| `njfu_jw_selection` | `kind(result\|preselect)`, `semester(str)` | 选课结果查询 / 学生预选查询（只读） |
| `njfu_jw_certificates` | `mode(history\|types)` | 教务可信证明历史生成记录（含 `generationId`）/ 支持生成的 6 类证明（只读） |
| `njfu_jw_certificate_action` | `action*(generate\|download)`, `manageId(str)`, `certType(str)`, `generationId(str)`, `saveDir(str)`, `savePath(str)`, `dryRun(bool)` | 一键申请生成并签章（默认 `dryRun=true`）或下载带电子签章 PDF 到本机（默认保存至 `~/Downloads`） |
| `njfu_jw_modules` | 无 | 当前账号可用的全部教务菜单及路径 |
| `njfu_jw_page` | `path*(str)` | 受限只读抓取 `/jsxsd/` 站内查询页 |
| `njfu_pingjia_list` | `scope(tasks\|courses\|rubric\|questionnaires)`, `taskId(str)`, `semester(str)`, `courseEvalId(str)`, `onlyPending(bool)` | 本科教学质量评价：历次任务、待评/已评课程与动态分数段名额规则、单门评分指标树与满意度调查问卷 |
| `njfu_pingjia_submit` | `action(submit_all\|evaluate_course\|finalize_task)`, `taskId(str)`, `semester(str)`, `scores(object)`, `courseEvalId(str)`, `courseName(str)`, `preset(excellent\|good\|average\|poor)`, `targetScore(number 20-100)`, `comment(str)`, `itemChoices(object)`, `avoidIdentical(bool=true)`, `dryRun(bool=true)` | 批量填总分校验区间并保存总提交（`submit_all`，自动锁「老师是否上课=是」）、单门草稿保存或任务最终总提交（提交后不可修改）；默认 `dryRun=true` |

## 3. 课程学习、实践教学与可信电子凭证（3 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_chaoxing_query` | `scope(courses\|works\|notices)`, `courseName(str)`, `courseId(str)`, `includeEnded(bool)`, `onlyPending(bool)`, `limit(int)` | 超星泛雅 / 水杉一体化教学平台：课程列表、作业与考试（含未交统计）、学习通知 |
| `njfu_sjjx_query` | `scope(overview\|cxcy\|xkjs\|messages)`, `section(notices\|promotions\|news\|all)`, `limit(int)` | 实践教学综合管理平台：子平台总览、大创项目/报告/成果/站内信、学科竞赛通知资讯（`xkjs` 默认仅查 `notices`） |
| `njfu_zzdy_query` | `scope(all\|templates\|downloads\|certificates\|orders)`, `page(int)`, `limit(int)` | 可信电子凭证平台（经 WebVPN 校内外通用）：可办理证明模板、下载记录、荣誉证书与打印订单 |

## 4. 学工请假与第二课堂（8 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_zhxg_leave_list` | `status(all\|pending\|approved\|rejected\|draft\|unreported)`, `page(int)`, `pageSize(int)`, `includeNotifications(bool)` | 查询「我的请假」与关联销假记录，默认附带未读数与近期流程通知 |
| `njfu_zhxg_leave_detail` | `leaveId*(str)`, `includeReportBack(bool)`, `includeNotifications(bool)` | 单条请假详情、服务端审批流程日志、销假状态及关联通知 |
| `njfu_zhxg_leave_notifications` | `limit(int)`, `onlyUnread(bool)`, `leaveId(str)`, `notificationId(str)` | 请假/销假各环节系统通知；传 `notificationId` 读原文 |
| `njfu_zhxg_leave_apply` | `startTime*(str)`, `endTime*(str)`, `reason*(str)`, `destination*(str)`, `category(事假\|病假\|因公\|其他\|1\|2\|3\|4)`, `phone(str)`, `parentNotified(bool)`, `leaveTypeCode(str)`, `extendLeaveId(str)`, `saveDraft(bool)`, `dryRun(bool=true)` | 发起请假或续假；默认 `dryRun=true` |
| `njfu_zhxg_leave_action` | `action*(report_back\|submit_draft\|withdraw\|cancel\|delete_draft\|withdraw_report_back\|cancel_report_back)`, `leaveId*(str)`, `reportBackId(str)`, `returnTime(str)`, `saveDraft(bool)`, `dryRun(bool=true)` | 销假、提交草稿、撤回/撤销请假或销假、删草稿；默认 `dryRun=true` |
| `njfu_sjyr_profile` | `includeRules(bool=false)` | 青林实践育人个人档案、六大类第二课堂学时进度、学时明细、荣誉证书与已加入社团 |
| `njfu_sjyr_activities` | `scope(all\|my\|detail\|clubs\|notices)`, `keyword(str)`, `category(str)`, `campus(str)`, `status(str)`, `activityId(str)`, `page(int)`, `limit(int)` | 青林活动大厅、我的活动、活动详情、社团列表与平台公告 |
| `njfu_sjyr_register` | `activityId*(str)`, `formData(object)`, `dryRun(bool=true)` | 报名青林第二课堂活动；默认 `dryRun=true` |

## 5. 财务收费、一卡通与校园后勤（10 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_icard_summary` | `dateFrom(str)`, `dateTo(str)` | 电子账户余额、卡片状态、自动圈存、脱敏银行卡与区间收支汇总 |
| `njfu_icard_bills` | `dateFrom(str)`, `dateTo(str)`, `type(str)`, `page(int)`, `limit(int)` | 付款/充值/退款流水明细（金额、余额、商户、支付方式、位置、时间、订单号） |
| `njfu_icard_electricity` | `campus(str)`, `group(str)`, `feeitemId(str)`, `building(str)`, `room(str)`, `meter(all\|ac\|light)` | 全三校区公寓电费实时查询（分表楼栋自动同查照明与空调）；不传 `room` 返回分组与楼栋列表 |
| `njfu_icard_charges` | `page(int)`, `limit(int)`, `includeItems(bool)`, `showerPhone(str)` | 个人缴费订单记录（电费/洗浴/充值等）、校园应缴费用、缴费项目目录及可选洗浴账户查询 |
| `njfu_pay_query` | `scope(all\|fees\|user\|bill)`, `billNo(str)` | 学生收费与财务查询（国密 v2 通道）：待缴学杂费、财务绑定信息与单号账单明细 |
| `njfu_bus_schedules` | `mode(regular\|friday_free)`, `date(str)`, `direction(新庄到白马\|白马到新庄)` | 双向可约发车时间；`mode=friday_free` 同时返回周五免费班车全部座位号 |
| `njfu_bus_records` | `scope(all\|regular\|friday_free\|todo\|start\|handle\|cc)`, `page(int)`, `limit(int)`, `instanceId(str)` | 预约记录与流程待办/我发起/我处理/抄送；传 `instanceId` 查审批流日志 |
| `njfu_bus_action` | `action*(book_regular\|book_friday_free\|cancel)`, `date(str)`, `direction(新庄到白马\|白马到新庄)`, `departureTime(str)`, `phone(str)`, `seatNo(str)`, `reason(str)`, `feedback(str)`, `recordId(str)`, `mode(regular\|friday_free)`, `dryRun(bool=true)` | 常规预约、周五免费预约（含选座与审批流）或取消预约；默认 `dryRun=true` |
| `njfu_repair_records` | `scope(all\|start\|todo\|handle\|cc)`, `page(int)`, `limit(int)`, `instanceId(str)` | 查询一站式在线报修（新庄校区）记录与单条审批流转日志 |
| `njfu_repair_submit` | `location*(str)`, `description*(str)`, `phone(str)`, `imagePath(str)`, `dryRun(bool=true)` | 提交新庄校区一站式校园报修（支持本机故障图片上传）；默认 `dryRun=true` |

## 6. 图书馆（借阅 · 座位 · 研修间）（8 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_lib_profile` | `includeRules(bool)`, `includeMessages(bool)` | 读者证状态、可借上限、欠费、违章、借阅规则、书单与消息 |
| `njfu_lib_loans` | `kind(current\|history\|requests\|violations)`, `page(int)`, `limit(int)` | 当前在借 / 借阅历史 / 预约与委托 / 违章记录 |
| `njfu_lib_search` | `mode(search\|hot\|new)`, `query(str)`, `field(keyword\|title\|author\|isbn\|callNo\|subject\|publisher)`, `onlyOnShelf(bool)`, `sortBy(relevance\|publishYear\|loanCount)`, `page(int)`, `limit(int)` | 馆藏检索（含实时在架册数）、热门借阅榜与新书通报 |
| `njfu_lib_book_detail` | `recordId*(int)`, `holdingsLimit(int)` | 单本图书详情与全校实体复本实时馆藏位置、索书号、应还日期 |
| `njfu_lib_action` | `action*(renew\|cancel_request)`, `loanIds(int[])`, `requestId(int)`, `dryRun(bool=true)` | 在线续借（不传 `loanIds` 续借全部）或取消预约/委托；默认 `dryRun=true` |
| `njfu_seat_rooms` | `floor(str)`, `roomName(str)`, `date(str)`, `seatName(str)`, `preference(str)`, `startTime(HH:MM)`, `endTime(HH:MM)`, `onlyAvailable(bool)`, `limit(int)` | 经 WebVPN 查全馆 8 层实时余座、靠窗/角落/安静空座与空闲时段（仅只读查询） |
| `njfu_seat_status` | `dateFrom(str)`, `dateTo(str)`, `includeStats(bool=true)`, `deductTempLeave(bool=false)`, `page(int)`, `limit(int)` | 经 WebVPN 查信用分、当前有效预约、历史记录与学习时长统计；传 `deductTempLeave=true` 温和限频扣除暂离 |
| `njfu_lib_spaces` | `kind(study_room\|projector)`, `date(str)`, `keyword(str)`, `startTime(HH:MM)`, `endTime(HH:MM)`, `onlyAvailable(bool)` | 经 WebVPN 查图书馆 5F 研修间与投影仪空间实时空闲时段、人数/时长规则及个人预约记录（仅只读查询） |

## 7. 文体演出预约与融合门户（14 个）

| 工具名 | 参数 | 说明 |
| :--- | :--- | :--- |
| `njfu_xz_badminton_status` | `campus(xinzhuang\|baima)` | 新庄 / 白马校区羽毛球馆开放公告、下周可约日期范围、个人预约记录与系统通知 |
| `njfu_xz_badminton_grid` | `campus(xinzhuang\|baima)`, `date(str)`, `venue(str)`, `onlyAvailable(bool)` | 新庄（1-9/10-15 号场）或白马校区羽毛球馆实时空场余量（默认下周一） |
| `njfu_xz_badminton_action` | `campus(xinzhuang\|baima)`, `action*(book\|cancel)`, `date(str)`, `startTime(str)`, `courtNo(str)`, `reservationId(str)`, `dryRun(bool=true)` | 新庄 / 白马校区羽毛球场地预约或取消；默认 `dryRun=true` |
| `njfu_badminton_status` | `page(int)`, `limit(int)` | 淮安校区本周/今日配额、剩余取消次数、封禁状态、规则、我的预约、候补与通知 |
| `njfu_badminton_grid` | `date(str)`, `courtId(int)`, `onlyAvailable(bool)`, `studentOnly(bool)` | 淮安校区开放日期与各场地实时空场网格（默认仅看学生可约场地） |
| `njfu_badminton_action` | `action*(book\|cancel\|join_waitlist\|cancel_waitlist\|confirm_waitlist\|read_notifications)`, `courtId(int)`, `date(str)`, `slots(array)`, `bookingId(int)`, `waitlistId(int)`, `dryRun(bool=true)` | 淮安校区预约、取消、候补与通知已读；默认 `dryRun=true` |
| `njfu_art_events` | `eventId(int)`, `page(int)`, `limit(int)`, `onlyBookable(bool)` | 艺术演出 / 剧场室内活动列表（不传 `eventId`）或单场详情、限选座位数、余座与本人已选座位 |
| `njfu_art_action` | `action*(book\|cancel)`, `eventId*(int)`, `seatIds(int[])`, `dryRun(bool=true)` | 艺术演出选座预约或退座取消；默认 `dryRun=true` |
| `njfu_ehall_card` | `includeSummary(bool)` | 融合门户一卡通余额速查；`includeSummary=true` 附带图书在借数与当前教学周 |
| `njfu_ehall_notices` | `scope(dept\|school\|columns)`, `site(str)`, `column(str)`, `limit(int)` | 所属学院通知公告 / 南林要闻 / 列出全校可查站点栏目 |
| `njfu_ehall_tasks` | `scope(all\|todo\|done\|apply\|track)`, `page(int)`, `limit(int)`, `includeApaas(bool=true)` | 全校统一待阅办 / 已阅办 / 我的申请 / 流程跟踪，默认合并 aPaaS 全校流程待办 |
| `njfu_ehall_schedule` | `startDate(str)`, `endDate(str)`, `includeCategories(bool=true)`, `includeIcs(bool=false)` | 融合门户「我的日程」指定日期范围内的个人与共享日历事件及分类 |
| `njfu_ehall_email` | `limit(int)` | 融合门户校内邮箱绑定状态、未读邮件数与近期收件摘要 |
| `njfu_teacher_search` | `name(str)`, `department(str)`, `discipline(str)`, `title(str)`, `profileUrl(str)`, `page(int)`, `limit(int)` | 公开检索官方教师主页（无需登录）；传 `profileUrl` 读取完整简介、研究方向与邮箱 |
