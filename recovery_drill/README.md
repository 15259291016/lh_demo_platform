# Exness MT5 断线恢复 · E4 故障演练与发布检查说明

本目录只提供**演练准备物**：前置条件、窗口申请、风险控制、逐步操作、6 条验收判定、回退步骤、只读辅助脚本和证据模板。

> **E4 边界（红线，任何阶段都不可越过）**
>
> - 本目录的脚本只做 GET / 只读文件检查 / 生成清单，**不关闭 MT5 终端、不 kill 任何进程、不中断实时策略、不发送任何下单请求**。
> - 本目录**不提供故障注入脚本、不提供终端重启脚本**。断线与恢复由负责人在获批窗口内手工执行；E4 只负责取证与判定。
> - 演练账户**只能是 demo 账户 277920373 / 服务器 Exness-MT5Trial5**。禁止连接真实账户。
> - 不得在脚本或文档中写入 login 密码、MT5 安装路径、API key；证据里账户只允许脱敏掩码（如 `***0373`）。
> - 不改动 `backend/`、`strategies/`、`frontend/`。不执行 `git commit` / `git push`。
> - **未取得负责人确认的演练窗口，不得执行任何注入动作。**

依据文档：`EXNESS_MT5_RECOVERY_SPEC.md`（§验收 1–6，第 57–62 行）与 `EXNESS_MT5_RECOVERY_CONTRACT.md`（v1.0 冻结契约）。字段口径以**冻结契约**为准；Spec 中的 `recovery.state` / `reason_code` 与契约的 `connection` / `code`/`reason` 表述不一致时，记录实际返回值并上报负责人裁决，不自行改契约。

---

## 1. 文件清单

| 文件 | 用途 |
|---|---|
| `README.md` | 本说明：前置条件、窗口申请、风险控制、步骤、判定、回退 |
| `drill_checklist.md` | 6 条验收逐条可勾选清单，含证据项与截图路径栏 |
| `inject_offline.py` | **不存在**：故障注入由负责人在窗口内手工完成，E4 不提供注入自动化 |
| `preflight_check.py` | 只读前置检查：拉取健康/状态接口与 runtime 状态文件，打印人工核对快照 |
| `capture_evidence.py` | 只读取证：把健康/策略状态/当日锁/持仓快照填入 `evidence_template.json` 结构并落盘 |
| `restore_check.py` | 只读恢复核对：对比当日锁是否保留，打印持仓归属、成交去重、保护提示的人工核对清单 |
| `evidence_template.json` | 验收证据记录模板（时间戳、API 响应字段、boot_id、风控锁、成交数等） |
| `evidence/` | 运行时生成的快照/证据输出目录（脚本按需创建） |

---

## 2. 前置条件（缺一不可）

1. **联调完成**：E1（后端健康接口与交易闸门）、E2（五支策略恢复模块）、E3（看板状态与提示）均已合入并通过静态/单元检查；否则只做模板准备，不申请窗口。
2. **账户确认**：负责人书面确认当前连接的是 demo 账户 `277920373` / `Exness-MT5Trial5`；确认 `trade_mode=demo`。`dry_run` 是策略属性，与账户模式无关，二者都要核对。
3. **服务可用**：后端 `http://127.0.0.1:8000` 可访问；`/api/exness/health` 与 `/api/exness/strategies/status` 返回契约字段（E1 若尚未实现新字段，记录为 `未提供`，不视为演练通过）。
4. **策略清单**：五支已注册策略 `gold_trade`、`gold_trade_guard`、`gold_score_gate`、`gold_box_hedge`、`gold_donchian` 均在 `runtime/exness_strategy_pids.json` 有 PID，且 `runtime/exness_strategy_status/` 下状态文件的 `pid`/`boot_id` 与进程实例一致。
5. **基线取证**：执行 `preflight_check.py` 保存断线前快照（含当日锁、持仓、成交数、心跳），作为验收 3/5 的对比基线。
6. **窗口与人员**：负责人、后端/策略/前端值班人、记录人到位；确认观察时长与终止条件。
7. **回退预案**：确认恢复路径由负责人手工执行；确认异常时升级联系人。

---

## 3. 窗口申请（未批准不得注入）

由发起人在演练前填写，交负责人审批；**审批栏为空则禁止演练**。

