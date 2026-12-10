# Binance 模块「AI 策略研判」赋能交接说明

日期：2026-12-09
面向：接手 Binance 模块的同事
一句话：**给 Binance 模块加了一个只读的本地大模型研判能力，输出给人看的研判结论，没有任何下单路径。**

---

## 一、这次到底加了什么

原来的 Binance 模块有行情、策略进程、模拟盘收益，但这些都要求人自己去看数据、自己判断。这次加的是中间那一层：**让 Agent 自己去调这些现成的数据接口，交叉验证后给出结构化研判结论**。

具体是三种用法：

1. **盘前研判**：「对 BTCUSDT 做一次盘前研判」→ 输出行情状态、方向倾向、依据、风险点、参数建议。
2. **信号核查**：「检查 ETHUSDT 当前行情状态和布林带信号」→ 只读检查，不下单。
3. **策略体检**：「看看现在几个 Binance 策略的运行状态，有没有卡住的」→ 读策略进程状态和模拟盘表现。

Agent 走的是 ReAct 循环（Thought → Action → Observation），模型自己决定先调哪个工具、调几次，最后 `action=finish` 输出结论。不是写死的 if-else 流程。

---

## 二、改了哪些文件

### 新增

| 文件 | 作用 |
|---|---|
| `backend/ai_advisor.py` | 研判模块核心：场景提示词、只读工具集、Agent 装配、对外 `analyze()` 入口。可直接 `python ai_advisor.py` 跑一次 BTC 冒烟测试。 |
| `frontend/src/components/BinanceAiAdvisor.vue` | 「AI 研判」页面：任务输入、示例提示、工具调用轨迹、六段结论、只读标识。 |
| `docs/BINANCE_AI_ADVISOR_HANDOFF.md` | 本文档。 |

### 修改

| 文件 | 位置 | 改动 |
|---|---|---|
| `backend/main.py` | 第 75 行 | 鉴权中间件把 `/api/binance/advisor` 纳入 Binance 登录态保护，未登录 401。 |
| `backend/main.py` | 第 246-258 行 | 新增 `GET /api/binance/advisor/tools`，返回可用只读工具清单。 |
| `backend/main.py` | 第 261-275 行 | 新增 `POST /api/binance/advisor/analyze`，用 `asyncio.to_thread()` 跑研判，避免阻塞 FastAPI 事件循环。 |
| `frontend/src/App.vue` | 第 133、178、204 行 | 异步组件注册 + 页面路由 + Binance 菜单新增「AI 研判」（图标 ✻）。 |
| `backend/strategy_management/process_manager.py` | 第 360、423 行 | `list_status()` 增加可选参数 `persist=True`；研判传 `False`，让状态查询不回写 PID 文件。默认行为不变。 |

**没有改动**：`binance_service.py`、任何策略逻辑、任何下单/交易代码、Exness 模块。Exness 和 Binance 的注册表、PID、日志、鉴权状态仍然完全隔离。

---

## 三、架构关系：复用，不侵入

Agent 内核在另一个工程 `E:\code\python\AI_agent_demo`，这次**一行内核代码都没改**，只用了它已经预留的扩展点：

```
lh_demo_platform/backend/ai_advisor.py
        │
        ├─ sys.path 引入 E:/code/python/AI_agent_demo（可用环境变量 AI_AGENT_DEMO_ROOT 覆盖）
        │
        ├─ src/tools.py       → ToolRegistry / ToolSpec（工具契约 + 参数校验 + 超时）
        ├─ src/agent.py       → ReActAgent（Thought/Action/Observation 循环）
        ├─ src/llm.py         → OllamaLLM（走本机 Ollama HTTP API）
        ├─ src/memory.py      → Memory（滚动窗口）
        └─ src/observability.py → EventLog（JSONL 事件轨迹）
```

这样做的收益：Agent 那边升级（比如换规划器、加检查点），平台这边不用同步改代码，只要 `AI_AGENT_DEMO_ROOT` 指对就行。

