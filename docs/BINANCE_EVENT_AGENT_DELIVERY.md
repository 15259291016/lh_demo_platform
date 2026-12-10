# 事件合约策略诊断 · 实施交付

版本 v1.1 ｜ 2026-12-09 ｜ 对应 `docs/BINANCE_EVENT_AGENT_IMPLEMENTATION.md` v1.1

> 第一轮按旧口径交付，复核 spec 后发现未对齐 §5.1「接手差异」表：状态码、统计字段、
> 覆盖区间、错误契约都是旧版。本版已按 v1.1 全量补齐。改动前文件备份在
> `.backup_20261209_1817/`（第一轮）和 `.backup_20261209_1840/`（v1.1 改造）。

## 一、做了什么

在 Binance → 事件合约的策略风控区加了「为什么没下单」入口。展开后按 **当前状态 → BTC/ETH 最新决策 → 近 60 分钟统计 → 证据列表 → AI 解读** 顺序展示，所有数字和时间来自后端同一份诊断快照，页面不自己算。

系统诊断与 AI 解读分开：诊断永远可读（不调模型），AI 解读按错误契约返回 502 指定文案，页面保留系统诊断。全程只读，不碰订单、风控、PID、策略进程。

## 二、v1.1 相对旧口径的对齐

| spec 要求 | 旧实现 | v1.1 现状 |
|---|---|---|
| §3.1 七个主状态 | `process_stopped`/`process_identity_unknown`/`blocked`/`data_stale`/`ready` | `stopped`/`unknown`/`risk_paused`/`settlement_pending`/`no_decisions`/`stale_data`/`ready`，按 spec 表格优先级 |
| 逐标的 `fresh/stale/missing` | 一个全局 `stale` 布尔 | `process.freshness` 按 BTC/ETH 分别判定，恰好 120s 为 fresh |
| `window.directional`/`blocked_by_reason`/`failed_attempts` | `signal`/`block_reasons`，无失败计数 | 全部改名 + `unattributed_failed_attempts`，`directional = opened + blocked` |
| `window.coverage = {status, intervals[]}` | 顶层字符串 `'完整覆盖'` | `complete/partial/none` + 左闭右开、不重叠的区间数组 |
| 结构化配置 + 订单数组 + `order:*` 证据 + `target.type` | config 是 JSON 字符串，无订单证据 | config 解成对象、contract_ids 整数数组、每笔关联订单一条带 `type:'order'` 的证据 |
| AI 输出回传 `snapshot_id` | 不回传 | `snapshot_id`/`summary`/`evidence_ids`/`next_step` 四字段齐全 |
| §2.1 重放保留原结果/时间/订单关联 | UPSERT 覆盖结果和时间 | 唯一键冲突只补空 `contract_id`，不覆盖结果、决策时间 |
| §3.3 错误契约 | 全部降级 200 + degraded | 模型不可用 → 502「模型暂不可用」；校验失败 → 502「解读结果校验失败」；409/429/422/500 各归其位 |

## 三、影响文件

| 文件 | 性质 | 内容 |
|---|---|---|
| `backend/event_contracts.py` | 改 | 三张表的可重复迁移；`by_id()` 按订单 ID 定位 |
| `backend/event_risk.py` | 改 | 决策冲突只补空关联（v1.1 §2.1）；风控事件快照、异常记录；与订单/状态同事务 |
| `backend/event_strategy.py` | 改 | `decision()` 返回阈值；`handle_signal()` 写 HOLD 决策，兼容简化风险桩 |
| `strategies/binance/event_direction/main.py` | 改 | 分阶段异常记录（行情/信号/开仓/结算），失败不推进去重游标 |
| `backend/event_diagnosis.py` | 新增/改 | 七状态、逐标的新鲜度、v1.1 window 字段、coverage 区间、结构化证据、快照缓存 |
| `backend/event_explain.py` | 新增/改 | AI 解读 Agent；只读快照工具；空证据允许空引用；模型/校验异常分类型抛出 |
| `backend/main.py` | 改 | 3 个路由 + §3.3 错误契约；复用 Binance 登录态 |
| `frontend/src/components/BinanceEventContracts.vue` | 改 | 诊断面板 v1.1 字段、coverage/失败计数展示、迟到响应丢弃、错误文案 |
| `backend/tests/test_event_diagnosis_records.py` | 新增 | 记录层 5 项 |
| `backend/tests/test_event_diagnosis.py` | 新增/改 | 诊断 8 项（七状态、coverage、window v1.1、结构化证据） |
| `backend/tests/test_event_explain.py` | 新增/改 | 解读 7 项（错误契约、空证据、snapshot_id 回传） |
| `backend/verify_event_diagnosis.py` | 新增/改 | §6.1 固定脱敏样本 + 变体，隔离账本可复现验收 |

