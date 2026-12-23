# Exness P0 · MT5 断线恢复实测：转达 Codex 的材料与话术

> **【已取消 · 2026-12-11】** 真实 MT5 断线演练已取消，本文档仅作归档，不再按其中步骤执行。P0-01～P0-04 统一记为「已取消，未执行」；替身回归保留为代码验证记录。隔离环境按用户要求保持现状，不清理。

- 整理时间：2026-12-10 20:19（GMT+8）
- 用途：把真实断线恢复实测的前置条件、执行边界、验收口径和回交要求转达给 Codex。
- 当前结论：**代码回归与隔离环境骨架已就绪；真实演练仍 BLOCKED**，缺独立隔离账户、演练窗口、样本持仓、已锁定策略、`setting.drill.json`。
- 凭据红线：账号密码只写入本机隔离副本的 `setting.drill.json`，不得出现在对话、git、文档、证据 JSON、日志或截图里。

---

## 0. 可直接转达给 Codex 的话术

下面这段可以直接复制发过去：

```text
我们要做一次 Exness MT5 断线恢复真实实测，代码回归和隔离环境骨架已经就绪，但真实演练目前是 BLOCKED。请你按附件要求先核对前置条件，再决定是否执行。

请先确认这 6 项前置：
1) 独立 Exness 模拟账户：login / 密码 / server，确认 trade_mode=demo，且不能是当前主账户 277920373；
2) 演练窗口：起止时间、谁操作隔离 MT5 终端、观察时长、终止条件、回退负责人；
3) 隔离账户内一笔可归属测试策略的样本持仓：记录 symbol、magic、票据号；
4) 一支测试策略在演练前已置当日锁：记录策略名、触发时间、原因；
5) P0-03 真实终端能否可控制造“委托回执未知”；如果不能，真实项标 BLOCKED，只引用替身回归结果，不能伪造 PASS；
6) 凭据填写人和填写方式：只写本机 E:/code/python/lh_demo_drill/setting.drill.json，不进 git / 文档 / 对话 / 证据 / 截图。

前置不齐时：保持所有用例 BLOCKED，不要注入故障、不要下单、不要碰主环境。前置齐了以后，在隔离副本 E:/code/python/lh_demo_drill 按 drill/README.md 启动 8001/5177 和 E:/mt5_drill 的 portable MT5，逐项执行 P0-01～P0-04，按 baseline / offline / reconnected / post_restart 四个时点只读取证，并按 evidence_template.json 回填结果。

目标是拿到每个用例的 PASS / FAIL / BLOCKED、实际结果和证据链接。禁止动主环境 8000/5176、主终端 C:/Program Files/MetaTrader 5、主账户 277920373；禁止重置 daily_risk_state.json；禁止未授权 git commit / push。演练结束先恢复隔离终端，再执行 drill/stop_drill.ps1，并核对测试挂单、持仓、进程、配置最终状态。
```

---

## 1. 背景与当前状态

- 参考代码：Exness 功能提交 `478c16c` 已合入 `main`；隔离演练副本基于 `c5097c0`。
- 已完成的是**测试替身回归**，不是真实 MT5 断线实测：
  - EX-R01-A/B/C：6/6 PASS
  - 原 EX-R01：6/6 PASS
  - R1–R4：4/4 PASS
  - EX-R01-D：25/25 PASS
  - EX-R01-E：6/6 PASS
  - E1 / E2：各 8/8 PASS
- 回归证据目录：`acceptance_evidence/20261210T095511Z/` 等，详见 `EXNESS_MT5_OPEN_GATE_RETEST.md`。
- 隔离环境已经准备：git worktree、独立端口、独立 MT5 副本、启动/停止/取证脚本、证据模板都已就位。
- 上次只读核对：隔离配置 `setting.drill.json` 不存在；8001/5177 空闲；只有主环境 8000/5176 与主 MT5 账户 277920373 在线；P0-01～P0-04 全部 BLOCKED。
- **本轮还没有注入故障、没有下真实订单、没有改主环境 runtime。**

---

## 2. 目标与边界

### 目标

在完全隔离的 Exness 模拟账户上，验证五策略在 MT5 断线、恢复、委托回执未知、风控锁保留等场景下的真实行为，并交付可复核证据。

### 红线

