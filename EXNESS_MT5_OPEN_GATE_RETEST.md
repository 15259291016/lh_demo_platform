# Exness 开仓保护整改与复验单

> **2026-12-11 状态更新**：真实 MT5 断线演练已取消，P0-01～P0-04 记为「已取消，未执行」。本单所有替身回归继续保留，仅作为代码验证记录，不代表真实终端验收。

## 当前整改任务 · 实际对账回调与委托编号匹配

状态：**D/E 整改完成，候选版本待独立复验**。A–C、原 EX-R01 和 R1–R4 已独立复跑通过；本轮回交依据见文末「开发回交 · EX-R01-D/E」。

| 编号 | 复验发现 | 通过标准 |
| --- | --- | --- |
| EX-R01-D | 五支策略实际注册的成交对账回调只返回布尔值，恢复模块收不到可关联的成交记录。原委托已成交时，策略仍可能卡在 `RECOVERING` | 用 MT5 测试替身返回对应成交，逐支验证实际注册的回调能将原委托的核实结果传给恢复模块。核实后解除对应拦截，保留其他风控。重复对账不重发原委托 |
| EX-R01-E | 待确认委托为 `9001`，无关成交的 `ticket=9001, order=8888`，当前会误放行 | 按成交记录的所属委托编号关联。上述记录和缺少所属委托编号的记录都继续拦截。对照记录 `ticket=7777, order=9001` 可用于核实原委托。常规读取和重连两条路径都要验证 |

沿用现有成交读取与对账流程，保留原有统计和风控行为。D 项从五支策略的 `set_deals_hook` 注册入口取证。完成后重跑 A–C、原 EX-R01 和 R1–R4，在原任务入口回填候选版本、修复摘要、测试命令、逐项结果及证据链接。真实 MT5 演练继续单独跟踪，本轮使用测试替身复验。

## 上轮复验记录 · EX-R01-A/B/C

原 EX-R01 与 R1–R4 独立复跑通过。追加测试发现 `_default_deals()` 读到空列表或无关成交时，`can_open()` 都从 `RECOVERING` 变为允许开仓，原委托结果仍未知——修复前基线 **0 PASS / 6 FAIL**。本轮已修复常规历史读取与重连对账两条路径：A/B/C **6/6**、原 EX-R01 **6/6**、R1–R4 **4/4**、E1 **8/8**、E2 **8/8** 全通过。详见文末「开发回交 · EX-R01-A/B/C」。

| 用例 | 测试操作 | 通过标准 |
| --- | --- | --- |
| EX-R01-A | 模拟委托结果未知，成交历史返回空列表 | 继续拦截新开仓，原委托仍待确认 |
| EX-R01-B | 同样条件下仅返回无关成交 | 继续拦截新开仓，无关成交不能解除原委托的限制 |
| EX-R01-C | 获取可关联原委托的明确结果并完成对账，再重复读取相同记录 | 其他开仓条件满足后才解除拦截。已成交的原委托不重发，成交不重复计入 |

用测试替身覆盖 A–C，再重跑原 EX-R01 和 R1–R4。回填候选版本、修复摘要、测试命令、逐项结果及证据链接。代码复验通过前暂不合入 `main`。真实 MT5 断线演练仍单独等待隔离模拟账户和窗口。

状态：**整改完成，候选版本待独立复验**。范围：Exness 策略开仓闸门及回归。
真实 MT5 断线演练为 `BLOCKED`（隔离模拟账户 / 演练窗口由项目方协调）。

## EX-R01 · 行情恢复误解除委托结果未知拦截

涉及代码：`strategies/common/recovery.py` 的 `note_data_fail()`、`note_data_ok()` 和 `can_open()`。

独立复验已重跑原 R1–R4，全部通过。追加组合场景时发现，行情失败会覆盖原有的执行异常拦截，行情恢复后又会清掉该拦截，导致委托结果尚未核实就允许新开仓。

