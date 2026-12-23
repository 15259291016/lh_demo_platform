# Exness MT5 断线恢复 · 开发自测与交付验收报告

版本：v1.0 ｜ 对应文档：`EXNESS_MT5_RECOVERY_SELF_ACCEPTANCE.md` v1.0

## 基本信息

| 项目 | 内容 |
|---|---|
| 负责人/任务 | E1 后端 / E2 策略 / E3 前端 / 联合演练（负责人统一汇总） |
| Git commit | `2ff7e4748e3fe9fe7c41de9c50a21114db39d6ee`（工作区含 E1–E4 实现及本报告新增的 E3 文案修复，**未提交**） |
| 环境与账户标识 | 账号尾号 `***0373`，服务器 `Exness-MT5Trial5`，类型 demo。**这是用户运行环境账户，不是隔离模拟账户，未在其上执行任何故障注入或测试订单。** |
| 测试时间（UTC） | 2026-12-10T05:48:18Z ～ 05:56:00Z |
| 证据目录 | `acceptance_evidence/20261210T054818Z/`（78 个文件） |
| 运行版本 | Python 3.11.18 / Node v22.23.4 / MT5 终端版本未采集（终端未运行） |
| 测试方式 | **测试替身 + 隔离沙箱**：真实 E1 `mt5_health` 闸门 + 真实 E2 `RecoveryMonitor` 代码，MT5 世界由替身控制；状态写证据目录内 `sandbox_status/`，不写用户 runtime |

## 0. 基线与隔离环境确认

| 项目 | 测试前记录 | 证据 |
|---|---|---|
| Git commit 与配置版本 | `2ff7e47`，工作区 E1–E4 改动未提交 | `baseline.json` |
| MT5 账户尾号/服务器/类型 | `***0373` / `Exness-MT5Trial5` / demo（用户运行环境） | `baseline.json` |
| 后端健康响应 | 服务离线（HTTP 连接失败），如实记录 | `baseline.json` |
| 五策略 PID / 进程 | 无运行中的策略进程（空列表） | `baseline.json:cleanup_check` |
| 持仓票据 | 无法通过 API 读取（服务离线），未假设持仓 | `baseline.json:positions` |
| 各策略当日风控锁 | `gold_score_gate` / `gold_box_hedge` / `gold_donchian` = locked；其余未锁 | `baseline.json:locks` |
| 策略状态文件 | 5 个文件存在（上次运行遗留），本次演练未写入 | `baseline.json:strategies` |

**结论：隔离账户未确认，当前账户不是隔离账户。** 按自验收规则 §12/§42，未在当前账户做任何故障注入；全部用例用测试替身完成。

## 1. 用例结果

