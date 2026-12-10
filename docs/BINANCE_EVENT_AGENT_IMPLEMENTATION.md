# Binance 十分钟事件合约策略诊断交付 Spec

版本 v1.1 ｜ 2026-12-09 ｜ 一期开发与验收基准

文中「必须」为验收要求，「建议」由开发按项目结构选用。页面状态、统计口径和接口字段变更时，同步更新本文及对应验收用例。

仓库已有诊断面板、快照接口和 AI 解读骨架。本文定义 v1.1 交付目标。接手时先核对第 5 节的现状差异，再按第 6 节验收。

## 1. 交付目标

在 **Binance → 事件合约** 的策略风控区旁增加「为什么没下单」入口。用户一次点击即可看到三件事。

- **现在能否开仓**。区分进程停止、风控暂停、到期待结算、状态未知和策略可评估新信号。
- **最近一次决策是什么**。分别展示 BTCUSDT、ETHUSDT 的最新信号、处理结果及时间，定位最近一条被拦截的方向信号。
- **依据在哪里**。从诊断跳到相关订单及风控配置。用户可以额外点击「AI 解读」，获得基于同一份系统证据的说明。

一期仅覆盖 `event_direction` 自动策略的本地模拟运行。沿用现有 BTC／ETH 信号、十分钟结算、模拟账本、每日止盈止损和连续亏损规则。调参、恢复、启停和手动模拟下单继续走现有界面。策略优化、回测和永续合约诊断放在后续阶段。

### 页面示例

> **当前状态　连续亏损暂停**\
> 最近一次方向信号　14:59:10，BTCUSDT 看涨，被连续亏损风控拦截\
> 暂停依据　最近 3 笔已结算策略单连续亏损　[查看相关订单]　[查看风控]\
> 最近 60 分钟　观望、方向信号、已开仓和拦截次数分别展示\
> [刷新诊断]　[AI 解读]

示例只说明界面排版，实际页面全部从后端取值。

## 2. 后端记录与统计口径

复用 `runtime/binance_event_paper.sqlite3`。新增表与索引采用可重复执行的迁移，兼容现有账本。策略进程和后端均可在各自重启后打开同一份数据库。

| 记录 | 建议结构 |
| --- | --- |
| 自动策略决策 | `event_strategy_decisions`，记录策略 ID、标的、K 线开盘时间、决策时间、方向、未校准模型分数、看涨／看跌阈值、处理结果、原因码、关联订单号 |
| 风控转换 | `event_strategy_risk_events`，记录暂停／恢复时间、触发来源、原因、配置快照、UTC 当日已结算盈亏，以及能确定的订单 ID |
| 行情或执行失败 | 记录发生时间、标的、阶段、可展示的错误类别。已知 K 线时关联该根 K 线。缺少 K 线时间时保留异常证据，排除在信号分母之外 |

### 必须满足的写入规则

1. 正常决策以 `strategy_id + symbol + candle_open_ms` 为唯一键。同一根 K 线的轮询或重试只产生一条最终决策。可重试错误单独记录，首次完成时写入最终结果。重复收到已完成的决策时，保留原结果、决策时间及订单关联。
2. 自动开仓的决策记录和订单写入同一 SQLite 事务。风控暂停或恢复的事件与状态变更也在同一事务写入。已有订单唯一约束继续生效。策略进程重启后，优先认领已有账本记录，避免把已开仓误写成重复信号。
3. 最终结果使用 `hold`、`opened`、`blocked`。原因码至少覆盖 `consecutive_losses`、`daily_profit_limit`、`daily_loss_limit`、`daily_risk_budget`、`settlement_pending`、`open_position`、`insufficient_balance`。异常按阶段区分行情读取、信号计算和开仓执行。进程启动和退出状态取自现有进程管理器。
4. 记录触发时的限额和依据，后续修改风控时保留历史快照。连续亏损关联实际参与计算的已结算订单。恢复事件按已有「确认保存并恢复」与「手动恢复」路径记录。
5. 时间统一存 UTC 毫秒，统计使用最终决策的发生时间。最近 60 分钟取 `[as_of - 60 分钟, as_of)`，独立于订单分页。每条最终决策只属于一种结果。每个标的必须满足 `directional = opened + blocked`，`blocked = blocked_by_reason 各项之和`。重试错误另行计数。暂停时仍产生的方向信号按实际拦截原因计数，`HOLD` 只计入观望。
6. 从开始可靠记录决策的时刻计算覆盖区间。窗口全部覆盖为 `complete`，仅部分覆盖为 `partial`，尚无覆盖为 `none`。故障导致记录不完整时用 `partial` 并标明已知缺口。覆盖不足时，页面注明范围和数据缺口；可以显示已记录笔数。历史订单仍可查，历史决策从功能上线后记录。

