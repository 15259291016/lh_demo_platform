# Exness 10019 明确拒单分流与日志限频 · 候选交付对接文档

- 整理时间：2026-12-11 10:46（GMT+8）；最近更新 2026-12-11 13:55（GMT+8，补主循环去重用例）
- 任务来源：`docs/EXNESS_10019_FIX_TASK.md` + 2026-12-11 追加的「持续信号主循环去重」补测要求（本轮只处理问题 1 的落地实现；问题 2 行情品种、问题 3 持仓保护另单跟踪）
- 状态：**候选补丁已在工作区就绪，未 commit/push，未上线，未重启策略，未清 pending，未轮转大日志**

## 1. 候选版本

| 项 | 值 |
|---|---|
| 基线提交 | `c5097c0af918200cb194ed807b89e1f8c0061303` |
| 工作区改动 | `strategies/common/recovery.py` + 五支策略，共 6 个源码文件 |
| 改动量 | 见 `git diff --stat`；在 10:46 候选基础上补入「持续信号去重」改动 |
| 候选补丁 | `acceptance_evidence/20261211T024202Z/candidate_10019_source.patch`（649 行，已随本轮更新） |
| 补丁 SHA256 | `5c73a9df52394556f36dbf0b6696a5c74405b45fbb8bae5d5c84a16ecb5ff142` |
| 10019 自测脚本 | `acceptance_evidence/20261211T024202Z/hard_reject_fix/ex_10019_fix_selftest.py`（SHA256 `cef84d180b107eb791b2a5875bd357b8d944997858233ba560aeb95fc680f0e9`） |
| 主循环补测脚本 | `acceptance_evidence/20261211T024202Z/loop_case/guard_loop_repeat_selftest.py`（SHA256 `9c6272d4fdb3ae0939053a42c6bd80aede9830065f489a376a1754265695e00d`） |
| 校验和清单 | `acceptance_evidence/20261211T024202Z/candidate_10019_sha256.txt` |
| 解释器 | `D:/Miniconda3/envs/lh-demo-0.1/python.exe` |

## 2. 关键改动

### `strategies/common/recovery.py`
- 新增 `HARD_REJECT_RETCODES = {10019}`（只含 `TRADE_RETCODE_NO_MONEY`，不扩大白名单）。
- 新增 `note_order_terminal()`：仅当拒单返回的委托编号与当前 `pending_order` **完全一致**时，清除该编号对应的 `execution` 来源拦截；`UNKNOWN` 编号、其他委托编号不清除。
- 明确拒单不新增 pending、不自动重发、不误报成交；当日锁、`bars` / `deals` / `positions` / `account` 来源拦截全部保留。
- 新增 `LogRateLimiter` / `log_throttled()`：按 `(strategy_id, code, reason[:80])` 去重，首条立即打印，同键 60 秒内抑制，下一条附 `suppressed=N`；状态与心跳文件仍按原频率更新。
- `data_fail` / `order_still_pending` / `order_rejected_terminal` 事件日志同步限频。
- **（本轮新增）持续信号去重**：新增 `signal_fingerprint(symbol, direction, sl, lot)`（按「品种|方向|止损价|手数」生成，sl 基于已收盘 K 线，同一根 K 线内稳定；不纳入逐 tick 变化的 entry）；新增 `SIGNAL_REJECT_COOLDOWN_SECONDS = 300.0`。`note_signal_rejected()` 在明确拒单时登记该信号指纹进入 5 分钟冷却，`is_signal_suppressed()` / `clear_signal_suppressed()` 供策略查询与解除。该状态只在进程内存，不写状态文件、不进版本、重启清空。

### 护栏主循环（`gold_trade_guard.py`，本轮新增）
- `send_order` 明确拒单分支除终结委托外，调用 `_rec_note_signal_rejected()` 冻结当前信号指纹。
- `run_loop` 拿到 M5 信号后、打印「★ 信号」与实际下单前，先查 `_rec_is_signal_suppressed()`：命中则输出一条限频「[信号去重] 同一信号刚被明确拒单，跳过本轮重复发单」并以 `fast_seconds` 等待后 `continue`，**不再调用 `order_send`**。
- 「★ 信号」「下单异常」打印一并改为走 `_rec_log_limited()` 限频（原来每轮无条件打印，是刷屏主因）。

### 五支策略开仓入口（`gold_trade.py`、`gold_trade_guard.py`、`gold_score_gate.py`、`gold_box_hedge.py`、`gold_donchian.py`）
统一使用同一套分流：
- `10019`：明确拒单 → `note_order_terminal()`，不进 pending / RECOVERING。
- `None` / `TIMEOUT(10012)` / `部分成交(10010)` / 其他非 DONE：保持原规则，登记 pending 并继续对账拦截（fail-closed）。
- `DONE`：原成功路径不变。
- 平仓路径、服务器止损挂单路径不在本轮范围，未改。

## 3. 测试结果

### 四项替身自测（新）
脚本：`acceptance_evidence/20261211T024202Z/hard_reject_fix/ex_10019_fix_selftest.py`
结果：**14 PASS / 0 FAIL**（`ex_10019_fix_result.json`、`ex_10019_fix_summary.json`）

