<div align="center">

# 南京林业大学 MCP (`njfu-mcp`)

**让任意 AI 助手直接接入南京林业大学校园服务：查课表成绩、一卡通账单、办智慧学工请假销假、图书借阅、查图书馆空座、统计图书馆学习时长、约羽毛球场与白马班车。**

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-2E8B57)](#快速安装与接入)
[![MCP Protocol](https://img.shields.io/badge/MCP-STDIO%20%7C%20Streamable%20HTTP-6366F1)](https://modelcontextprotocol.io/)
[![Docker Ready](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-F59E0B)](LICENSE)

[功能一览](#-能做什么) · [更新日志](#-更新日志) · [使用示例（请假全流程）](#-使用示例以请假全流程为例) · [快速安装（MCP + Skill）](#-快速安装与接入) · [全部 38 个工具](#-全部工具列表共-38-个)

</div>

---

## ✨ 能做什么

`njfu-mcp` 基于 Python 标准库实现，共 **38 个标准 MCP 工具**，一次统一身份认证即可全自动复用会话；图书馆系统已内置官方代理，无需校园网：

| 模块 | 支持的能力 |
| :--- | :--- |
| **🎓 教务系统** | 教学周历、个人课表（含未排课/集中实践与完整名册）、全校班级/教师/课程课表、空教室查询、5 类成绩（课程/等级考/认定/形势与政策/发展加分）、考试安排与考试事务（补考/缓考/免听/重修）、学籍卡片、执行计划与学习完成情况审核报告（按属性/性质/体系及跨专业对比）、学业预警、选课结果、可信证明记录 |
| **📝 智慧学工 · 请假** | 请假/续假申请、自动匹配请假类型与天数校验、审批流程日志追踪、**全流程系统通知返回**、销假、草稿管理、撤回与撤销 |
| **💳 一卡通管理** | 电子账户实时余额、卡片状态（挂失/冻结/自动圈存）、每笔消费/充值/退款流水明细（商户/位置/时间/余额）、区间收支统计 |
| **📢 融合门户通知** | 自动识别所属学院的「通知公告」、南林要闻及全校各部门站点栏目资讯 |
| **📚 图书借阅系统** | 读者证与各分馆借阅规则、欠费/违章/催还通知、当前在借与历史借阅、馆藏书目实时在架检索、单本复本分布、**在线续借**与取消预约 |
| **🪑 图书馆座位与学习统计** | 内置官方 WebVPN 校内外通用（暂不支持选座/预约）：查全馆 8 层实时余座与**靠窗/角落/安静**空位及空闲时段；支持查询**信用分、当前有效预约、历史记录**与**学习时长统计**（总学时、有效场次、打卡天数、最长连续天数、按日/按周/按月/按区域分布，支持可选扣除暂离时长并内置频率保护） |
| **🏸 淮安羽毛球预约** | 配额/剩余取消次数/爽约状态/规则、开放日期与场地实时空场网格、**预约/取消**、候补队列与通知已读 |
| **🚌 白马班车预约** | 常规/周五免费班车双向（新庄↔白马）发车时刻与 46 座位查询、个人预约与流程待办/审批日志、**预约与取消** |

> [!TIP]
> **全平台通用**：支持 **STDIO**（豆包电脑版、WorkBuddy、Cherry Studio、Cursor、Claude Desktop、ChatGPT 等桌面 AI）与 **Streamable HTTP**（手机端 AI App、网页端及远程自托管）。

---

## 📅 更新日志

- **2026-12-24 · 修复限流报错问题、新增部分功能**
- **2026-12-24 · 图书馆座位查询与学习统计 上线**
  - 新增官方 WebVPN 代理层（校外和云端 Docker 均可直连校内系统）；
  - 新增 `njfu_seat_rooms`：支持全馆 8 层实时余座汇总，以及按楼层/区域/靠窗·角落·安静偏好/时段查看空闲座位；
  - 新增 `njfu_seat_status`：支持查询信用分、当前有效预约、历史记录及学习时长统计（总学时、有效场次、打卡天数、最长连续天数、按日/按周/按月/按区域分布），并支持可选限频扣除暂离时长。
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

审批通过、返校后，你只需再说一句：

> **你**：帮我查下请假通知，顺便把这条假销掉。

AI 自动调用 `njfu_zhxg_leave_detail` 拉取审批通过与「销假提醒」通知，再通过 `njfu_zhxg_leave_action(action="report_back", dryRun=true)` 预演并在你确认后完成销假，同时返回销假审批结果。

---

## 🚀 快速安装与接入

> [!IMPORTANT]
> **本项目由「MCP 服务 + 配套 Skill」两部分组成。** 请按下方顺序完成接入，装好配套 Skill 后，新开对话应该可以直接提问（如“明天有什么课”“帮我请个事假”）即可自动触发，无需指定。

### 第一步：接入 MCP 服务

#### 方式一：桌面 AI 客户端（`uvx` / `pip` 一行接入）

适用于豆包电脑版、WorkBuddy、Cherry Studio、Cursor、Claude Desktop、ChatGPT 等任意支持 MCP 的桌面 AI 客户端。

**使用 `uvx`（免安装，推荐）**

在客户端的 MCP 配置中添加：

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

> 若直接从 Git 仓库运行，可将 `"args"` 写为 `["--from", "git+https://github.com/ZilaiWang/njfu-mcp", "njfu-mcp"]`。

**或使用 `pip` 安装到本地**

```bash
pip install njfu-mcp
# 从本地源码安装：pip install .
```

安装后在客户端中配置命令为 `njfu-mcp`：

```json
{
  "mcpServers": {
    "njfu-mcp": {
      "command": "njfu-mcp"
    }
  }
}
```

---

#### 方式二：Docker 自托管（Streamable HTTP，支持手机与远程 AI）

项目提供完整的 [Dockerfile](Dockerfile) 与 [docker-compose.yml](docker-compose.yml)，内置非 root 运行、命名卷持久化会话、Bearer Token 鉴权与 `/healthz` 健康检查：

```bash
# 1. 生成强随机访问令牌并启动服务（默认监听 127.0.0.1:8765）
export NJFU_MCP_TOKEN="$(openssl rand -hex 24)"
docker compose up -d --build

# 2. 验证健康检查
curl http://127.0.0.1:8765/healthz
```

通过 Nginx / Caddy / Cloudflare Tunnel 为 `http://127.0.0.1:8765` 提供 HTTPS 域名后，在手机端 AI App 或 ChatGPT「流式 HTTP」中填写：

- **服务器 URL**：`https://<你的域名>/mcp`
- **Auth Token / Bearer 令牌**：`Bearer <NJFU_MCP_TOKEN>`

也可以不经 Docker 直接以命令行启动 HTTP 服务：

```bash
njfu-mcp --http --host 127.0.0.1 --port 8765 --token "<强随机密钥>"
```

> [!IMPORTANT]
> 监听非回环地址时必须设置 `--token`（或环境变量 `NJFU_MCP_TOKEN`），否则服务会直接拒绝启动，防止校园账号暴露公网。

---

### 第二步：安装配套 Skill（必装）

[`skills/njfu-mcp/`](skills/njfu-mcp/SKILL.md) 是本项目的**必装配套组件**，内含模糊意图触发、口语时间自动补全、自然语言确认流程以及全部 38 个工具参数速查（[`references/tools.md`](skills/njfu-mcp/references/tools.md)）。

运行一行命令自动安装，或直接将仓库中的 `skills/njfu-mcp/` 文件夹导入客户端的 Skills 目录：

```bash
npx skills add ZilaiWang/njfu-mcp
```

> 如所用的客户端暂不支持直接安装 Skill，也可将 [`skills/njfu-mcp/SKILL.md`](skills/njfu-mcp/SKILL.md) 正文复制到助手的系统提示词 / 自定义指令中。

---

### 第三步：首次登录

统一身份认证首次在新设备登录时，学校会要求完成一次短信双因子验证；验证通过后 `njfu-mcp` 会自动将本机绑定为**可信设备**，之后所有查询与续期均全自动完成，无需再次收短信。

支持以下两种方式（任选其一）：

1. **直接在 AI 对话中完成**
   - 告诉 AI 你的学号与密码，调用 `njfu_login_begin`（仅保存至本机 `0600` 凭据文件，不回显）；
   - 收到学校短信后把 6 位验证码发给 AI，调用 `njfu_login_verify(code="...")` 即完成绑定。
2. **在终端一步完成**
   ```bash
   # 本地安装
   njfu-mcp --login

   # Docker 部署
   docker compose exec -it njfu-mcp njfu-mcp --login
   ```

---

## 🧰 全部工具列表（共 38 个）

<details open>
<summary><b>诊断与认证（4 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_status` | 离线检查本机凭据权限、熔断状态与可选公网入口探测（绝不读取密码或 Cookie） |
| `njfu_login_begin` | 登录统一身份认证（可选写入本机 `0600` 凭据），新设备自动发送双因子短信 |
| `njfu_login_verify` | 提交短信验证码，自动设为可信设备并持久化会话 |
| `njfu_refresh_login` | 复用现有 TGC 换票续期或强制重登 |

</details>

<details>
<summary><b>教务系统 · 严格只读（12 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_jw_calendar` | 教学周历查看（开学日期、全部教学周 ISO 日期及今天所在教学周） |
| `njfu_jw_schedule` | 个人学期理论课表（精确节次与单双周，同时补全未排课/集中实践课程与课表备注） |
| `njfu_jw_lookup_schedule` | 全校班级课表 / 教师课表 / 课程课表查询 |
| `njfu_jw_classrooms` | 教室课表与空闲教室查询（本部 / 汤山 / 淮安 / 白马） |
| `njfu_jw_grades` | 课程成绩 / 等级考试 / 成绩认定 / 形势与政策 / 发展因素加分 |
| `njfu_jw_exams` | 考试安排查询（考场与座位号）及补考 / 缓考 / 免听 / 重修考试事务状态汇总 |
| `njfu_jw_profile` | 学籍卡片（身份证、手机号、邮箱、住址自动脱敏） |
| `njfu_jw_plan` | 执行计划 / 培养方案及完成情况 / 教学进程 / 学习完成情况审核报告（按属性·按性质·按体系，含已修与正修读学分及跨专业对比）/ 学业预警查询 |
| `njfu_jw_selection` | 学生预选查询 / 选课结果查询（严格只读） |
| `njfu_jw_certificates` | 可信证明可生成类型与历史生成记录查看（严格只读） |
| `njfu_jw_modules` | 列出当前账号可用的教务功能菜单与路径 |
| `njfu_jw_page` | 受限只读抓取 `/jsxsd/` 站内查询页（自动拦截写路径与外站链接） |

</details>

<details>
<summary><b>智慧学工 · 请假全流程（5 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_zhxg_leave_list` | 查询「我的请假」与关联销假记录，默认附带未读数与近期流程通知 |
| `njfu_zhxg_leave_detail` | 查看单条请假详情、审批流程日志、销假状态及关联全流程通知 |
| `njfu_zhxg_leave_notifications` | 专查请假/销假各环节通知（提交、审批通过/退回、销假提醒、销假通过）与通知原文 |
| `njfu_zhxg_leave_apply` | 发起请假或续假申请（默认 `dryRun=true` 预演校验，确认后提交并返回通知） |
| `njfu_zhxg_leave_action` | 执行销假、提交草稿、撤回/撤销请假或销假、删除草稿（默认 `dryRun=true`） |

</details>

<details>
<summary><b>一卡通与融合门户（4 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_icard_summary` | 一卡通电子账户余额、卡片状态（挂失/冻结/自动圈存）、脱敏银行卡及区间收支统计 |
| `njfu_icard_bills` | 查询付款/充值/退款流水明细（金额、余额、商户、支付方式、位置、时间与订单号） |
| `njfu_ehall_card` | 融合门户一卡通余额查询（可选附带图书已借册数与当前教学周） |
| `njfu_ehall_notices` | 通知公告与校园资讯（自动匹配所属学院、南林要闻与全校各部门栏目） |

</details>

<details>
<summary><b>图书借阅系统（5 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_lib_profile` | 读者账户总览（读者证状态、可借上限、欠费、违章、各分馆借阅规则、书单及通知） |
| `njfu_lib_loans` | 查询当前在借图书、历史借阅、预约/委托借书及违章记录 |
| `njfu_lib_search` | 馆藏书目检索（含实时在架可借册数与仅看在架筛选）、热门借阅榜与新书通报 |
| `njfu_lib_book_detail` | 查看单本图书书目详情及全校实体复本实时馆藏位置与应还日期 |
| `njfu_lib_action` | 在线续借在借图书（单本或全部）与取消预约/委托（默认 `dryRun=true`） |

</details>

<details>
<summary><b>图书馆座位查询与学习时长统计（2 个，仅只读，内置 WebVPN 校内外通用）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_seat_rooms` | 查询全馆 8 层实时余座；传入楼层/区域与位置偏好（靠窗、南侧靠窗、北侧靠窗、角落、安静）或时段可查看具体空闲座位与空闲时段（仅查询，不支持选座/预约） |
| `njfu_seat_status` | 查询信用分、当前有效预约、历史记录与学习时长统计（总学时、有效场次、打卡天数、最长连续天数、按日/按周/按月/按区域分布），支持可选 `deductTempLeave=true` 限频扣除暂离时长 |

</details>

<details>
<summary><b>淮安羽毛球预约与白马班车预约（6 个）</b></summary>

| 工具名 | 说明 |
| :--- | :--- |
| `njfu_badminton_status` | 淮安校区羽毛球馆配额、剩余取消次数、封禁状态、规则、我的预约、候补与通知 |
| `njfu_badminton_grid` | 查询开放日期与各场地实时空场网格（支持仅看学生场与仅看可约） |
| `njfu_badminton_action` | 预约场地、取消预约、加入/取消/确认候补、通知全部已读（默认 `dryRun=true`） |
| `njfu_bus_schedules` | 查询白马班车指定日期双向（新庄↔白马）可约发车时间，及周五免费班车 46 个座位号 |
| `njfu_bus_records` | 查询本人常规/周五免费预约记录及流程中心待办/我发起/我处理/抄送与审批日志 |
| `njfu_bus_action` | 发起常规班车预约、周五免费班车预约（选座+审批流）或取消预约（默认 `dryRun=true`） |

</details>

---

## 免责声明与开源协议

- 本项目为南京林业大学学生开源工具，与学校官方无隶属关系，仅供个人学习与便捷查询使用。请合理控制查询频率，遵守校园信息系统相关管理规定。
- 采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) 协议发布。
