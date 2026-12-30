<div align="center">

# 南京林业大学 MCP (`njfu-mcp`)

**让任意 AI 助手直接接入南京林业大学校园服务：查课表成绩、可信证明下载、本科教学评价、一卡通账单与公寓电费、智慧学工请假销假、青林第二课堂、白马班车、图书借阅、图书馆空座/研修间与学习时长统计、三校区羽毛球、艺术演出选座预约、校内邮箱、统一待办日程与教师主页等。**

[![Version v1.3](https://img.shields.io/badge/Version-v1.3-10B981)](pyproject.toml)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-2E8B57)](#快速安装与接入)
[![MCP Protocol](https://img.shields.io/badge/MCP-STDIO%20%7C%20Streamable%20HTTP-6366F1)](https://modelcontextprotocol.io/)
[![Docker Ready](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-F59E0B)](LICENSE)

[功能一览](#-能做什么) · [更新日志](#-更新日志) · [使用示例（请假全流程）](#-使用示例以请假全流程为例) · [快速安装（MCP + Skill）](#-快速安装与接入) · [Python SDK](#-python-sdk-直接调用) · [全部 64 个工具](#-全部工具列表共-64-个)

</div>

---

## ✨ 能做什么

`njfu-mcp` 使用 Python 标准库实现，共 **64 个标准 MCP 工具**（同时提供稳定 Python SDK）；一次统一身份认证即可复用会话，内置官方 WebVPN 代理：

| 领域 | 包含系统与核心能力 |
| :--- | :--- |
| **🎓 教务与教学评价** | 教学周历、个人课表、**课表与考试一键导出标准 `.ics` 日历**、班级/教师/课程课表、空教室、5 类成绩（课程/等级考/认定/形势与政策/发展加分）、**成绩与绩点/加权均分分析（含分学期趋势与课程类别筛选）**、考试安排与考试事务（补考/缓考/免听/重修）、学籍卡片、执行计划与学习完成情况审核报告、学业预警、选课结果、**教务可信证明一键生成签章与带章 PDF 下载**；**本科教学质量评价系统** |
| **💻 课程学习、实践与电子凭证** | **超星泛雅 / 水杉一体化教学云平台**；**实践教学综合管理平台**（毕业论文/大创/学科竞赛子平台总览、大创项目/季度报告/中期/结题/成果/站内信、学科竞赛通知资讯）；**可信电子凭证平台**（查可办理证明模板、电子证明下载记录、荣誉证书与打印订单） |
| **📝 学工请假与第二课堂** | **智慧学工请假全流程**（请假/续假申请、自动匹配类型、审批流追踪、全流程通知返回、销假、草稿与撤回）；**青林实践育人平台**（第二课堂六大类学时进度、荣誉证书、活动大厅检索与**在线报名**、社团查询） |
| **💳 财务、一卡通与校园后勤** | **一卡通与公寓电费**（实时余额、卡状态、每笔消费/充值流水、**全三校区空调+照明分表电费查询**、缴费订单与洗浴账户）；**学生收费 / 财务查询**（查待缴学杂费、财务绑定信息与单号账单）；**白马班车预约**（双向时刻、46 座位、预约与取消）；**一站式在线报修**（记录查询与带图提交报修） |
| **📚 图书馆（借阅 · 座位 · 研修间）** | **图书借阅系统**（读者证与规则、在借/历史/违章、馆藏检索、复本位置、**在线续借**与取消预约）；**座位、研修间与学习统计**（仅只读，查全馆 8 层余座与靠窗/角落/安静空位、5F 研修间与投影仪空间、信用分与学习时长统计，可选限频扣除暂离） |
| **🎭 文体与艺术演出预约** | **新庄 & 白马羽毛球**（新庄羽毛球馆 1-9 号场 & 综合馆 10-15 号场、白马校区羽毛球馆空场、预约与取消）；**淮安羽毛球**（配额、空场网格、预约/取消与候补队列）；**艺术演出预约**（剧场室内演出列表、详情余座、本人已选座位、**选座预约与退座取消**） |
| **📢 融合门户与校内检索** | 自动识别所属学院的「通知公告」与南林要闻；**校内邮箱未读与收件摘要**；我的任务与我的日程；**官方教师主页检索**（按姓名/学院/学科/职称检索完整简介与邮箱） |

> [!TIP]
> **全平台通用**：支持 **STDIO**（豆包电脑版、WorkBuddy、Cursor、ChatGPT 等桌面 AI）与 **Streamable HTTP**（手机端 AI App、网页端及远程自托管）。

---

## 📅 更新日志

- **2026-12-30 · v1.3 发布：修复 SDK 切号会话残留与参数校验，导出底层认证/WebVPN 积木并补全高频便捷方法**
- **2026-12-30 · v1.2 发布：上线 PyPI、新增课表与考试 `.ics` 导出、优化评教区间校验与批量提交、兼容 Python 3.8+**
- **2026-12-25 · v1.0 正式版发布：成绩分析、教务可信证明签发与PDF下载、稳定 Python SDK 与三平台自动化CI**
- **2026-12-25 · 新增白马校区羽毛球预约与校内邮箱查询，优化接口稳定性与查询速度**
- **2026-12-24 · 教学云平台、评教提交、财务收费、实践教学、电子凭证与艺术演出预约上线**
- **2026-12-24 · 一卡通系统详细查询、其他融合门户功能**
  - 新增全三校区公寓电费实时查询（支持空调/照明分表同查）、一卡通缴费订单与应缴费用/洗浴账户查询等。
- **2026-12-24 · 修复限流报错问题、新增部分功能**
- **2026-12-24 · 图书馆座位查询与学习统计 上线**
  - 新增官方 WebVPN 代理层（校外和云端 Docker 均可直连校内系统）；
- **2026-12-21 · 配套 Skill 上线**
  - 推出 `skills/njfu-mcp/` 配套 Skill，支持自然语言模糊触发与口语时间自动补全；
- **2026-12-20 · 南京林业大学MCP项目开源版本发布**

---

## 💬 使用示例：以「请假全流程」为例

### 对话示意

> **你**：豆包，我打算明早九点回南京的家，后天晚上八点回来，帮我请个事假。

AI 自动整理请假单并核对是否可请（尚未提交）：

> **AI**：我帮你整理好了请假单，没问题的话回我一声我就直接提交：
> - **请假类别 / 类型**：事假 · `1天以上-3天以内`（自动匹配）
> - **起止时间**：`2026-12-22 09:00` → `2026-12-23 20:00`
> - **外出事由 / 地点**：回家 · 南京（家长已知悉：是）

> **你**：确认提交。

AI 调用 `njfu_zhxg_leave_apply(..., dryRun=false)` 正式提交，并自动回查审批链与系统通知：

> **AI**：已提交成功！
> - **当前状态**：待辅导员审核
> - **系统通知**：`您的1天以上-3天以内在 待辅导员审核 环节提交`

---

## 🚀 快速安装与接入

> [!IMPORTANT]
> **本项目由「MCP 服务 + 配套 Skill」两部分组成。** 按下方三步完成后，新开对话直接用自然语言提问（如“明天有什么课”“帮我请个事假”“帮我把这学期评教做了”）即可自动触发。

### 第一步：接入 MCP 服务

适用于 **豆包电脑版、WorkBuddy、Cursor、ChatGPT** 等任意支持 MCP 的桌面 AI 客户端：

**方式 A：使用 `uvx`（免安装，推荐）**

```json
{
  "mcpServers": {
    "njfu-mcp": {
      "command": "uvx",
      "args": ["njfu-mcp"]
    }
  }
}
```

**方式 B：使用 `pip` 安装到本地**

```bash
pip install njfu-mcp
```

安装后在客户端 MCP 配置中填写：

```json
{
  "mcpServers": {
    "njfu-mcp": {
      "command": "njfu-mcp"
    }
  }
}
```

<details>
<summary><b>方式 C：Docker / Streamable HTTP 自托管（支持手机端与远程 AI）</b></summary>

使用仓库自带的 [Dockerfile](Dockerfile) 与 [docker-compose.yml](docker-compose.yml) 启动服务（非 root 运行、命名卷持久化会话、Bearer Token 鉴权与 `/healthz` 健康检查）：

```bash
export NJFU_MCP_TOKEN="$(openssl rand -hex 24)"
docker compose up -d --build
curl http://127.0.0.1:8765/healthz
```

或直接命令行启动：

```bash
njfu-mcp --http --host 127.0.0.1 --port 8765 --token "<强随机密钥>"
```

通过 Nginx / Caddy / Cloudflare Tunnel 为 `http://127.0.0.1:8765` 配置 HTTPS 后，在支持 Streamable HTTP 的手机或网页 AI 客户端中填入：
- **服务器 URL**：`https://<你的域名>/mcp`
- **Auth Token / Bearer 令牌**：`Bearer <NJFU_MCP_TOKEN>`

> 监听非回环地址时必须设置 `--token`（或 `NJFU_MCP_TOKEN`），否则服务会直接拒绝启动。

</details>

### 第二步：安装配套 Skill（必装）

[`skills/njfu-mcp/`](skills/njfu-mcp/SKILL.md) 提供模糊意图触发、口语时间补全、确认流程及全部 64 个工具参数速查（[`references/tools.md`](skills/njfu-mcp/references/tools.md)）：

```bash
npx skills add ZilaiWang/njfu-mcp
```

> 若客户端暂不支持直接安装 Skill，可将 [`skills/njfu-mcp/SKILL.md`](skills/njfu-mcp/SKILL.md) 正文复制到助手的系统提示词 / 自定义指令中。

### 第三步：首次登录

新设备首次登录需完成一次学校短信验证，通过后自动绑定为**可信设备**，之后所有查询与续期均自动完成、无需再收短信（任选一种方式）：

1. **AI 对话中完成**：直接告诉 AI 学号与密码调用 `njfu_login_begin`（仅写入本机 `0600` 凭据，不回显），收到短信后将 6 位验证码发给 AI 调用 `njfu_login_verify`；
2. **终端一步完成**：本地执行 `njfu-mcp --login`（Docker 执行 `docker compose exec -it njfu-mcp njfu-mcp --login`）。

---

## 🐍 Python SDK 直接调用

除了作为 MCP 服务接入 AI，`njfu-mcp` 也已发布至 [PyPI](https://pypi.org/project/njfu-mcp/)，可直接通过 `pip` 安装并在课表软件、桌面应用或个人脚本中作为零依赖 Python SDK（`NjfuClient`）调用，复用同一套认证与数据解析能力（支持 Python 3.8+）：

```bash
pip install njfu-mcp
```

```python
from njfu_mcp import NjfuClient

client = NjfuClient()  # 默认复用 ~/.config/njfu/ 会话，可传 config_dir 自定义目录
cal = client.calendar()
schedule = client.schedule(weeks=[cal["currentWeek"]], fmt="json")
elec = client.electricity(campus="新庄校区", building="9栋", room="9301")

# 任意 64 个工具均可通过 client.call(...) 调用，支持 tool_names() / tool_schema() 自省与 clear_session() 切号清理
works = client.call("njfu_chaoxing_query", scope="works", onlyPending=True)
```

> 如需对接未封装的新校内系统，可直接 `from njfu_mcp import CampusAdapter, UiaAuthManager, resolve_webvpn_base, fetch_url`，复用同一套统一身份认证、可信设备与校外 WebVPN 能力自行扩展。

---

## 🧰 全部工具列表（共 64 个）

<details open>
<summary><b>1. 诊断与认证（4 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_status` | 离线检查本机凭据权限、熔断状态与可选公网入口探测（绝不读取密码或 Cookie） |
| `njfu_login_begin` | 登录统一身份认证（可选写入本机 `0600` 凭据），新设备自动发送双因子短信 |
| `njfu_login_verify` | 提交短信验证码，自动设为可信设备并持久化会话 |
| `njfu_refresh_login` | 复用现有 TGC 换票续期或强制重登 |

</details>

<details>
<summary><b>2. 教务与教学评价（17 个：教务查询与分析 13 + 日历导出与证明签发下载 2 + 本科教学质量评价读写 2）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_jw_calendar` | 教学周历查看（开学日期、全部教学周 ISO 日期及今天所在教学周） |
| `njfu_jw_schedule` | 个人学期理论课表（精确节次与单双周，同时补全未排课/集中实践课程与课表备注） |
| `njfu_jw_export_ics` | 按南林新庄/白马/淮安三校区真实作息，将课表和/或考试安排（含考场座位）导出为标准 `.ics` 日历文件（支持停课与调休补课映射） |
| `njfu_jw_lookup_schedule` | 全校班级课表 / 教师课表 / 课程课表查询 |
| `njfu_jw_classrooms` | 教室课表与空闲教室查询（本部 / 汤山 / 淮安 / 白马） |
| `njfu_jw_grades` | 课程成绩（附带本地 4.5 制 GPA 摘要）/ 等级考试 / 成绩认定 / 形势与政策 / 发展因素加分 |
| `njfu_jw_gpa` | 纯本地成绩分析（南林 4.5 制绩点 / 加权均分 / 按学期与课程类别统计 / 分数段分布，0 额外请求） |
| `njfu_jw_exams` | 考试安排查询（考场与座位号）及补考 / 缓考 / 免听 / 重修考试事务状态汇总 |
| `njfu_jw_profile` | 学籍卡片（身份证、手机号、邮箱、住址自动脱敏） |
| `njfu_jw_plan` | 执行计划 / 培养方案及完成情况 / 教学进程 / 学习完成情况审核报告（按属性·按性质·按体系及跨专业对比）/ 学业预警查询 |
| `njfu_jw_selection` | 学生预选查询 / 选课结果查询（严格只读） |
| `njfu_jw_certificates` | 教务可信证明可生成类型与历史生成记录查看（含 `generationId` 与脱敏邮箱） |
| `njfu_jw_certificate_action` | **教务可信证明一键生成并签章**（默认 `dryRun=true`）与**下载带电子签章 PDF 到本机** |
| `njfu_jw_modules` | 列出当前账号可用的教务功能菜单与路径 |
| `njfu_jw_page` | 受限只读抓取 `/jsxsd/` 站内查询页（自动拦截写路径与外站链接） |
| `njfu_pingjia_list` | 本科教学质量评价查询：历次评教任务、待评/已评课程列表、单门课评分指标树与学生满意度调查问卷 |
| `njfu_pingjia_submit` | **提交本科课程评教**：支持单门课程评价保存（预设档位或逐项打分+评语，自动防全同校验）与整个任务最终总提交（默认 `dryRun=true`） |

</details>

<details>
<summary><b>3. 课程学习、实践教学与可信电子凭证（3 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_chaoxing_query` | 超星泛雅 / 水杉一体化教学云平台：在修与历史课程、课程作业与考试（含未交统计）、学习通知 |
| `njfu_sjjx_query` | 实践教学综合管理平台：子平台总览（毕业论文/大创/学科竞赛）、大创项目/季度报告/中期/结题/成果/站内信、学科竞赛通知资讯 |
| `njfu_zzdy_query` | 可信电子凭证平台（经 WebVPN 校内外通用）：可办理证明模板、电子证明下载记录、本人荣誉证书与自助打印订单 |

</details>

<details>
<summary><b>4. 学工请假与第二课堂（8 个：智慧学工 5 + 青林实践育人 3）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_zhxg_leave_list` | 查询「我的请假」与关联销假记录，默认附带未读数与近期流程通知 |
| `njfu_zhxg_leave_detail` | 查看单条请假详情、审批流程日志、销假状态及关联全流程通知 |
| `njfu_zhxg_leave_notifications` | 专查请假/销假各环节通知（提交、审批通过/退回、销假提醒、销假通过）与通知原文 |
| `njfu_zhxg_leave_apply` | 发起请假或续假申请（默认 `dryRun=true`，确认后提交并返回通知） |
| `njfu_zhxg_leave_action` | 执行销假、提交草稿、撤回/撤销请假或销假、删除草稿（默认 `dryRun=true`） |
| `njfu_sjyr_profile` | 青林实践育人个人档案、六大类第二课堂学时进度、学时明细、荣誉证书与已加入社团 |
| `njfu_sjyr_activities` | 检索青林活动大厅、我的活动、活动详情、社团列表与平台公告 |
| `njfu_sjyr_register` | 报名青林第二课堂活动（默认 `dryRun=true`） |

</details>

<details>
<summary><b>5. 财务收费、一卡通与校园后勤（10 个：一卡通与电费 4 + 学生收费 1 + 白马班车 3 + 在线报修 2）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_icard_summary` | 一卡通电子账户余额、卡片状态（挂失/冻结/自动圈存）、脱敏银行卡及区间收支统计 |
| `njfu_icard_bills` | 查询付款/充值/退款流水明细（金额、余额、商户、支付方式、位置、时间与订单号） |
| `njfu_icard_electricity` | 全三校区（新庄/白马/淮安）学生公寓电费实时余量查询，支持空调与照明分表同查及楼栋列表查询 |
| `njfu_icard_charges` | 一卡通缴费平台个人订单记录（电费/洗浴/充值）、校园应缴费用、缴费项目目录与本部公寓洗浴账户查询 |
| `njfu_pay_query` | 学生收费 / 财务查询（国密 v2 通道）：待缴学费/住宿费/医保等学杂费、财务绑定信息与按单号查账单 |
| `njfu_bus_schedules` | 查询白马班车指定日期双向（新庄↔白马）可约发车时间，及周五免费班车 46 个座位号 |
| `njfu_bus_records` | 查询本人常规/周五免费预约记录及流程中心待办/我发起/我处理/抄送与审批日志 |
| `njfu_bus_action` | 发起常规班车预约、周五免费班车预约（选座+审批流）或取消预约（默认 `dryRun=true`） |
| `njfu_repair_records` | 查询一站式在线报修（新庄校区）记录与单条流程审批处理日志 |
| `njfu_repair_submit` | 提交新庄校区一站式校园报修（支持附带现场故障图片，默认 `dryRun=true`） |

</details>

<details>
<summary><b>6. 图书馆（8 个：图书借阅 5 + 座位/研修间只读与学习统计 3）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_lib_profile` | 读者账户总览（读者证状态、可借上限、欠费、违章、各分馆借阅规则、书单及通知） |
| `njfu_lib_loans` | 查询当前在借图书、历史借阅、预约/委托借书及违章记录 |
| `njfu_lib_search` | 馆藏书目检索（含实时在架可借册数与仅看在架筛选）、热门借阅榜与新书通报 |
| `njfu_lib_book_detail` | 查看单本图书书目详情及全校实体复本实时馆藏位置与应还日期 |
| `njfu_lib_action` | 在线续借在借图书（单本或全部）与取消预约/委托（默认 `dryRun=true`） |
| `njfu_seat_rooms` | 经 WebVPN 查全馆 8 层实时余座与靠窗/角落/安静空座及空闲时段（仅查询，不支持选座/预约） |
| `njfu_seat_status` | 经 WebVPN 查信用分、当前有效预约、历史记录与学习时长统计（支持可选 `deductTempLeave=true` 限频扣除暂离） |
| `njfu_lib_spaces` | 经 WebVPN 查图书馆 5F 研修间与投影仪空间实时空闲时段、人数/时长规则及个人空间预约记录（仅查询） |

</details>

<details>
<summary><b>7. 文体演出预约与融合门户（14 个：新庄/白马羽毛球 3 + 淮安羽毛球 3 + 艺术演出 2 + 门户 5 + 教师主页 1）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_xz_badminton_status` | 新庄 / 白马校区羽毛球馆开放公告、下周可约日期范围、个人预约记录与系统通知（白马传 `campus="baima"`） |
| `njfu_xz_badminton_grid` | 查询新庄校区（羽毛球馆 1-9 号场 & 综合馆 10-15 号场）或白马校区羽毛球馆各时段实时空场余量 |
| `njfu_xz_badminton_action` | 预约或取消新庄 / 白马校区羽毛球场地（默认 `dryRun=true`） |
| `njfu_badminton_status` | 淮安校区羽毛球馆配额、剩余取消次数、封禁状态、规则、我的预约、候补与通知 |
| `njfu_badminton_grid` | 查询淮安校区开放日期与各场地实时空场网格（支持仅看学生场与仅看可约） |
| `njfu_badminton_action` | 淮安校区预约场地、取消预约、加入/取消/确认候补、通知全部已读（默认 `dryRun=true`） |
| `njfu_art_events` | 查询学校艺术演出 / 剧场室内活动列表、可约状态、场次详情余座与本人已选座位 |
| `njfu_art_action` | 艺术演出选座预约或退座取消（默认 `dryRun=true`） |
| `njfu_ehall_card` | 融合门户一卡通余额速查（可选附带图书已借册数与当前教学周） |
| `njfu_ehall_notices` | 通知公告与校园资讯（自动匹配所属学院、南林要闻与全校各部门栏目） |
| `njfu_ehall_tasks` | 融合门户「我的任务」（全校统一待阅办/已阅办/我的申请/流程跟踪，默认合并 aPaaS 流程待办） |
| `njfu_ehall_schedule` | 融合门户「我的日程」（个人与共享日历事件及日程分类查询） |
| `njfu_ehall_email` | 融合门户校内邮箱绑定状态、未读邮件数与近期收件摘要 |
| `njfu_teacher_search` | 公开检索官方教师主页（无需登录），按姓名/学院/学科/职称搜索或查看教师完整简介与邮箱 |

</details>

---

## 免责声明与开源协议

- 本项目为南京林业大学学生开源工具，与学校官方无隶属关系，仅供个人学习与便捷查询使用。请合理控制查询频率，遵守校园信息系统相关管理规定。
- 采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) 协议发布。