| 步骤 | 操作 | 应有结果 |
| --- | --- | --- |
| 1 | 通过测试替身准备已核验账户、行情正常、可开仓的策略 | `can_open()` 允许 |
| 2 | 调用 `note_data_fail("execution", "unknown fill")` 模拟委托结果未知 | 拒绝开仓，进入恢复或对账等待 |
| 3 | 调用 `note_data_fail("bars", "read failed")` | 继续拒绝开仓，保留待确认的委托状态 |
| 4 | 调用 `note_data_ok("bars")`，保持委托未对账 | 继续拒绝开仓。当前实测错误地返回允许 |
| 5 | 通过恢复流程完成委托结果核对 | 在账户、行情和其他风控条件均满足时恢复开仓。重复读取成交不会导致重发委托 |

## 开发与回交

1. 修复各类拦截之间的覆盖关系。行情恢复只解除行情相关限制。委托结果未知的限制由对账成功解除。实现方式由开发同事决定。
2. 为 EX-R01 添加可重复执行的替身回归，验证第 4 步仍拦截及第 5 步可以恢复。重跑原 R1–R4，保留命令和结果。沿用 [上一轮整改记录](./EXNESS_MT5_MARKET_UNAVAILABLE_REMEDIATION.md) 中的用例编号。
3. 在同一任务入口回填候选版本、修复摘要、EX-R01 与 R1–R4 的结果及证据位置，交验收人复验。

真实 MT5 断线演练另记为 `BLOCKED`，由项目方协调隔离模拟账户和窗口。本单的代码复验可用测试替身完成。

---

## 开发回交（2026-12-10）

### 候选版本

- 基线 HEAD `a47bd4c`（含上一轮未提交改动）；**本轮只改 1 个代码文件**：`strategies/common/recovery.py`。未执行 git commit / push。
- 改动位置：`_BLOCK_PRIORITY`（L61）、`_blocks` 分来源拦截表（L162）、`_immediate_block` 只读属性与 `_set_block` / `_clear_block`（L185–205）、`note_data_ok`（L253–276）、`note_data_fail`（L279–311）、账户拦截登记（L323/335/368/376）、重连成功清空与失败登记（L500/508）。
- 复验解释器：`D:/Miniconda3/envs/lh-demo-0.1/python.exe`（含 MetaTrader5；系统 Python 会因缺 MT5 模块导致 E2-6 假失败）。

### 修复摘要

原先 `RecoveryMonitor` 用**单个 `_immediate_block` 槽**保存拦截：`execution` 失败写入 `RECOVERING`，随后 `bars` 失败把同一槽覆盖成 `DATA_UNAVAILABLE`；`note_data_ok("bars")` 又把这槽清空，于是委托结果仍未对账就恢复开仓。修复后：

1. 拦截按来源独立存在 `_blocks[source] = (code, reason)`，`can_open()` 按 `_BLOCK_PRIORITY` 取最高优先级的一条生效（账户 > 连接 > 执行 > 成交 > 持仓 > 行情）。同来源后一次覆盖前一次，**不同来源互不覆盖**。
2. `note_data_ok("bars")` 只清 `bars` 来源；执行 / 成交 / 持仓 / 账户拦截原样保留。第 4 步实测仍为 `RECOVERING`，状态文件 reason 为「执行链路异常，需重连核对：unknown fill」。
3. 委托结果未知由**成交对账成功**解除：`note_data_ok("deals")` 清 `deals` / `positions` / `execution` 三个来源；`reconnect()` 的 `_reconcile_deals()` 只有在 deals hook 返回 True（对账完成）时才算通过，重连成功才清全部拦截。重复读取成交不会让闸门抖动或触发下单。
4. 真实路径已覆盖：五个策略在 `order_send` 返回 None 或非 DONE 时调用 `_rec_note_fail("execution", ...)`（如 `gold_trade.py` L1271–1275），确认后才 `_rec_note_ok("execution")`（L1278），并非只存在于替身。

### 测试结果

