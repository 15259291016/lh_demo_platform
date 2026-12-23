# Exness 日常巡检与已知问题：对接 Codex 的材料

- 整理时间：2026-12-11 10:20（GMT+8）
- 用途：真实 MT5 断线演练取消后，把「日常巡检分工 + 已知问题优先级 + 处理边界」转达给 Codex。
- 配套文案：`docs/EXNESS_DAILY_INSPECTION_CODEX_MESSAGE.txt`（纯文本，可直接转发）。

---

## 1. 当前状态与边界

| 项目 | 状态 |
| --- | --- |
| 真实 MT5 断线演练 | **已取消**。P0-01～P0-04 统一记为「已取消，未执行」，不再回填 PASS/FAIL/BLOCKED |
| 替身回归 | EX-R01、A–C、D/E、R1–R4、E1/E2 全部保留，但**仅作为代码验证记录**，不代表真实终端验收 |
| 隔离环境 | `E:/code/python/lh_demo_drill`、`E:/mt5_drill` 内的临时改动、测试配置和预置锁**原样保留**；不执行 `stop_drill.ps1`，不重置 `daily_risk_state.json` |
| 开发范围 | 暂不为演练改代码；只针对影响 Exness 正常运行的已知问题，先确认顺序再动手 |
| 巡检责任 | **用户负责**日常巡检；异常由用户附运行版本、时间、复现步骤、实际影响、日志/截图后，再和 Codex 确认处理顺序 |

红线：不动主环境 8000/5176、主终端 `C:/Program Files/MetaTrader 5`、主账户 `277920373`；不把密码写进 git / 文档 / 对话 / 证据 / 截图；未授权不 git commit / push；只读排查优先，重启策略、平仓、重置锁、改配置都要先确认。

---

## 2. 10:16 只读核对到的主环境基线

- 代码：HEAD `c5097c0`（2026-12-10 18:06:15 +0800，含 `478c16c`）；五策略进程启动时间 20:08–20:09，晚于提交时间，**加载的是当前代码**。
- 服务：8000/5176 在线；主 MT5 `277920373 / Exness-MT5Trial5 / demo` 在线，窗口标题正常，`/api/exness/health` 返回 `connected` / `verified`。
- 行情：`detail.market.readable=true`，但探测品种是 **EURUSDm**（见问题 2）。
- 策略状态：五策略 `running=true`；快攻、箱体、唐奇安、评分门槛 `connection=connected`；护栏 `degraded`（见问题 1）。心跳 / data_age 均在 3–9 秒内。
- 当日锁：箱体对冲、唐奇安、评分门槛 `locked=true`；快攻、护栏 `locked=false`。
- 持仓：`/api/exness/positions` 返回 2 笔，均无服务器端 SL/TP（见问题 3）。
- 隔离终端：`E:/mt5_drill/terminal64.exe` 运行中，窗口显示账户 `278113316`。按要求未触碰。

---

## 3. 已知问题清单（按建议优先级）

### 问题 1 · 护栏策略被未确认委托卡死（建议排第一）

- **问题**：`gold_trade_guard` 自 2026-12-10 20:41:31 起 `connection=degraded`，状态文件 `reason=执行链路异常，需重连核对：order_send 未确认 retcode=10019`，`pending_order=3110826863`。日志显示 `reconnect_ok`，但仍 `order_still_pending`，之后每轮都打「恢复闸门 阻止开仓 code=RECOVERING」。截至 10:17 未恢复。
- **影响**：护栏策略完全不能开新仓。retcode=10019 通常是 MT5 资金/保证金不足（拒单），该 pending 可能永远等不到成交，闸门会一直关闭；若其实已成交，则委托归属和去重没闭环。fail-closed 生效是对的，但缺「硬拒单后清除 pending」的出口。
- **复现 / 证据**：
  - `GET /api/exness/strategies/status` → `gold_trade_guard.reason`、`pending_order`
  - `runtime/exness_strategy_status/gold_trade_guard.json` L8–17
  - `logs/exness/gold_trade_guard.log` 第 1529、1552–1554 行及后续「恢复闸门 阻止开仓」
  - 触发条件：`order_send` 返回未确认且 `retcode=10019`
