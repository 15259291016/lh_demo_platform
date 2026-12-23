# Exness 问题 1 · 10019 硬拒单误判：核对与回交

- 时间：2026-12-11 10:22–10:28（GMT+8）
- 范围：**仅问题 1**。问题 2（健康看板行情品种错配）、问题 3（持仓无服务器端 SL/TP）另单跟踪。
- 红线遵守：只读核对、测试替身复现；**未改生产代码、未重启策略、未手动清除 pending、未改 runtime、未下真实订单**。

---

## 1. 结论

1. 委托 `3110826863` 的最终状态：**服务器拒单 / 未成交 / 未形成持仓**。
   - MT5 活动委托：0 条匹配。
   - 近 7 天历史委托 504 条：0 条匹配。
   - 近 7 天历史成交 504 条：按 `order` 和 `ticket` 均 0 条匹配。
   - `last_error=(1, "Success")`，读取成功。
   - 与 `retcode=10019 = TRADE_RETCODE_NO_MONEY` 一致。
2. 当前问题：`order_send` 只要 `retcode != TRADE_RETCODE_DONE`，一律走 `note_data_fail("execution", ..., pending=result.order)`，把**明确的服务器硬拒单**也登记成「结果未知」。后续成交读取为空、读到无关成交、甚至重连成功，都不会解除 `RECOVERING`，护栏策略持续禁止开仓。
3. 复现结果：替身 **7/7 PASS**（当前行为基线 2/2、候选方案 5/5）。全部为测试替身，未连真实 MT5、未下真实订单、未写用户 `runtime/`。

---

## 2. 只读核对委托 3110826863

- 脚本：`acceptance_evidence/20261211T022458Z/problem1_order_check/check_order_3110826863.py`
- 原始结果：`acceptance_evidence/20261211T022458Z/problem1_order_check/order_check.json`
- 核对时间：2026-12-11 10:25:34 +08:00
- 核对方式：只读 `initialize()` 连到当前已登录终端，不 login、不 order_send、不写状态。

| 项 | 结果 |
| --- | --- |
| 账户 | `***0373 / Exness-MT5Trial5 / demo`，与主环境一致 |
| 活动委托匹配 | 0 |
| 历史委托匹配（按 ticket） | 0 |
| 7 天历史委托总数 | 504 |
| 7 天历史成交总数 | 504 |
| 按 `order=3110826863` 匹配成交 | 0 |
| 按 `ticket=3110826863` 匹配成交 | 0 |
| MT5 last_error | `(1, "Success")` |
| 当前余额 / 可用保证金 | 224.16 / 303.19（仅当前快照，不反推当时拒单原因） |

**判断**：该编号没有形成历史委托或成交。它不是「已下单但回执未知」，而是服务器明确拒绝的订单。策略在硬拒单后仍登记 `pending_order=3110826863`，属于误判。

---

## 3. 替身复现

- 脚本：`acceptance_evidence/20261211T022458Z/problem1_repro/ex_r01_hard_reject_regression.py`
- 结果：`ex_r01_hard_reject_result.json`、`ex_r01_hard_reject_summary.json`
- 解释器：`D:/Miniconda3/envs/lh-demo-0.1/python.exe`
- 结果：**7 PASS / 0 FAIL**

| 用例 | 场景 | 结果 |
| --- | --- | --- |
| EX-R01-F1 | 当前代码：10019 + 空成交 + 重连成功 | `after=(False, RECOVERING)`、0 单、pending=3110826863。**复现成功** |
| EX-R01-F2 | 当前代码：10019 + 无关成交 + 重连成功 | 同上，继续拦截。**复现成功** |
| EX-R01-F3 | 候选方案：10019 硬拒单 | 清除 pending、`can_open=(True, "")`、3 轮 3 单。**通过** |
| EX-R01-F4 | 候选方案：TIMEOUT 10012 仍按结果未知拦截 | `RECOVERING`、0 单、pending 保留。**通过** |
| EX-R01-F5 | 候选方案：`order_send` 返回 None | `RECOVERING`、0 单、pending=UNKNOWN。**通过** |
| EX-R01-F6 | 候选方案：无 pending 时收到硬拒单 | 不制造新的误拦截。**通过** |
| EX-R01-F7 | 候选方案：已有其他 pending=8888 时收到硬拒单 9999 | 保留 8888、不误清。**通过** |