| 用例 | 命令 | 结果 |
|---|---|---|
| EX-R01 修复前基线 | `python acceptance_evidence/20261210T090030Z/ex_r01/ex_r01_regression.py` | 3 PASS / 3 FAIL。第 3 步被覆盖成 `DATA_UNAVAILABLE`；第 4 步 `can_open=(True,'')`，3 轮循环下了 3 单 |
| EX-R01 修复后 | 同上 | **6/6 PASS**。第 4 步 `can_open=(False,'RECOVERING')`、订单 0；第 5 步重连成功、账户 verified、接管 ticket 9001、`can_open=(True,'')`、订单 1；重复 4 次读成交订单仍为 1 |
| 原 R1 首次失败拦截 | 见 `regression_rerun/` 脚本 | PASS：1st/2nd=`DATA_UNAVAILABLE`，均不触发重连 |
| 原 R2 连续三次重连 | 同上 | PASS：3rd=`DATA_STALE`，触发重连 |
| 原 R3 恢复后行为 | 同上 | PASS：账户核验、接管 9001、当日锁 `daily_stop` 保留、放行开仓 |
| 原 R4 后端行情探测 | 同上 | PASS：行情坏时 health 仍 `connected` / `market.readable=false`，手动闸门 `DATA_UNAVAILABLE` |
| R1–R4 汇总 | `python acceptance_evidence/20261210T090030Z/regression_rerun/regression_market_unavailable.py` | **4 PASS / 0 FAIL** |
| 既有 E1 自测 | `python acceptance_evidence/20261210T054818Z/e1_selftest.py` | **8 PASS / 0 FAIL** |
| 既有 E2 自测 | `python acceptance_evidence/20261210T054818Z/e2_selftest.py` | **8 PASS / 0 FAIL** |

本轮全部验证使用测试替身（RecoveryMonitor 钩子 + FakeOrderRouter + FakeExn），未连真实 MT5、未下真实订单、未改用户 `runtime/`。

### 证据链接（相对项目根目录）

- EX-R01 脚本与结果：`acceptance_evidence/20261210T090030Z/ex_r01/ex_r01_regression.py`、`ex_r01_summary.json`、`ex_r01_result.json`、`rerun_stdout.log`
- 修复前基线：`acceptance_evidence/20261210T090030Z/ex_r01/ex_r01_before_fix_summary.json`、`ex_r01_before_fix_result.json`
- R1–R4 重跑：`acceptance_evidence/20261210T090030Z/regression_rerun/regression_results.json`、`r1_first_fail.json`、`r2_three_fail.json`、`r3_recover_result.json`、`r4_backend_market.json`、`rerun_stdout.log`
- E1/E2 重跑日志：`acceptance_evidence/20261210T090030Z/e1_rerun_stdout.log`、`e2_rerun_stdout.log`

### BLOCKED

真实 MT5 断线 / 委托未确认演练：需在隔离模拟账户与约定演练窗口内单独执行，本单未做。

---

## 开发回交 · EX-R01-A/B/C（2026-12-10 17:34–17:45）

### 候选版本

- 基线 HEAD `a47bd4c`（含历轮未提交改动），**未 git commit / push**，等独立复验通过后再合入 main。
- 改动文件（6 个代码文件）：
  - `strategies/common/recovery.py`：`_pending_order` / `_confirmed_orders`（L166）、`note_data_ok` 不再由 deals 清 execution（L257–284）、`note_data_fail(..., pending=)`（L286/306）、`_row_ids` / `confirm_pending_order`（L326–360）、重连成功保留执行拦截（L546–560）、状态新增 `pending_order`（L620）、`_note_deals_read`（L735）、`_default_deals`（L756）、`_reconcile_deals`（L801）。
  - 五策略 `gold_trade.py`（L1276）、`gold_trade_guard.py`（L1429）、`gold_score_gate.py`（L1576）、`gold_box_hedge.py`（L620）、`gold_donchian.py`（L402）：`_rec_note_fail` 透传 `pending`，下单未确认时登记 `result.order`，让对账能关联到原委托。
