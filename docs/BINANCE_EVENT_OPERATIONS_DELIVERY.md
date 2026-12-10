# Binance 十分钟事件合约运营一期 · 实施交付

版本 v1.0 · 2026-12-10 · 对应 `docs/BINANCE_EVENT_OPERATIONS_SPEC.md`

## 1. 交付结论

运营一期三项能力已完成：P0 报价与结算闭环、P1 运营总览与下钻、P1 风控配置与恢复分离。原有策略诊断与 AI 解读链路（`event_diagnosis.py` / `event_explain.py`）未改行为，运营接口直接读取同一账本和决策/证据表，进程状态与近 60 分钟覆盖复用诊断口径，但不依赖解读缓存、不调用模型。

自测结果：后端单测 **116/116**；A01–A11 验收脚本 **29/29 PASS**；前端构建通过、15 项前端契约静态断言通过；`py_compile` 通过。全程使用临时 SQLite，运行中的策略、运行账本与 Binance 账户未改动。

## 2. 代码变更说明

| 文件 | 变更 |
| --- | --- |
| `backend/event_contracts.py` | 统一 `FUTURES_URL` 为 U 本位主网公开行情，现货入口显式保留；新增 `event_market_quotes` 健康表与 `quote_status()`；手动 30 秒、自动 2 秒报价时效；`GET /quote` 改为只读健康查询。新增 `event_settlement_attempts`：失败类别、最近尝试、连续失败数、下次计划时间、可过期租约；15/30/60 秒退避；条件更新保证单笔只入账一次；网络请求期间不持写锁；`list()`/`by_id()` 不再触发结算并支持时间维度与 `overdue_only`。新增后台行情采样器及 `BINANCE_EVENT_DB` / `BINANCE_EVENT_SAMPLER` 隔离开关。 |
| `backend/event_operations.py`（新增） | UTC 自然日策略漏斗、结算收益、待结算积压、共用账本资金聚合；`decisions()` 明细按时间/结果/标的过滤，时间相同按 ID 降序；金额十进制字符串、时间 UTC 毫秒。 |
| `backend/event_risk.py` | `configure()` 默认只保存配置并写审计；`resume()` 独立入口在事务内重新复核积压与当日限额；`GET status()` 增加 `resume_preview`；恢复/保存新增 `event_strategy_audit` 审计，记录 UTC 时间、渠道、前后状态/配置、结果与原因；兼容旧调用 `resume=true` 与响应里的 `resume_blocked`；到期判断覆盖手动与自动共用账本。 |
| `backend/main.py` | 新增 `GET /operations`、`GET /decisions`、`GET /risk-audit`；订单列表新增 `time_field` / `from_ms` / `to_ms` / `overdue_only`；未登录 401、筛选错误 422、账本失败固定 502 文案；启动时开启行情采样器（隔离环境可关闭）；报价只读化。 |
| `frontend/src/components/BinanceOverview.vue` | 新增事件合约运营卡：待处理事项优先、BTC/ETH 行情与决策新鲜度、今日漏斗、待结算与资金；指标点击携带同口径 UTC 时间窗下钻；401 清理旧快照，失败保留上次成功快照并标时间；60 秒/300 秒积压分级。 |
| `frontend/src/components/BinanceEventContracts.vue` | 保存配置与恢复策略拆成独立按钮与请求状态；恢复确认展示暂停原因、UTC 日盈亏/限额、待结算笔数；新增审计面板、决策明细面板、失败证据筛选、订单重试信息、只读报价状态与待结算独立刷新时刻。 |
| `frontend/src/App.vue` | 总览下钻参数传入事件合约页。 |
| 测试/文档 | 新增 `backend/tests/test_event_operations.py`（5 项）、`backend/verify_event_operations.py`（A01–A11）、`docs/BINANCE_EVENT_OPERATIONS_A11_EVIDENCE.json`、本文档。 |

### 新增接口

- `GET /api/binance/event-contracts/operations`：返回 `as_of_ms`、`utc_day_start_ms`、`process`、`quotes`、`symbols`、`unattributed_failed_attempts`、`settlement`、`account`。
- `GET /api/binance/event-contracts/decisions`：支持 `symbol`、`result`（`hold`/`opened`/`blocked`/`directional`）、`from_ms`、`to_ms`、`page`、`page_size`。
- `GET /api/binance/event-contracts/risk-audit`：支持 `action`、`page`、`page_size`。
- `GET /api/binance/event-contracts`：新增可选 `time_field=opened|settled`、`from_ms`、`to_ms`、`overdue_only`，旧筛选与分页兼容。
- `GET /api/binance/event-contracts/quote`：只读返回 `status`、`source`、`last_price`、`last_trade_at_ms`、`last_success_at_ms`、`last_attempt_at_ms`、`failure_code`。

### SQLite 迁移与回退

`EventContracts.__init__` 以 `CREATE TABLE IF NOT EXISTS` / `PRAGMA table_info + ALTER TABLE` 幂等新增 `event_market_quotes`、`event_settlement_attempts`、`event_strategy_audit`。旧订单的 `price_source`、`settlement_at`、`settled_recorded_at` 与赔付率均保留，现货单继续按 `spot` 结算。