- **附带风险**：同一日志文件 `logs/exness/gold_trade_guard.log` 已达约 **3.36 GB**（3,361,784,814 字节）并持续增长，存在磁盘占用风险，建议随本问题一起处理轮转。
- **建议处理方向**：区分「硬拒单」与「结果未知」；硬拒单应清除 pending 并恢复开仓，不能无限等待成交。具体修法由 Codex 判断，改前先确认。

### 问题 2 · 健康看板关键行情品种与策略交易品种错配

- **问题**：`/api/exness/health` 的 `detail.market.symbol=EURUSDm`（取自 `setting.json` 的 `EXNESS.symbol=EURUSDm`），但五支策略实际交易 `XAUUSDm`。
- **影响**：XAUUSDm 的 K 线读取故障时，看板「关键行情(K线)」徽标可能仍显示正常；手动下单闸门如果按默认品种探测，会误放行。
- **复现**：`GET /api/exness/health` 看 `detail.market.symbol`；对照策略状态/日志中的交易品种。按代码逻辑推断，**未做真实注入验证**。
- **建议**：让健康探测盯策略实际交易品种，或明确标注探测品种，避免把 EURUSDm 正常当成 XAUUSDm 正常。

### 问题 3 · 两笔持仓无服务器端 SL/TP

- **问题**：`3113303214`（gold_trade，XAUUSDm SELL 0.01，浮盈 +114.29）、`3120798745`（gold_score_gate，XAUUSDm SELL 0.04，浮亏 −26.50），`sl=0`、`tp=0`；对应策略 `positions_unprotected=1`。
- **影响**：跳空、断线或策略未运行时没有服务器端止损兜底，只依赖策略内部 EMA8±ATR 保护。
- **复现**：`GET /api/exness/positions` 看 `sl/tp`；看板「持仓保护」提示。
- **备注**：需要确认这是策略设计选择还是遗漏；不擅自改单。

---

## 4. 处理顺序与回交要求

1. 用户确认先处理哪一项；**未确认前只做只读排查**，不改代码、不重启、不平仓、不重置锁。
2. 每项的回交至少包含：问题 / 影响 / 复现条件 / 证据路径 / 建议修法 / 影响面 / 是否需要重启或改配置。
3. 如果确认处理问题 1，先明确：是否允许重启护栏策略、是否允许清理 pending、是否需要先核对 MT5 中委托 `3110826863` 的最终状态。
   - 注意：日志显示 `reconnect_ok` 但 `order_still_pending`；在没核实委托结果前，**不能手动放行开仓**，避免重复下单。
4. 日志轮转属于运维动作，不是演练代码改动；可单独确认后再做，避免影响正在写入的日志。

回交格式：

```text
处理项 / 结论（待确认、只读排查中、已修复、需用户决策）：
问题 / 影响 / 复现条件：
证据路径与时间：
建议处理顺序与原因：
需要用户确认的动作（重启 / 平仓 / 改配置 / 清 pending / 日志轮转）：
主环境未受影响核对：
下一步 / 复查时间：
```

---

## 5. 参考材料

- 演练关闭归档：`docs/EXNESS_MT5_RECOVERY_DRILL_TASK.md`
- 日常巡检模板：`docs/EXNESS_DAILY_OPERATIONS_TEMPLATE.md`
- 开仓保护回归记录：`EXNESS_MT5_OPEN_GATE_RETEST.md`
- 行情不可用整改记录：`EXNESS_MT5_MARKET_UNAVAILABLE_REMEDIATION.md`
- 护栏状态文件：`runtime/exness_strategy_status/gold_trade_guard.json`
- 护栏日志：`logs/exness/gold_trade_guard.log`