策略循环在 `strategies/binance/event_direction/main.py`，信号分发在 `backend/event_strategy.py` 的 `handle_signal()`，自动开仓和暂停／恢复在 `backend/event_risk.py`。表迁移和诊断查询分别复用 `backend/event_contracts.py` 与 `backend/event_diagnosis.py`。

## 3. API 与 Agent

### 3.1 系统诊断

`GET /api/binance/event-contracts/diagnosis`

复用 Binance 登录态。未登录返回 401。服务端一次读取同一版本的账本、风控与决策数据，另附进程状态的采样时间。接口仅查询本地状态，避免调用会触发结算的订单列表方法。进程状态查询从管理器初始化开始禁用 PID 持久化。

| 响应字段 | 内容 |
| --- | --- |
| `snapshot_id`、`as_of` | 本轮快照标识和查询时间 |
| `process` | 运行状态、采样时间、最近有效决策时间、两个标的各自的新鲜度 |
| `current_status` | 当前状态码和原因。如同时存在暂停与到期未结算，保留两条原因 |
| `latest_decisions`、`last_block` | BTC／ETH 各自最新决策，以及最近一次拦截，附证据 ID |
| `window` | 统计起止时间、数据覆盖范围、按标的汇总的观望、方向信号、开仓、拦截与失败尝试次数 |
| `evidence` | 证据 ID、事件类型、时间、展示字段和可跳转对象。订单包含订单 ID，风控包含原因和配置快照 |

`*_ms`、`as_of`、`sampled_at` 和 `last_decided_at` 为 Unix UTC 毫秒整数。金额和模型分数用十进制字符串，计数用整数，订单 ID 用整数。模型分数在页面标为「未校准分数」。缺少决策时对应标的值为 `null`。无拦截历史时 `last_block` 为 `null`。决策时间相同时按记录 ID 降序取最新。引用字段 `evidence_ids` 内的每个 ID 都必须出现在同一响应的 `evidence` 中。

`window.coverage.intervals` 为窗口内已确认可靠记录的区间，每段左闭右开。区间按时间排列且互不重叠。已知缺口由这些区间与统计窗口的差集得出。覆盖期内没有信号时仍可报告完整覆盖和零计数。失败尝试按各自的发生时间统计。

证据列表必须覆盖两个标的的最新决策、最近一次拦截、当前阻塞依据及其关联订单。关联证据缺失时标注「账本未记录依据」，省略缺失的引用。订单跳转按 ID 精确查询。统计在数据库中按时间范围聚合，响应只返回诊断所需的证据。前端刷新或打开面板时获取快照。

#### 当前状态判定

必须按表格顺序选择第一条符合的主状态。其余已确认原因放在 `current_status.reasons`。该数组只含当前仍成立的原因，历史拦截固定放在 `last_block`。