| 项目 | 填写 |
|---|---|
| 演练编号 drill_id | `DRILL-YYYYMMDD-NN` |
| 申请时间 / 申请人 | |
| 计划窗口（本地时间） | 起：　 止：　（建议避开交易活跃时段） |
| 负责人审批（签名/时间） | **必填，否则不得执行** |
| 参与角色 | 后端 / 策略 / 前端 / QA 记录人 |
| 账户 | demo `277920373` / `Exness-MT5Trial5`（只记录脱敏掩码） |
| 影响范围 | 五支 Exness 黄金策略；仅 demo 账户 |
| 注入动作 | 由负责人手工执行；E4 不提供脚本 |
| 终止条件 | 出现真实账户连接、异常下单、无法在窗口内恢复、影响非 demo 账户 |
| 回退负责人 / 联系方式 | |

---

## 4. 风险控制

- 全程只用 demo 账户；**任一时刻发现 `trade_mode != demo` 或账户掩码不匹配，立即停止演练并上报**。
- 不开真实仓、不下真单；验收 1 的“手动开仓返回明确原因”只允许由负责人在获批窗口内用 `dry_run=true` 的测试替身/闸门校验方式验证，**E4 脚本不发送任何 `POST /trade`**；若不做该子项，记为 `N/A` 并说明以契约静态核对替代。
- 不 kill 策略进程、不关闭终端、不修改任何策略/后端/前端代码与配置；断线/恢复动作全部由负责人手工完成。
- 脚本默认不调用 `/api/exness/positions`、`/api/exness/account` 等可能触发后端 MT5 初始化或登录的只读接口；如确需抓取持仓快照，由负责人决定是否加 `--include-positions`。
- 断线期间加强观察 `positions_unprotected`；持仓缺少服务器端 SL/TP 时，看板应提示“策略侧保护可能无法执行”，不可把提示当作仓位已受保护。
- 当日锁是人工/策略风控状态，**任何人不得在演练中重置 `runtime/daily_risk_state.json`**；演练只读取。
- 证据中禁止出现密码、路径、API key；截图需检查是否暴露凭据后再归档。

---

## 5. 逐步操作（顺序执行，逐步取证）

### Step 0 · 基线与准入
1. 填写 `drill_checklist.md` 顶部元信息与“安全闸门”勾选表。
2. 运行只读基线检查：
   ```bash
   python recovery_drill/preflight_check.py --out recovery_drill/evidence/baseline.json
   ```
3. 人工核对打印出的账户掩码、server、mode、五支策略 PID/boot_id、当日锁、持仓数。确认无误后记录 `baseline.json` 路径。

### Step 1 · 断线注入（负责人手工，E4 不提供脚本）
- 仅在第 3 节窗口获批后，由负责人手工制造 MT5 终端离线；E4 人员**不执行**关闭终端/杀进程动作。
- 记录实际触发时间 `triggered_at`（精确到秒）到 `drill_checklist.md` 与证据模板。

### Step 2 · 断线期取证（脚本只读）
```bash
python recovery_drill/preflight_check.py --out recovery_drill/evidence/offline_snapshot.json
python recovery_drill/capture_evidence.py --acceptance 1 --drill-id DRILL-YYYYMMDD-NN --note "MT5 离线观察"
python recovery_drill/capture_evidence.py --acceptance 2 --drill-id DRILL-YYYYMMDD-NN
python recovery_drill/capture_evidence.py --acceptance 4 --drill-id DRILL-YYYYMMDD-NN
python recovery_drill/capture_evidence.py --acceptance 5 --drill-id DRILL-YYYYMMDD-NN --note "断线期当日锁与保护提示"
```
- 手工核对看板：API 可用性、终端离线、五策略停开仓原因、当日锁、无服务器端 SL/TP 的提示。
- 逐条填写 `drill_checklist.md` 的“预期/实际/证据/截图路径”。

### Step 3 · 恢复（负责人手工）
- 由负责人重开终端并用**同一个 demo 账户**重连；记录恢复时间、观测到的 `recovering` 过程与最终 `connected`。
- E4 不执行任何恢复/启动/下单命令。

### Step 4 · 恢复后核对
```bash
python recovery_drill/restore_check.py --baseline recovery_drill/evidence/baseline.json
python recovery_drill/capture_evidence.py --acceptance 3 --drill-id DRILL-YYYYMMDD-NN --note "重连后对账"
python recovery_drill/capture_evidence.py --acceptance 6 --drill-id DRILL-YYYYMMDD-NN
```
- 对照 `restore_check.py` 打印的清单，人工在 MT5 终端核对持仓归属、成交去重、无重复下单、单笔风控继续生效。

