# Exness「账户在线但行情读不到」整改记录

- 轮次：断线恢复第一版自测完成后的下一轮，聚焦「MT5 账户在线、策略仍读不到行情」
- 时间：2026-12-10 16:34–16:41（UTC 08:34–08:41）
- 状态：候选版本就绪，待独立复验；**真实断网演练 BLOCKED**（隔离账户/演练窗口由负责人协调）
- 证据根目录：`acceptance_evidence/20261210T083409Z/`（414 个文件）

---

## 一、候选版本

基线与本轮改动均在工作区未提交（HEAD `a47bd4c`），未执行 git commit/push。本轮在原有 E1–E4 未提交改动之上新增 4 个文件的修改：

| 文件 | 改动位置 | 内容 |
|---|---|---|
| `strategies/common/recovery.py` | L226、L248–278 | bars 首次失败即 `DATA_UNAVAILABLE` 拦截开仓；连续 3 次升级 `DATA_STALE` 触发重连；行情恢复成功清拦截 |
| `backend/exness_service.py` | L143 `probe_market()` | 新增只读行情探测（不 initialize/login），返回可读性与脱敏原因 |
| `backend/mt5_health.py` | L241–251、L472–481 | 健康响应 `detail.market` 附行情可读性；手动下单闸门识别 K 线不可读 → `DATA_UNAVAILABLE`/503 |
| `frontend/src/components/ExnessPanel.vue` | L74–77、L584–586、L606–609、L628–631 | 健康卡新增「关键行情(K线)」徽标、行情不可用提示、下单拦截原因 |

前端已重新构建：`frontend/dist/`（`npm run build` 通过，4.11s）。

复验环境解释器：`D:/Miniconda3/envs/lh-demo-0.1/python.exe`（含 MetaTrader5）。

---

## 二、故障原因（定位结论）

用同一套环境核对后端与策略读取链路，复现脚本 `reproduce_market_unavailable.py`：

1. **后端健康探测只看账户不看行情**：`probe_connection()` 只读 `account_info` + `terminal_info.connected`；账户可读即返回 `connected`、`mt5_available=true`。所以「账户在线、K 线全挂」时健康接口仍报一切正常。
2. **K 线接口无降级**：`get_klines()` 底层 `copy_rates_from_pos` 返回 None 时直接抛异常，被 `main.py` 统一 `_raise(e,502)` → XAUUSDm 的 M5/M15/H1 全部返回 502 `Terminal: Call failed`。
3. **策略侧首次行情失败不拦截（核心缺陷）**：`RecoveryMonitor.note_data_fail("bars")` 只累计次数，`can_open()` 要 `cnt >= fail_limit(3)` 才返回 `DATA_STALE`。复现实测：首次、第二次失败 `allow=True`、`code=''`——策略带着旧行情继续开仓。
4. **手动下单闸门只看 tick**：本次故障特征是 tick 可读但 K 线失败，`check_data_freshness` 仅用 tick 时间判定，会误放行。

> 说明：本次为测试替身复现（注入 `Terminal: Call failed`），未对真实账户注入故障。真实故障的历史背景见 `EXNESS_MT5_RECOVERY_SPEC.md` 背景节。

---

## 三、修复说明

**策略侧（核心）**：`note_data_fail("bars")` 首次失败设置 `immediate_block=("DATA_UNAVAILABLE", ...)`，`can_open()` 立即拒绝本轮开仓；该码不在主循环 `_RECOVERABLE_CODES` 中，因此首次/二次抖动**不触发重连**。累计到 `fail_limit=3` 时升级为 `DATA_STALE`（在可恢复码集合内），主循环据此进入退避重连。`note_data_ok("bars")` 在行情恢复时精确清除 bars 自己的拦截码，不动账户/成交类拦截。

**后端侧**：新增只读 `probe_market()`（不登录、不改连接状态、空 bar 视为成功、None/异常视为失败），把结果放进健康响应扩展字段 `detail.market`（不新增 state 枚举，兼容冻结契约）；手动下单闸门在 tick 之外增加 K 线可读性校验，不可读则 `DATA_UNAVAILABLE`/503。测试替身无 `probe_market` 时自动跳过，保持既有 E1 自测兼容。

**前端侧**：健康卡把「MT5 终端」（账户维度）与「关键行情(K线)」（数据维度）拆成两个徽标；账户在线但行情不可读时给出专门提示文案，并把具体原因加入手动下单拦截理由，点击下单即时 Toast 反馈。

**恢复后行为（未改动、经回归确认）**：`reconnect()` 仍按 重建连接 → 核对账户 → 接管持仓 → 补读成交去重 → 验证行情 → 恢复持仓管理 的顺序执行；清空失败计数与拦截码，但当日锁只读不写，保持不变。

---

## 四、复测结果

