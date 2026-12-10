# Binance 十分钟事件合约运营一期自测记录

版本 v1.0 · 自测完成时间：2026-12-10 14:02（北京时间） · 结论：**A01–A10 PASS，A11 BLOCKED**

本记录按 `docs/BINANCE_EVENT_OPERATIONS_SELF_ACCEPTANCE_SPEC.md` v1.0 执行。A01–A10 先以隔离账本、固定行情和受控时钟验证，再由 Chrome 真实点击复核总览下钻、保存配置和恢复策略。A11 单独判定；本次环境无法访问 Binance U 本位主网公开行情，故为 **BLOCKED**，不是 PASS。脚本打印“证据已保存”只表示文件生成，本记录不以此替代闭环验证。

## 1. 候选版本

| 项目 | 值 |
| --- | --- |
| 仓库 | `E:/code/python/lh_demo_platform` |
| 分支 | `main` |
| HEAD | `2ff7e4748e3fe9fe7c41de9c50a21114db39d6ee` |
| HEAD 说明 | `2026-12-10 11:03:23 +0800 feat(binance): add event contract diagnosis and testnet dashboards` |
| 候选范围 | HEAD + 当前未提交差异；**未提交、未推送** |
| 工作区差异 SHA-256 | `8694f24fa0ff3a694b9223e2db83511455f56e9a0902f4a27c8409ce3c6d4bfe` |
| 运行账本 SHA-256（前后不变） | `c70298513b2bb3b0c8c38fa82c8a50b55a651ff3bdf08bfc241f7472112de993` |
| 锁定详情 | `docs/acceptance_evidence/2026-12-10-self-acceptance/candidate_version.json` |

本次自测中发现并修复以下问题，修复后候选版本才锁定：

| 问题 | 修复 | 回归 |
| --- | --- | --- |
| A02 并发旧循环在订单已结算后仍可能重新领取租约、重复请求行情 | `event_settlement_attempts` 领取条件增加 `contracts.status='open'` | A02 并发/重启双断言、合约单测 7/7 |
| A05 结算只看成交列表首笔；到期前候选会导致误判失败，且精确样本未覆盖到期前候选 | 改为取 `成交时间 >= 到期时间` 的首笔合格成交 | A05 双市场/候选价断言、新增单测 |
| A06 UTC 日界 23:59:59.999 的事件因 `< as_of` 被排除 | 运营快照内部统计改为 `<= as_of`；明细接口仍保持 `[from_ms, to_ms)` | A06 UTC 跨日断言、全量单测 |
| A11 旧脚本把“证据已保存”计为 PASS，且用修改到期点加速闭环 | 脚本改为：A11 独立判定，不加速到期点；不可达写 BLOCKED；完整十分钟才允许 PASS | 最终回归 A11 BLOCKED |

## 2. 环境与命令返回码

| 命令 | 返回码 | 结果摘要 |
| --- | --- | --- |
| `python -m unittest discover -s backend/tests` | 0 | 117/117 OK |
| `python backend/verify_event_operations.py` | 0 | A01–A10 30/30 PASS；A11 BLOCKED |
| `python backend/verify_event_diagnosis.py --no-ai` | 0 | PASS |
| `python -m py_compile ...` | 0 | 全部编译通过 |
| `npm.cmd --prefix frontend run build` | 0 | 构建通过，3.22s |
| `node docs/acceptance_evidence/.../browser_selfaccept.cjs` | 0 | 浏览器 22 PASS / 3 INFO / 0 FAIL |
| `python docs/acceptance_evidence/.../verify_migration_rollback.py` | 0 | 迁移与回退演练 PASS |

环境：Python 3.11.15（项目 conda 环境）、Node v22.23.4、npm 10.9.9、Chrome 实测。浏览器测试通过临时 Vite 配置代理到隔离后端 `127.0.0.1:8011`，账本为独立 SQLite，`BINANCE_EVENT_SAMPLER=0`；原运行实例使用 8000 端口和原账本，未被修改。证据截图只截取事件合约区域，不含真实账户身份、API 密钥或真实持仓。

## 3. A01–A10 逐项结果

下文“候选版本 / 环境 / 时间”统一见第 1、2 节：候选版本为上述 HEAD + 未提交差异；环境为隔离账本、固定行情、受控时钟/Chrome 临时副本；后端断言时间见 `backend_a01_a10_results.json`，浏览器时间见 `browser_results.json`。证据目录：`docs/acceptance_evidence/2026-12-10-self-acceptance/`。