### Step 5 · 判定与归档
- 按 `drill_checklist.md` 逐条勾选；每条失败项记录复现条件与责任组，修复后复测并更新证据。
- `capture_evidence.py` 默认写入 `recovery_drill/evidence/evidence_<drill_id>_a<N>_<时间戳>.json`；人工把对应截图归档到 `recovery_drill/evidence/<drill_id>/`，并填写证据模板的预期/实际与截图路径。

### Step 6 · 回退（见第 7 节）
- 演练结束或触发终止条件时执行；回退后再次运行 `preflight_check.py` 留档。

---

## 6. 六条验收判定标准（摘要）

| # | 验收项 | 关键判定 |
|---|---|---|
| 1 | MT5 关闭 | `/api/health` 仍可用；`/api/exness/health` 的 `mt5` 为 `offline`（仅 `connected` 才 `mt5_available=true`）；五策略 `connection`/`recovery.state` 非 `ready`、`can_open=false`；手动开仓被拒且返回明确 `code`（如 `MT5_OFFLINE`） |
| 2 | 单策略数据故障 | 只有受影响策略标记降级/数据过期；`data_at`/`last_data_at` 与 `data_age_seconds` 给出最近成功时间；休市无新 K 线不判为连接故障（`reason` 不是断线类） |
| 3 | 恢复接管 | 重连后 `account_login_masked`/`server`/`trade_mode` 均为 demo 期望值；持仓按账户+品种+magic 归属原策略；单笔风控继续生效；断线期成交可按 `ticket` 核对且无重复下单；先接管持仓再允许开仓 |
| 4 | 不匹配/对账未完成 | 账户/服务器/模式不符返回 `ACCOUNT_MISMATCH`/409 或对应 `code`；`RECONCILE_PENDING`/对账未完成时保持停开仓；界面显示具体原因而非静默失败 |
| 5 | 锁与保护 | 三条已锁策略（`gold_score_gate`、`gold_box_hedge`、`gold_donchian`）的 `triggered/kind/at` 在断线、重连、策略进程重启前后一致；`positions_unprotected>0` 时看板显示保护可能失效提示 |
| 6 | 证据留存 | 6 条均有触发时间、策略 ID、预期/实际、API 响应、策略心跳、风控锁、MT5 成交历史与截图路径；发布前负责人核对当前持仓与策略保护状态，再安排切换窗口 |

> 注意：验收 6 的“发布前核对”是**发布检查项**，不是演练内可自动完成的事情；需负责人签字确认。

---

## 7. 回退步骤

1. 由负责人终止注入、恢复 MT5 终端与 demo 账户连接（E4 不执行关闭/启动/杀进程动作）。
2. 运行 `python recovery_drill/preflight_check.py --out recovery_drill/evidence/rollback_snapshot.json`，确认 `/api/health` 可用、`mt5` 最终为 `connected`、`mt5_available=true`。
3. 运行 `python recovery_drill/restore_check.py --baseline recovery_drill/evidence/baseline.json`，确认当日锁未丢失、`positions_unprotected` 提示与实际一致、持仓归属未错乱。
4. 人工在 MT5 终端核对成交历史：无重复 ticket、无异常新仓；如有异常立即上报负责人，不做自动处置。
5. 确认五支策略心跳恢复且 `boot_id` 与当前进程一致；若状态仍来自旧进程（`pid` 不匹配），按契约应显示 `unknown`，不得当作就绪。
6. 归档 `evidence/`，在 `drill_checklist.md` 记录回退结果、时间与执行人；失败项交对应责任组，修复后复测。
7. 若触发终止条件（真实账户、异常下单、不可恢复）：立即停止演练并通知负责人，保留全部快照与截图，不做任何自行修复。

---

## 8. 公共约定

- 所有脚本可用 `--api-base` 覆盖默认 `http://127.0.0.1:8000`；不读取 `setting.json`，因此不会接触任何凭据。
- 输出目录默认是本目录的 `evidence/`；相对路径按本目录解析。
- 字段缺失（E1/E2 尚未实现）时脚本打印 `未提供`/`null`，不伪造数据、不判定为通过。
- 契约错误码以 `EXNESS_MT5_RECOVERY_CONTRACT.md` 第 0 节为准：`MT5_OFFLINE`、`ACCOUNT_MISMATCH`、`ACCOUNT_UNVERIFIED`、`RECOVERING`、`DATA_STALE`、`RECONCILE_PENDING`、`DAILY_LOCKED`、`PARAM_INCOMPLETE`。
