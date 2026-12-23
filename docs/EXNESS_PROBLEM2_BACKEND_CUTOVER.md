# 问题 2 后端切换记录 · 提交号 / 回退版本 / 重启 Runbook

- 记录时间：2026-12-11 19:10（GMT+8）
- 任务来源：组长指令（本轮对话）
- 状态：**代码侧完成；后端重启待窗口（19:30–19:45）+ Binance 同事确认后执行**

---

## 一、提交记录（用于切换 / 回退）

| 项 | 值 |
|---|---|
| 已验收候选（六源码修复） | `7bf7fb7`（`7bf7fb7969bdeb011c8dbc203fd3f9e101f98de9`） |
| 远端整合提交 | `08a14c6`（merge origin/main，`7bf7fb7` 哈希保持不变） |
| **问题 2 切换提交** | **`9a5ef66`**（`9a5ef667225500285912a9ed1a7573ddccc154c4`），仅含 `backend/exness_service.py` |
| **可回退版本（切换前基线）** | **`08a14c6`**（`08a14c624a9da80a293b410a6fa8c98f2820ce23`） |
| 远端状态 | origin/main = `08a14c6`；`9a5ef66` **本地提交，未 push**（待重启验收通过后再决定） |

说明：
- `7bf7fb7` 推送时被远端 3 个 Binance 永续研究提交阻挡，采用 `merge --no-ff` 整合为 `08a14c6` 后推送成功；`7bf7fb7` 哈希未改写，仍是 HEAD 祖先。
- 问题 2 单独提交，未与 `7bf7fb7` 混提；`backend/exness_service.py` 改动 = 新增 `strategy_probe_symbol()` + `probe_market()` 默认取策略实际交易品种（XAUUSDm），新增 `symbol_source` 返回字段。

### 回退方法（任一）
```bash
# 方式 A（推荐，保留历史、可追溯）：反向提交
git revert 9a5ef66

# 方式 B（9a5ef66 尚未 push，可直接把文件恢复到切换前基线）
git checkout 08a14c6 -- backend/exness_service.py
```
回退后必须重启 8000 后端并复验（回退只改文件，不热生效）。

---

## 二、重启前只读基线（19:08–19:09 采集）

| 检查项 | 当前值 |
|---|---|
| 后端进程 | PID `17608`，`D:\Miniconda3\envs\lh-demo-0.1\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000`，启动于 12-10 20:07 |
| `/api/exness/health` | `mt5=connected`、`account=verified`、`detail.market.symbol=EURUSDm`、**无** `symbol_source` → 确认仍是旧代码（未重启） |
| 五支策略 | 全部存活：guard `19348` / gold_trade `23728` / box_hedge `21512` / donchian `1668` / score_gate `22044` |
| **策略父进程** | **五支 PPID 全部 = 17608（后端）** |
| `auto_login` | 未开启（后端启动不自动连 MT5；当前会话由前端登录建立） |

**关键风险**：后端 `on_shutdown` 会对 `exness_strategy_mgr` / `binance_strategy_mgr` 逐个调用 `stop()`，而 `stop()` 会终止落盘 PID 对应的策略进程。五支策略正是后端子进程，**若优雅关闭后端会连带停掉五支策略**，违反"五支保持运行"的红线。

---

## 三、重启 Runbook（窗口 19:30–19:45，Binance 同事确认后执行）

### 前置
- [ ] Binance 同事已确认窗口（组长期待的外部条件，需人工确认，不在本_RECORD 内自动判断）
- [ ] 到达 19:30–19:45 时间窗

### 步骤
1. **记录基线**：再次只读抓 `health`、五支策略 PID、`/api/binance/event-contracts/account`、`/api/binance/strategies/status` 返回，留档对比。
2. **强杀后端**：`taskkill /F /PID 17608`（`/F` 绕过 `on_shutdown`，避免连带停策略）。**不要**用 CTRL+C / 正常退出。
3. **确认策略存活**：核对 5 个 PID 仍在、端口 8000 已释放。
4. **原命令行拉起后端**（cwd = `backend/`）：
   `D:\Miniconda3\envs\lh-demo-0.1\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000`
5. **等启动完成**：确认 `Application startup complete` / uvicorn running。

### 验收（全部只读）
- [ ] `GET /api/exness/health` → `detail.market.symbol = XAUUSDm` 且 `symbol_source = strategy_sections`
- [ ] 看板行情徽标：读 `detail.market.readable`（注意：重启后后端 MT5 会话可能未建立，若 `readable=false` 属会话问题而非品种错配，需如实记录并由用户决定是否重新登录）
- [ ] 五支策略心跳：逐支确认 PID 存活 + status 文件中 `last_heartbeat` 持续更新、`stale=false`
- [ ] Binance 基础接口：`/api/binance/event-contracts/account`、`/api/binance/strategies/status` 等恢复正常（对比步骤 1 基线，无新增异常）

### 回退触发条件（任一命中即回退）
- 后端起不来；
- 探测品种仍是 `EURUSDm`（说明改动未生效）；
- 共享接口出现新增异常。

回退动作：按"一、回退方法"恢复 `backend/exness_service.py` → 按本 Runbook 重启后端 → 重新执行验收。

---

## 四、需回传组长
- 实际重启时间
- 切换提交号 `9a5ef66` / 可回退版本 `08a14c6`（及是否 push）
- 验收结果（逐项 PASS/FAIL + 回退是否发生）

问题 3（持仓服务器端 SL/TP）继续另单跟踪，本轮未动。
