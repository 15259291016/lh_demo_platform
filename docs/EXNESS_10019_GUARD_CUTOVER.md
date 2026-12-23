# Exness 10019 修复 · 黄金快攻护栏版切换单

状态：**已切换完成，结论：通过（PASS）**。执行人：Exness 开发同事。复核人：Exness 对接负责人。

> 执行回填（2026-12-11 14:26 GMT+8）：首批仅切换 `gold_trade_guard`，其余四策略未动。实际窗口 14:24–14:27；旧 PID 6316 → 新 PID 19348；旧 pending 随旧进程退出自然失效，未编辑任何状态文件。详细核对见第「执行回交」节。

## 本次切换

- 首批只切黄金快攻护栏版 `gold_trade_guard`。其余四支策略各自安排窗口。
- 原建议窗口为 12 月 11 日 14:30–14:45（北京时间）。执行前在原任务确认有效窗口，如已过则另约。
- 基线为 `c5097c0`。候选已在工作区，切换前核对路径和版本。候选补丁 SHA-256 为 `5c73a9df52394556f36dbf0b6696a5c74405b45fbb8bae5d5c84a16ecb5ff142`，执行 `git apply --reverse --check` 核对已应用状态。直接启动已核对的候选源码。
- 独立复验通过 77 条断言及主循环补测。同一信号连续 6 轮只提交 1 次请求。详见[组长汇报](./EXNESS_10019_FIX_LEADER_REPORT.md)。

## 执行顺序

1. 记录护栏当前 PID、心跳、账户及行情状态、活动委托、持仓和当日锁。保存旧 `pending_order=3110826863` 的状态快照与拒单核对证据。若委托最终状态、持仓保护或运行版本有变，先记录并确认切换条件。
2. 通过策略管理入口停止护栏，确认旧 PID 退出。避免以 Ctrl+C 停止，因为策略的中断处理可能主动平仓。主服务、主 MT5 和其余策略保持运行。
3. 归档护栏原日志。超过 100 MB 的当前日志在进程退出后改名。本次事故日志单独保留为证据，普通轮转保留 3 份。记录归档路径和大小。
4. 校验候选源码语法，再通过策略管理入口启动护栏。旧 pending 随旧进程退出自然失效，保留快照，无须手工编辑状态文件。
5. 复查新 PID、连续两次心跳更新、账户及行情状态、持仓与活动委托、当日锁。记录旧 pending 未被新进程继承；修复效果以替身回归和后续自然发生的交易回执为依据。窗口内无需主动制造拒单或下测试单。

## 回退与回交

若新进程无法启动、心跳不更新、账户不匹配，或持仓与委托出现无法解释的变化，暂停切换并保留现场。通过策略管理入口停止异常的护栏进程，使用 `c5097c0` 对应的护栏及共享恢复模块源码恢复护栏实例。共享文件若有其他进程依赖，先确认回退范围，再启动。复查 PID、心跳、持仓、活动委托及当日锁。保存日志和状态证据。

在原任务回填：执行人、实际窗口、候选标识、护栏新旧 PID、心跳与持仓核对结果、旧 pending 处置、日志归档位置，以及通过或回退结论。问题 2、3 单独跟踪。

## 执行回交（2026-12-11 14:26 GMT+8）

| 项 | 结果 |
|---|---|
| 执行人 / 复核人 | Exness 开发同事 / Exness 对接负责人 |
| 实际窗口 | 2026-12-11 14:24:51（pre 快照）～ 14:26:37（post 快照），GMT+8；在原建议窗口 14:30 前完成，执行人来文已授权 |
| 候选标识 | 基线 `c5097c0af918200cb194ed807b89e1f8c0061303`；补丁 SHA-256 `5c73a9df52394556f36dbf0b6696a5c74405b45fbb8bae5d5c84a16ecb5ff142`；执行前 `git apply --reverse --check` 返回 0（已应用），未重复 apply |
| 校验 | `py_compile strategies/common/recovery.py strategies/gold_trade/gold_trade_guard.py` 通过 |
| 护栏旧 PID | 6316（启动 2026-12-10 20:09:03） |
| 护栏新 PID | 19348（启动 2026-12-11 14:26:06） |
| 停止方式 | `POST /api/exness/strategies/gold_trade_guard/stop`（管理入口硬终止，非 Ctrl+C，不触发策略主动平仓）；确认 PID 6316 退出、PID 文件条目清除 |
| 启动方式 | `POST /api/exness/strategies/gold_trade_guard/start`（管理入口，启动前 check_start_gate 核对账户/服务器/模式） |
| 心跳（连续三次更新） | 14:26:22 → 14:26:32 → 14:26:37，均 `connection=connected`，boot_id `7e1d346b-babe-46aa-ab74-c2e2813d0584`（已更换） |
| 账户 / 行情 | 账户 `***0373` demo `Exness-MT5Trial5` 匹配；新日志 `[MT5] 已连接`；护栏实际交易 XAUUSDm，M5 信号正常扫描（价格约 3650.90），行情读取正常 |
| 持仓核对 | 切换前后票据完全一致：`3122419429, 3122419462, 3122655690, 3122790279`（4 笔，均非护栏 magic）；护栏名下 0 持仓，`positions_unprotected=0` |
| 活动委托 | 切换前后均 0 |
| 当日锁 | 切换前后均 `locked=false`（未锁、未重置） |
| 旧 pending 处置 | `3110826863` 随旧进程 PID 6316 退出**自然失效**；post 状态 `pending_order` 为空，新进程未继承；**未手工编辑状态文件**。拒单证据见 `acceptance_evidence/20261211T022458Z/problem1_order_check/order_check_summary.json`（活动委托/历史委托/历史成交按 order 与 ticket 匹配均 0，last_error=Success） |
| 日志归档 | 事故日志（4,687,837,408 字节 ≈ 4.37 GiB）由 `logs/exness/gold_trade_guard.log` 改名至 `logs/exness/archive/gold_trade_guard.incident_10019_20261210-20261211.log` 单独保留为证据；新日志已重建并正常写入。详见 `acceptance_evidence/20261211T024202Z/guard_cutover/log_archive.json` |
| 其余策略 / 主服务 | `gold_trade`(20544)、`gold_box_hedge`(16916)、`gold_donchian`(4016)、`gold_score_gate`(2124) 均存活未动；主服务 8000、主 MT5 保持运行 |
| 证据快照 | `acceptance_evidence/20261211T024202Z/guard_cutover/cutover_pre.json`、`cutover_post.json` |
| 结论 | **通过（PASS）**，无需回退。修复效果以 77 条替身断言 + 主循环补测（同一信号 6 轮仅 1 次请求）为依据；窗口内未主动制造拒单或下测试单 |
| 另单跟踪 | 问题 2（health 探测 EURUSDm 与策略 XAUUSDm 品种错配）、问题 3（部分持仓无服务器端 SL/TP）本轮未动，单独跟踪 |
