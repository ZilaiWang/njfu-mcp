# 图书馆余座与本人学习统计

座位模块只公开两个只读工具。不提供具体选座、预约及变更入口。班车、羽毛球和图书借阅仍沿用原项目逻辑。仅限本人在校方允许的范围内使用。

## 推荐的在线净时长查询

在项目根目录执行 `python -m pip install .`，在自己的设备按主项目说明登录 MCP。使用标准输入输出客户端时，启动命令为 `python -m njfu_mcp`。普通在线统计使用标准库，无需安装 Edge、Playwright 或单独的统计项目，也不要求本地数据库。仅在账户及学校允许的范围内使用。

调用 `njfu_seat_status` 时选择 `source="online"`，建议从一天开始。没有设置本地库的用户默认使用 online。以前只根据列表估算的功能可通过 `source="list"` 调用。配置本地库时，省略来源仍保持离线查询。

1. 在线模式复用当前 MCP 登录会话。会话失效时提示本人重新登录，不自动输入密码或重放整批查询。
2. 只从本次本人预约列表中取已结束的单人预约编号。完成去重后串行读取操作明细。工具不接受指定编号。以网页分钟精度核对签到、结束和每一次暂离与返回。列表时间缺失时可按完整操作明细计算，列表与明细时间冲突时排除。
3. 只输出汇总，不保存新明细。确认 `truncated`、`detailsComplete` 与 `excluded` 后再解读时长。系统自动结束会扣除已配对的暂离并单列为估算。缺页、未知动作、时间不一致或连续暂离时不会改用预约时段补算。
4. 单次最多查询 10 条已结束预约，每条最多 5 页操作，每页请求 10 条。预约列表每页请求 50 条，最多 10 页。串行翻页和明细请求之间至少等待 1 秒。上限属于客户端保护措施，无法据此推断学校的允许范围。超出时会标记未完整覆盖，不会自动拆分日期反复调用。

已用少量本人记录核对签到、暂离、返回、手机结束与系统结束。多次暂离、明细跨页、异常与限量处理另用合成数据测试。不能据此保证其他账号或整学期的覆盖率。

## 可选的网页明细查询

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
python -X utf8 -m unittest discover -s tests -p test_seat_*.py -v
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
| 联网核对已同步的明细 | `njfu_seat_status` | `{"source":"matched","dateFrom":"2000-01-01","dateTo":"2000-01-31"}` |
| 在线明细扣除暂离 | `njfu_seat_status` | `{"source":"online","dateFrom":"2000-01-01","dateTo":"2000-01-02"}` |
| 在线列表估算 | `njfu_seat_status` | `{"source":"list","dateFrom":"2000-01-01","dateTo":"2000-01-31"}` |

如要验证浏览器模式，可设置环境变量 `NJFU_TEST_EDGE=1`，执行 `python -m unittest discover -s tests -p test_seat_browser.py`。这组测试只使用本地合成网页。

### 数据来源与隐私

- 设置了 `NJFU_STUDY_DB` 时默认查询本机库。未设置则默认在线。各模式不会把同一预约的在线时长和本地时长相加。显式选 local 时，数据库缺失、无效或未配置都会报错，不会转为联网。
- local 需要先用独立的 njfu-library-stats 同步或导入个人明细。只读打开已有 SQLite 库，无需 MCP 登录，不执行同步或迁移。只统计已入库的预约，未入库的违约和缺失记录无法从库中还原。空结果不代表从未到馆。
- matched 需要本人已有的本地库和 MCP 认证。它联网查本人列表，按预约编号的本地摘要、签到分钟和实际结束分钟核对，再从匹配的本地时间线复算。它不打开 Edge，不会从学校下载新操作明细，不会把本地记录发到学校。只想查看已同步的时长时，使用 local 即可。
- matched 的 `excluded` 中，`missingDetails` 表示本机无对应编号或缺少可核对的编号，`invalidEvents` 表示操作明细不完整，`changedBoundaries` 表示首尾时间不一致。以上情况不累加预约时长。相同编号和起止时间无法证明期间的每次暂离都没被修订，必要时请本人核对。禁止不同用户共用同一个数据库。
- online 和余座查询沿用提供的 njfu-mcp 校园认证及 WebVPN 访问方式，与独立项目的 Playwright 会话分离。请在本人设备正常完成 MCP 登录。查询按串行方式进行，每页请求 50 条，最多 10 页，页间至少等 1 秒。这是客户端保护上限。短期列表已核对。单人预约可从唯一成员字段补读签到时间，已结束状态可能保留使用中标记。实测列表未提供成对的暂离与返回记录。长期可查范围和实际分页仍需核实。
- 仅在个人受信环境配置。能访问该 MCP 的客户端也能收到按日和区域汇总，可能将结果发送给模型。不要在多人共享服务上配置个人库。工具参数不接受本地路径、账号、座位编号或 URL。不要上传数据库、日志和登录文件。