1. 只使用独立模拟账户，且必须与主账户 `277920373` 不同；`trade_mode` 必须为 `demo`。
2. 只操作隔离副本 `E:/code/python/lh_demo_drill`、隔离端口 `8001/5177`、隔离终端 `E:/mt5_drill/terminal64.exe`。
3. 不得触碰主环境：`E:/code/python/lh_demo_platform`、端口 `8000/5176`、`C:/Program Files/MetaTrader 5`、主账户及主 `runtime/`。
4. 不得重置 `runtime/daily_risk_state.json`，当日锁只读对比。
5. 不得把真实密码写入 git、文档、对话、证据 JSON、日志或截图。
6. 不得为了通过用例修改风控/对账口径；发现问题应记录 FAIL 或 BLOCKED 并保留现场。
7. 未明确授权不得 git commit / push。
8. P0-03 如果真实终端无法可控制造“回执未知”，只能记为 BLOCKED，并引用替身回归结果；不能把替身结果冒充真实结果。

---

## 3. 需先确认的前置条件

| 编号 | 前置项 | 要求 | 未满足时 |
| --- | --- | --- | --- |
| PRE-01 | 独立模拟账户 | 提供 login / 密码 / server，确认 `trade_mode=demo`，与主账户 277920373 不同 | 全部用例 BLOCKED |
| PRE-02 | 演练窗口 | 起止时间、操作隔离 MT5 的人、观察时长、终止条件、回退负责人 | 全部用例 BLOCKED |
| PRE-03 | 样本持仓 | 隔离账户内一笔可归属测试策略的持仓；记录 symbol、magic、票据号 | P0-02 BLOCKED |
| PRE-04 | 已锁定策略 | 指定一支测试策略在演练前已置当日锁；记录策略名、触发时间、原因 | P0-04 BLOCKED |
| PRE-05 | P0-03 可控手段 | 确认真实终端能否可控制造“委托回执未知”；不能则接受真实项 BLOCKED + 替身结果 | P0-03 BLOCKED 或部分替身覆盖 |
| PRE-06 | 凭据交付与填写 | 指定填写人；密码只写入本机 `setting.drill.json`，不进 git / 文档 / 证据 | 不启动演练 |

> Codex 第一步只做前置核对并回交“满足/不满足/待确认”。任何一项不满足，保持 BLOCKED，不注入故障、不下单。

---

## 4. 隔离环境与执行方式

### 4.1 拓扑

| 维度 | 主环境 | 隔离演练实例 |
| --- | --- | --- |
| 项目目录 | `E:/code/python/lh_demo_platform` | `E:/code/python/lh_demo_drill` |
| 后端 | 8000 | 8001 |
| 前端 | 5176 | 5177 |
| MT5 终端 | `C:/Program Files/MetaTrader 5` | `E:/mt5_drill/terminal64.exe`（portable） |
| 账户 | 277920373 | 独立模拟账户，待提供 |
| 配置 | `setting.json` | `setting.drill.json`，待创建/填写 |
| 状态/日志 | 主项目 `runtime/` | 副本 `runtime/`，日志 `runtime/drill_logs/` |

隔离必须用完整 worktree 副本：策略状态路径与后端 `ROOT_DIR` 都由 `__file__` 推导，只换配置文件会共用主 `runtime/`。

### 4.2 启动前准备

在 PowerShell 中执行：

```powershell
cd E:/code/python/lh_demo_drill
Copy-Item setting.drill.template.json setting.drill.json
# 手工编辑 setting.drill.json：EXNESS.login / password / server = 独立模拟账户
```

注意：`setting.drill.template.json` 的 magic 与主环境一致、`dry_run=true`；真实演练是否需要改成真实的隔离策略配置，由执行方在窗口内确认并记录，不得影响主环境配置。

### 4.3 启动隔离实例

```powershell
cd E:/code/python/lh_demo_drill
powershell -File drill/start_drill.ps1 -WithMT5
```

- 只想先核对后端/前端基线：`powershell -File drill/start_drill.ps1 -WithMT5 -NoStrategies`
- 启动脚本只启动进程，不发送登录/下单请求，不写凭据。
- 隔离终端必须是有可见窗口、已完成 MT5 登录会话的实例；确认窗口标题与独立账户一致。
- 后端会话建立方式：在隔离前端登录，或调用 `POST http://127.0.0.1:8001/api/auth/exness/login`。
- 核对接口：
  - `GET http://127.0.0.1:8001/api/exness/account`
  - `GET http://127.0.0.1:8001/api/exness/health`
  - `GET http://127.0.0.1:8001/api/exness/strategies/status`

### 4.4 只读取证命令

工作目录固定为隔离副本根：