| 用例 | 结果 | 证据路径 | 备注 |
|---|---|---|---|
| E1-1 未登录健康 | PASS | `e1/api_01_not_logged_in.json` | `not_logged_in`，探测调用 0 次，未触发登录 |
| E1-2 MT5 离线健康 | PASS | `e1/api_02_offline.json` | `offline` / `mt5_available=false` / checked_at + reason |
| E1-3 开仓闸门结构化错误 | PASS | `e1/api_03_gate_errors.json` | `MT5_OFFLINE/503`、`ACCOUNT_MISMATCH/409`、`DATA_STALE/409`、`DAILY_LOCKED/423`；订单 0 |
| E1-4 正确账户启动 | PASS | `e1/api_04_start_ok.json` | probe=connected，boot_id 与 PID 守卫一致 |
| E1-5 错误账户启动 | PASS | `e1/api_05_account_mismatch.json` | `ACCOUNT_MISMATCH/409`，无下单 |
| E1-6 恢复后在线判定 | PASS | `e1/api_06_recovery.json` | 成功读取才 connected；tick 失败=`DATA_STALE` |
| E1-7 平仓入口不受开仓闸门阻断 | PASS | `e1/api_07_close_entry.json` | 2 条平仓路由，未挂 `check_trade_gate`，仍核账户 |
| E1-8 心跳过期/旧 PID 守卫 | PASS | `e1/api_08_stale_boot.json` | 过期→degraded；PID 不符→unknown、时间置 null |
| E2-1 失败检测/退避/恢复 | PASS | `e2/e2_01_failbackoff.json` | 3 连败停开仓；退避 1/2/4/8/16/30s；重连恢复 |
| E2-2 bars/deals 读取失败 | PASS | `e2/e2_02_datafail.json` | 两类失败均写事件；`RECONCILE_PENDING`；心跳过期 `HEARTBEAT_EXPIRED` |
| E2-3 休市无新 K 线 | PASS | `e2/e2_03_market_closed.json` | 读取成功不误报断线 |
| E2-4 开仓闸门全覆盖 | PASS | `e2/e2_04_open_gates.json` | 对账/账户不符/账户为空/bars 三连败全部停开仓 |
| E2-5 持仓归属与接管 | PASS | `e2/e2_05_positions.json` | 只接管本策略 symbol+magic 的 ticket 9001 |
| E2-6 成交未知先对账 | PASS | `e2/e2_06_deals_unknown.json` | 未知→停开仓；对账完成才恢复 |
| E2-7 当日锁跨重连保留 | PASS | `e2/e2_07_daily_lock.json` | 锁保持，boot_id 更新，旧实例不复用 |
| E2-8 五策略接入与状态字段 | PASS | `e2/e2_08_integration.json` | 5/5 接入；必需字段齐全 |
| E3-1 API 失败→状态未知、禁止开仓 | PASS | `e3/fixtures/api_down.json`、`e3/screenshots/api_down_desktop.png` | 按钮拦截态 |
| E3-2 未登录 | PASS | `e3/screenshots/not_logged_in_desktop.png` | 徽标正确 |
| E3-3 MT5 离线 | PASS | `e3/screenshots/offline_desktop.png` | 徽标+拦截 |
| E3-4 恢复中 | PASS | `e3/screenshots/recovering_desktop.png` | 显示对账原因 |
| E3-5 账户不匹配 | PASS | `e3/screenshots/account_mismatch_desktop.png` | 中性紫色徽标 |
| E3-6 行情/数据异常 | PASS | `e3/screenshots/data_anomaly_desktop.png` | 数据降级+过期 |
| E3-7 策略就绪 | PASS | `e3/screenshots/ready_desktop.png` | 无锁、数据新鲜 |
| E3-8 策略停止 | PASS | `e3/screenshots/stopped_desktop.png` | 无心跳时间 |
| E3-9 null 字段文案 | FAIL → RETEST PASS | 失败 `heartbeat_expired_desktop.png`；重测 `heartbeat_expired_RETEST_desktop.png` | 见失败项记录 |
| E3-10 当日锁与连接异常并存 | PASS | `e3/screenshots/daily_lock_and_offline_desktop.png` | 三种连接态各自与锁徽标并列，未互相覆盖 |
| E3-11 无 SL/TP 保护提示 | PASS | `e3/screenshots/unprotected_desktop.png` | 停止/异常行均显示提示 |
| E3-12 下单失败原因/平仓独立 | PASS | 源码 `frontend/src/components/ExnessPanel.vue:596-633` | 源码审查，非交互测试 |
| E3-13 宽屏/窄屏布局 | PASS | `e3/screenshots/*_desktop.png` + `*_narrow.png` | 11 场景 × 2 尺寸 |
| 联合演练 1 测试持仓快照 | PASS | `drill/drill_step1_baseline.json` | ticket 9001，0 订单 |
| 联合演练 2 策略 ready | PASS | `drill/drill_step2_ready.json` | 心跳/数据时间持续更新 |
| 联合演练 3 离线停开仓 | PASS | `drill/drill_step3_offline.json` | 后端 offline，闸门 MT5_OFFLINE，订单前后 0 |
| 联合演练 4 离线成交对账 | PASS | `drill/drill_step4_deals.json` | 替身重复返回同一 ticket，去重后 1 笔；**无真实成交** |
| 联合演练 5 同账户恢复 | PASS | `drill/drill_step5_recover.json` | 经历 reconnect_start → reconnect_ok，回 ready |
| 联合演练 6 接管/去重/锁/无重复单 | PASS | `drill/drill_step6_takeover.json` | ticket 接管、成交计一次、锁仍在且仍触发 DAILY_LOCKED/423、订单 0 |
| 联合演练 7 错误账户/对账未完成 | PASS | `drill/drill_step7_mismatch_reconcile.json` | `ACCOUNT_MISMATCH` / `RECONCILE_PENDING` 均停开仓 |
| 联合演练 8 清理与基线核对 | PASS | `drill/drill_step8_cleanup.json` | 测试持仓/成交清空，用户 runtime 哈希零变化 |

**汇总：E1 8/8、E2 8/8、E3 12 项通过（1 项失败已修复重测）、联合演练 8/8。真实订单 0 笔。**

## 2. 订单及持仓前后对账

- 演练全程**真实订单 0 笔**、真实持仓 0 笔变动；测试持仓 ticket `9001`（XAUUSDm / magic 1001 / 0.01 手 / SL 3700 / TP 3900）只存在于替身内存。
- 替身委托计数器 `ORDERS` 全程为 0，离线与恢复阶段前后一致（`drill_step3_offline.json`、`drill_step6_takeover.json`）。
- 离线期间成交由替身注入同一 ticket 两次（`drill_step4_deals.json`），去重后 1 笔，恢复后只计一次；**未在任何真实账户产生成交**，报告已注明。
- 演练结束测试持仓与成交均清空，用户 runtime 文件哈希前后一致（`drill_step8_cleanup.json`）。