### 如何解读 studyStats

日期按北京时间，包含起止日。省略结束日时取今天，省略起始日时回溯 89 天。学期按校历显式指定两端。先裁剪区间，再跨午夜分配到各日。每次预约保留整分钟。

- `recorded` 由完整操作明细计算。签到后开始累计，暂离停表，返回继续，按结束操作停止。合成示例中，09:00 签到，10:00 暂离，10:20 返回，12:20 结束，得到 200 − 20 = 180 分钟。
- `estimated` 单独报告。在线、网页与本地明细中的系统结束按估算处理，扣除已配对暂离。list 模式只有实际签到与实际结束时，计两者之差，无法确认暂离，`awayMinutes` 为 null。上例如果只看到首尾则为估算 200 分钟。没有可计算的记录时请看 `sessions` 和 `excluded`，不能把空分组当作已验证的零出勤。
- 两组分别提供 `minutes`、`awayMinutes`、`sessions`、`activeDays`、`averageMinutesPerActiveDay`、`longestSessionMinutes` 和 `longestStreakDays`。按日、ISO 周、月、楼层、区域的字典值均为分钟。同名区域按名称汇总。分组的活跃天数可能重叠。
- `excluded` 给出未计入数量。在线跳过取消、违约、进行中、缺少实际时间、缺少标识或编号冲突的记录，重复记录只计一次。不同记录重叠时整组剔除待核对。缺失时间不会用计划时段或当前时刻补齐。
- 在线 `truncated=true` 表示达到上限或整页没有新编号，应缩小查询范围。`false` 仅表示客户端遇到短页，并不证明校方返回了所有记录。跨日裁剪仅适用于已经返回的记录。

### 操作记录完整性

查询前保持操作类型为全部。网页明细核对每页的总条数，分页重叠、重复行、缺页、暂离未返回或动作无法识别时，不能认定净时长。若服务端直接过滤了一整对暂离和返回并同时减少总数，仅凭首尾时间无法发现。明细总数必须来自未筛选的查询，不能直接用已收集行数替代。

`adapters/seat_events.py` 只接收规范化后的事件和总数，不接受任意请求地址或登录信息。离线执行 `python -m unittest discover -s tests -p test_seat_events.py` 可验证缺整对记录、重复明细和多次暂离。在线 `detailsComplete` 表示本次返回的符合条件预约是否均通过明细核验，不能证明校方返回了所有历史。请关注 `incompleteDetails`（不完整）、`invalidEvents`（不支持的编码或操作序列）、`changedBoundaries`（首尾不符）和 `detailLimit`（超限）。

### 维护

`duration.py`、`study_stats.py`、`study_db.py` 沿用独立项目的计时规则。前两个模块负责计算，第三个只读 SQLite。本地查询支持按编号复核，更新计时规则时请运行两侧测试。在线字段映射单独放在 `adapters/seat_history.py`，可选的网页读取在 `adapters/seat_browser.py`，只读访问与分页在 `adapters/libseat.py`，工具声明和参数约束在 `service.py`。
