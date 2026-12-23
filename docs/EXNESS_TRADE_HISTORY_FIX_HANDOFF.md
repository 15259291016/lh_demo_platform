# Exness 交易页成交记录修复 · 回交记录

- 回交时间：2026-12-11 23:20（GMT+8）；2026-12-12 11:15 复测并补齐页面样例
- 任务来源：`docs/EXNESS_TRADE_HISTORY_FIX_SPEC.md`
- 状态：**开发 + 自测完成，候选已本地固化。本轮（12-12）按同一 Spec 重跑 T1–T7 全绿并补齐真实页面截图样例，未改任何源码、未 push。**
- 线上现状：候选代码已随 12-12 上午冷启动恢复生效——后端重启加载了 `6009a22` 的 `stats_service.py`，前端已 `npm run build` 编入新 store/组件；只读核对 `/stats/trades` 已返回 `status`/`last_event_time`/`symbol` 等新字段。推送仍待组长确认。

---

## 一、候选版本与改动文件

| 项 | 值 |
|---|---|
| 本次候选 commit | `6009a22`（`6009a22fe88649a48e99a3abfa6e63618547a6fc`） |
| 基线（本次改动前） | `9a5ef66`（问题 2 健康探测修复，仍是本地未 push 提交） |
| 远端状态 | origin/main = `08a14c6`；本地领先 2 个提交（问题 2 + 本次成交修复），**均未 push** |
| 主环境 | 后端 PID 17608 / 8000、五支策略、MT5、前端均保持原样运行，未重启、未切换 |

改动文件（3 个，+291/-81，`git diff --check` 无错误）：
- `backend/stats_service.py`：区间筛选与持仓归集分离；开仓字段从入场腿取（入场缺失标 `entry_missing`）；用 `entry_volume/closed_volume/remaining_volume + 1e-6 容差`区分持仓中/部分平仓/已平仓/历史不完整；日净盈亏按每笔成交实际发生日归集；新增 `status`、`last_event_time`（排序键）、`daily_legs`。
- `frontend/src/stores/exness.js`：`loadTradeRows` 加请求序号（旧响应丢弃）、独立 `tradeRowsError/tradeRowsLoading/tradeRowsTotal`；手动刷新 `force=true`。
- `frontend/src/components/ExnessPanel.vue`：表格补品种/持仓编号/完整时间/状态，部分平仓显示已平/剩余/已实现盈亏；按后端最近成交时间倒序，保留 30 条预览并显示"展示 X / 共 Y"；CSV 导出当前显示行；成交表约 20 秒兜底刷新、离开交易页清理、手动刷新绕过缓存；错误态禁用导出且不被图表轮询清除。

未改动：`backend/exness_service.py`（问题 2 已单独提交 `9a5ef66`，本单沿用，未再改）；策略交易逻辑、订单管理、当日锁、10019 修复、行情健康探测、SL/TP、Binance 模块均在本单范围外。

## 二、T1–T7 结果

后端替身：`acceptance_evidence/20261211T231500Z/trade_history_fix/backend_selftest.py` → **27 PASS / 0 FAIL**
前端替身：同目录 `frontend_selftest.mjs` → **16 PASS / 0 FAIL**
前端产物：`npm run build` 成功（ExnessPanel chunk 正常生成）。

| 用例 | 结果 | 证据要点 |
|---|---|---|
| T1 跨日空单（含平仓腿 magic=0） | PASS | `3113303214`：今天/多日开仓字段一致（12-10 22:40 / SELL / 3768.26 / gold_trade）；今天当日净盈亏不含 12-10 开仓费用；列表与策略统计同口径 |
| T2 入场腿查不到 | PASS | `entry_missing=true`、`status=incomplete`，开仓时间/价/方向留空，出场与盈亏可见；方向统计不把缺失计 BUY/SELL |
| T3 部分平仓与最终出场 | PASS | 开 0.03 平 0.01 → 部分平仓、剩 0.02、未计 closed；平完 0.02 → closed、剩余 0；跨日分次出场 12-11 净 +10 / 12-12 净 +30 各归各日 |
| T4 筛选乱序与请求失败 | PASS | 旧响应后返回不覆盖新筛选；失败错误可见、旧行保留但禁用导出；图表轮询成功不清错误；再次刷新成功恢复 |
| T5 快照之间完成开平仓 | PASS | 两次快照间多出回合，20 秒兜底刷新后可见；手点刷新带 `refresh=1` 绕过缓存 |
| T6 排序/品种/日期/CSV | PASS | 32 条混合样本，早开晚平排在最新成交首位；展示 30/共 32；黄金比特币可区分；CSV 31 行（表头+30），顺序/持仓编号/完整时间与表格一致 |
| T7 现有消费者复核 | PASS | 单次开平方向/手数/净盈亏一致；有效开平仓生成开仓标记、入场缺失不生成；主环境 `/stats/summary` 可加载（5 策略/1 日）、`/stats/trades?days=1` 返回 94 条（旧代码连通性） |

