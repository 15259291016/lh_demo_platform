# BN-PERP-02 复提单

基线：BN-PERP-01 归档 `11f5eac`｜候选留本地，未提交未推送｜R08 `NOT_RUN`
独立复验退回两项整改已修完：① 分组按成本场景拆开；② 窗口按实际退出时点归属。冻结行情、500 USDT、原参数与成本配置均未改动。

## 复提整改内容

| 项 | 交付 | 通过标准落地 |
| --- | --- | --- |
| 1 分组场景隔离 | `output_perp02/attribution_groups.csv`、`output_perp02/scenario_reconciliation.json` | 按 (策略, 场景, 维度, 组名) 汇总；30 个 (策略,场景,维度) 组合的笔数/毛盈亏/费用/净盈亏逐字段对回该场景逐笔总账 |
| 2 窗口退出归属 | `output_perp02/window_boundary_check.json`、`RECONCILIATION.json` | 逐笔 window、窗口收益、跨窗持仓统一用 `exit_event_ms`；双月边界超时退出+同刻资金费与全期末强平合成用例通过 |

**复提1 关键对账**：快攻 SHORT 由旧版混合的 29 笔拆为 **base 22 / stress 7**；低频 SHORT 拆为 base 243 / stress 243。每个维度按场景合计回到该场景总账（30/30 组全对平，bollinger/stress 零成交无分组、合计为 0 与总账一致）。

**复提2 关键对账**：合成用例中退出事件 `2026-08-01T00:00:00Z` 恰落双月边界，`close_ms`（07-31 23:55）归旧窗、`exit_event_ms` 归新窗（08-01~10-01）；同刻资金费先结 -0.00124 U；该笔只在唯一窗口计一次。全期末强平 `end_of_window` 归属最后窗口 `2026-10-01~2026-12-01`，仅计一次。冻结数据里 22 笔 `close_ms≠exit_event_ms`（均 5 分钟差、无跨双月边界），故门槛数字不变。

## 完整交付内容

1. 复提整改：`output_perp02/scenario_reconciliation.json`、`window_boundary_check.json`、`RECONCILIATION.json`
2. 修复与逐笔证据：`output_perp02/BN_PERP_02_EVIDENCE.json`、`result_diff.json`
3. 一页结论：`BN_PERP_02_CONCLUSION.md`
4. 逐笔成本明细：`output_perp02/cost_detail.csv`（935 行，含恒等式误差列）
5. 分组统计：`output_perp02/attribution_groups.csv`（按策略+场景隔离，行情/方向/退出原因/双月窗口/组合维度）
6. 布林带漏斗：`output_perp02/bollinger_funnel.json`（冻结选型 + KDJ 对照）
7. 报告与图表：`output_perp02/report.md`、`equity_drawdown.png`、`cost_breakdown.png`
8. 完整回放：`output_perp02/trades.csv`、`equity.csv`、`summary.json`、`variant_selection.json`
9. 自测与版本：`BN_PERP_02_SELF_TEST_RESULTS.json`（含 C1–C4 复提用例）、`BN_PERP_02_CANDIDATE_VERSION.json`

## 复跑命令

```
python backend/perp_research_cli.py all --out-dir docs/perp_research/output_perp02
cd backend && python -m unittest tests.test_perp_research -v
cd backend && python -m unittest discover -s tests -p "test_*.py"
python -m py_compile backend/perp_research_engine.py backend/perp_research_cli.py backend/tests/test_perp_research.py
```

冻结数据与策略参数未改动，无需 `fetch`。空目录复跑已用 `docs/perp_research/perp02_recheck_tmp` 验证：逐笔、成本、权益、分组、漏斗、对账 JSON 与两张图逐字节一致；summary.json/variant_selection.json/report.md/RECONCILIATION.json/BN_PERP_02_EVIDENCE.json 仅生成时间不同。

## 结果（未变）

| 策略 | 笔数（基础/压力） | 基础净收益 | 压力净收益 | Demo |
| --- | ---: | ---: | ---: | --- |
| 低频趋势 | 445 / 445 | -202.31 U | -253.70 U | 未通过 |
| 布林带回归 | 2 / 0 | -3.53 U | 0.00 U | 未通过（证据不足） |
| 永续快攻 | 34 / 9 | -3.89 U | -11.84 U | 未通过（压力证据不足） |

三条均未达 Demo 门槛；R08 保持 `NOT_RUN`。

## 验证

针对性自测 **31/31 OK**（原 27 + 复提 C1–C4）、后端全量 **150/150 OK**、`py_compile` OK；935 笔逐笔恒等式最大误差 0。

## 未解决事项

无工程阻塞。快攻基础毛利为正但成本倒挂、收益集中首个窗口，仅形成需隔离新数据验证的研究假设；本轮不支持调参或 Demo 决策。F10/F11 与本次两项复提整改均已修完，不再列为后续项。