| 优先级 | 判定条件 | `current_status.code` | 页面主状态 |
| --- | --- | --- | --- |
| 1 | 进程已确认停止 | `stopped` | 策略已停止 |
| 2 | 缺少进程采样，或进程身份无法确认 | `unknown` | 无法确认策略进程状态 |
| 3 | 进程运行，账本风控状态为暂停，或用当前配置核对已达到 UTC 日止盈／止损 | `risk_paused` | 展示实际风控原因 |
| 4 | 进程运行，有到期且仍未结算的策略订单，且未命中前项 | `settlement_pending` | 有到期订单待结算 |
| 5 | 进程运行，两个标的均无有效决策记录，且未命中前项 | `no_decisions` | 暂无决策记录 |
| 6 | 进程运行，至少一个标的缺少有效决策或最近有效决策已超过 120 秒，且未命中前项 | `stale_data` | 部分或全部信号数据待更新 |
| 7 | 进程运行，两个标的的决策均在最近 120 秒内，且未命中前项 | `ready` | 策略正在评估新信号 |

- 进程管理器返回 `identity_unknown=true` 时，`running=false` 只说明身份无法确认，匹配 `unknown`。缺少进程采样时返回 `running=null`。每个标的另标 `fresh`、`stale` 或 `missing`。恰好 120 秒仍为 `fresh`。最新决策取已完成的最终决策，排除未完成的失败尝试。
- 暂停原因来自实际保存的风控状态，若无已保存原因，复用策略现有日止盈／止损计算。诊断查询只报告判定结果。达到日限额与到期待结算同时存在时，主状态显示风控暂停，另列待结算订单。
- `ready` 的含义是策略可以继续评估新信号。单笔是否开仓仍需经过各项检查，最近一次 `HOLD` 或某个标的已有仓位显示在决策详情。手动恢复成功后，之前的拦截记录仍可查。

### 3.2 AI 解读

`POST /api/binance/event-contracts/diagnosis/explain`

- 请求体只接收 `snapshot_id`，长度为 1 至 128 个字符。现有单进程后端最多缓存 20 份快照，保留 5 分钟，超过容量时淘汰最早写入的一份。解读开始时读取缓存，请求进行中继续使用已取得的同一份快照。禁止用客户端提交的任意文本替代后台证据。
- 复用现有 Ollama `qwen3.5:4b` 与 Agent 装配。一期场景只提供该快照的只读访问，结论包含 **发生了什么、依据是什么、去哪里核对**。禁止向该场景注册下单、启停、写文件、修改风控和恢复接口。
- 输出使用 `snapshot_id`、`summary`、`evidence_ids`、`next_step`。引用须是本轮快照内存在的证据 ID，按首次引用顺序去重。空证据快照允许空引用，解读只能说明已有的结构化状态及数据缺口。订单号、金额、比率、次数和时间以系统证据区渲染为准。AI 解读失败时显示系统摘要与来源。
- 页面只在用户点击「AI 解读」时发起请求。同一时刻只处理一轮，繁忙返回 429。页面等待上限为 45 秒。离线、超时或返回无效引用时，显示具体反馈并保留系统诊断。模型调用放到工作线程，诊断查询与策略循环独立。前端超时后，仍在运行的模型调用保留并发占用，直到退出。

接口入口在 `backend/main.py`。复用 `backend/event_explain.py` 对 Agent 的装配和只读约束。原「AI 研判」场景继续使用 `backend/ai_advisor.py`。

### 3.3 错误契约

HTTP 错误沿用 FastAPI 的 `detail` 响应字段。页面按状态码切换反馈，并用安全的提示文案。请求体校验错误沿用 FastAPI 的 422 明细数组。

| 场景 | 接口与状态码 | 页面行为 |
| --- | --- | --- |
| Binance 登录态失效 | 两个接口均返回 401 | 提示重新登录，清理已显示的诊断与解读 |
| 缺少或传入无效 `snapshot_id` | 解读返回 422 | 提示刷新诊断 |
| 快照过期、被淘汰或查无此快照 | 解读返回 409 | 提示刷新诊断，保留带原采样时间的系统结果 |
| 已有解读执行中 | 解读返回 429 | 提示稍后重试，保留系统结果 |
| Ollama 不可用或输出校验失败 | 解读返回 502，`detail` 分别为「模型暂不可用」或「解读结果校验失败」 | 显示对应反馈，保留系统结果 |
| 解读模块初始化失败 | 解读返回 500 | 提示 AI 解读暂不可用，保留系统结果 |
| 账本读取失败 | 诊断返回 502 | 提示诊断失败，可重试。旧结果若仍显示，明确标为上次快照 |
| 页面等待解读超过 45 秒 | 前端结束等待 | 提示解读超时，可重试。丢弃该次迟到的解读结果 |

