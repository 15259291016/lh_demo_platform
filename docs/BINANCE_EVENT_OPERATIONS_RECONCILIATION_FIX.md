# 运营一期独立验收退回项整改交付

2026-12-10 · 对照 `BINANCE_EVENT_OPERATIONS_INDEPENDENT_ACCEPTANCE.md` 三项退回项 · 未提交、未推送

## 1. 候选版本

| 项目 | 值 |
| --- | --- |
| 分支 / HEAD | `main` / `2ff7e4748e3fe9fe7c41de9c50a21114db39d6ee` |
| 候选范围 | HEAD + 当前未提交差异 |
| 新工作区差异 SHA-256 | `2aab4563b63a30c460ba529939bca7bc6e7b5af293bb69375acd18264fd5f078` |
| 上轮候选差异 SHA-256 | `8694f24fa0ff3a694b9223e2db83511455f56e9a0902f4a27c8409ce3c6d4bfe` |
| 运行账本 SHA-256 | `c70298513b2bb3b0c8c38fa82c8a50b55a651ff3bdf08bfc241f7472112de993`（前后一致） |
| 锁定明细 | `docs/acceptance_evidence/2026-12-10-self-acceptance/reconciliation_candidate_version.json` |

代码改动仅涉及：`backend/event_operations.py`、`frontend/src/components/BinanceOverview.vue`、`frontend/src/components/BinanceEventContracts.vue`，以及测试/验收脚本与证据脚本。未改行情、结算、诊断或 AI 解读逻辑。

## 2. 三项整改

### 2.1 策略结算下钻来源过滤（独立验收退回项 1）

- 总览策略结算卡（`BinanceOverview.vue`）下钻参数新增 `source=strategy`，保留 `symbol` 与 `[UTC 日起点, as_of)` 结算时间窗。
- 订单页 `BinanceEventContracts.vue` 的 `drilldown` 处理改为读取 `payload.source`；订单页手动 / 全部来源的独立筛选不变。
- 后端无需改筛选：`GET /api/binance/event-contracts` 已支持 `source=strategy`，本次只让入口带上正确参数。

复验结果：BTC 同日 1 笔策略已结算 + 1 笔手动已结算。卡片 `settled=1`；策略下钻 `matches=1`、页面 1 行；全部来源 `matches=2`。

### 2.2 跨日积压下钻（独立验收退回项 2）

- `drillOrders()` 对 `overdue_only=true` 不再注入 `from_ms` / `to_ms`。积压按 `expires_at<=读取时刻` 统计，与卡片一致，覆盖此前自然日到期的 open 单。
- 明细页保留独立的「待结算列表刷新时刻」，取订单接口返回的 `server_time`。

复验结果：一笔前一日开仓并到期、一笔当日到期，均仍为 open。积压卡 `overdue_count=2`；待结算明细 `matches=2`、页面 2 行、请求无 `from_ms`；明细页显示「待结算列表刷新时刻 2026/12/10 14:38:54（北京时间）」。

### 2.3 采样时间边界统一（独立验收退回项 3）

- `backend/event_operations.py` 的决策、采集失败、已结算三处统计统一为 `>= UTC 日起点 AND < as_of`，与 `GET /decisions` 和订单明细的 `[from_ms, to_ms)` 完全一致。
- 消除了此前总览用 `<=`、明细用 `<` 造成的「卡片 1 条、明细 0 条」。

补测三场景（后端断言 + 常驻单测）：

| 场景 | 决策时间 | 卡片 | 明细 | 判定 |
| --- | --- | --- | --- | --- |
| 恰好等于采样时刻 | `as_of` | 0 | 0 | PASS |
| 早 1 毫秒 | `as_of - 1` | 1 | 1 | PASS |
| UTC 跨日 | 前一日 `day_start - 2`，次日采样 | 前一日 1 / 次日 0 | 前一日 1 / 次日 0 | PASS |

## 3. 浏览器实际下钻请求与笔数对照

真实 Chrome（CDP）点击，隔离端口 8012 / 5178 / 9225，隔离账本 `browser_reconcile.sqlite3`，样本见 `seed_browser_evidence.py` 的 `reconcile` 场景。

| 入口 | 实际请求（查询串） | 卡片 | 明细 matches | 页面行数 | 结果 |
| --- | --- | --- | --- | --- | --- |
| BTC 今日结算卡 | `/api/binance/event-contracts?page=1&page_size=15&source=strategy&symbol=BTCUSDT&time_field=settled&from_ms=1796860800000&to_ms=1796884560860&overdue_only=false` | 1 | 1 | 1 | PASS |
| 待结算明细 | `/api/binance/event-contracts?page=1&page_size=15&source=all&overdue_only=true` | 2 | 2 | 2 | PASS |
| BTC 观望卡 | `/api/binance/event-contracts/decisions?symbol=BTCUSDT&result=hold&from_ms=1796860800000&to_ms=1796884565247&page=1&page_size=10` | 3 | 3 | — | PASS |

完整请求、响应摘要、控件状态与截图见 `docs/acceptance_evidence/2026-12-10-self-acceptance/reconciliation_browser_results.json`（4/4 PASS）及 `reconcile_*.png`。截图只取事件合约区域；浏览器缓存目录已删除。

## 4. 回归结果

| 项目 | 结果 |
| --- | --- |
| 后端全量单测 | `119/119 OK`（新增 2 项常驻回归：采样边界、下钻口径） |
| `verify_event_operations.py` A01–A10 | `35/35 PASS`（新增 5 项：策略下钻、跨日积压、三条边界场景） |
| `verify_event_diagnosis.py --no-ai` | PASS |
| `py_compile` | PASS |
| 前端 `npm run build` | PASS |
| 浏览器对账下钻 | `4/4 PASS` |

返回码日志：`docs/acceptance_evidence/2026-12-10-self-acceptance/reconciliation_regression.log`。所有测试使用隔离账本与固定样本；运行账本、运行中的策略与前端服务未改动。

## 5. A11 状态

继续记为 **BLOCKED**。Binance U 本位主网 `/fapi/v1/time`、`recentTrades`、`aggTrades` 仍连接超时；本次未重试跨市场兜底，也未加速到期点。由行情与结算负责人在可达 `fapi.binance.com` 的环境补跑完整 10 分钟本地模拟单，单独提交开仓、结算与余额对账证据。

## 6. 复验提示

请按同一份 `reconcile` 样本复验：卡片与明细应使用同一 `as_of_ms` / `utc_day_start_ms`；策略结算下钻必须带 `source=strategy`；待结算下钻请求不应含 `from_ms`；决策时间恰好等于 `as_of_ms` 的记录在卡片和明细均不计入。复验通过后再提交推送。