**依赖**：本机 Ollama 服务 `http://localhost:11434`，模型 `qwen3.5:4b`（RTX 3070 8G 实测约 94.6 tok/s，显存占用约 5.3G）。可用 `OLLAMA_BASE_URL` 环境变量改地址。

---

## 四、只读红线是怎么保证的

这是这次设计里最关键的一点，同事接手时**不要破坏这四层**：

1. **能力层**：下单函数根本没有注册进工具表。模型不是「被提示词劝住不下单」，而是**物理上拿不到下单工具**。
2. **注册表层**：`ToolRegistry` 构造时默认带 `read_file/write_file/calculator/now`，`build_registry()` 里主动移除 `read_file` 和 `write_file`（`ai_advisor.py:106-107`），只留只读的 `calculator/now`。
3. **自检层**：构建完成后检查最终注册表，任何 `side_effect=True` 的工具，或名字里含 `order/trade/buy/sell/file` 的工具，直接抛 `RuntimeError` 让服务起不来（`ai_advisor.py:239-243`）。
4. **文件系统层**：`strategy_status` 调 `mgr.list_status(persist=False)`（`ai_advisor.py:187-191`）。原 `list_status()` 末尾会 `_save_pids()` 回写 PID 文件（`process_manager.py:423`），虽然不碰交易，但仍是文件写入；研判显式关掉它，让查询在文件系统层面也无副作用。

换句话说：**要加新工具，先过这四关**。想加下单工具，自检会直接把模块打死，这是故意的。

---

## 五、注册的工具清单

业务工具 7 个，全部在 `backend/ai_advisor.py:87-243` 的 `build_registry()` 里注册。加上 Agent 骨架自带的 `calculator` 和 `now`，`/tools` 接口实际返回 **9 个工具，全部只读**：

| 工具名 | 参数 | 读什么 |
|---|---|---|
| `market_quote` | `symbol`（默认 BTCUSDT） | U 本位永续合约盘口 bid/ask 中价、模式、更新时间（`futures_orderbook_ticker`） |
| `fetch_klines` | `symbol`, `interval`(5m/15m/1h/4h/1d), `limit` | U 本位合约**已收盘** K 线摘要：根数、首末收盘价、涨跌幅、区间高低、MA20、近 20 根均量 |
| `regime_check` | `symbol` | 用最近 80 根 M15 **合约已收盘** K 线判断 TREND/RANGE/UNKNOWN + ADX + EMA 斜率，与两个策略进程同口径 |
| `range_signal_check` | `symbol` | 同口径下的布林带 + RSI 均值回归信号；非 RANGE 直接返回 `HOLD / NO_ORDER` |
| `tech_indicators` | `symbol`, `interval`, `limit` | 基于合约已收盘 K 线的 RSI14、EMA20、布林带上中下轨、ADX14；ADX 固定 80 根 M15 与 `regime_check` 同口径，另返回 `adx_timeframe` / `adx_bars` |
| `strategy_status` | 无 | 5 个 Binance 策略的 running / stale / last_signal_at；传 `persist=False`，不回写 PID 文件 |
| `demo_performance` | `days`（默认 7） | 模拟盘近 N 天收益、持仓摘要，Decimal 已转字符串 |
| `calculator`（骨架自带） | `expr` | 算术表达式求值，无副作用 |
| `now`（骨架自带） | 无 | 返回当前时间，无副作用 |

`read_file` 和 `write_file` 虽然是骨架默认工具，但在注册后被主动移除，所以这 9 个里没有任何文件工具。

三个数据细节值得注意：

- **行情口径已对齐策略**：所有 K 线走 `futures_klines`，多取一根后按交易所 `closeTime < now` 过滤掉当前未收盘那根（`ai_advisor.py:120-134`），与 `strategies/binance/btc_perpetual/main.py:27-33` 的 `closed_candles()` 同口径。价格走合约盘口买卖中价，不再是现货 ticker。
- **K 线不传原文**：`fetch_klines` 用 `_summarize_klines()`（`ai_advisor.py:66-84`）把上百根 K 线压成 8 个字段再给模型。既省上下文，也避免模型被数字淹没。
- **`strategy_status` 字段裁剪且不写盘**：只给模型关心的三个字段，日志路径和本机绝对路径不进上下文（`ai_advisor.py:187-194`），同时 `persist=False` 关掉 PID 回写。