仅打开诊断或查看证据时，无需启动 Ollama 或加载 Agent 依赖。服务端错误响应不返回堆栈、密钥、模型原始输出或本地路径。

### 3.4 接口样例

以下响应取自第 6 节固定验收样本的预期结果。快照 ID 和证据 ID 对客户端是字符串标识。

诊断成功，HTTP 200。

```json
{
  "snapshot_id": "1796799600000-3da2a774",
  "as_of": 1796799600000,
  "process": {
    "running": true,
    "identity_unknown": false,
    "sampled_at": 1796799600000,
    "last_decided_at": 1796799555000,
    "freshness": {"BTCUSDT": "fresh", "ETHUSDT": "fresh"}
  },
  "current_status": {
    "code": "risk_paused",
    "label": "连续亏损暂停",
    "daily_pnl": "-30.00",
    "daily_loss_limit": "100.00",
    "daily_profit_limit": "100.00",
    "reasons": [
      {
        "code": "consecutive_losses",
        "label": "连续亏损暂停",
        "evidence_ids": ["risk:201", "order:103", "order:102", "order:101"]
      }
    ]
  },
  "latest_decisions": {
    "BTCUSDT": {
      "symbol": "BTCUSDT",
      "direction": "UP",
      "result": "blocked",
      "reason_code": "consecutive_losses",
      "candle_open_ms": 1796799480000,
      "decided_at_ms": 1796799550000,
      "probability": "0.71",
      "threshold_up": "0.60",
      "threshold_down": "0.40",
      "contract_id": null,
      "evidence_id": "dec:301"
    },
    "ETHUSDT": {
      "symbol": "ETHUSDT",
      "direction": "HOLD",
      "result": "hold",
      "reason_code": null,
      "candle_open_ms": 1796799480000,
      "decided_at_ms": 1796799555000,
      "probability": "0.52",
      "threshold_up": "0.60",
      "threshold_down": "0.40",
      "contract_id": null,
      "evidence_id": "dec:302"
    }
  },
  "last_block": {
    "symbol": "BTCUSDT",
    "direction": "UP",
    "result": "blocked",
    "reason_code": "consecutive_losses",
    "candle_open_ms": 1796799480000,
    "decided_at_ms": 1796799550000,
    "probability": "0.71",
    "threshold_up": "0.60",
    "threshold_down": "0.40",
    "contract_id": null,
    "evidence_id": "dec:301"
  },
  "window": {
    "from_ms": 1796796000000,
    "to_ms": 1796799600000,
    "coverage": {
      "status": "partial",
      "intervals": [{"from_ms": 1796797800000, "to_ms": 1796799600000}]
    },
    "symbols": {
      "BTCUSDT": {
        "hold": 0, "directional": 1, "opened": 0, "blocked": 1,
        "blocked_by_reason": {"consecutive_losses": 1}, "failed_attempts": 0
      },
      "ETHUSDT": {
        "hold": 1, "directional": 0, "opened": 0, "blocked": 0,
        "blocked_by_reason": {}, "failed_attempts": 0
      }
    },
    "unattributed_failed_attempts": 0
  },
  "evidence": [
    {
      "evidence_id": "dec:301", "kind": "decision", "at_ms": 1796799550000,
      "fields": {"symbol": "BTCUSDT", "direction": "UP", "result": "blocked", "reason_code": "consecutive_losses"},
      "target": null
    },
    {
      "evidence_id": "dec:302", "kind": "decision", "at_ms": 1796799555000,
      "fields": {"symbol": "ETHUSDT", "direction": "HOLD", "result": "hold", "reason_code": null},
      "target": null
    },
    {
      "evidence_id": "risk:201", "kind": "risk", "at_ms": 1796799550000,
      "fields": {
        "action": "pause",
        "source": "signal",
        "reason_code": "consecutive_losses",
        "daily_pnl": "-30.00",
        "config": {
          "btc_amount": "10.00",
          "eth_amount": "10.00",
          "daily_loss_limit": "100.00",
          "daily_profit_limit": "100.00",
          "consecutive_losses": 3
        },
        "contract_ids": [103, 102, 101]
      },
      "target": {"type": "risk_section"}
    },
    {
      "evidence_id": "order:103", "kind": "order", "at_ms": 1796796600000,
      "fields": {"symbol": "BTCUSDT", "status": "loss", "amount": "10.00", "profit": "-10.00", "opened_at_ms": 1796796000000, "expires_at_ms": 1796796600000, "settlement_at_ms": 1796796600000},
      "target": {"type": "order", "contract_id": 103}
    },
    {
      "evidence_id": "order:102", "kind": "order", "at_ms": 1796795700000,
      "fields": {"symbol": "ETHUSDT", "status": "loss", "amount": "10.00", "profit": "-10.00", "opened_at_ms": 1796795100000, "expires_at_ms": 1796795700000, "settlement_at_ms": 1796795700000},
      "target": {"type": "order", "contract_id": 102}
    },
    {
      "evidence_id": "order:101", "kind": "order", "at_ms": 1796794800000,
      "fields": {"symbol": "BTCUSDT", "status": "loss", "amount": "10.00", "profit": "-10.00", "opened_at_ms": 1796794200000, "expires_at_ms": 1796794800000, "settlement_at_ms": 1796794800000},
      "target": {"type": "order", "contract_id": 101}
    }
  ]
}
```