说明：候选方案只在替身内模拟，未写回生产代码。

---

## 4. 拟修方案

### 4.1 分流原则

不再把「所有非 DONE」都当成结果未知。按 MT5 `retcode` 分成三类：

1. **成功**：`TRADE_RETCODE_DONE` → 现有路径 `_rec_note_ok("execution")`。
2. **服务器硬拒单**：明确不会产生成交/持仓的拒绝码 → 终结该委托，不进入 pending/RECOVERING。
3. **结果未知 / 可能已发生**：`None`、`TIMEOUT`、`ERROR`、`CONNECTION`、`PRICE_CHANGED`、`PLACED`、`DONE_PARTIAL` 等 → 保留现有 fail-closed，需要成交对账。

### 4.2 建议的硬拒单白名单

放在 `strategies/common/recovery.py` 作为共享常量，避免五支策略各自维护：

```python
HARD_REJECT_RETCODES = frozenset({
    10006,  # REJECT
    10013,  # INVALID
    10014,  # INVALID_VOLUME
    10015,  # INVALID_PRICE
    10016,  # INVALID_STOPS
    10017,  # TRADE_DISABLED
    10018,  # MARKET_CLOSED
    10019,  # NO_MONEY（本次问题）
    10022,  # INVALID_EXPIRATION
    10024,  # TOO_MANY_REQUESTS
    10025,  # NO_CHANGES
    10028,  # LOCKED
    10029,  # FROZEN
    10030,  # INVALID_FILL
    10032,  # ONLY_REAL
    10033,  # LIMIT_ORDERS
    10034,  # LIMIT_VOLUME
    10035,  # INVALID_ORDER
    10036,  # POSITION_CLOSED
    10038,  # INVALID_CLOSE_VOLUME
    10039,  # CLOSE_ORDER_EXIST
    10040,  # LIMIT_POSITIONS
    10041,  # REJECT_CANCEL
    10042,  # LONG_ONLY
    10043,  # SHORT_ONLY
    10044,  # CLOSE_ONLY
    10045,  # FIFO_CLOSE
})
```

保守项：`REQUOTE(10004)`、`PRICE_CHANGED(10020)`、`PRICE_OFF(10021)`、`ORDER_CHANGED(10023)`、`TIMEOUT(10012)`、`ERROR(10011)`、`CONNECTION(10031)`、`DONE_PARTIAL(10010)`、`PLACED(10008)` **不进白名单**，仍按结果未知/待对账处理。

### 4.3 建议新增 API

在 `RecoveryMonitor` 增加显式终态确认方法（示意，不在本轮实现）：

```python
def note_order_terminal(self, retcode: int, order=None) -> bool:
    """服务器明确拒单：终结该委托，但绝不误清其他 pending。"""
```

行为：
- `retcode` 不在白名单 → 返回 `False`，调用方继续走现有 `note_data_fail("execution", ..., pending=)`。
- 当前 `pending_order` 为空或与本次 `order` 一致 → 清 `pending_order`，只清 `execution` 来源拦截；不动 `bars/deals/positions/account` 来源。
- 当前 `pending_order` 是**另一个编号**或 `UNKNOWN` → 不清除，保留现有拦截。
- 写事件 `order_rejected_terminal`，含 retcode、常量名、order、是否清 pending。
- 不调用会清全部拦截的重连逻辑；不改当日锁。

### 4.3 策略侧改动范围

五支策略的开仓 `order_send` 分支统一改为：

```python
if result is None:
    _rec_note_fail("execution", "order_send 返回 None", pending=None)
elif result.retcode in HARD_REJECT_RETCODES:
    _rec_note_terminal(result.retcode, getattr(result, "order", None))
elif result.retcode != mt5.TRADE_RETCODE_DONE:
    _rec_note_fail("execution", f"order_send 未确认 retcode={result.retcode}",
                   pending=getattr(result, "order", None))
else:
    _rec_note_ok("execution")
```