---

## 六、输出契约

`DOMAIN_PROMPT` 定义在 `ai_advisor.py:40-59`，是注入到 Agent 全链路的场景规则（不只是 system prompt，规划器和执行器都走同一个出口）。硬约束里已写明行情口径是 U 本位永续合约已收盘 K 线。模型最终 `final_answer` 必须是中文六段：

```
【行情状态】TREND/RANGE/UNKNOWN + ADX 数值 + 依据
【方向倾向】偏多/偏空/中性 + 置信度(高/中/低)
【关键依据】2-3 个带具体数值的数据点
【风险点】反向信号或不确定性
【参数建议】该用哪套策略的参数方向（不写具体下单动作）
【免责】本研判仅供参考，不构成交易指令。
```

默认任务模板在 `ai_advisor.py:63`：`TASK_TEMPLATE = "对 {symbol} 做一次盘前研判：..."`，前端和路由都可以覆盖 `goal`。

---

## 七、HTTP 接口

两个接口都在 `backend/main.py`，都需要 Binance 登录态（未登录返回 401）。

### 1. 列出工具

```http
GET /api/binance/advisor/tools
```

响应：

```json
{
  "tools": [
    {"name": "market_quote", "readonly": true, "description": "查询 U 本位永续合约盘口买卖中价（只读）"},
    ...
  ]
}
```

前端用它渲染「可用工具 (9)」标签，加载失败不影响主流程。所有条目 `readonly` 都是 `true`。

### 2. 执行一次研判

```http
POST /api/binance/advisor/analyze
Content-Type: application/json

{
  "goal": "对 BTCUSDT 做一次盘前研判：判断行情状态、方向倾向、风险点并给出参数建议。",
  "symbol": "BTCUSDT",
  "mode": "testnet",
  "model": "qwen3.5:4b"
}
```

- `goal` 为空时使用默认研判模板。传入的自定义任务原样保留，`symbol` 作为默认交易对，任务中明确指定交易对时以任务为准。
- 默认读取 Binance Demo 公共合约行情。行情工具使用交易所时间和共享校验去除未收盘 K 线，并拒绝缺失、断档及过期序列。收益工具使用本地配置的 Demo 账户凭证。
- 后端单进程一次执行一轮研判，繁忙时返回 429。全部业务工具失败或模型未生成完整六段时，返回 502。
- 单次耗时 20-35 秒，前端 axios 超时设的是 180 秒。

响应：

```json
{
  "run_id": "...",
  "answer": "【行情状态】...\n【方向倾向】...",
  "tool_calls": [
    {"action": "regime_check", "args": {"symbol": "BTCUSDT"}, "ok": true, "latency_ms": 123}
  ],
  "total_tokens": {"prompt": 3408, "completion": 697},
  "elapsed": 19.33,
  "events": [...]
}
```

`events` 是本轮收集的事件轨迹（决策、工具调用、耗时、token）。同时追加到本地 JSONL 审计日志。

---

## 八、前端入口

Binance 侧边菜单 → **AI 研判**（`src/App.vue:204`）。

页面结构（`BinanceAiAdvisor.vue`）：

- 顶部说明 + 「可用工具 (9)」按钮，展开后每个工具带 `R` 只读标记。
- 三个示例提示词（盘前研判 / 信号核查 / 策略体检），点击填入。
- 交易对输入框 + 任务输入框 + 「开始研判」按钮（`Ctrl+Enter` 触发）。
- 运行中显示 Agent 状态；完成后按序列出工具轨迹（工具名、参数、成功标记、耗时）。
- 下方是六段研判结论和 token 统计；底部固定「工具全部只读，无任何下单能力」。

组件是异步加载的，不影响首屏。

---

## 九、怎么跑、怎么验证

