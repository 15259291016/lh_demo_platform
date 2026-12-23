# Exness 日常巡检与交接模板（真实演练取消后）

真实 MT5 断线演练已于 2026-12-11 取消，P0-01～P0-04 记为「已取消，未执行」。当前转入日常巡检，**巡检由用户负责**。发现异常时先在任务里附证据并确认处理顺序；开发暂不继续为演练改代码。

## 巡检范围

| 关注项 | 看什么 | 异常判定 / 记录 |
| --- | --- | --- |
| MT5 连接 | `/api/exness/health` 的 `mt5`、`detail.terminal_running`、`checked_at` | `mt5 != connected` 或检查时间停滞；记最近一次成功读取时间 |
| 行情读取 | `detail.market.readable`、`symbol`、`timeframe`，以及策略状态里的 `data_age_seconds` | 健康探测默认品种是 `EURUSDm`（`setting.json` 的 EXNESS.symbol），五策略实际交易 `XAUUSDm`；两者要分别核对，不能用 EURUSDm 正常代替 XAUUSDm 正常 |
| 策略心跳 | 五支策略的 `running`、`connection`、`heartbeat_at`、`stale`、`reason` | 任一 `degraded` / `RECOVERING` / 心跳过期；记 `pending_order` 与触发时间 |
| 风控锁 | 每支策略 `daily_lock.locked / kind / at` | 锁定策略继续禁止开仓；跨重连、跨重启保持一致，不重置 `daily_risk_state.json` |
| 待确认委托 | `reason` 中的 `pending_order`，日志中的 `order_still_pending` / `reconcile_deals_ok` | 委托未核实期间禁止放行；记 order 号、deal 关联证据、是否出现重复委托 |
| 持仓保护 | `/api/exness/positions` 的 `sl` / `tp`、策略内部止损状态、`positions_unprotected` | 无服务器端 SL/TP 的持仓要记录当前保护方式和敞口 |

## 每次巡检记录

| 每次巡检 | 记录内容 |
| --- | --- |
| 环境 | 时间、值守人、运行提交（git HEAD）、账户类型与尾号 |
| 通路 | API、MT5 账户连接、行情可用性及最近有效数据时间 |
| 策略 | 分别记录主策略、护栏版、箱体对冲、唐奇安、评分门槛的进程、心跳、当日锁及能否开仓 |
| 委托与持仓 | 待确认委托及处理进度、持仓归属、无服务器端 SL/TP 的持仓及当前保护状态 |
| 交接 | 异常影响、已执行操作、处理人、下一步和复查时间 |

```text
巡检时间 / 值守人 / 运行提交 / 模拟账户尾号：
API / MT5 / 行情（EURUSDm 与 XAUUSDm 分别核对）：
五支策略状态与开仓限制（connection / heartbeat / pending_order / daily_lock）：
待确认委托 / 持仓保护：
异常及影响 / 证据链接：
处理人 / 下一步 / 复查时间：
```

## 异常上报（先给证据，再定处理顺序）

异常必须一次给全以下信息，否则只能记为「待核实」：

```text
运行版本（commit / 策略启动时间）：
发生时间（首次发现 / 最近一次成功）：
复现步骤（请求、操作、策略信号）：
实际影响（哪支策略、能否开仓、持仓/委托、金额口径）：
日志或截图（路径 / 时间点）：
期望处理顺序 / 是否允许我先动手：
```

收到后由双方确认处理顺序再执行。只读排查优先；重启策略、平仓、重置锁或改配置都先确认。

一周后汇总反复出现的问题、影响时长和人工处理次数，确定最值得自动化的一项。策略表现评估留到运营数据可核对后安排。