## 3. 风控锁前后状态

- 基线：`gold_score_gate` / `gold_box_hedge` / `gold_donchian` 已锁（用户运行环境既有状态）。
- 演练中替身锁 `{"triggered":true,"kind":"stop"}` 贯穿离线、重连、恢复全过程（E2-7、联合演练 6），恢复后仍触发 E1 `DAILY_LOCKED/423`，证明未被恢复流程清除。
- 用户 `runtime/daily_risk_state.json` 与 5 个策略状态文件哈希前后零变化，未写入。

## 4. 未覆盖项 / 已知限制

1. **真实隔离模拟账户演练未执行（BLOCKED）**：无隔离账户凭据与窗口。Spec §4 的真实断网重连、真实成交接管需在负责人确认窗口后由 E4 复测。本次替身演练只覆盖逻辑正确性。
2. **真实浏览器交互截图未执行**：本会话前端 dev server 的 esbuild 常驻子进程被 Windows Job 限制（EPIPE），且页面有登录门槛。E3 截图使用固定 API fixture + 真实构建 CSS 的同构 DOM 渲染，证明展示逻辑与样式，不等同于端到端点击测试。
3. **E3-12 为源码审查**，未做真实点击验证 Toast 与平仓入口。
4. **MT5 终端版本未采集**：终端当前未运行，未拉起（健康接口硬约束：不得 initialize）。
5. **后端/策略服务当前离线**：基线时 8000 端口无监听、无策略进程；本次自测未启动任何服务，避免触碰用户运行环境。

## 5. 失败项负责人及复测记录

| # | 用例 | 初测失败 | 原因归属 | 处理 | 复测 |
|---|---|---|---|---|---|
| 1 | E1-3/4/5 | FAIL | **测试替身**缓存复用，2 秒 TTL 沿用上次探测结果 | 替身构造时调用产品提供的 `invalidate_probe_cache()` | PASS |
| 2 | E2-2 | FAIL | **测试断言**：`can_open` 中对账闸门优先于心跳过期；`reason` 按设计只留最后一次失败 | 拆分干净实例测心跳过期；改用事件日志核对两类失败 | PASS |
| 3 | **E3-9** | **FAIL** | **产品缺陷**：null 字段显示「数据过期（无有效读数）」，不符合「尚无成功数据」 | 修复 `frontend/src/components/ExnessPanel.vue` 的 `dataText()`：`data_age_seconds` 或 `data_at` 为 null 时统一返回「尚无成功数据」；`npm run build` 通过（3.42s） | PASS（重测截图） |
| 4 | 联合演练 5/7 | FAIL | **测试替身**清缓存时序晚于 `_do_probe` 读终端缓存 | 统一 `probe_world()` 在探测前清缓存 | PASS |

真实产品缺陷仅 #3，已修复并复测通过；其余为替身/断言问题，未改产品代码。

## 6. 测试清理确认

- 未启动/停止任何服务或策略进程；未登录 MT5；未下单；未修改用户 `runtime/`、交易配置、风控锁或 momentum 文件。
- 证据目录内 Chrome 临时 profile 已清理，目录内 78 个文件均为验收脚本、JSON 响应、事件日志与截图。
- 沙箱状态文件 `drill/sandbox_status/`、`e2/sandbox_status/` 保留作为证据，与用户 `runtime/exness_strategy_status/` 完全隔离。
- 代码改动（含 E3 文案修复）**未提交 git**。

## 7. E4 接收清单核对

| 项 | 状态 | 说明 |
|---|---|---|
| 收到 E1/E2/E3 各自签名自测报告和证据 | ✅ | 本报告汇总三组结果 + 联合演练 |
| 报告 commit 与集成分支一致，接口契约无未批准偏差 | ✅ | `2ff7e47`；E3 文案修复为按自验收要求修正，非契约偏差 |
| 开发者未通过项均已关闭或明确阻塞 | ✅ | 1 项产品缺陷已修复重测；真实账户演练明确 BLOCKED |
| 测试负责人确认模拟账户、MT5 窗口、策略进程和订单状态 | ⛔ | **未确认隔离账户**，当前账户为用户运行环境，禁止演练 |
| 联合演练按 Spec 验收项复测，记录缺陷/负责人/复测结果 | ⚠️ | 替身演练 8/8 完成；真实模拟账户复测待窗口 |
| 完成测试数据清理与配置恢复 | ✅ | 用户 runtime 哈希零变化，无真实订单/进程残留 |
| 通过/不通过结论提交产品/架构负责人复核，未复核前不发布 | ⛔ | **待提交产品/架构负责人复核** |

**自测通过不等于发布批准。** 发布前仍需：① 提供隔离模拟账户并确认演练窗口；② E4 在该账户完成真实断线恢复复测；③ 产品/架构负责人签署复核。