### A01 / PASS
- 复现 / 固定数据：500 U 初始，三笔 BTCUSDT 看涨各 10 U，开仓价 100，到期首笔合格成交 101 / 99 / 100。
- 预期 / 实际：开仓占用 30.00、可用 470.00；逐笔 +8.00 / -10.00 / 0.00；最终净 -2.00、账面和可用 498.00、占用 0。实际一致。
- 证据 / 订单：`backend_a01_a10_results.json` 的 A01 明细，含三笔订单 ID、状态、结算价、入账时间。
- 缺陷 / 阻塞：无。

### A02 / PASS
- 复现 / 固定数据：A01 同样三笔，两调用方并发结算，随后重开 SQLite 再次结算。
- 预期 / 实际：三笔状态与净盈亏与首次成功一致，入账时间不重复变化；余额只变化一次，仍为 498.00。实际一致。
- 证据 / 订单：`backend_a01_a10_results.json` A02，含调用方数、行情请求次数、最终订单与余额。
- 缺陷 / 阻塞：自测发现旧租约竞态，已修复并回归。

### A03 / PASS
- 复现 / 固定数据：先记录成功报价，再注入 ReadTimeout；刷新总览/详情，点击手动提交；自动信号用同一失败行情入口。
- 预期 / 实际：旧价、来源和成交时间仍可查看，状态 unavailable；手动/自动均不新增订单，占用与余额不变；运营卡与报价详情只读，不请求外部行情。实际一致。
- 证据 / 订单：`browser_results.json`、`a03_a04_a06_a07_overview.png`、`a03_detail_quote.png`、`a03_manual_blocked.png`，订单数 3 → 3。
- 缺陷 / 阻塞：无。

### A04 / PASS
- 复现 / 固定数据：冻结时钟，10 U 到期后 60 秒和 300 秒观察；先注入结算请求超时，再恢复行情并在到期前放一笔候选成交。
- 预期 / 实际：60 秒提示、300 秒高亮；失败时 open、占用 10 U，含失败原因/次数/下次尝试；恢复后按原到期点取首笔合格成交，只入账一次。实际一致。
- 证据 / 订单：`backend_a01_a10_results.json` A04；`a04_overdue_orders.png`。
- 缺陷 / 阻塞：无。

### A05 / PASS
- 复现 / 固定数据：旧现货单与新 U 本位单同标的，分别给出不同结算成交价，并放入到期前候选成交。
- 预期 / 实际：现货单按 `get_aggregate_trades`、合约单按 `futures_aggregate_trades` 结算；到期前候选被忽略；两次请求的市场、标的、到期点均正确。实际一致。
- 证据 / 订单：`backend_a01_a10_results.json` A05，含市场调用明细和两笔订单结算价。
- 缺陷 / 阻塞：自测发现首笔成交选择缺陷，已修复并回归。

### A06 / PASS
- 复现 / 固定数据：UTC 前一日 23:59:59.999 开仓，次日 00:10 结算；含手动单和前一日到期未结算单。
- 预期 / 实际：开仓归上一日、结算收益归下一日；手动单只影响共用资金与积压。浏览器点击已结算/待结算，请求分别为 `time_field=settled` 与 `overdue_only=true`，窗口为 UTC 日起点到采样时刻，页面时间北京时间。实际一致。
- 证据 / 订单：`a06_settled_drilldown.png`、`a06_overdue_drilldown.png`、`browser_results.json` 请求记录；后端 `backend_a01_a10_results.json` A06。
- 缺陷 / 阻塞：自测发现 UTC 边界排除问题，已修复并回归。

### A07 / PASS
- 复现 / 固定数据：BTC 2 观望、1 开仓、2 拦截、1 采集失败；ETH 无有效决策。
- 预期 / 实际：BTC 为 2 / 3 / 1 / 2 / 1；ETH 全 0 且显示真实新鲜度。逐个点击观望、方向、开仓、拦截、失败，明细总数 2 / 3 / 1 / 2，失败入口打开诊断。实际一致。
- 证据 / 订单：`a07_hold_drilldown.png`、`a07_directional_drilldown.png`、`a07_opened_drilldown.png`、`a07_blocked_drilldown.png`、`a07_failed_diagnosis.png`。
- 缺陷 / 阻塞：无。