### 环境

- conda 环境：`lh-demo-0.1`，解释器 `C:/Users/Administrator/.conda/envs/lh-demo-0.1/python.exe`
- 后端 8000，前端 Vite 5176
- Ollama 本机 11434，模型 `qwen3.5:4b`

### 直接跑研判（绕过 HTTP）

```bash
cd E:\code\python\lh_demo_platform\backend
python ai_advisor.py
```

会打印任务、六段结论、工具轨迹、耗时和 token。

### 实测结果

**旧口径（现货 K 线，已废弃，只留作历史记录）**：

| 路径 | 耗时 | 实际工具调用次数 | token |
|---|---|---|---|
| 直接运行 `python ai_advisor.py` | 34s | 5 次（都是只读工具） | — |
| HTTP `POST /api/binance/advisor/analyze` | 19.33s | 3 次（都是只读工具） | 3408 / 697 |

这两次确认了零下单工具、零文件工具，结论数据都有真实工具返回来源。但行情源是现货，和两个永续策略口径不同，**不能作为新版本的验收依据**。

**新口径（U 本位合约已收盘 K 线，2026-12-09 交接修正后）**：

- `py_compile` 通过；`backend/tests` 58/58 通过。
- Mock 合约客户端验证：工具调用序列为 `futures_klines → futures_orderbook_ticker → futures_klines`，没有现货 `get_klines`；请求 81 根、按 closeTime 过滤掉 1 根未收盘后保留 80 根；`market_quote` 返回 `market=usdm-perpetual`；9 个工具 `side_effect` 全为 False。
- PID 副作用验证：`list_status(persist=False)` 后 PID 文件 mtime 不变；默认 `list_status()` 后 mtime 改变，说明原有调用方行为保留。
- **域名可达性问题已解决（2026-12-09 17:34）**：`api.binance.com`、`fapi.binance.com`、`demo-fapi.binance.com` 在当前网络全部超时（HTTP 000，8-10s），但同一套 Binance USD-M 测试网的官方别名 `testnet.binancefuture.com` 可达（200，约 1s）。研判模块原本从下单执行器 `import DEMO_FUTURES_URL`，跟着一起被墙。已改为研判专用常量 `ADVISOR_FUTURES_URL`（`ai_advisor.py:34-35`），默认 `https://testnet.binancefuture.com/fapi`，可用环境变量 `BINANCE_ADVISOR_FUTURES_URL` 覆盖。只影响只读行情，下单执行器仍用原域名，两者解耦。
- **ADX 口径打架已修（同批）**：`regime_check` 固定用 80 根 M15 算 ADX，`tech_indicators` 原来按模型传的 `limit`（如 50 根）算，同一次研判里出现过 27.33 / 28.44 两个 ADX。现 `tech_indicators` 的 ADX 统一取 80 根 M15（`ai_advisor.py:210-220`），并多返回 `adx_timeframe` / `adx_bars` 两个字段标明口径；RSI/EMA/布林带仍按请求的周期。实测两个工具 ADX 完全一致。

**真实合约行情端到端已跑通（2026-12-09 17:36）**：

| 路径 | 耗时 | 工具调用 | token |
|---|---|---|---|
| 进程内替换域名直接跑 `analyze()` | 30.77s | 4 个只读工具全 ok | prompt 5624 / completion 808 |
| HTTP `POST /api/binance/advisor/analyze`（修复后重启服务） | 31.03s | 5 个只读工具全 ok | prompt 7970 / completion 1097 |

HTTP 这次的 5 个工具：`regime_check → range_signal_check → tech_indicators → market_quote → strategy_status`，全部 `ok=true`，九宫格只读无一下单。结论里的 ADX 27.33、RSI 70.67、布林带上轨、盘口中价 48276.6 都来自真实工具返回。注意平台原有的 `/api/binance/event-contracts/quote`、`demo-performance` 仍走被墙的 `fapi.binance.com`，会 502，与研判模块无关。复现命令：

```bash
cd E:\code\python\lh_demo_platform\backend
python ai_advisor.py
```