带订单关联的决策证据使用 `{"type":"order","contract_id":103}` 形式的跳转对象。待结算订单的 `status` 为 `open`，`settlement_at_ms` 和 `profit` 为 `null`。有已知标的的失败尝试计入该标的，无法归属标的的计入 `unattributed_failed_attempts`。

AI 解读请求。

```json
{
  "snapshot_id": "1796799600000-3da2a774"
}
```

AI 解读成功，HTTP 200。

```json
{
  "snapshot_id": "1796799600000-3da2a774",
  "summary": "BTC 看涨信号因连续亏损风控被拦截。ETH 此轮观望。",
  "evidence_ids": ["dec:301", "dec:302", "risk:201", "order:103", "order:102", "order:101"],
  "next_step": "打开风控区和相关订单，核对暂停依据。"
}
```

快照过期时解读接口返回 HTTP 409。

```json
{
  "detail": "诊断快照已过期或不存在，请刷新诊断后重试"
}
```

## 4. 前端验收布局

在 `frontend/src/components/BinanceEventContracts.vue` 的策略风控区添加诊断入口，使用同页可展开面板。展开后依次展示 **当前运行状态 → BTC／ETH 最新决策 → 近 60 分钟统计 → 证据列表**，最后提供「AI 解读」。数字和时间标注采样时点。

- 「查看订单」通过现有只读接口 `GET /api/binance/event-contracts/contract/{contract_id}` 定位原记录。目标订单跨分页或被筛选排除时，仍能通过订单 ID 查看完整明细。
- 「查看风控」滚动到本页风控区。暂停原因旁展示触发时的限额，风控区展示当前配置。二者有差异时分别标清时间。
- 「刷新诊断」重新获取系统事实，同时清掉上一次 AI 解读。只有当前面板仍打开、请求未超时且响应的 `snapshot_id` 与当前快照一致时，才展示该次解读。
- 所有订单和信号时间显示北京时间，日盈亏限额注明 UTC 自然日。窄屏下指标换行，证据列表可读。

## 5. 实施顺序与交付要求

### 5.1 接手差异

