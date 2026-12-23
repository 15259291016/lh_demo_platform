# Exness 全套冷启动恢复 + 验收结果

- 执行时间：2026-12-12 09:59–10:12（GMT+8）
- 触发：机器于 09:42:42 关机、09:43:52 重启，Exness 全套进程（后端/前端/MT5/五策略）全部停止；用户确认「全套恢复 + 验收」后执行
- 状态：**恢复完成，全部验收 PASS；代码提交未 push、未新增改动**

---

## 一、恢复前状态（只读核对）
| 项 | 状态 |
|---|---|
| 开机时间 | 2026-12-12 09:43:52（关机 09:42:42，MT5 日志 `terminal stopped due to system shutdown`） |
| 8000 后端 | 无监听（HTTP=000） |
| 5176 前端 | 无监听 |
| MT5 终端 | 无进程 |
| 五策略 | 进程 0，PID 落盘 `{}` |
| git | 本地领先 origin/main 2 个：`9a5ef66`（问题2）+ `6009a22`（成交修复），均未 push |

## 二、恢复执行（按冷启动顺序）
1. **后端**：`python -m uvicorn main:app --host 127.0.0.1 --port 8000`（cwd=backend/，DETACHED），新 PID **20092**，1s 内就绪。
2. **前端**：先 `npm run build` 成功（ExnessPanel chunk `BmtxjJik`，成交修复编入）；再 node 直起 `vite --host 127.0.0.1 --port 5176`，新 PID **9148**，HTTP=200。
3. **MT5 终端**：关键坑——首次 `auto-login` 触发 `mt5.initialize(path)` 时终端未起，`IPC initialize failed (-10003), Pipe server didn't answer in 60 sec`。改用 PowerShell `Start-Process` **可见窗口**启动 `C:/Program Files/MetaTrader 5/terminal64.exe`（新 PID **30124**），独立进程验证 `initialize=True / connected=True` 后，重试 auto-login 成功（HTTP=200）。
4. **auto-login**：`POST /api/auth/exness/auto-login` → `{"ok":true,"system":"exness"}`。
5. **五策略**：process_manager 经 Popen（BREAKAWAY|DETACHED|NEW_GROUP）启动在本会话受限 Job 下返回 **rc=5**（历史已知环境限制，非产品缺陷）。改用无 creationflags 的手动 Popen 逐支启动，全部存活；PID 写入 `runtime/exness_strategy_pids.json`。
   - guard **21716** / gold_trade **7172** / box_hedge **11276** / donchian **19168** / score_gate **21136**
6. **Binance 登录态**：重启后清空，`/api/binance/strategies/status` 返回 401。用 demo login（`POST /api/auth/binance/login`，仅校验非空）恢复登录态，接口回到 200。

## 三、验收结果（全部只读，2026-12-12 10:12:05）
| 验收项 | 要求 | 实际 | 结果 |
|---|---|---|---|
| 问题2 探测品种 | `symbol=XAUUSDm`、`symbol_source=strategy_sections` | mt5=connected / account=verified / mode=demo / **symbol=XAUUSDm** / **source=strategy_sections** / readable=True | **PASS** |
| 看板行情徽标 | detail.market.readable | readable=True | **PASS** |
| 五策略心跳 | PID 存活 | 5/5 ALIVE；momentum/状态文件持续刷新 | **PASS** |
| 成交修复字段 | status/last_event_time/symbol 等新字段 | `/stats/trades` 返回全部新字段；`/stats/summary` strategies=4/daily=1 | **PASS** |
| 前端 | 看板可访问 | 5176 HTTP=200，成交修复已编入构建产物 | **PASS** |
| Binance 基础接口 | 无新增异常 | key-status=200（keys 齐全）、strategies/status=200、event-contracts/account=200 | **PASS** |
| 回退 | 任一验收 FAIL 才触发 | 全部 PASS，**未回退** | — |

## 四、提交号 / 回退版本
- 问题2 切换提交：`9a5ef66`（仅 backend/exness_service.py），本地未 push；回退基线 `08a14c6`。回退：`git checkout 08a14c6 -- backend/exness_service.py` 或 `git revert 9a5ef66`，回退后需重启后端。
- 成交修复候选：`6009a22`（backend/stats_service.py + 前端 store/组件），本地未 push；回退基线 `9a5ef66`。回退：`git revert 6009a22` 或 `git checkout 9a5ef66 -- <3 files>`，重新 build 前端 + 重启后端。
- 本轮恢复**未改任何代码、未新增提交**，仅拉起进程 + 恢复登录态。

## 五、已知限制（环境相关，非产品缺陷）
- `/api/exness/strategies/status` 显示五支 `running=false / pid=null`：因会话工具启动的后端在受限 Job 里，process_manager 未认领手动启动的策略进程。记忆 2026-12-10 已确认这是守卫按契约工作（PID 不匹配强制 unknown），策略进程实际运行且状态文件正常。真实场景从平台点「启动」走 process_manager Popen 正常。
- MT5 终端窗口标题可能为空（最小化/无焦点），但 IPC 与行情探测正常，不影响功能。
- Binance 策略未启动（重启前也未运行），仅恢复接口可用性与登录态。

## 六、待组长确认
- 两个本地提交 `9a5ef66`、`6009a22` 是否 push 到 origin/main（当前本地领先 2，远端=08a14c6）。
- 问题 3（持仓服务器端 SL/TP）继续另单，本轮未动。