**未改动**：两个 BTC 永续策略、Exness 模块、手动模拟下单、到期结算、风控保存与恢复的既有逻辑。

## 四、数据表与迁移

`runtime/binance_event_paper.sqlite3` 新增三张表，全部 `CREATE TABLE IF NOT EXISTS`，旧账本直接打开即升级，不删不改历史数据：

- `event_strategy_decisions`：唯一键 `(strategy_id, symbol, candle_open_ms)`，方向、未校准分数、上下阈值、`hold/opened/blocked`、原因码、关联订单号。重放不覆盖已有结果/时间/原因。
- `event_strategy_risk_events`：暂停/恢复时间、来源（`signal`/`confirm_save`/`manual`）、原因、触发时配置快照、UTC 当日已结算盈亏、订单 ID 数组。
- `event_strategy_errors`：发生时间、标的、阶段、错误类别、已知时关联 K 线；不进信号分母。

回退：停策略进程 → 用备份目录恢复旧程序 → 旧程序忽略新表，原账本照常读写。无需删表。

## 五、接口与错误契约

| 接口 | 鉴权 | 响应 |
|---|---|---|
| `GET /api/binance/event-contracts/diagnosis` | Binance 登录态，未登录 401 | `snapshot_id`/`as_of`/`process`（含 `freshness`）/`current_status`（含带 evidence_ids 的 `reasons`）/`latest_decisions`/`last_block`/`window`（含 `coverage`、`directional`、`blocked_by_reason`、`failed_attempts`、`unattributed_failed_attempts`）/`evidence` |
| `POST .../diagnosis/explain` | 同上；`{"snapshot_id":"..."}`，长度 1–128 | `snapshot_id`/`summary`/`evidence_ids`/`next_step` |
| `GET .../contract/{id}` | 同上；路径参数 `ge=1` | 单笔订单完整明细，未找到 404 |

| 场景 | 状态码 | `detail` |
|---|---|---|
| 未登录 | 401 | — |
| `snapshot_id` 缺失/超长 | 422 | FastAPI 校验明细 |
| 快照过期/淘汰/查无 | 409 | `诊断快照已过期或不存在，请刷新诊断后重试` |
| 已有解读执行中 | 429 | `已有 AI 解读正在执行，请稍后重试` |
| 解读模块初始化失败 | 500 | `AI 解读模块暂不可用` |
| Ollama 不可用 | 502 | `模型暂不可用` |
| 输出校验失败（三段不全/越界引用） | 502 | `解读结果校验失败` |
| 账本读取失败 | 502 | `事件合约诊断失败` |

空证据快照是 **200** 的降级摘要（回传同一 `snapshot_id`、空引用），不调用模型；页面保留系统诊断。前端等待上限 45 秒，超时后丢弃迟到的旧快照响应。

## 六、口径

