# 图书馆余座与本人学习统计

座位模块只公开两个只读工具。不提供具体选座、预约及变更入口。班车、羽毛球和图书借阅仍沿用原项目逻辑。仅限本人在校方允许的范围内使用。

## 一次安装，读取网页操作明细

在本仓库根目录安装带浏览器支持的 MCP。只需要这一个项目，无须另外部署统计服务或准备数据库。此方式需要桌面环境、Microsoft Edge 和带 Tk 的 Python。普通列表与本地查询仍只用标准库。

```powershell
python -m pip install ".[browser]"
python -m njfu_mcp --study-browser webvpn
```

本机 MCP 客户端使用同一 Python，启动参数为 `-m njfu_mcp --study-browser webvpn`。校园网直连可将 `webvpn` 换为 `campus`。未启用该参数或使用 HTTP 服务时无法启动浏览器。客户端应留出本人登录与逐条查询的时间。

1. 明确选择 `njfu_seat_status` 的 `source="browser"` 并指定短日期范围。在弹出的临时 Edge 中自行登录，等门户首页或座位首页加载完成后，在本地确认窗口点确定。WebVPN 模式沿融合门户进入座位系统，也可先手动进入个人预约再确认。
2. 脚本读取网页当前勾选的状态，请包含已结束，并保持操作类型为全部。程序通过「更多功能 → 操作记录」逐条读本人已结束预约，核对明细总数及分页。登录过期、访问受限或缺页时停止。每次最多 10 条明细、5 页预约列表，每条最多 5 页操作。只在内存中统计，结束即关闭临时会话，不复用其他浏览器的凭据。
3. 按 `recorded` 和 `estimated` 分组查看。先确认 `truncated` 和 `excluded`，部分读取不能作为全期总数。浏览器不会把本次查询写入 SQLite。

## 快速验证

在 njfu-mcp 根目录运行。以下测试全部离线，使用合成响应和临时数据库。

```powershell
python -X utf8 -m unittest discover -s tests -p test_libseat.py -v
python -X utf8 -m unittest discover -s tests -p test_study_stats.py -v
```

在 MCP 客户端选择本机 Python 和参数 `-X utf8 -m njfu_mcp`，将工作目录设为解压后的 njfu-mcp 根目录。也可直接在这个目录启动标准输入输出服务。使用本地模式时请先设置环境变量，将下面的示例路径换成本人的数据库绝对路径。

```powershell
$env:NJFU_STUDY_DB = 'D:\njfu-library-stats\data\library.sqlite3'
python -X utf8 -m njfu_mcp
```

| 想查什么 | MCP 工具 | 示例参数 |
|---|---|---|
| 图书馆当前余座 | `njfu_seat_rooms` | `{}` |
| 二层 A 区余座 | `njfu_seat_rooms` | `{"floor":"二层","roomName":"A区"}` |
| 本地已同步的月度统计 | `njfu_seat_status` | `{"source":"local","dateFrom":"2000-01-01","dateTo":"2000-01-31"}` |
| 网页明细扣除暂离 | `njfu_seat_status` | `{"source":"browser","dateFrom":"2000-01-01","dateTo":"2000-01-02"}` |
| 在线列表估算 | `njfu_seat_status` | `{"source":"online","dateFrom":"2000-01-01","dateTo":"2000-01-31"}` |

如要验证浏览器模式，可设置环境变量 `NJFU_TEST_EDGE=1`，执行 `python -m unittest discover -s tests -p test_seat_browser.py`。这组测试只使用本地合成网页。

### 数据来源与隐私

- 设置了 `NJFU_STUDY_DB` 时默认查询本机库。未设置则默认在线。每次只用一种来源。显式选 local 时，数据库缺失、无效或未配置都会报错，不会转为联网。
- local 需要先用独立的 njfu-library-stats 同步或导入个人明细。只读打开已有 SQLite 库，无需 MCP 登录，不执行同步或迁移。只统计已入库的预约，未入库的违约和缺失记录无法从库中还原。空结果不代表从未到馆。
- online 和余座查询沿用提供的 njfu-mcp 校园认证及 WebVPN 访问方式，与独立项目的 Playwright 会话分离。请在本人设备正常完成 MCP 登录。查询按串行方式进行，每页请求 50 条，最多 10 页，页间至少等 1 秒。这是客户端保护上限。短期列表已核对。单人预约可从唯一成员字段补读签到时间，已结束状态可能保留使用中标记。实测列表未提供成对的暂离与返回记录。长期可查范围和实际分页仍需核实。
- 仅在个人受信环境配置。能访问该 MCP 的客户端也能收到按日和区域汇总，可能将结果发送给模型。不要在多人共享服务上配置个人库。工具参数不接受本地路径、账号、座位编号或 URL。不要上传数据库、日志和登录文件。

### 如何解读 studyStats

日期按北京时间，包含起止日。省略结束日时取今天，省略起始日时回溯 89 天。学期按校历显式指定两端。先裁剪区间，再跨午夜分配到各日。每次预约保留整分钟。

- `recorded` 由完整操作明细计算。签到后开始累计，暂离停表，返回继续，按结束操作停止。合成示例中，09:00 签到，10:00 暂离，10:20 返回，12:20 结束，得到 200 − 20 = 180 分钟。
- `estimated` 单独报告。本地与网页系统结束按估算处理，扣除已配对暂离。在线列表只有实际签到与实际结束时，计两者之差，无法确认暂离，`awayMinutes` 为 null。上例如果只看到首尾则为估算 200 分钟。没有可计算的记录时请看 `sessions` 和 `excluded`，不能把空分组当作已验证的零出勤。
- 两组分别提供 `minutes`、`awayMinutes`、`sessions`、`activeDays`、`averageMinutesPerActiveDay`、`longestSessionMinutes` 和 `longestStreakDays`。按日、ISO 周、月、楼层、区域的字典值均为分钟。同名区域按名称汇总。分组的活跃天数可能重叠。
- `excluded` 给出未计入数量。在线跳过取消、违约、进行中、缺少实际时间、缺少标识或编号冲突的记录，重复记录只计一次。不同记录重叠时整组剔除待核对。缺失时间不会用计划时段或当前时刻补齐。
- 在线 `truncated=true` 表示达到上限或整页没有新编号，应缩小查询范围。`false` 仅表示客户端遇到短页，并不证明校方返回了所有记录。跨日裁剪仅适用于已经返回的记录。

### 维护

`duration.py`、`study_stats.py`、`study_db.py` 与独立项目使用同一份源码快照。前两个模块负责计算，第三个只读 SQLite。更新时同步三份文件并运行两侧测试。在线字段映射单独放在 `adapters/seat_history.py`，可选的网页读取在 `adapters/seat_browser.py`，只读访问与分页在 `adapters/libseat.py`，工具声明和参数约束在 `service.py`。