回退步骤：停止应用 → 从备份恢复 `runtime/binance_event_paper.sqlite3` → 部署旧版后端/前端 → 启动。新增三张表无外键依赖，不删除也不会影响旧版读写；若只需关闭采样，设置 `BINANCE_EVENT_SAMPLER=0`。

## 3. 测试结果

复现命令（项目根目录）：

```bash
C:/Users/Administrator/.conda/envs/lh-demo-0.1/python.exe -m unittest discover -s backend/tests -q
C:/Users/Administrator/.conda/envs/lh-demo-0.1/python.exe backend/verify_event_operations.py
cd frontend && npm run build
```

- 后端单测：**116/116 OK**（原有 111 项 + 运营一期 5 项）。
- 验收脚本：**29/29 PASS**，每项均使用临时账本；HTTP 部分另起 8011 端口隔离服务并以 `BINANCE_EVENT_DB` 指向临时库。
- 前端：`npm run build` 成功；组件契约静态断言 15/15 PASS；无浏览器自动化运行器，页面人工点击验收留给独立验收环节（见第 5 节清单）。
- 编译：`py_compile` 全部通过。
- 诊断/AI 解读：未改行为，历史 111 项及原 `verify_event_diagnosis.py` 回归仍通过。

### A01–A11 结果

| 编号 | 结果 | 关键证据 |
| --- | --- | --- |
| A01 | PASS | 三笔各 10 U：占用 30.00、可用 470.00；结算后净盈亏 -2.00，账面/可用 498.00、占用 0。 |
| A02 | PASS | 并发两方 + 重启重复执行，只入账一次；净盈亏仅为单笔收益，价格请求 1 次。 |
| A03 | PASS | 故障状态 `unavailable` 且保留最后成功价；手动与自动入口均抛 `MarketUnavailable`，账本 0 笔。 |
| A04 | PASS | 失败后仍 `open`、占用 10 U、记录 15 秒退避；5 分钟积压延迟 300000；恢复后按原 `expires_at` 首笔成交结算一次。 |
| A05 | PASS | 同账本现货/合约各按原来源和不同成交价结算，调用入口与落库 `price_source` 分别核对。 |
| A06 | PASS | 23:59 开仓计入上一日，次日 00:10 结算收益计入次日；手动单不进策略漏斗但影响共用资金/积压。 |
| A07 | PASS | BTC 观望 2、方向 3、开仓 1、拦截 2、失败 1；ETH 全 0；决策明细过滤总数与卡片一致。 |
| A08 | PASS | 保存新日限额后仍暂停；显式恢复后解除；两类审计事件均落库。 |
| A09 | PASS | 确认后新增到期单导致 409；新增亏损达限额导致 `resume_blocked=daily_loss_limit`；阻塞均进审计。 |
| A10 | PASS | 未登录 401；模型离线不影响 `operations`/`decisions`/`audit`；账本异常返回固定文案且不含内部路径；非法筛选 422。 |
| A11 | BLOCKED（外部依赖） | 当前环境 `fapi.binance.com` 读超时，`time` 端点 `ReadTimeout`；未做跨市场兜底。证据见 `docs/BINANCE_EVENT_OPERATIONS_A11_EVIDENCE.json`。隔离功能闭环由 A01–A05 覆盖。 |

## 4. 已知限制

1. **A11 外部行情阻塞**：当前网络无法访问 Binance U 本位主网公开行情入口。按 Spec §2.1 未切换测试网或现货兜底；报价健康会如实显示 `unavailable`，到期订单持续退避重试。需在可访问同源公开行情的环境补完成一笔真实闭环并补充证据。
2. **浏览器人工验收**：本环境无浏览器自动化运行器，已用构建 + HTTP 契约 + 组件静态断言覆盖可自动化部分；独立验收需按第 5 节点击确认。
3. 运营卡的 `fresh` 为 30 秒展示口径；自动开仓仍独立校验 2 秒报价时效，二者不可互相替代。

## 5. 独立验收建议清单

1. 登录 Binance 后打开「总览」，确认事件合约运营卡显示统计日 UTC、采样时间北京时间，且无外部行情请求由页面刷新触发（看后端日志 `/quote` 不增长）。
2. 制造行情超时或观察当前阻塞：卡片应显示 `unavailable` 与最后成交时间；手动/自动下单均被拒。
3. 点击「观望/方向/开仓/拦截」进入决策明细，核对总数与卡片一致且时间窗相同。
4. 点击待结算/结算明细，核对 `overdue_only=true` 与 `time_field=settled` 参数、独立刷新时刻。
5. 风控页：保存配置后暂停不变；恢复确认显示日盈亏与积压；确认后若新增到期单应被 409 拒绝且审计可查；成功后运营卡与诊断刷新。
6. 在可访问主网 fapi 的环境补做 A11，保存开仓价/时间、到期点、首笔结算成交、入账时间、订单状态与余额前后值。