- **窗口**：`[as_of - 60min, as_of)` 左闭右开；HOLD 只计观望，`directional = opened + blocked`，`blocked = blocked_by_reason` 各项之和；失败按发生时间统计，无标的计入 `unattributed_failed_attempts`。
- **覆盖**：`window.coverage.status` 为 `complete/partial/none`；`intervals[]` 左闭右开、按时间排序、互不重叠；缺口 = 窗口减区间。`reliable_from_ms` 可由构造参数注入（验收样本用 06:30 UTC），无决策时一律 `none`。
- **状态优先级**（§3.1 表格）：已确认停止 > 身份未知/缺采样 > 风控暂停（含当前日限额核对）> 到期待结算 > 无决策 > 数据过期 > 可评估。`reasons` 只含当前仍成立的原因并带 `evidence_ids`；历史拦截固定在 `last_block`。风控暂停与待结算同时存在时主状态 `risk_paused`，两条原因都列。
- **证据**：`dec:<id>`/`risk:<id>`/`err:<id>`/`order:<id>`；`target.type` 为 `order` 或 `risk_section`；AI 引用必须在本轮快照内。金额/未校准分数用十进制字符串，计数用整数，订单 ID 用整数。
- **时间**：统一 UTC 毫秒存储，接口输出北京时间；日盈亏限额注明 UTC 自然日。

## 七、验证结果

```
py_compile                                   通过
backend/tests                                84/84 通过
verify_event_diagnosis.py --no-ai            28/28 通过（§6.1 固定样本 + 变体）
verify_event_diagnosis.py（含真实 Ollama）    31/31 通过
npm run build                                通过
HTTP 健康 / 鉴权 / 字段 / 409 / 422 / 降级 / PID 只读  通过
```

§6.1 固定样本验收：三笔连亏订单 101/102/103、两条决策 301/302，主状态 `risk_paused`、日盈亏 -30 U、覆盖 `[06:30,07:00)` `partial`、BTC 方向 1/拦截 1、ETH 观望 1、订单证据三笔齐全。变体覆盖：重放保留原结果/时间、恢复后 `ready` 且历史拦截仍在、到期待结算 `settlement_pending`、双阻塞两条原因、逐标 freshness、进程停止/身份未知、过期快照。AI 引用实测为 `['dec:1','order:103','order:102','order:101','risk:1']`，全部落在快照内。

HTTP 端到端（登录态）：未登录 401/401、诊断 200 且字段为 v1.1 结构、过期快照 409、空 body 422、空证据解读 200 且回传同一 `snapshot_id`、诊断前后 PID 文件 mtime 不变。

真实账本当前无决策记录（`current_status.code = no_decisions`、`coverage.status = none`），因为记录层刚上线；策略继续跑就会填充。带证据的真实 AI 解读在隔离账本 + 真实 Ollama 下已验证。平台原有的 `/api/binance/event-contracts/quote` 和 `demo-performance` 仍因 `fapi.binance.com` 超时报 502，与本次改动无关。

## 八、复现命令

```powershell
cd E:\code\python\lh_demo_platform
$PY = C:\Users\Administrator\.conda\envs\lh-demo-0.1\python.exe

& $PY -m py_compile backend/event_contracts.py backend/event_risk.py backend/event_strategy.py backend/event_diagnosis.py backend/event_explain.py backend/main.py strategies/binance/event_direction/main.py
& $PY -m unittest discover -s backend/tests -v
& $PY backend/verify_event_diagnosis.py
npm --prefix frontend run build
```

后端与前端：

```powershell
cd backend; & $PY -m uvicorn main:app --host 127.0.0.1 --port 8000
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5176
```

## 九、接手入口

- 改诊断字段/状态口径 → `backend/event_diagnosis.py` 的 `snapshot()`、`_window()`、`_coverage()`。
- 改覆盖区间来源 → `EventDiagnosis(..., reliable_from_ms=..., coverage_intervals=...)` 构造参数。
- 改 AI 解读规则/输出 → `backend/event_explain.py` 的 `DOMAIN_PROMPT` 与 `_validate()`。
- 改错误文案 → `backend/main.py` 的 `event_contracts_explain()` 路由。
- 加记录类型 → `backend/event_contracts.py` 迁移 + `backend/event_risk.py` 写入方法。
- 改前端布局 → `BinanceEventContracts.vue` 的 `.diagnosis` 区块。