### 交接差异修正（2026-12-09）

交接时同事指出两处实现与文档口径不一致，都已修：

| 差异 | 根因 | 修法 |
|---|---|---|
| 行情口径 | 原 `ai_advisor.py:103` 用 `bnb.get_klines()`，底层是现货 `client.get_klines()`；两个 BTC 永续策略用 `futures_klines()`，且按交易所 closeTime 过滤掉未收盘 K 线，ADX / 布林带可能对不上 | 新增 `_futures_client()` / `_klines()`（`ai_advisor.py:109-134`），改走 U 本位合约已收盘 K 线；`market_quote` 改合约盘口买卖中价；`DOMAIN_PROMPT` 加口径说明 |
| 只读边界 | `strategy_status` 调用的 `list_status()` 末尾会 `_save_pids()` 写 PID 文件（`process_manager.py:423`），没有交易能力但有文件系统副作用 | `list_status()` 加可选参数 `persist: bool = True`（`process_manager.py:360`），研判传 `False`；默认行为不变，其他调用方不受影响 |

---

## 十、同事接手后常改的地方

源码里用 `改这里 1/3`、`2/3` 标了位置：

1. **改研判规则 / 输出格式** → 改 `ai_advisor.py:40-59` 的 `DOMAIN_PROMPT`。加段落、改字段、换措辞都在这里。
2. **改默认任务** → 改 `ai_advisor.py:63` 的 `TASK_TEMPLATE`，或直接由前端传 `goal`。
3. **加只读工具** → 在 `build_registry()`（`ai_advisor.py:87`）里写函数 + `ToolSpec` 注册。注意：新函数必须只读，名字不能含 `order/trade/buy/sell/file`，否则自检会抛错；如果内部调用了会写文件的平台方法，要传类似 `persist=False` 的只读开关。
4. **改行情源** → `ai_advisor.py:109-134` 的 `_futures_client()` / `_klines()`。换品种或周期口径改这里，不要退回现货 `get_klines()`。

换模型：路由传 `model` 字段，或 `build_advisor(model="...")`。当前默认 `qwen3.5:4b`。

跨工程路径：设置 `AI_AGENT_DEMO_ROOT` 指向新的 Agent 工程根目录。

---

## 十一、当前边界（工程事实，不是待办清单）

- **单轮**：一次 `/analyze` 就是一次完整研判，没有多轮追问上下文。Agent demo 里有 `SessionStore` 多轮能力，这次没有接进来。
- **非流式**：整个研判跑完才返回，前端轮询/流式输出没做。
- **模型固定在本机**：依赖 Ollama 服务在本机或 `OLLAMA_BASE_URL` 可达。
- **时间**：20-35 秒一次，不适合高频调用。
- **合约行情依赖**：研判走 U 本位合约接口（testnet 默认 `testnet.binancefuture.com`，环境变量 `BINANCE_ADVISOR_FUTURES_URL` 可覆盖），已实测可达；平台其他模块用的 `demo-fapi.binance.com` / `fapi.binance.com` 在当前网络超时，事件合约报价和模拟盘收益接口会 502，与研判模块无关，见第九节。
- **日志位置**：`logs/binance/ai_advisor_events.jsonl`，按 `run_id` 过滤看单次轨迹。

---

## 十二、验收口径

给同事验收时按这四条看：

1. Binance 未登录时调两个 advisor 接口 → 401。
2. 登录后 `/tools` 返回 9 个工具且 `readonly` 全为 true；点「开始研判」→ 出六段结论，工具轨迹里全是 `R` 标记，`tool_calls` 里没有任何下单工具，K 线来源是 `futures_klines` 而不是现货 `get_klines`。
3. `logs/binance/ai_advisor_events.jsonl` 里同一 `run_id` 有完整决策链，token 统计非零。
4. 研判前后 `runtime/binance_strategy_pids.json` 的 mtime 不变（确认 `persist=False` 生效）；结论里的 ADX / 布林带与策略日志同一时间窗口的值一致。