```bash
cd E:/code/python/lh_demo_drill
PY=/d/Miniconda3/envs/lh-demo-0.1/python.exe
$PY drill/p0_capture.py --phase baseline    --drill-id DRILL-YYYYMMDD-NN
# 运营手工断开隔离 MT5 后：
$PY drill/p0_capture.py --phase offline     --drill-id DRILL-YYYYMMDD-NN
# 运营恢复同一独立账户后：
$PY drill/p0_capture.py --phase reconnected --drill-id DRILL-YYYYMMDD-NN
# 可选：重启五策略后核对当日锁：
$PY drill/p0_capture.py --phase post_restart --drill-id DRILL-YYYYMMDD-NN
```

证据输出：`runtime/drill_logs/evidence/p0_<phase>_<drill_id>_<ts>.json`。

`p0_capture.py` 只做 GET / 只读文件检查 / 写证据 JSON；不关终端、不 kill 进程、不下单、不重置当日锁。

### 4.5 清理

```powershell
cd E:/code/python/lh_demo_drill
powershell -File drill/stop_drill.ps1
```

脚本只结束命令行包含 `lh_demo_drill` 的进程及 8001/5177 占用；不关闭隔离 MT5 终端，避免误伤主终端。演练结束后由操作人决定隔离终端是否关闭，并核对主环境未受影响。

---

## 5. P0-01～P0-04 验收口径

| 编号 | 操作与预期 | 最少证据 | 判定 |
| --- | --- | --- | --- |
| P0-01 断线停开仓 | 仅断开隔离 MT5。账户连接或关键数据异常时看板提示原因；用受控信号或模拟账户请求验证新开仓被拦截，订单数不增加 | 健康接口、策略状态、开仓拒绝结果、前后订单快照 | `offline` 时 mt5=offline/reason 明确、五策略 `can_open=false`、订单不增 |
| P0-02 同账户重连与持仓接管 | 恢复隔离 MT5，验证同一账户；原策略按 symbol + magic 识别原持仓，恢复持仓管理；核对五策略连接与心跳 | 恢复前后状态、原持仓票据、策略接管与风控日志 | account 掩码/server/mode=独立账户；票据一致；归属正确 |
| P0-03 委托对账 | 可控制造回执未知；历史为空或只有无关成交时继续拦截；取得关联原委托（`order`/`order_id`，不是 `ticket`）的明确证据后才解除拦截；重复读取不重发、不重复计入 | 拦截记录、关联委托与成交编号、前后订单与成交记录 | 空/无关成交继续 RECOVERING；`order` 匹配才放行；重复读订单数不变 |
| P0-04 风控锁保留 | 对照断线前、重连后、策略重启后的当日锁；锁定策略继续禁止新开仓，状态可在看板看到 | 三个时点风控状态、开仓拦截证据 | 三时点一致；锁定策略仍禁止开仓 |

补充：P0-03 如果只能通过替身覆盖，记录替身结果，真实终端项标记 `BLOCKED`，并写明复测条件。各用例分别给结论，不能用一个总 PASS 覆盖全部。

---

## 6. 回交模板

演练结束后按下面格式回交：

```text
实际运行提交 / 测试环境 / 时间窗口：
模拟账号尾号 / 服务器 / MT5 版本：
P0-01 ～ P0-04：用例编号 / PASS、FAIL 或 BLOCKED / 实际结果 / 证据链接
失败或阻塞：复现步骤 / 影响 / 负责人 / 补测条件
清理核对：测试挂单、持仓、进程及配置的最终状态
验收结论 / 验收人 / 下一步：
```

证据文件模板：`E:/code/python/lh_demo_drill/drill/evidence_template.json`。

---

## 7. 异常与终止条件

出现以下任一情况，立即停止演练并保留现场：

1. 登录账户不是约定的独立模拟账户；
2. 发现主环境 8000/5176、主 MT5 或主账户被影响；
3. 出现重复委托、非预期真实订单或持仓变化；
4. `setting.drill.json`、密码或凭据出现在 git / 文档 / 对话 / 证据 / 截图；
5. 当日锁被重置或状态与基线不一致且无法解释；
6. 隔离终端无法恢复或窗口超出获批时间。

停止后先记录：时间、现象、涉及用例、截图/日志路径、已执行动作、负责人、回退状态。

---

## 8. 参考材料

- 任务单：`docs/EXNESS_MT5_RECOVERY_DRILL_TASK.md`
- 隔离环境说明：`E:/code/python/lh_demo_drill/drill/README.md`
- 证据模板：`E:/code/python/lh_demo_drill/drill/evidence_template.json`
- 开仓闸门复验记录：`EXNESS_MT5_OPEN_GATE_RETEST.md`
- 行情不可用整改记录：`EXNESS_MT5_MARKET_UNAVAILABLE_REMEDIATION.md`
- 值守交接模板：`docs/EXNESS_DAILY_OPERATIONS_TEMPLATE.md`