## 十、验收反馈修复记录（2026-12-09）

验收结论"暂不通过"的四项已全部修复并回归通过。

| 级别 | 问题 | 修复 | 位置 |
| --- | --- | --- | --- |
| 高 | 风控恢复后重放已处理信号多开一单，并给原 blocked 决策挂新订单 | `open_signal()` 幂等第一道闸门改为查决策表 `(strategy_id,symbol,candle_open_ms)`，已有最终决策直接短路；有订单关联沿用 `duplicate_signal`，无订单用 `duplicate_decision` | `backend/event_risk.py` |
| 中 | 覆盖起点用首条决策推断、无决策一律 none；页面显示毫秒戳 | `_coverage()` 有显式可靠区间时无决策也报 partial/complete；`coverage_note` 只看 status；intervals 补 `from_beijing/to_beijing`；新增 `BINANCE_DIAG_RELIABLE_FROM` 环境变量供生产声明可靠起点 | `backend/event_diagnosis.py`、`backend/main.py` |
| 中 | 诊断 502 把原始异常文本返回前端 | 改固定文案「事件合约诊断失败，请稍后重试」，`logger.exception` 记录的细节只留服务端日志 | `backend/main.py` |
| 中 | 验收脚本日期与 Spec 不一致、恢复变体直接改库、漏掉"恢复→重放→仍 3 笔"路径 | NOW 改回 2026-12-09 07:00 UTC；恢复走真实 `risk.resume()` 并重放校验订单仍 3 笔、决策未改写未挂新单 | `backend/verify_event_diagnosis.py` |

生产若要让"采集正常但无信号"显示完整覆盖，设置环境变量 `BINANCE_DIAG_RELIABLE_FROM`（UTC 毫秒或 ISO-8601，如 `2026-12-09T06:00:00+00:00`）；未配置时保持原行为（首条决策推断，无则 none）。

回归结果：`py_compile` 通过；backend 测试 86/86；`verify_event_diagnosis.py --no-ai` 41/41、含真实 Ollama 全 PASS；`npm run build` 通过；HTTP 诊断 200（覆盖带北京时分）/explain 过期快照 409/订单路径 422。回归用例已覆盖"确认恢复 → 重放 → 订单仍为 3 笔"。

## 十一、复验反馈修复记录（2026-12-09）

复验确认重复开仓、错误响应已修复；剩余一项：采集连续失败时覆盖仍报 complete。

| 级别 | 问题 | 修复 | 位置 |
| --- | --- | --- | --- |
| 中 | BTC/ETH 行情采集连续 10 分钟失败后覆盖仍返回 complete，未按 Spec 降 partial 并标缺口 | `_coverage()` 消费 `event_strategy_errors`：把 `quote`/`signal` 阶段失败点按 30s 采样周期聚成缺口，从可靠区间做差集挖除；有缺口时状态降 partial；`coverage` 新增 `gaps[]`（含北京时间），前端 `coverageLabel` 展示缺口 | `backend/event_diagnosis.py`、`BinanceEventContracts.vue` |

判定口径：一次行情/信号失败使该标的该轮无最终决策落表，按一个采样周期（30s）计缺口；相邻失败点间隔 ≤ 30s 合并为同一次连续故障，避免 10 分钟中断被拆成碎片。`open`/`settlement` 阶段失败不影响"是否记录决策"，不计入缺口（仍进 `failed_attempts`）。缺口 = 窗口 − intervals，与 Spec §2 rule6、§3.1 line69 一致。

回归结果：`py_compile` 通过；backend 测试 88/88（新增连续失败挖缺口、开仓失败不挖缺口两例）；`verify_event_diagnosis.py --no-ai` 47/47、含真实 Ollama 全 PASS，固定缺口变体验证缺口 `14:10–14:20`、可靠区间挖成两段、逐标失败计数 20；`npm run build` 通过；HTTP 诊断 200 且返回 `gaps[]`。

## 十二、复验反馈修复记录 · 二（2026-12-09）