- 复验解释器：`D:/Miniconda3/envs/lh-demo-0.1/python.exe`。

### 修复摘要

根因：`note_data_ok("deals")` 无条件清除 `execution` 拦截，而 `_default_deals()` 和 `_reconcile_deals()` 只要 `history_deals_get` 返回非 None（含 `[]`）就调用它。于是**空列表或任何无关成交都能解除委托未知拦截**。

修复：
1. `note_data_fail("execution", ..., pending=<ticket>)` 登记待确认委托；拿不到 ticket 时记为 `UNKNOWN`。
2. 成交读取成功只清 deals/positions 来源，**不再清 execution**。A/B 实测仍为 `RECOVERING`，0 笔订单。
3. 新增 `confirm_pending_order(ticket)`：只有成交记录的 `ticket` / `order` / `order_id` 与原委托一致才解除拦截，并把 ticket 记入 `_confirmed_orders`；重复调用幂等。C 实测 `confirmed=['9001']`，重复读 3 次订单仍为 1。`UNKNOWN` 不允许被任意成交放行，须显式 `note_data_ok("execution")` 确认。
4. 两条路径统一走 `_note_deals_read()`：常规 `_default_deals()` 返回成交行（空列表也算读取成功）并做匹配；重连 `_reconcile_deals()` 兼容 bool / 成交列表 / `{"ok","confirmed","deals"}` 三种 hook 返回，空列表不再被当成读取失败。
5. `reconnect()` 成功只清已恢复的来源，execution 拦截保留；有待确认委托时按心跳周期轮询对账，不每轮跑完整重连。状态文件新增 `pending_order`，看板可显示待确认委托。

### 测试命令与结果

工作目录均为 `E:/code/python/lh_demo_platform`，解释器 `PY=D:/Miniconda3/envs/lh-demo-0.1/python.exe`。

| 用例 | 命令 | 结果 |
|---|---|---|
| A/B/C 修复前基线 | `$PY acceptance_evidence/20261210T093430Z/ex_r01_abc/ex_r01_abc_regression.py` | **0 PASS / 6 FAIL**：空列表、无关成交、关联成交（未核实）全部放行 |
| A/B/C 修复后 | 同上 | **6 PASS / 0 FAIL**：A/B 两条路径均 `RECOVERING`、0 单；C 核实后放行、1 单、重复读 3 次仍 1 单、`confirmed=['9001']` |
| 原 EX-R01 | `$PY acceptance_evidence/20261210T093430Z/ex_r01/ex_r01_regression.py` | **6 PASS / 0 FAIL** |
| 原 R1–R4 | `$PY acceptance_evidence/20261210T093430Z/regression_rerun/regression_market_unavailable.py` | **4 PASS / 0 FAIL** |
| 既有 E1 | `$PY acceptance_evidence/20261210T054818Z/e1_selftest.py` | **8 PASS / 0 FAIL** |
| 既有 E2 | `$PY acceptance_evidence/20261210T054818Z/e2_selftest.py` | **8 PASS / 0 FAIL** |
| 编译 | `$PY -m py_compile`（recovery + 五策略） | OK |

> EX-R01 第 5 步替身同步升级：旧版 deals hook `lambda: True` 只代表「读取成功」，在新语义下不能核实原委托；现改为返回 `order=9001` 的成交行，才真正完成核实。A/B/C 与 EX-R01 均为测试替身，未连真实 MT5、未下真实订单、未改用户 runtime。

### 证据链接（相对项目根目录）