CSV 样例：`acceptance_evidence/20261211T231500Z/trade_history_fix/trades_csv_sample.csv`（T6 生成，31 行 = 表头 + 30 行，含持仓编号/完整时间/品种，顺序与表格一致）。

页面样例（2026-12-12 补齐）：`acceptance_evidence/20261211T231500Z/trade_history_fix/screenshots/trade_page.png` —— 真实 Chrome(CDP) + 真实 dist 构建 + 隔离 fixture 渲染的交易页截图（`capture_page_isolated.py`，零风险不碰主环境）。截图可见：
- 成交表列齐全：最近成交 / 品种 / 持仓编号 / 开仓时间 / 平仓时间 / 策略 / 方向 / 手数 / 开仓价 / 平仓价 / 净盈亏 / 状态；
- 部分平仓行：手数 `0.01/0.03 已平·剩 0.02`、净盈亏 `+21.80 USD`、状态 `部分平仓`；
- 入场缺失行：方向/开仓价显示 `缺失`、状态 `历史不完整`；
- 底部 `展示 4 条 / 共 4 条 · 按最近成交时间倒序 · 时间按本机时区`；按钮 `导出当前显示`；提示 `开平仓后自动刷新 · 每 20 秒兜底刷新`。
DOM 抓取证据：`page_capture_result.json`。

**12-12 复测**：后端替身 27 PASS / 0 FAIL、前端替身 16 PASS / 0 FAIL（同目录脚本重跑）；浏览器真实渲染确认新字段落地。

## 三、已知限制
- 入场腿向前回溯上限 365 天；超长持仓若入场在窗口外，标 `entry_missing`（历史不完整），不臆造开仓字段。
- 日净盈亏按成交发生日归集；列表行盈亏按持仓完整历史（含真实开仓费用），两者口径有意不同，页面分列展示。
- T4/T5/T6 用请求替身复现前端逻辑（与 store/组件同构），叠加隔离 fixture 的真实 dist 页面截图确认字段/布局；筛选乱序、失败禁用导出、20 秒兜底刷新等交互仍建议在测试页手点复核一次。
- 12-12 上午冷启动恢复后主环境已加载新接口代码：`/stats/trades?days=1` 只读核对已返回 `status`/`last_event_time`/`symbol`/`entry_volume` 等新字段（当前 1 笔 open 持仓）；但当日实时样本不足以覆盖 T1/T3，故仍以替身固定样本为验收依据。

## 四、部署组件与切换步骤（待验收确认后执行）
需部署 2 个组件：
1. 后端 `backend/stats_service.py`（随后端进程加载）；
2. 前端静态产物 `frontend/dist`（ExnessPanel + exness store 已编入)。

切换步骤（建议窗口，逐项核对）：
1. 确认候选 `6009a22` 已在目标分支；如需 push 由组长确认后执行。
2. 后端：保存当前 stats_service.py 快照 → 部署 `6009a22` 版本 → 重启 8000 后端 → 只读核对 `/api/exness/stats/summary?days=1` 与 `/stats/trades?days=1` 返回新增字段（`status`/`last_event_time`/`entry_volume` 等）、五支策略心跳与 Binance 基础接口无新增异常。
3. 前端：部署构建产物 → 硬刷新交易页 → 按 T4–T6 手点核对筛选切换、失败提示禁用导出、20 秒兜底刷新、列字段与 CSV。
4. 现场用 `3113303214` 复核 T1（今天/多日一致），用部分平仓样本复核 T3。
5. 记录切换时间、commit、验收结果。

## 五、回退步骤
- 代码回退：`git revert 6009a22`（或 `git checkout 9a5ef66 -- backend/stats_service.py frontend/src/stores/exness.js frontend/src/components/ExnessPanel.vue`），重新构建前端。
- 后端回退后必须重启 8000 才生效；前端回退后硬刷新清缓存。
- 若问题 2（问题 2 修复 `9a5ef66`）也要一并回退，另行按其单独回退步骤执行；本单回退不影响策略进程与持仓（本单未动交易链路）。

问题 3（持仓服务器端 SL/TP）继续另单跟踪，本轮未动。