| 组 | 覆盖 | 结果 |
|---|---|---|
| T1 | 五策略 10019 入口：单次 order_send、无 pending、无重发、放行开仓 | 5/5 PASS |
| T2 | TIMEOUT / 空回执 / 部分成交继续拦截；DONE 成功路径 | 4/4 PASS |
| T3 | 其他委托编号与 UNKNOWN 不清除；其他拦截与当日锁保留 | 3/3 PASS |
| T4 | 策略日志与事件日志 60 秒限频，心跳/状态照常 | 2/2 PASS |

### 持续信号主循环补测（本轮新增，PASS）
脚本：`acceptance_evidence/20261211T024202Z/loop_case/guard_loop_repeat_selftest.py`
场景：护栏 `run_loop` 替身跑 6 轮，同一 BUY 信号（entry=2000 / sl=1980 / lot=0.01）持续有效，每笔 `order_send` 均返回 10019。
证据：`guard_loop_repeat_before.json`（修复前，FAIL）、`guard_loop_repeat_after.json`（修复后，PASS）。

| 指标 | 修复前 | 修复后 | 期望上限 |
|---|---|---|---|
| `order_send` 实际调用次数 | 6 | **1** | 1 |
| 「★ 信号!」输出行数 | 6 | **1** | 1 |
| 「下单异常」输出行数 | 6 | **1** | 1 |
| 「[明确拒单]」输出行数 | 1 | **1** | 1 |
| 「[信号去重]」输出行数 | 0 | **1** | 1 |
| 主循环轮数 | 6 | 6 | 6 |
| 去重等待 sleep 次数 | 0 | 5 | — |

结论：**同一持续信号在首笔 10019 后不再逐轮重发，信号与失败日志不再刷屏**；主循环仍跑满 6 轮，心跳/状态不受影响。

复现 / 验证命令：
```bash
cd E:/code/python/lh_demo_platform
PY=/d/Miniconda3/envs/lh-demo-0.1/python.exe
# 修复前基线（当前代码已修复，此命令现应输出 PASS；before 证据为修复前留存）
$PY acceptance_evidence/20261211T024202Z/loop_case/guard_loop_repeat_selftest.py --phase after
# 原有 14 项 10019 自测
$PY acceptance_evidence/20261211T024202Z/hard_reject_fix/ex_10019_fix_selftest.py
```

### 现有回归批量重跑（同一候选）
证据目录：`acceptance_evidence/20261211T024202Z/`

| 套件 | 结果 |
|---|---|
| EX-R01 | 6 PASS / 0 FAIL |
| EX-R01-A/B/C | 6 PASS / 0 FAIL |
| EX-R01-D | 25 PASS / 0 FAIL |
| EX-R01-E | 6 PASS / 0 FAIL |
| R1–R4（行情不可用） | 4 PASS / 0 FAIL |
| E1（启动与旧实例） | 8 PASS / 0 FAIL |
| E2（恢复闭环） | 8 PASS / 0 FAIL |

`py_compile` 对 6 个改动源码文件通过；`git diff --check` 无空白错误。

## 4. 线上状态与边界（本轮保持不动）

- 护栏进程 PID `6316`（启动 `2026-12-10 20:09:03`）未变；状态仍为 `degraded / RECOVERING`、`pending_order=3110826863`。
- 未重启任何策略；未手动清除 pending；未重置 `runtime/daily_risk_state.json`。
- 未改主账户、持仓、配置；未碰主环境 8000/5176 与主 MT5 终端。
- `gold_trade_guard.log` 约 3.36 GB，先保留为证据，未轮转。
- 未执行 `git commit` / `git push`；未把密码写入任何文件、对话、证据或截图。
- 问题 2、问题 3 本轮未动。

## 5. 切换与回滚建议

### 切换（需另行授权窗口）
> 工作区已包含候选补丁（`candidate_10019_source.patch` 是当前工作区改动的一份快照，仅供备份 / 迁移 / 回滚核对）。**切换时不要再执行 `git apply`**，否则重复打补丁会冲突。

1. 备份当前策略状态与 `runtime/daily_risk_state.json`。
2. 停止五支策略，确认进程与心跳退出。
3. 确认候选改动仍在工作区（`git status --short -- strategies/`，6 个源码文件为 M）；`py_compile` 校验 6 个文件。
4. 启动策略，核对 `/api/exness/health`、`/api/exness/strategies/status`、五策略心跳。
5. 再单独决定旧 `pending_order=3110826863` 如何处理：**新进程不会从状态文件恢复 pending，不能把“重启后状态被覆盖”当成修复自动清 pending**。

### 回滚
- `git apply -R acceptance_evidence/20261211T024202Z/candidate_10019_source.patch`。
- 按需移除本轮证据/脚本；不需要回滚 runtime、持仓或风控锁。

## 6. 待确认事项（交回用户/对接方）

1. 是否接受本候选补丁进入切换窗口；若接受，指定窗口与执行人。
2. 旧 `pending_order=3110826863` 的处置策略：随重启自然失效，还是先按明确拒单结论做一次显式清理。
3. `gold_trade_guard.log` 轮转授权：启动前轮转，超过 100 MB 改名并保留 3 份。
4. 问题 2、问题 3 的排期与责任人。