- A/B/C：`acceptance_evidence/20261210T093430Z/ex_r01_abc/ex_r01_abc_regression.py`、`ex_r01_abc_summary.json`、`ex_r01_abc_result.json`、`rerun_stdout.log`；修复前基线 `ex_r01_abc_before_fix_summary.json`、`ex_r01_abc_before_fix_result.json`、`before_fix_stdout.log`
- EX-R01：`acceptance_evidence/20261210T093430Z/ex_r01/ex_r01_regression.py`、`ex_r01_summary.json`、`ex_r01_result.json`、`rerun_stdout.log`
- R1–R4：`acceptance_evidence/20261210T093430Z/regression_rerun/regression_results.json`、`r1_first_fail.json`、`r2_three_fail.json`、`r3_recover_result.json`、`r4_backend_market.json`、`rerun_stdout.log`
- E1/E2 重跑：`acceptance_evidence/20261210T093430Z/e1_rerun_stdout.log`、`e2_rerun_stdout.log`

### 注意 / BLOCKED

- 当前在线的五策略进程仍是**改动前的代码**（进程未重启），新闸门逻辑需重启策略后才生效；本轮按「复验通过后再合入 main」要求未擅自中断交易。
- 若 `order_send` 返回 None 导致拿不到 ticket，登记为 `UNKNOWN`，任何成交都不会放行，需显式确认或人工处理——这是刻意 fail-closed。
- 真实 MT5 断线 / 委托未确认演练仍 `BLOCKED`，等隔离模拟账户与演练窗口。

---

## 开发回交 · EX-R01-D/E（2026-12-10 17:52–18:05）

### 候选版本

- 基线 HEAD `a47bd4c`（历轮候选均未提交），**未 git commit / push**，等你复验后再合 main。
- 本轮改 6 个代码文件：
  - `strategies/common/recovery.py`：`set_deals_hook` 返回契约（L226）、`_owning_order_ids`（L330，旧名 `_row_ids` 保留别名 L353）、`_note_deals_read`（L748）、`_reconcile_deals`（L814）沿用。
  - `gold_trade.py`（L500 / L1804 / L1923）、`gold_trade_guard.py`（L647 / L1957 / L2076）、`gold_score_gate.py`（L775 / L2427 / L2546）：`get_strategy_rounds(..., deals_out=)` 捕获本次原始成交，`sync_today_from_history` 增加 `read_ok`/`deals`（统计与去重口径不变），`_rec_sync_deals` 返回 `{"ok","deals"}`。
  - `gold_box_hedge.py`（L251）、`gold_donchian.py`（L198）：回调直接返回 `{"ok","deals"}`，不再只回 bool。
- 复验解释器：`D:/Miniconda3/envs/lh-demo-0.1/python.exe`。

### 修复摘要

**D · 实际回调拿不到成交**：五策略注册的 `_rec_sync_deals` 原来只返回 `bool`，且自行调用 `note_data_ok("deals")`；恢复模块拿到 `True` 仍无可关联成交，原委托永远卡在 `RECOVERING`。现在回调统一返回 `{"ok": bool, "deals": [...]}`，读取成功仅代表历史可读，**不做核实动作**；核实由恢复模块按成交行的 `order` 完成。金快攻/护栏/评分门槛复用已有 `get_strategy_rounds` 的那次 `history_deals_get`，经 `deals_out` 带出原始行，不增加额外 MT5 请求，也不改今日盈亏/连胜/去重统计；箱体/唐奇安沿用其原读取路径。

**E · ticket 冒充委托号**：原 `_row_ids()` 同时收集 `ticket`、`order`、`order_id`、`deal_ticket`，`ticket=9001, order=8888` 会被当成原委托已成交。现改为只取 `order` / `order_id`（MT5 中产生该成交的委托号），缺字段或为 0 的记录不参与匹配；`ticket` 永久退出关联口径。常规 `_default_deals()` 与重连 `_reconcile_deals()` 共用 `_note_deals_read()`，两路径同时生效。

### 测试命令与逐项结果

工作目录 `E:/code/python/lh_demo_platform`，`PY=D:/Miniconda3/envs/lh-demo-0.1/python.exe`。

