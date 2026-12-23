# Exness 护栏切换后三项任务 · 回交记录

- 回交时间：2026-12-11 17:50（GMT+8）
- 任务来源：`docs/EXNESS_POST_GUARD_CUTOVER_HANDOFF.md`（E-POST-01 / 02 / 03）
- 总状态：**三项均完成**；问题 3 按约定另单跟踪，未改。

---

## E-POST-01 · 固化已验收候选

```text
任务编号：E-POST-01
候选 commit / 工作区状态：7bf7fb7969bdeb011c8dbc203fd3f9e101f98de9；本地 main 领先 origin/main 1 个提交，未 push；源码工作区干净
改动文件与关键 diff：6 个源码文件（+388/-35）
  strategies/common/recovery.py            +184/-…  HARD_REJECT_RETCODES / note_order_terminal / LogRateLimiter(60s) / 信号指纹冷却
  strategies/gold_trade/gold_trade.py       +37     开仓入口 10019 分流
  strategies/gold_trade/gold_trade_guard.py +90     分流 + 信号去重 + 日志限频
  strategies/gold_trade/gold_score_gate.py  +37     开仓入口 10019 分流
  strategies/gold_trade/gold_box_hedge.py   +38     开仓入口 10019 分流
  strategies/gold_trade/gold_donchian.py    +37     开仓入口 10019 分流
测试命令 / 返回码 / 证据：
  py_compile 6 文件 → 0；ex_10019_fix_selftest.py → 14 PASS/0 FAIL；
  guard_loop_repeat_selftest.py --phase after → PASS(6 轮仅 1 次请求)；git diff --check → 无错误
  证据 acceptance_evidence/20261211T024202Z/
切换窗口 / 旧 PID / 新 PID：不适用（仅提交代码）
账户、行情、心跳、pending、持仓、活动委托、当日锁：不适用（未动运行状态）
日志归档与回退结果：不适用；回退 = git revert 7bf7fb7
未完成项 / 阻塞 / 下一步：无。未 push（未获授权）；runtime 的 3 个 momentum 文件与未跟踪文档证据均未提交
```

提交说明关联了本任务与 `docs/EXNESS_10019_GUARD_CUTOVER.md`。提交前确认只暂存 6 个源码文件，runtime/文档/证据零混入。

## E-POST-02 · 其余四支策略切换

```text
任务编号：E-POST-02
候选 commit / 工作区状态：7bf7fb7（四支均切到该候选）；源码工作区干净
改动文件与关键 diff：无源码改动；仅运行进程切换
测试命令 / 返回码 / 证据：每支 strategy_snapshot.py <name> pre/post；证据 acceptance_evidence/20261211T024202Z/guard_cutover/

切换窗口 / 旧 PID / 新 PID（GMT+8）：
  gold_trade        17:26:22  20544 → 23728
  gold_box_hedge    17:27:24  16916 → 21512
  gold_donchian     17:36:27  4016  → 1668
  gold_score_gate   17:37:09  2124  → 22044
  （护栏首批已于 14:26:06 切换，PID 6316 → 19348）

账户、行情、心跳、pending、持仓、活动委托、当日锁：
  账户：五支均 ***0373 / Exness-MT5Trial5 / demo，account_matches=true
  行情：五支均 connected，XAUUSDm 信号正常扫描
  心跳：每支切换后连续两次更新（如 gold_trade 17:26:32→17:26:37），stale=false
  pending：五支均空
  持仓：gold_trade 0→0；gold_box_hedge 2 笔在启动瞬间经 BOX-breakout 反手平仓（见下）；
        gold_donchian 1 笔(3124601164)前后一致；gold_score_gate 0→0
  活动委托：各支切换前后均 0
  当日锁：status 文件里 box_hedge/donchian/score_gate 原显示 locked=true 但 at=2026-12-10（跨日陈旧），
        今日权威口径 /api/exness/risk/daily 均 locked=false；切换后新进程如实发布 locked=false（跨日自动失效，
        经用户确认按此口径）；gold_trade/护栏原本未锁

日志归档与回退结果：本次四支日志均 <6MB，未超 100MB，无需归档（仅护栏首批 4.37GB 事故日志已单独归档）；
  回退=用 c5097c0 对应源码重启对应策略；本次无回退
未完成项 / 阻塞 / 下一步：无。一个需知会事项见下「现象说明」
```