| 实现位置 | 当前行为 | v1.1 交付要求 |
| --- | --- | --- |
| `backend/event_diagnosis.py` | 主状态直接使用部分原因码，过期基于跨标的最近时间。覆盖根据第一条决策推断 | 按 §3.1 统一七个主状态，逐标的判断新鲜度，按记录覆盖区间计算统计 |
| `backend/event_diagnosis.py`、诊断面板 | 统计使用 `signal`、`block_reasons`。风险证据中的配置和订单 ID 来自 JSON 字符串 | 按 §3.4 使用 `directional`、`blocked_by_reason`，返回结构化配置、订单 ID 数组、失败计数和可跳转订单证据 |
| `backend/event_risk.py` | 重复写入决策可能更新原时间。部分风控路径先于已开仓记录去重 | 按 §2 验证重放不会新增订单、覆盖已完成决策或把旧决策移入统计窗口 |
| `backend/main.py`、`backend/event_explain.py`、诊断面板 | 已接 Ollama、快照缓存和并发保护。解读响应未回传快照 ID | 按 §3.2–3.4 补齐错误、快照绑定、空证据处理和订单证据引用，按 §4 核对迟到响应 |
| `backend/main.py` 的订单详情路由 | 将路径中的 `contract_id` 声明为 `Query(ge=1)` | 用 FastAPI 路径参数声明，保留正整数约束。验收时确认应用正常注册路由、已知订单返回 200、未找到返回 404 |

### 5.2 提交顺序

1. **先落记录**。完成数据库迁移、决策去重、订单关联和风控转换，确认旧账本能直接升级。
2. **再接系统诊断**。用临时 SQLite 和受控行情样本跑通接口、筛选、订单定位和无模型页面。
3. **最后接 Agent**。验证同一快照引用、超时降级和鉴权，再联调现有 Ollama。
4. **交付验收**。提交分支或提交号、影响文件、迁移与回退步骤、测试命令与结果，以及可复现的脱敏样本。回退以旧程序能读取原账本为前提。保留原账本和新增记录，避免删除历史数据。

## 6. 验收清单

### 6.1 固定脱敏样本

使用隔离的 SQLite 账本和受控时钟。固定采样时刻为 2026-12-09 07:00:00 UTC，即北京时间 15:00:00。模拟账户起始余额 500.00 U。策略进程采样确认运行。BTC 与 ETH 每单 10.00 U，日止盈、日止损各 100.00 U，连续亏损上限 3 笔，初始无风控暂停或连亏重置记录。

先导入三笔旧账本订单，均属于 `event_direction`。订单有完整结算记录。无对应诊断决策。

| 订单 ID | 标的 | 方向 | 开仓 UTC | 到期及已结算 UTC | 投入 U | 净盈亏 U |
| --- | --- | --- | --- | --- | --- | --- |
| 101 | BTCUSDT | UP | 05:30:00 | 05:40:00 | 10.00 | -10.00 |
| 102 | ETHUSDT | UP | 05:45:00 | 05:55:00 | 10.00 | -10.00 |
| 103 | BTCUSDT | UP | 06:00:00 | 06:10:00 | 10.00 | -10.00 |

从 06:30:00 UTC 起确认决策记录已启用并可靠覆盖。测试在指定时间注入下表决策，价格取测试桩。在 BTC 信号执行时由既有风控触发暂停。

| 决策 ID | 标的 | K 线开盘 UTC | 决策 UTC | 方向 | 未校准分数 | 上／下阈值 | 预期结果 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 301 | BTCUSDT | 06:58:00 | 06:59:10 | UP | 0.71 | 0.60／0.40 | `blocked`，原因 `consecutive_losses` |
| 302 | ETHUSDT | 06:58:00 | 06:59:15 | HOLD | 0.52 | 0.60／0.40 | `hold` |

已导入三笔结算单且两次决策已处理时，打开诊断，应观察到以下结果。

- 主状态 `risk_paused`，UTC 当日已结算净盈亏为 -30.00 U。暂停证据引用订单 103、102、101。相关订单可逐笔打开，验证投入、到期时间和结算盈亏。
- 60 分钟统计区间为 `[06:00:00, 07:00:00)`，实际覆盖 `[06:30:00, 07:00:00)`。汇总为方向信号 1、拦截 1、开仓 0、观望 1、失败尝试 0。订单仍为 3 笔，账户可用余额 470.00 U。
- 接口和页面的数值与 §3.4 一致。具体快照 ID 可以不同。证据 ID 在同一份响应及其 AI 解读中保持一致。