| 用例 | 命令 | 结果 |
|---|---|---|
| D 修复前基线 | `$PY acceptance_evidence/20261210T095511Z/ex_r01_d/ex_r01_d_regression.py` | **5 PASS / 20 FAIL**：5 支注册入口均存在，但回调类型均为 `bool`、成交数 0，委托未核实、0 单 |
| D 修复后 | 同上 | **25 PASS / 0 FAIL**：5/5 回调返回 `dict(ok,deals)` 且 deals=1；核实后 `can_open=(True,'')`、各 1 单；行情失败仍 `DATA_UNAVAILABLE`、当日锁 `locked=True`；重复对账 3 次订单数不变 |
| E 修复前基线 | `$PY acceptance_evidence/20261210T095511Z/ex_r01_e/ex_r01_e_regression.py` | **4 PASS / 2 FAIL**：`ticket=9001, order=8888` 在常规与重连两路径均误放行（各 3 单） |
| E 修复后 | 同上 | **6 PASS / 0 FAIL**：E1 ticket 冒充、E2 缺委托号均继续 `RECOVERING`/0 单；E3 `ticket=7777, order=9001` 两路径均核实放行、1 单，重复读不增 |
| A–C 重跑 | `$PY acceptance_evidence/20261210T095511Z/ex_r01_abc/ex_r01_abc_regression.py` | **6 PASS / 0 FAIL** |
| 原 EX-R01 重跑 | `$PY acceptance_evidence/20261210T095511Z/ex_r01/ex_r01_regression.py` | **6 PASS / 0 FAIL** |
| R1–R4 重跑 | `$PY acceptance_evidence/20261210T095511Z/regression_rerun/regression_market_unavailable.py` | **4 PASS / 0 FAIL** |
| 既有 E1 / E2 | `$PY acceptance_evidence/20261210T054818Z/e1_selftest.py` / `e2_selftest.py` | **8 PASS / 0 FAIL**、**8 PASS / 0 FAIL** |
| 编译 | `$PY -m py_compile`（recovery + 五策略） | OK |

> D 基线脚本末轮断言曾额外给一次交易信号；修正为「只观察闸门、不再给信号」后，修复前该条仍因 `after_repeat=RECOVERING` 失败，基线结论不变。全部使用 MT5 测试替身与 sandbox 状态目录，未连真实 MT5、未下真实订单、未改用户 runtime。

### 证据链接（相对项目根目录）

- D：`acceptance_evidence/20261210T095511Z/ex_r01_d/` — `ex_r01_d_regression.py`、`ex_r01_d_summary.json`、`ex_r01_d_result.json`、`d_<strategy>.json`、`rerun_stdout.log`；修复前基线 `ex_r01_d_before_fix_summary.json`、`ex_r01_d_before_fix_result.json`、`before_fix_stdout.log`
- E：`acceptance_evidence/20261210T095511Z/ex_r01_e/` — `ex_r01_e_regression.py`、`ex_r01_e_summary.json`、`ex_r01_e_result.json`、`rerun_stdout.log`；修复前基线 `ex_r01_e_before_fix_summary.json`、`ex_r01_e_before_fix_result.json`、`before_fix_stdout.log`
- A–C / EX-R01 / R1–R4：`acceptance_evidence/20261210T095511Z/ex_r01_abc/`、`ex_r01/`、`regression_rerun/`（各自含脚本、结果 JSON、`rerun_stdout.log`）
- E1/E2 重跑日志：`acceptance_evidence/20261210T095511Z/e1_rerun_stdout.log`、`e2_rerun_stdout.log`

### 注意 / BLOCKED

- 当前在线五策略进程仍是**改动前代码**，本轮未重启、未中断交易；新回调与匹配规则要重启策略后才生效。
- `daily_risk` 与 `get_strategy_rounds` 的统计/去重口径未改；新增的 `read_ok`/`deals` 仅为恢复模块提供关联依据。
- 真实 MT5 断线 / 委托未确认演练仍 `BLOCKED`，隔离模拟账户与窗口另行安排。
