<div align="center">

# 南京林业大学 MCP (`njfu-mcp`)

**让任意 AI 助手直接接入南京林业大学校园服务：查课表成绩、看一卡通账单、办智慧学工请假销假、借还续借图书、约羽毛球场与白马班车。**

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-2E8B57)](#快速安装与接入)
[![MCP Protocol](https://img.shields.io/badge/MCP-STDIO%20%7C%20Streamable%20HTTP-6366F1)](https://modelcontextprotocol.io/)
[![Docker Ready](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

[功能一览](#-能做什么) · [使用示例（请假全流程）](#-使用示例以请假全流程为例) · [快速安装](#-快速安装与接入) · [配套 Skill](#-配套-skill让-ai-新对话主动调用本-mcp) · [全部 36 个工具](#-全部工具列表共-36-个) · [安全机制](#-安全与可靠性设计)

</div>

---

## ✨ 能做什么

`njfu-mcp` 基于纯 Python 标准库实现，**零第三方依赖**，覆盖南京林业大学 **7 大常用校园系统**（共 **36 个标准 MCP 工具**），一次统一身份认证即可全自动复用会话：

| 模块 | 支持的能力 |
| :--- | :--- |
| **🎓 教务系统** | 教学周历、个人课表、全校班级/教师/课程课表、空教室查询、5 类成绩（课程/等级考/认定/形势与政策/发展加分）、考试安排、学籍卡片、执行计划与培养方案完成度、选课结果、可信证明记录 |
| **📝 智慧学工 · 请假** | 请假/续假申请、自动匹配请假类型与天数校验、审批流程日志追踪、**全流程系统通知返回**、销假、草稿管理、撤回与撤销 |
| **💳 一卡通管理** | 电子账户实时余额、卡片状态（挂失/冻结/自动圈存）、每笔消费/充值/退款流水明细（商户/位置/时间/余额）、区间收支统计 |
| **📢 融合门户通知** | 自动识别所属学院的「通知公告」、南林要闻及全校各部门站点栏目资讯 |
| **📚 图书借阅系统** | 读者证与各分馆借阅规则、欠费/违章/催还通知、当前在借与历史借阅、馆藏书目实时在架检索、单本复本分布、**在线续借**与取消预约 |
| **🏸 淮安羽毛球预约** | 配额/剩余取消次数/爽约状态/规则、开放日期与场地实时空场网格、**预约/取消**、候补队列与通知已读 |
| **🚌 白马班车预约** | 常规/周五免费班车双向（新庄↔白马）发车时刻与 46 座位查询、个人预约与流程待办/审批日志、**预约与取消** |

> [!TIP]
> **全平台通用**：支持 **STDIO**（Claude Desktop、Cursor、ChatGPT Desktop、Cherry Studio、Windsurf、Cline 等桌面 AI）与 **Streamable HTTP**（手机端 AI App、网页端及远程自托管）。

---

## 💬 使用示例：以「请假全流程」为例

把 `njfu-mcp` 接入 AI 客户端后，你只需要像平时聊天一样告诉 AI，即可安全走完**校验 → 预演确认 → 提交审批 → 查看通知 → 返校销假**的完整闭环：

```mermaid
flowchart LR
    A["1. 自然语言发起请假"] --> B["2. dryRun=true 预演校验<br/>自动匹配类型/天数/未销假检查"]
    B --> C["3. 用户确认信息"]
    C --> D["4. dryRun=false 正式提交<br/>返回审批节点 + 系统通知"]
    D --> E["5. 随时查询进度与通知<br/>提交 / 审批通过 / 销假提醒"]
    E --> F["6. 返校后一句话销假<br/>同样先预演再提交"]
```

### 对话示意

> **你**：帮我请个事假，明天 09:00 出校，后天 20:00 返校，事由是回家，地点写江苏南京。

AI 自动调用 `njfu_zhxg_leave_apply(..., dryRun=true)` 完成智慧学工前置校验（未提交）：

> **AI**：已为你完成智慧学工预演校验，确认无误后回复“确认提交”：
> - **请假类别 / 类型**：事假 · `1天以上-3天以内`（自动匹配）
> - **起止时间**：`2026-12-22 09:00` → `2026-12-23 20:00`（符合天数与无未销假校验）
> - **外出事由 / 地点**：回家 · 江苏南京（家长已知悉：是）

> **你**：确认提交。

AI 调用 `njfu_zhxg_leave_apply(..., dryRun=false)` 正式提交，并自动回查审批链与系统通知：

> **AI**：已提交成功！
> - **当前状态**：待辅导员审核
> - **系统通知**：`您的1天以上-3天以内在 待辅导员审核 环节提交`

审批通过、返校后，你只需再说一句：

> **你**：帮我查下请假通知，顺便把这条假销掉。

AI 自动调用 `njfu_zhxg_leave_detail` 拉取审批通过与「销假提醒」通知，再通过 `njfu_zhxg_leave_action(action="report_back", dryRun=true)` 预演并在你确认后完成销假，同时返回销假审批结果。

> [!NOTE]
> 不止请假——图书续借、羽毛球场预约、白马班车预约等**全部写操作**都遵循相同的「先 `dryRun=true` 预演校验 → 用户确认 → `dryRun=false` 正式执行」安全协议，避免 AI 误操作。

---

## 🚀 快速安装与接入

### 方式一：桌面 AI 客户端（`uvx` / `pip` 一行接入）

适用于 Claude Desktop、Cursor、ChatGPT Desktop（STDIO）、Cherry Studio、Windsurf、Cline、VS Code Copilot 等任意标准 MCP 客户端。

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

### 方式二：Docker 自托管（Streamable HTTP，支持手机与远程 AI）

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

## 🔐 首次登录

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

## 🧠 配套 Skill（让 AI 新对话主动调用本 MCP）

部分 AI 客户端在接入自定义 MCP 后，新开对话时并不会主动意识到可以调用校园工具。仓库内置了符合 **Agent Skills 开放标准** 的配套技能包 [`skills/njfu-mcp/SKILL.md`](skills/njfu-mcp/SKILL.md)（含完整路由表、组合查询流程、写操作 `dryRun` 安全守则与 [`references/tools.md`](skills/njfu-mcp/references/tools.md) 参数速查），装好后哪怕你只说一句“明天有什么课”“饭卡还剩多少钱”“帮我请个假”，AI 也会自动命中并正确调用。

- **方式 A：一行命令安装（支持 Claude Code / Cursor / Codex / Antigravity / OpenCode 等）**
  ```bash
  npx skills add ZilaiWang/njfu-mcp
  ```
- **方式 B：手动复制到各客户端的 Skills 目录**
  将本仓库的 `skills/njfu-mcp/` 文件夹复制到对应目录即可：
  - Claude Code：`~/.claude/skills/njfu-mcp/`
  - Cursor：`~/.cursor/skills/njfu-mcp/`
  - Codex：`~/.codex/skills/njfu-mcp/`
  - Antigravity：`~/.gemini/config/skills/njfu-mcp/`
- **方式 C：不支持 Skill 目录的客户端（如 ChatGPT / Cherry Studio / 手机端 App）**
  直接把 [`skills/njfu-mcp/SKILL.md`](skills/njfu-mcp/SKILL.md) 正文复制粘贴到助手的「系统提示词 / 自定义指令」中即可。

---

## 🧰 全部工具列表（共 36 个）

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
| `njfu_jw_schedule` | 个人学期理论课表（精确节次与单双周） |
| `njfu_jw_lookup_schedule` | 全校班级课表 / 教师课表 / 课程课表查询 |
| `njfu_jw_classrooms` | 教室课表与空闲教室查询（本部 / 汤山 / 淮安 / 白马） |
| `njfu_jw_grades` | 课程成绩 / 等级考试 / 成绩认定 / 形势与政策 / 发展因素加分 |
| `njfu_jw_exams` | 考试安排查询（自动汇总学期全部考试批次与考场座位号） |
| `njfu_jw_profile` | 学籍卡片（身份证、手机号、邮箱、住址自动脱敏） |
| `njfu_jw_plan` | 执行计划 / 培养方案及完成情况（应修与已修学分） / 教学进程查询 |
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

## 🛡️ 安全与可靠性设计

- **写操作默认预演**：教务模块严格只读，绝不触碰选课、退课、评教、改密接口；请假、销假、续借、羽毛球与班车预约等写操作默认 `dryRun=true`，预演校验并由用户确认后再正式提交。
- **防锁号熔断与温和限流**：密码错误或触发安全验证立即熔断停止重试；内置密码登录（3s）与发短信（30s）冷却、跨进程文件锁单飞续期与同域名限速。
- **本地隔离与隐私脱敏**：账号凭据与会话仅存于本机 `~/.config/njfu/`（容器内 `/data/njfu`），采用原子写入与 `0600` 权限；所有报错、日志、Cookie/JWT 与学籍敏感字段均自动脱敏。
- **结构化统一响应**：
  - 成功：`{"ok": true, "source": "<system>", "fetchedAt": "<ISO-8601>", ...}`
  - 失败：`{"ok": false, "error": {"kind": "...", "message": "...", "retryable": bool, "hint": "...", "tool": "..."}}`

---

## 🧪 开发与验证

```bash
# 运行离线单元测试（零网络请求）
python3 -W error -m unittest discover -s tests -v

# 离线检查本机配置权限与熔断状态
njfu-mcp --status

# 无登录态检测各校园系统公网入口连通性
njfu-mcp --probe

# 登录后执行全量只读接口验证
njfu-mcp --discover
```

## 📄 免责声明与开源协议

- 本项目为南京林业大学学生社区开源工具，与学校官方无隶属关系，仅供个人学习与便捷查询使用。请合理控制查询频率，遵守校园信息系统相关管理规定。
- 基于 [MIT License](LICENSE) 开源。
