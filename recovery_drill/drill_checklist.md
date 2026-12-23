# E4 · 故障演练验收清单（6 条验收逐条勾选）

依据：`EXNESS_MT5_RECOVERY_SPEC.md` §验收（第 57–62 行）；字段口径：`EXNESS_MT5_RECOVERY_CONTRACT.md` v1.0。
勾选规则：证据齐全且预期=实际才勾 `[x]`；证据不足勾 `[ ]`；不适用填 `N/A` 并写明原因。失败项必须记录复现条件与责任组，修复后复测。

## 演练元信息

| 项 | 值 |
|---|---|
| drill_id | |
| 窗口（起 / 止） | |
| 负责人审批 | **未填写则禁止演练** |
| 账户（脱敏） | `***0373` / `Exness-MT5Trial5` / `demo` |
| 断线触发时间 | |
| 恢复完成时间 | |
| 记录人 | |
| baseline 快照路径 | |
| 证据归档目录 | `recovery_drill/evidence/<drill_id>/` |

## 安全闸门（演练前全部勾选，否则停止）

- [ ] 负责人已审批窗口（时间、人员、终止条件均已填写）
- [ ] 已确认连接 demo 账户 `277920373` / `Exness-MT5Trial5`，未连真实账户
- [ ] 未关闭终端、未 kill 进程、未改动策略/后端/前端代码与配置
- [ ] E4 脚本仅做只读检查，未包含下单/注入/重启逻辑
- [ ] 已运行 `preflight_check.py` 并保存 baseline 快照
- [ ] 已确认 `runtime/daily_risk_state.json` 只读，不重置当日锁
- [ ] 已确认截图与证据中不含密码 / MT5 path / API key

---

## 验收 1 · MT5 关闭时 API 可用、终端离线、停开仓

- [ ] 触发时间已记录；断线由负责人在窗口内手工执行
- [ ] `/api/health` 仍返回 `ok=true`，`api=ok`，`mt5=offline`
- [ ] `/api/exness/health` 仍可访问；`mt5` 状态为 `offline`（或 `not_logged_in`），`mt5_available=false`
- [ ] 响应含 `checked_at`，时间新鲜；`reason`/`code` 为 `MT5_OFFLINE` 或等价明确原因
- [ ] 五支策略 `connection` 非 `ready`；`can_open=false`（若契约字段已提供）
- [ ] 手动开仓被闸门拒绝且返回明确错误码；由负责人用 `dry_run=true` 测试替身验证，E4 未发 POST（否则记 `N/A`）
- [ ] 看板显示终端离线，新开仓按钮禁用并给出原因（不静默失败）

| 证据项 | 路径 / 字段 | 已留存 |
|---|---|---|
| API 响应 | `/api/health`、`/api/exness/health`（含 `mt5`、`mt5_available`、`account`、`checked_at`、`code`/`reason`） | [ ] |
| 策略心跳 | `/api/exness/strategies/status` 五支 `connection`/`heartbeat_at`/`reason`；`runtime/exness_strategy_status/<id>.json` | [ ] |
| 风控锁 | `runtime/daily_risk_state.json` 只读快照 | [ ] |
| MT5 成交历史 | 断线期无新增成交（人工在 MT5 终端核对，记录条数） | [ ] |
| 截图路径 | `evidence/<drill_id>/a1_*.png` | [ ] |

结果：`[ ] 通过  [ ] 失败  [ ] N/A`　责任组：　　　复现条件/备注：

---

## 验收 2 · 单策略数据故障只影响该策略；休市无新 K 线不算断线

- [ ] 只注入/观察单个策略的关键数据读取失败（`bars`/`deals`/`positions`/`account_info`）
- [ ] 只有该策略标记 `degraded`/`reconnecting`/`data_unavailable`，其余四支仍为 `connected`/`ready`（或保持各自原状态）
- [ ] 受影响策略展示最近成功时间：`data_at`/`last_data_at` 与 `data_age_seconds`；无有效读数则为 `null`
- [ ] 连续 3 次关键读取失败后 `can_open=false`；账户校验失败/执行链路断开时立即阻止开仓（不等 3 次）
- [ ] 休市期间 K 线非空但时间未推进：不计故障、不标断线，`reason` 非连接类错误
- [ ] 看板只标记受影响策略，不误报整个终端离线