### A08 / PASS
- 复现 / 固定数据：预置连亏暂停和连亏重置点 7/123；浏览器修改 BTC 每笔为 12 U，点“仅保存配置”，再点“恢复策略”并确认。
- 预期 / 实际：保存请求不触发恢复，暂停状态与重置点保持原值；显式恢复后 paused 为空；保存和恢复各留一条审计。实际一致。
- 证据 / 订单：`a08_save_only.png`、`a08_resume.png`、`browser_results.json` PUT/POST 请求与响应、`backend_a01_a10_results.json` A08 审计。
- 缺陷 / 阻塞：无。

### A09 / PASS
- 复现 / 固定数据：两个独立账本变体：① 到期未结算单；② 当日已亏损 -40 U 且日止损 30 U。
- 预期 / 实际：① 后端复核后 409，页面显示“存在到期未结算订单”；② 返回 `resume_blocked=daily_loss_limit`，页面保持暂停并显示“已达每日止损”。两次均留审计。实际一致。
- 证据 / 订单：`a09_reserve_overdue.png`、`a09_reserve_daily_loss.png`、`browser_results.json`、`backend_a01_a10_results.json` A09。
- 缺陷 / 阻塞：无。

### A10 / PASS
- 复现 / 固定数据：退出登录、非法筛选、Ollama 指向不可达地址；账本异常用受控异常模拟；成功快照后再查询失败。
- 预期 / 实际：未登录 401，非法筛选 422；模型离线时运营与订单仍可查；账本失败固定提示不泄露路径或凭据；退出后本地登录态清除且接口 401。实际一致。
- 证据 / 订单：`browser_results.json` 的 401/422 记录、`backend_a01_a10_results.json` A10、`a10_uvicorn.log`。
- 缺陷 / 阻塞：无。

### A11 / BLOCKED
- 复现 / 固定数据：按要求尝试 U 本位主网最近成交与聚合成交端点，计划保持原 600000ms 到期点跑完整十分钟 BTCUSDT 本地模拟单。
- 预期 / 实际：预期同源闭环 200 并留存开仓/结算/余额对账；实际 `time`、`recentTrades`、`aggTrades` 三个端点均 ReadTimeout（10s），未开仓、未加速到期、未跨市场兜底。
- 证据 / 订单：`a11_market_probe.json`；同步文件 `docs/BINANCE_EVENT_OPERATIONS_A11_EVIDENCE.json`。该证据只证明探测与阻塞，**不证明闭环通过**。
- 缺陷 / 阻塞：外部行情依赖阻塞。补测负责人：行情与结算负责人。补测方式：在可访问 `fapi.binance.com` 的环境重复 A11，保持原到期点等待结算任务正常执行，采集订单 ID、开仓/结算价与时间、余额前后值及同源行情请求。

## 4. 迁移与回退演练

- 脱敏副本：`docs/acceptance_evidence/2026-12-10-self-acceptance/migration_rollback.json`。
- 升级前：基线订单 #1，状态 win、价格来源 usdm_futures、到期 1799999400000、结算行情时间 1799999401000、净盈亏 8.00，账面 508.00。
- 新版本连续启动两次：存量订单/余额不变，新增表 `event_market_quotes`、`event_settlement_attempts` 存在。
- 新增订单 #2（open、usdm_futures、600000ms 到期）后用 HEAD 基线代码演练回退：旧版可见 #1 与 #2，新增额外表被忽略，账户可用余额 498.00、占用 10.00。结论：新增订单保留，演练 PASS。
- 原运行账本 SHA-256 前后相同，未参与演练。

## 5. 交付与独立验收

- 自测结论：A01–A10 及相关回归、迁移回退、浏览器路径全部通过；A11 有明确外部行情 BLOCKED 证据。
- 按 Spec 第 5 节，当前可提请**隔离功能独立验收**；A11 保留待验证，完整同源闭环仍未通过。
- 候选版本保持未提交、未推送；独立验收接手同一候选版本和脱敏样本。验收明确通过后再按既有安排提交推送。
- 主要证据：`backend_a01_a10_results.json`、`browser_results.json`、`a11_market_probe.json`、`migration_rollback.json`、`final_regression.log`、`candidate_version.json` 及 16 张事件合约区域截图。
