# BN-PERP-01 第二轮整改复提（F06–F09）

2026-12-11 · 基线 `main 35cbfa56b5ecf8b7d947679b85835782ff626cda`（HEAD 未变，候选全部留在本地工作区，未提交、未推送）· 对应独立复验 [F06–F09 清单](./BN_PERP_01_SECOND_REWORK_HANDOFF.md) 与 [复验记录](./BN_PERP_01_REWORK_INDEPENDENT_ACCEPTANCE.md)。

本轮用**同一份冻结官方数据**从空输出目录重跑探索期与留出期，选型由本轮探索冻结后驱动留出期。上一候选证据已复制到 `docs/perp_research/prev_round2/` 供对照。

## 1. 整改结果与边界用例

| 编号 | 改动 | 边界用例与结果 |
| --- | --- | --- |
| F06 · H1 前视 | `signals_lowfreq` 的 H1 索引改为 `bisect_right(times1h, m15_close - 3_600_000)`，只纳入收盘时间不晚于 M15 确认时刻的 H1；信号记录 `h1_closed_through_ms` | 原 2026-06-01T01:45Z 空单：旧口径 bias=-1（用 01:00–02:00 未收盘 H1），收盘 H1 口径 bias=0，信号移除。非整点 01:45 与整点 02:00 分别做截断历史/完整历史回算，方向与决策一致。留出期方向匹配信号 807 → 749，方向差异 58 条 |
| F07 · 24 小时持仓 | 配置改为 `lowfreq_trend.max_hold_hours=24`，派生 `max_bars=288` 根 M5；退出按实际持仓时长判定，逐笔新增 `close_bar_end_ms` | 合成仓位覆盖 4h、24h 前一根、24h 边界：4h 与 23h55m 均不超时，24h 边界 `reason=timeout`。旧候选 66 笔 4h 超时，新候选 2 笔超时且均为 24.0h，无小于 24h 的超时 |
| F08 · 波动标签时点 | 标签取入场时最近已收盘 M15：`(fill_ms - 900_000) // 900_000 * 900_000`，逐笔输出 `volatility_label_ms` / `volatility_label_utc`；分行情指标据此重算 | 覆盖 M15 区间内与收盘边界；修改未收盘 K 线的后续标签不改变已发生入场。旧口径基础场景 24 笔快攻 + 2 笔布林带使用未收盘 M15，本轮 0 笔；标签值实际变化 3 笔 |
| F09 · 权益与滑点归因 | 执行损耗按真实模拟成交参考价（入场下一根 M5 开盘、出场原始参考价）归因；持仓权益从含滑点入场价出发，计入已发生入场手续费与已过账资金费、预估退出手续费；移除重复扣减 | 固定价格样本验证估值、资金费过账和平仓衔接；跳空样本验证成交价差与滑点明细对平。935 笔逐笔净盈亏/费用拆分/滑点/资金费最大绝对误差均为 0；权益序列回撤与 `summary.json` 对平 |

上轮 F01–F05 的成本、资金费代理取价、KDJ 当根交叉、显式选型和空目录复跑已随本轮全量回归再次通过。详细机器可读证据见 `F06_F09_REGRESSION.json`，自测清单见 `SELF_TEST_RESULTS.json`。

## 2. 留出期结果（基础 / 压力，500 USDT 起）

| 策略 | 笔数 | 基础净收益 | 压力净收益 | 最大回撤 | 去最佳两笔 | Demo 门槛 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 低频趋势 | 445 | -202.31 USDT | -253.71 USDT | 42.38% | -209.34 | 未通过 |
| 布林带回归 | 2 | -3.53 USDT | 0.00 USDT | 0.71% | 0.00 | 未通过 |
| 永续快攻 | 34 | -3.87 USDT | -11.84 USDT | 2.84% | -10.95 | 未通过 |

三条策略均未达到 Demo 入围门槛，R08 继续 `NOT_RUN`。与上一候选相比，低频趋势由 500 笔 -208.03 USDT 变为 445 笔 -202.31 USDT：F06 移除前视信号，F07 把持仓窗口从 4 小时延长到 24 小时后占用仓位更久，进一步改变后续入场机会；布林带与快攻的笔数和净收益不变，仅 F08 的标签归属和 F09 的归因字段按新口径重算。

分行情、双月窗口、KDJ 对照、规则敏感性和逐笔成本详见 [新版报告](./output/report.md) 与 `output/summary.json`。

## 3. 复跑命令（工作目录 `E:\code\python\lh_demo_platform`）

```bash
python backend/perp_research_cli.py fetch
python backend/perp_research_cli.py all
python backend/perp_research_cli.py all --out-dir docs/perp_research/second_rework_tmp
cd backend && python -m unittest tests.test_perp_research -v
cd backend && python -m unittest discover -s tests -p "test_*.py"
python -m py_compile backend/perp_research_data.py backend/perp_research_engine.py backend/perp_research_cli.py backend/tests/test_perp_research.py
```

第一条 `fetch` 只在需要重建冻结数据时执行；本轮复跑直接使用现有冻结包。第二条从当前**空输出目录**重跑探索期与留出期；第三条在另一个空目录做隔离复跑。两条 `all` 的 `trades.csv`、`equity.csv` 和两张 PNG 逐字节一致，`summary.json`、`variant_selection.json`、`report.md` 仅生成时间不同。

针对性自测 **21/21 OK**，后端全量 **140/140 OK**，`py_compile` OK。

## 4. 候选与材料

- 新候选哈希清单与 Git 状态：`candidate_version.json`（27 个文件，HEAD 仍为 `35cbfa5`）；上一候选：`prev_round2/candidate_version.json`。
- 逐笔与权益：`output/trades.csv`（935 行，基础+压力）、`output/equity.csv`；图表：`output/equity_drawdown.png`、`output/cost_breakdown.png`。
- 证据：`F06_F09_REGRESSION.json`、`SELF_TEST_RESULTS.json`；证据生成脚本 `rework_tmp/verify_second_rework.py`、诊断脚本 `rework_tmp/diagnose_f06.py`。
- 配置与数据：`research_config.json`、`data/manifest.json`、`data/*.csv`（未改动，与上一候选同一份冻结包）。
- 报告：`output/report.md`；旧候选结果保留在 `prev_round2/`。

## 5. 可直接转发

> BN-PERP-01 第二轮整改已完成独立复跑。F06 用已收盘 H1 重算趋势，01:45 UTC 原空单确认移除；F07 把低频趋势持仓时限改为 24 小时；F08 波动标签改用入场时最近已收盘的 M15；F09 滑点归因改用真实成交参考价，持仓权益与逐笔费用均已对平。
>
> 本轮用同一份冻结数据从空目录重跑，935 笔净盈亏与费用拆分误差为 0，21/21 针对性自测和 140/140 后端回归通过。三条策略均未达到 Demo 门槛，R08 记 NOT_RUN。新候选哈希、复跑命令、F06–F09 证据和新版报告见第二轮复提文档，候选留在本地，待独立复验通过后再安排提交推送。