复验确认 30s 固定采样断流已正确显示、错误响应已通过；剩余三项已修复。

| 级别 | 问题 | 修复 | 位置 |
| --- | --- | --- | --- |
| 中 | 按真实节奏（BTC/ETH 串行各超时 8s + sleep 30s）模拟后，10 分钟故障被切成 12 段可靠覆盖 | 合并窗口由单一 `SAMPLE_MS`（30s）扩为 `ROUND_MS = 30s + 2×8s = 46s`，按相邻失败点间距判定是否同一故障；14 轮串行超时现在合并为一段缺口 | `backend/event_diagnosis.py` `_failure_gaps()` |
| 中 | 故障从窗口开始前 15s 延续进窗口内 15s，仍报 complete | 窗口过滤由「`at_ms` 落在窗口内」改为「失败点覆盖区间 `[at_ms, at_ms+SAMPLE_MS)` 与窗口相交」，窗口前失败点参与聚类后再裁剪到左界，保留窗口内 45s 缺口 | `backend/event_diagnosis.py` `_failure_gaps()` |
| 中 | Ollama 引用合法但把「日亏 30U、连亏触发」误述为「触及 100U 限额」 | 新增 `_validate_facts()`：答案断言「达到/触及/超过 + 日限额」而系统 `current_status.reasons` 无对应日限额码时抛 `IncompleteExplain`（502 固定提示，前端降级系统摘要）；带否定的「未触及」放过 | `backend/event_explain.py` |

判定口径：连续故障的相邻失败点最远相隔一轮内两标的串行超时加 sleep（46s），据此设合并窗口；缺口裁剪后仍左闭右开、按时间排列、互不重叠。解读事实校验只拦明确因果矛盾，不做自由文本全数字比对，避免误伤正常复述。

回归结果：`py_compile` 通过；backend 测试 92/92（新增串行超时合并、跨窗口缺口、限额误判拦截、否定陈述放行四例）；`verify_event_diagnosis.py --no-ai` 52/52、含真实 Ollama 全 PASS；`npm run build` 通过；HTTP 诊断 200、返回 `gaps[]`。

## 十三、复验反馈修复记录 · 三（2026-12-09）

复验确认跨窗口缺口、串行超时、原「触及限额 100」误判均已通过；剩余两项已修复。

| 级别 | 问题 | 修复 | 位置 |
| --- | --- | --- | --- |
| 中 | 两笔到期订单结算请求也超时时，一轮达 62s（两笔结算 8s+8s + BTC/ETH 行情 8s+8s + sleep 30s），原 46s 合并窗口没算结算耗时，10 轮故障被切成 10 个缺口、中间时段误标可靠 | 合并窗口由 46s 扩为 `ROUND_MS = SAMPLE_MS + 2×QUOTE_TIMEOUT + 2×SETTLE_TIMEOUT = 62s`（完整一轮）；10 轮结算超时现在合并为一段连续缺口，缺口前后各一段可靠区间 | `backend/event_diagnosis.py` 常量 + `_failure_gaps()` |
| 中 | 「本次暂停由每日止损触发，累计亏损为 30 U」在连亏快照下仍返回 200——正则只认带「限额/上限/预算」字样的写法，无「限额」二字的「每日止损触发」漏过 | `_validate_facts()` 的触发表述扩为四种写法，新增「日 + 止损/止盈/亏损 + 动词」与其反向（止损本身即日级阈值语义）；否定陈述「未触及每日止损」「每日止损未触发」仍放行 | `backend/event_explain.py` `_validate_facts()` |

判定口径：合并窗口取完整一轮（62s），既能覆盖同一次故障内相邻失败点最远 54s 间隔，又不会把两轮以上的独立故障误并（正常轮次间无失败点，间隔 ≥ 124s）；`settlement` 失败只计入轮询间隔、不挖缺口。事实校验仍只拦明确因果矛盾，不比对自由文本数字。