**现象说明（gold_box_hedge）**：新进程 17:27:24 启动瞬间，先"已接管对冲 BUY=3122419429 / SELL=3122419462"，随即触发 `BOX-breakout-BUY/SELL` 突破信号把两笔平掉（+229.47 / −230.67，净 −1.20 USD），日志 89141–89150 行。stop 用进程 kill 不触发平仓，这是策略启动后首波行情的正常突破反手，已进冷却；经用户确认认定为可解释变化并继续切换。当前五支策略全部 running/connected。

## E-POST-03 · 问题 2 健康探测品种错配

```text
任务编号：E-POST-03
候选 commit / 工作区状态：改动的 backend/exness_service.py 未提交（工作区 M），未纳入 7bf7fb7
改动文件与关键 diff：
  backend/exness_service.py：新增 strategy_probe_symbol()，健康探测默认品种不再取顶层 EXNESS.symbol(EURUSDm)，
    改为按策略节 EXNESS_* 的 symbol 取实际交易品种（当前解析为 XAUUSDm，source=strategy_sections）；
    优先级：EXNESS.health_probe_symbol 显式覆盖 > 策略节品种众数 > 顶层兜底；
    probe_market() 默认用该品种，显式 symbol 仍优先(source=caller)，返回新增 symbol_source 字段。
  setting.example.json：未改（探测逻辑自动取策略品种，无需新增配置项，避免无用配置）
  前端 / 手动下单 symbol 传参：未改（看板徽标只读 detail.market.readable）

测试命令 / 返回码 / 证据：
  py_compile exness_service.py / mt5_health.py / main.py → 0
  problem2_market_symbol_selftest.py → 4 PASS/0 FAIL（S1 XAUUSDm 可读；S2 XAUUSDm 不可读；
    S3 账户在线但行情不可读→health=connected 但 detail.market.readable=false/symbol=XAUUSDm/闸门 DATA_UNAVAILABLE，
    EURUSDm 恒可读也不能掩盖；S4 显式品种优先）
  regression_market_unavailable.py（R1-R4）→ 4 PASS/0 FAIL，无回归
  证据 acceptance_evidence/20261211T024202Z/problem2_market_symbol/、.../regression_rerun/
切换窗口 / 旧 PID / 新 PID：不适用（代码改动，未重启后端）
账户、行情、心跳、pending、持仓、活动委托、当日锁：未动
日志归档与回退结果：不适用；回退 = 撤销 backend/exness_service.py 未提交改动
未完成项 / 阻塞 / 下一步：需另行窗口重启后端使改动生效。当前后端仍加载旧代码，health 探测仍显示 EURUSDm
  （实测 detail.market.symbol=EURUSDm, source 无），红线要求未经窗口确认不重启主服务，故本轮未重启。
```

---

## 汇总与下一步

| 项 | 状态 | 关键产物 |
|---|---|---|
| E-POST-01 | 完成 | commit `7bf7fb7`（未 push） |
| E-POST-02 | 完成 | 四策略逐支切换，五策略现全部 running/connected 于 `7bf7fb7` |
| E-POST-03 | 代码完成，**待窗口重启后端生效** | `backend/exness_service.py` 改动 + 4/4 替身验证 |

**待用户决定的两件事**：
1. 是否 push commit `7bf7fb7` 到 origin/main（当前领先 1 个提交，未授权不推送）。
2. 问题 2 后端改动需重启主服务（8000）才能生效，请指定窗口；重启后 health 应从 EURUSDm 变为 XAUUSDm（`source=strategy_sections`），需重新核对。

**未动**：问题 3（持仓服务器端 SL/TP）另单；主 MT5、用户持仓、当日锁文件均未手工改动；未清 pending；未下测试单。