只改开仓路径；平仓、服务器止损挂单等路径不在本轮范围。

### 4.4 现有状态处理

本轮**不**清除线上 `pending_order=3110826863`。修复上线后，是否人工清除由你决定；建议顺序：先备份状态文件 → 确认无在途委托 → 再按你的指示处理，不在本轮自动操作。

---

## 5. 回归用例（拟补）

已执行：EX-R01-F1～F7（见第 3 节）。

实施修复前建议补齐：

| 编号 | 场景 | 通过标准 |
| --- | --- | --- |
| EX-R01-F8 | 10006 / 10018 / 10024 等其他硬拒单码 | 不进入 pending，正常放行 |
| EX-R01-F9 | 10008 PLACED、10010 DONE_PARTIAL | 保持 fail-closed，不清除 pending |
| EX-R01-F10 | 10011 ERROR、10012 TIMEOUT、10031 CONNECTION | 保持 fail-closed |
| EX-R01-F11 | 10019 硬拒单同时 `bars` 读取失败 | execution 放行，但 `DATA_UNAVAILABLE` 仍拦截；各来源独立 |
| EX-R01-F12 | 10019 硬拒单时策略当日锁 locked=true | 当日锁仍拦截 |
| EX-R01-F13 | 五支策略 `_set_deals_hook` 注册入口 | 5/5 使用共享硬拒单分流，日志/状态字段一致 |
| EX-R01-F14 | 重跑 EX-R01、A–C、D/E、R1–R4、E1/E2 | 既有回归全绿，无新回归 |

---

## 6. 日志限频方案

当前 `logs/exness/gold_trade_guard.log` 约 **3.36 GB**，5,034,418 行命中「恢复闸门/order_still_pending/下单失败」。主因是 `open_position()` 在 `can_open()` 返回不通过时，每轮打印 `[恢复闸门] 阻止开仓 ...`；`_note_deals_read()` 每轮成交读取后又写 `order_still_pending` 事件。

建议分两层处理，**本轮均不实施**：

1. **代码层限频（需后续授权改代码）**
   - 对 `[恢复闸门] 阻止开仓` 按 `(strategy_id, code, reason 前 80 字符)` 去重，首次立即打印，之后每 60 秒最多一条，并带 `suppressed=N`。
   - `order_still_pending` 与 execution `data_fail` 事件同样限频：每 60 秒一条 + 累计次数，状态文件 heartbeat 仍照常写。
   - 拦截码或原因变化时立即打印新一条，避免隐藏状态切换。
2. **运行层轮转**
   - 当前 3.36 GB 日志先按证据保留，不在本轮删除或改名。
   - 获授权后，在策略启动脚本里加启动前轮转：超过 100 MB 改名为 `gold_trade_guard.log.<timestamp>`，保留 3 份；不删除历史，除非用户明确同意。
   - 只用 `os.replace` / `Move-Item`，不写 `.ps1` 非 ASCII 路径；轮转不影响策略状态与当日锁。

---

## 7. 当前保持状态

- 护栏策略 `gold_trade_guard` 进程未重启，PID 6316、启动时间 2026-12-10 20:09:03 不变。
- `pending_order=3110826863` 未手动清除，`connection=degraded` / `RECOVERING` 拦截保持。
- `runtime/daily_risk_state.json` 未重置。
- 主环境 8000/5176、主 MT5 终端与账户未改动。
- 问题 2、3 未处理，留待另单。

---

## 8. 证据路径

- 只读委托核对：`acceptance_evidence/20261211T022458Z/problem1_order_check/`
- 替身复现与候选方案：`acceptance_evidence/20261211T022458Z/problem1_repro/`
- 生产日志证据：`logs/exness/gold_trade_guard.log`（1529、1552–1554 行及后续重复拦截）
- 状态文件：`runtime/exness_strategy_status/gold_trade_guard.json`