回归结果：`py_compile` 通过；backend 测试 94/94（新增结算超时合并、每日止损误判拦截两例）；`verify_event_diagnosis.py --no-ai` 含结算节奏变体（10 轮合并成 1 段、缺口 `14:10:16–14:20:12`）与每日止损拦截，全 PASS；含真实 Ollama 完整验收 PASS（中途一次 Ollama 偶发未输出三段结构，重跑通过，与本轮改动无关）；`npm run build` 通过；HTTP 诊断 200、返回 `gaps[]`。

## 十四、自查修复记录（2026-12-09）

主动构造验收方未覆盖的边界场景，发现并修复两处上轮扩宽逻辑引入的残留问题。

| 级别 | 问题 | 修复 | 位置 |
| --- | --- | --- | --- |
| 中 | 事实校验误伤准确描述：「暂停并非由每日止损触发」「连亏造成当日亏损 30 U」被当成日限额触发而拒绝，会让真实 Ollama 正常解读被误杀降级 | 反向分支动词收紧为纯触发义（触发/达到/触及/撞上/启动），去掉「造成/导致/产生」，使金额结果复述不再命中；否定语境窗口由 3 字扩到 8 字并补「并非/不是/未由/并未由」 | `backend/event_explain.py` `_validate_facts()` |
| 中 | 整窗故障时缺口吃掉全部可靠区间，`covered<=0` 分支误报 `none`（语义为「无从判断覆盖」），应为 `partial` 并带缺口 | 状态判定改为「有 gaps 一律 partial」优先，`none` 只留给既无缺口也无覆盖的情形 | `backend/event_diagnosis.py` `_coverage()` |

判定口径：触发断言与金额结果复述按动词语义区分——只有阈值「被触发」才断言日级风控原因；「动词 + 亏损 + 金额」是事实复述，不比对金额也不拦截。整窗故障是「采集不可靠且已知缺口」，归 partial，与「无从判断覆盖的 none」分开。

回归结果：`py_compile` 通过；backend 测试 96/96（新增误伤放行、整窗故障两例）；`verify_event_diagnosis.py --no-ai` 与含真实 Ollama 完整版均 PASS，新增「金额复述与否定描述不被误伤」「整窗故障报 partial 不报 none」两条；`npm run build` 通过；HTTP 诊断 200、`gaps=[]`。

## 十五、本轮修复

- 策略按标的写入故障区间，从首次失败的采集请求开始，到该标的成功取得信号评估时结束。未恢复的区间延续到诊断采样时刻，重启后继续使用账本中的区间。一轮处理多少笔待结算订单都不改变这套口径。
- 账本迁移新增 `event_strategy_collection_gaps`，给错误记录增加可空的区间关联。升级前只记录失败时刻的历史数据继续按原口径估算。回退后旧程序可继续读写原账本。
- AI 分别核对日止盈、日止损和风险预算的原因码。解读声称触发了与系统不符的阈值时，返回 HTTP 502 并保留系统诊断。

## 十六、复验反馈修复记录 · 四（2026-12-10）

复验结论：采集覆盖通过（结算超时合并、逐标恢复边界、旧账本迁移均正确）；AI 解读两处未通过。

| 级别 | 问题 | 修复 | 位置 |
| --- | --- | --- | --- |
| 中 | 「连续亏损次数达到上限，策略因此暂停」被日限额正则命中，正确解读返回 HTTP 502 | 先识别「连续/连亏/亏损 + 次数/笔数 + 达到/已达 + 上限/阈值/线」区间，落在其中的匹配跳过日限额核对；真正的日止损/止盈/预算误报仍按原因码拦截 | `backend/event_explain.py` `_validate_facts()` |
| 中 | 真实 Ollama 连续三次把 ETH 的 HOLD 解读成「保持持有」，而该决策是观望且无对应未平仓订单 | 提示词明确 HOLD=观望、不代表持有仓位；新增 `_validate_hold_claim()`：仅有 HOLD 决策且该标的无 open 订单时，按标的短名邻近匹配「持有/持仓/保持持有」，命中且无否定语境则拒绝；否定与「ETH 未持仓、BTC 持仓」这类正确表述放行 | `backend/event_explain.py` `DOMAIN_PROMPT` / `_validate_hold_claim()` |