| 测试 | 结果 | 证据 |
|---|---|---|
| 阶段1 复现（后端 502 + 策略首次放行缺陷） | 4 项症状全部复现 | `reproduce_market_unavailable.py`、`repro/repro_*.json` |
| 阶段2 回归 R1 首次失败拦截 | PASS：`1st/2nd=(False, DATA_UNAVAILABLE)`，均不触发重连 | `regression/r1_first_fail.json` |
| 阶段2 回归 R2 连续三次重连 | PASS：`3rd=(False, DATA_STALE)`，触发重连，failures=3 | `regression/r2_three_fail.json` |
| 阶段2 回归 R3 恢复后行为 | PASS：账户 verified、接管 ticket 9001（排除 2002）、当日锁 `daily_stop` 保留、`can_open=(True,'')` | `regression/r3_recover_result.json` |
| 阶段2 回归 R4 后端行情探测 | PASS：行情坏时 health 仍 `connected` 但 `market.readable=false`，手动闸门=`DATA_UNAVAILABLE` | `regression/r4_backend_market.json` |
| 既有 E1 自测回归 | 8/8 PASS | `acceptance_evidence/20261210T054818Z/e1_results.json`（本次 conda 复跑） |
| 既有 E2 自测回归 | 8/8 PASS | 同上 `e2_results.json`（本次 conda 复跑） |
| 阶段3 真实页面联调 market_down | PASS：3 处 UI 均显示具体拦截原因，含 `Terminal: Call failed` | `dashboard/dashboard_results.json`、截图、`dashboard/logs/market_down_requests.json` |
| 前端构建 | PASS（4.11s） | `npm run build` |

> 回归汇总：`regression/regression_results.json`（4 PASS / 0 FAIL）。

**阶段3 联调要点（market_down 场景）**：
- 健康请求实际响应：`GET /api/exness/health` → 200，`mt5=connected`，`detail.market={readable:false, symbol:XAUUSDm, timeframe:M5, reason:"(1, 'Terminal: Call failed')"}`
- UI：健康卡「关键行情(K线)」徽标=数据降级；提示条「账户已连接、但关键行情(K线)读取失败…」；下单按钮 `btn-blocked`；Toast「账户在线但关键行情(K线)不可读，已阻止手动下单：(1, 'Terminal: Call failed')；当日锁定（评分门槛实验）…」
- 下单 POST 未到达后端即被前端闸门拦截（符合"立即反馈、不静默失败"设计）；后端闸门拒绝由 R4 单独验证。
- 对照场景 `market_ok`：无降级徽标、无提示、按钮未拦截。

---

## 五、证据链接（相对项目根目录）

**复现**
- `acceptance_evidence/20261210T083409Z/reproduce_market_unavailable.py`
- `acceptance_evidence/20261210T083409Z/repro/repro_summary.json`
- `acceptance_evidence/20261210T083409Z/repro/repro_01_backend_market_down.json`
- `acceptance_evidence/20261210T083409Z/repro/repro_02_strategy_gate.json`

**回归**
- `acceptance_evidence/20261210T083409Z/regression/regression_market_unavailable.py`
- `acceptance_evidence/20261210T083409Z/regression/regression_results.json`
- `acceptance_evidence/20261210T083409Z/regression/r1_first_fail.json`、`r2_three_fail.json`、`r3_recover_result.json`、`r4_backend_market.json`

**联调看板**
- `acceptance_evidence/20261210T083409Z/dashboard/dashboard_results.json`
- `acceptance_evidence/20261210T083409Z/dashboard/screenshots/market_down_strategy.png`
- `acceptance_evidence/20261210T083409Z/dashboard/screenshots/market_down_trade.png`
- `acceptance_evidence/20261210T083409Z/dashboard/screenshots/market_ok_strategy.png`
- `acceptance_evidence/20261210T083409Z/dashboard/logs/market_down_requests.json`
- `acceptance_evidence/20261210T083409Z/dashboard/fixtures/market_down.json`、`market_ok.json`

---

## 六、BLOCKED 与待协调

- **真实断网演练（E4）：BLOCKED**。未使用隔离模拟账户、未注入真实终端故障、未下真实订单。需负责人提供隔离账户与演练窗口后单独执行，按 `EXNESS_MT5_RECOVERY_SPEC.md` 验收项 1–6 逐条取证。
- 本轮所有回归与联调均在测试替身/隔离 fixture 下完成，未触碰用户真实 `runtime/` 状态文件与持仓。
- 代码改动未提交 git，等独立复验通过后再决定是否提交。

---

## 七、后续：EX-R01（2026-12-10）

独立复验发现组合场景缺陷（委托结果未知 → 行情失败 → 行情恢复后误放行），已在本轮整改记录之外单独修复：仍只改 `strategies/common/recovery.py`，把单一拦截槽改为按来源独立登记 + 优先级生效；行情恢复只清行情来源，委托结果未知须由成交对账成功解除。EX-R01 6/6、原 R1–R4 4/4、E1 8/8、E2 8/8 全通过。详见 [EXNESS_MT5_OPEN_GATE_RETEST.md](./EXNESS_MT5_OPEN_GATE_RETEST.md) 与 `acceptance_evidence/20261210T090030Z/`。