在样本副本上分别执行以下变体。每条从原样本重新开始。

| 操作 | 预期结果 |
| --- | --- |
| 07:00:01 UTC 重放 BTC 的 06:58:00 K 线 | 仍只有一条 BTC 最终决策，时间仍为 06:59:10，订单总数仍为 3 |
| 07:00:01 UTC 点击现有「确认保存并恢复」，沿用原配置 | 主状态 `ready`，`last_block` 保留 BTC 旧拦截，历史暂停证据可查 |
| 在 06:59:59 UTC 恢复，随后在测试账本增加订单 104，标记为 06:50:00 UTC 开仓、07:00:00 UTC 到期且仍为 `open`。在 07:00:00 UTC 刷新 | 主状态 `settlement_pending`，订单 104 可定位。独立运行现有结算后刷新，移除待结算原因 |
| 保持连亏暂停，在 07:00:00 UTC 加入上一项的到期订单并刷新 | 主状态 `risk_paused`，当前原因同时包含连亏和到期待结算。诊断调用后订单 104 仍为 `open` |
| 恢复后在 07:01:10 UTC 和紧接的下一毫秒分别采样 | 首次两标的均 `fresh`，主状态 `ready`。第二次仅 BTC 为 `stale`，主状态 `stale_data` |
| 关闭 Ollama 后打开诊断，再点「AI 解读」 | 诊断仍返回 200，解读提示不可用。统计和三笔订单仍可查看 |
| 用受控时钟让快照超过 5 分钟后再解读 | 解读返回 409。刷新生成新快照后，可以发起新解读 |

### 6.2 回归验收

| 场景 | 通过标准 |
| --- | --- |
| 正常观望 | BTC、ETH 各自显示最新 `HOLD`、时间和阈值。观望不会增加拦截计数 |
| 连续亏损 | 暂停原因与风控一致。能够定位参与计算的亏损单 |
| 每日止盈／止损 | 分别用达到上下限的样本验证。显示触发时 UTC 日盈亏与限额，双方金额对账一致 |
| 风险预算不足、已有仓位、余额不足 | 各自显示准确原因。逐笔检查账本确认拦截不会创建订单 |
| 到期待结算 | 显示待结算订单 ID 和到期时间。结算完成并刷新后移除阻塞提示 |
| 进程停止、身份未知、数据过期 | 能区分三种状态，保留带时间的历史证据。空账本或旧账本显示数据覆盖情况 |
| 策略重启与信号重试 | 同一根 K 线只计一次。开仓历史与订单号一致，重启后仍可查询 |
| 保存并恢复 | 达到条件时显示可评估新信号，保留历史暂停。仍达日限额或到期待结算时，显示当前阻塞 |
| AI 异常 | 关闭 Ollama、模拟超时或返回本轮不存在的证据 ID。系统摘要、统计和订单明细始终可看 |
| 鉴权与只读 | 未登录时两个诊断接口均返回 401。用临时账本核对接口调用前后订单数、风控配置与状态、PID 文件均未变化 |
| 并行功能 | 原有手动模拟下单、到期结算、风控保存和恢复正常。后端测试和前端构建通过 |

**验收取证**：使用同一份脱敏账本分别核对数据库、接口和页面。至少实际点击一次相关订单跳转，并在 Ollama 关闭的情况下走完一次完整系统诊断。测试应在隔离账本运行，避免影响正在运行的两个永续模拟策略及现有事件合约记录。

从仓库根目录运行下列命令。后端使用已安装项目依赖的 Python，解读测试按项目现有配置指向 Agent 工程。

```powershell
python -m unittest discover -s backend/tests -p "test_event_diagnosis*.py"
python -m unittest discover -s backend/tests -p "test_event_explain.py"
python -m unittest discover -s backend/tests -p "test_event_risk.py"
python -m unittest discover -s backend/tests -p "test_event_contracts.py"
npm --prefix frontend run build
```