| 证据项 | 路径 / 字段 | 已留存 |
|---|---|---|
| API 响应 | `/api/exness/strategies/status` 五支逐项 `connection`、`data_at`、`data_age_seconds`、`reason` | [ ] |
| 策略心跳 | `runtime/exness_strategy_status/<id>.json` 的 `read_failures`、`heartbeat_at`、`data_at`；`events.jsonl` 失败事件 | [ ] |
| 风控锁 | `runtime/daily_risk_state.json`（确认未被清除） | [ ] |
| MT5 成交历史 | 无新增成交；与断线前 ticket 列表一致 | [ ] |
| 截图路径 | `evidence/<drill_id>/a2_*.png` | [ ] |

结果：`[ ] 通过  [ ] 失败  [ ] N/A`　责任组：　　　复现条件/备注：

---

## 验收 3 · 同账户重连后持仓接管、单笔风控、成交对账、无重复下单

- [ ] 由负责人用同一 demo 账户重连；记录恢复时间与 `recovering` 过程
- [ ] `account_login_masked=***0373`、`server=Exness-MT5Trial5`、`trade_mode=demo`
- [ ] 已有持仓按账户 + 品种 + `magic` 归属原策略（`strategy` 字段与注册表一致）
- [ ] 单笔风控继续生效（止盈止损/单笔保护行为与断线前一致）
- [ ] 断线期间成交可按 `ticket` 逐笔核对，且按票据去重
- [ ] 无重复下单：断线前后成交 ticket 无重复、无异常新仓
- [ ] 恢复顺序正确：先接管持仓，再允许满足条件的策略开仓（对账未完成保持 `recovering`）
- [ ] 与 baseline 快照对比：持仓数、持仓 ticket 集合的差异均有成交历史解释

| 证据项 | 路径 / 字段 | 已留存 |
|---|---|---|
| API 响应 | `/api/exness/health`（`account_login_masked`/`server`/`trade_mode`/`checked_at`）、`/api/exness/strategies/status` | [ ] |
| 策略心跳 | 五支 `boot_id`、`boot_at`、`heartbeat_at`、`data_at`、`positions_unprotected` | [ ] |
| 风控锁 | `runtime/daily_risk_state.json`（断线前后一致） | [ ] |
| MT5 成交历史 | 断线期成交列表（ticket / time / symbol / magic / entry）与去重结论 | [ ] |
| 截图路径 | `evidence/<drill_id>/a3_*.png` | [ ] |

结果：`[ ] 通过  [ ] 失败  [ ] N/A`　责任组：　　　复现条件/备注：

---

## 验收 4 · 账户不匹配或对账未完成时保持停开仓并展示原因

- [ ] 模拟账户不匹配场景：`ACCOUNT_MISMATCH` / HTTP 409（`ACCOUNT_UNVERIFIED` 同属 409 类），`can_open=false`
- [ ] 服务器或账户模式不符场景有明确 `code`/`reason`（契约 `ACCOUNT_MISMATCH`；Spec `TRADE_MODE_MISMATCH` 表述差异需记录）
- [ ] 成交对账未完成场景：`RECONCILE_PENDING` / HTTP 409（Spec `RECONCILIATION_PENDING`），状态保持 `recovering`，停开仓
- [ ] 界面显示具体原因，不静默失败、不自动改写账户或交易配置
- [ ] 平仓接口不受开仓闸门阻止（MT5 可读时保留风控/平仓能力）——由负责人只读核对契约与接口行为，E4 不下单

| 证据项 | 路径 / 字段 | 已留存 |
|---|---|---|
| API 响应 | 拒绝响应 `detail` + `code` + `reason` + 可选 `state`，HTTP 状态码 | [ ] |
| 策略心跳 | `/api/exness/strategies/status` 五支 `connection`/`reason`；状态文件 `account.verified` | [ ] |
| 风控锁 | `runtime/daily_risk_state.json` | [ ] |
| MT5 成交历史 | 不匹配/对账期间无新增成交 | [ ] |
| 截图路径 | `evidence/<drill_id>/a4_*.png` | [ ] |