判定口径：连亏次数上限是策略计数阈值，与日级金额限额是两套语义，前者按 `consecutive_losses` 原因解释；持有断言只在「标的仅有 HOLD 且无未平仓订单」时判矛盾，否定词可出现在标的名与「持有」之间，避免误伤准确描述。

回归结果：`py_compile` 通过；backend 测试 100/100（新增连亏次数放行、HOLD 持有拦截两例）；`verify_event_diagnosis.py --no-ai` 与含真实 Ollama 完整版均 PASS，新增三条断言；真实 Ollama 连续三次解读固定样本均输出「ETHUSDT 处于观望状态」；`npm run build` 通过（124 modules）；HTTP 诊断 200、explain 过期快照 409、订单路径 422。测试使用隔离账本，运行中的策略与账本未改动。

## 十七、验收报告反馈修复（2026-12-10）

对照 `BINANCE_EVENT_AGENT_ACCEPTANCE.md` 的 10 项逐条修复：

| 编号 | 修复 | 位置 |
| --- | --- | --- |
| 1 | 持有断言只看断言词紧邻的否定（「没有开新仓但继续持有」不再被放过），补上「仍有未平仓订单」断言；金额与连亏笔数按 `current_status.daily_pnl` 和当前暂停证据的 `contract_ids` 核对，单笔语境仅在紧邻「每笔/各/三笔」时豁免 | `event_explain.py` `_validate_hold_claim()` / `_validate_numbers()` |
| 2 | 三段按标题切分保留段内全部行；引用从整份对外解读中提取、按出现顺序去重、全文校验越界 ID | `event_explain.py` `_sections()` / `_validate()` |
| 3 | 当前暂停只引用最近一次 pause/resume 中的 pause 证据；`stopped`/`unknown` 仍列出仍成立的连亏与待结算原因，证据缺失只留原因不留证据 | `event_diagnosis.py` `snapshot()` |
| 4 | `resume()` 先让事务正常提交再抛 409，保留 `resume_blocked` 审计；`open_signal()` 把决策/订单幂等闸门移到暂停检查之前，旧单重放不再补写 `blocked` | `event_risk.py` `resume()` / `open_signal()` |
| 5 | `process.sampled_at` 取最近决策时刻，日志时间单独留在 `last_log_at`；确认停机后从最后采样到诊断时刻计入缺口，无采样时用可靠起点/窗口左界 | `event_diagnosis.py` `snapshot()` / `_coverage()` |
| 6 | 证据按窗口聚合：窗口内决策最多 60 条 + 两标的最新决策 + 最近拦截 + 当前暂停 + 待结算订单，错误最多 20 条；当前风控/待结算证据排序在前 | `event_diagnosis.py` `snapshot()` |
| 7 | 每次打开面板都重新取快照；401 清理诊断与解读并提示重新登录；提交快照、响应快照、当前快照三者一致才展示 | `BinanceEventContracts.vue` |
| 8 | 定位订单用独立详情卡片展示，自动刷新不再让被定位订单消失 | `BinanceEventContracts.vue` |
| 9 | 暂停原因旁展示触发时快照、触发限额与时间及当前限额；风控区展示当前生效配置；模型打分改标「未校准分数」 | `BinanceEventContracts.vue` |
| 10 | `DiagnosisExplainRequest` 设 `extra='forbid'`，额外字段返回 422 明细 | `main.py` |

回归结果：`py_compile` 通过；backend 测试 **108/108**；`verify_event_diagnosis.py --no-ai` 与含真实 Ollama 完整版均 PASS，新增停机状态/采样时间/证据聚合/引用与金额校验断言；`npm run build` 通过（124 modules）；HTTP 诊断 200、额外字段 422、过期快照 409、订单路径 422。服务在 8000 正常运行。全程隔离账本，运行中的策略与账本未改动。