结果：`[ ] 通过  [ ] 失败  [ ] N/A`　责任组：　　　复现条件/备注：

---

## 验收 5 · 当日锁与保护提示跨断线/重连/进程重启保留

- [ ] 三条已锁策略：`gold_score_gate`、`gold_box_hedge`、`gold_donchian`
- [ ] 断线前锁定值记录：`date`、`triggered=true`、`kind`、`reason`、`at`
- [ ] 断线期间读取 `runtime/daily_risk_state.json`，三条锁与 baseline 完全一致
- [ ] 重连后读取，三条锁仍完全一致（未被恢复流程清除）
- [ ] 策略进程重启后（由负责人执行）读取，三条锁仍完全一致；新 `boot_id` 与状态文件 PID 匹配
- [ ] `positions_unprotected > 0` 的持仓，在策略离线/停机时看板显示“持仓无服务器端 SL/TP，策略侧保护可能无法执行”
- [ ] 当日锁与连接异常可同时显示，互不覆盖

| 证据项 | 路径 / 字段 | 已留存 |
|---|---|---|
| API 响应 | `/api/exness/strategies/status` 每项 `daily_lock.locked/kind/at`、`positions_unprotected` | [ ] |
| 策略心跳 | 状态文件 `boot_id`、`pid`、`daily_lock`、`positions_unprotected`；`events.jsonl` | [ ] |
| 风控锁 | `runtime/daily_risk_state.json` 三时间点快照（断线前/断线中/恢复后/重启后） | [ ] |
| MT5 成交历史 | 锁定策略无新增开仓成交 | [ ] |
| 截图路径 | `evidence/<drill_id>/a5_*.png` | [ ] |

结果：`[ ] 通过  [ ] 失败  [ ] N/A`　责任组：　　　复现条件/备注：

---

## 验收 6 · 证据留存与发布前核对

- [ ] 六条验收均记录触发时间、策略 ID、预期状态、实际状态
- [ ] 六条均留存 API 响应（`checked_at`、`mt5`、`connection`、`code`/`reason`）
- [ ] 六条均留存策略心跳文件或 API 中的 `heartbeat_at`、`data_at`、`boot_id`
- [ ] 六条均留存当日锁状态快照
- [ ] 六条均留存 MT5 成交历史核对结论（ticket 列表 / 成交数 / 去重结论）
- [ ] 每条均有截图路径，且截图已脱敏（无密码 / path / API key）
- [ ] 演练只用 demo 账户；发布前由负责人核对当前持仓与策略保护状态并签字
- [ ] 失败项均有复现条件、责任组与复测记录
- [ ] 切换窗口安排已由负责人确认（发布检查项，非演练内自动完成）

| 证据项 | 路径 / 字段 | 已留存 |
|---|---|---|
| API 响应 | `evidence/<drill_id>/` 下 `capture_evidence.py` 生成记录 | [ ] |
| 策略心跳 | 同上 `strategy_heartbeat` 字段 | [ ] |
| 风控锁 | 同上 `daily_lock` 字段 + `runtime/daily_risk_state.json` 快照 | [ ] |
| MT5 成交历史 | 同上 `mt5_side.deals`/`positions` 与人工核对结论 | [ ] |
| 截图路径 | `evidence/<drill_id>/a1…a6_*.png` 清单 | [ ] |

结果：`[ ] 通过  [ ] 失败  [ ] N/A`　责任组：　　　复现条件/备注：

---

## 回退核对（演练结束或触发终止条件）

- [ ] 负责人已恢复 MT5 终端与 demo 账户连接
- [ ] `/api/health` 可用且 `mt5=connected`、`/api/exness/health` 的 `mt5_available=true`
- [ ] `restore_check.py --baseline ...` 显示当日锁未丢失、PID/boot_id 与当前进程一致
- [ ] 成交 ticket 无重复、无异常新仓
- [ ] 五支策略心跳恢复；旧进程状态未被误判为当前状态
- [ ] `rollback_snapshot.json` 已归档，记录回退时间、执行人、结论
- [ ] 若触发终止条件：已停止演练并上报，未自行修复
