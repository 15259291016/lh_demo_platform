# BN-PERP-02｜二次复提对接单（独立复验退回两项整改）

基线：BN-PERP-01 已验收归档 `11f5eac`｜冻结官方行情、500 USDT、1 倍敞口，策略参数与成本配置未改动｜留出期 2026-06-01 至 2026-12-01｜R08 `NOT_RUN`
状态：候选留本地，**未提交、未推送**；本地 HEAD 仍为 `11f5eac`。本次只处理退回的两项整改，不涉及策略逻辑、参数或冻结数据变更。

## 一、本次复提改了什么

| 退回项 | 修复口径 | 落地文件 |
| --- | --- | --- |
| ① 分组归因按成本场景拆开 | `attribution_rows()` 分组键改为（策略、场景、维度、组名），不再取组内首笔的场景标签；每维按场景合计对回该场景逐笔总账 | `attribution_groups.csv`、`scenario_reconciliation.json` |
| ② 双月窗口按实际退出时点归属 | 新增 `window_of_exit()`，逐笔 window、窗口收益与跨窗持仓统一用 `exit_event_ms`（半开区间 `[start,end)`）；全期末 `end_of_window` 显式归最后窗口 | `window_boundary_check.json`、`RECONCILIATION.json`、`trades.csv` |

**① 关键对账**：复验点名的快攻空单由旧版混合 29 笔更正为 **base 22 / stress 7**；低频空单 base 243 / stress 243。`scenario_reconciliation.json` 对 30 个（策略、场景、维度）组合逐字段核对笔数、毛盈亏、手续费、执行损耗、资金费、净盈亏，**30/30 全对平**；布林带压力零成交无分组，合计为 0 与总账一致，样本不足已标注。

**② 关键对账**：合成用例中退出事件 `2026-08-01T00:00:00Z` 恰落双月边界——`close_ms`（07-31 23:55）归旧窗，`exit_event_ms` 归新窗（08-01~10-01），同刻资金费 -0.00124 U 先结，该笔只在唯一窗口计一次；全期末强平 `end_of_window` 归最后窗口 `2026-10-01~2026-12-01`。冻结数据有 22 笔 `close_ms≠exit_event_ms`（均 5 分钟差、无一跨双月边界），**门槛数字不因口径修正变化**。

## 二、结果（留出期，与上次一致）

| 策略 | 笔数（基础/压力） | 基础净收益 | 压力净收益 | Demo |
| --- | ---: | ---: | ---: | --- |
| 低频趋势 | 445 / 445 | -202.31 U | -253.70 U | 未通过 |
| 布林带回归 | 2 / 0 | -3.53 U | 0.00 U | 未通过（证据不足） |
| 永续快攻 | 34 / 9 | -3.89 U | -11.84 U | 未通过（压力证据不足） |

三条均未达 Demo 门槛；归因结论不变：快攻基础毛利 +13.08 U 被手续费 12.13 U + 滑点 4.85 U 吃光，布林带卡在信号少与盈亏比门槛，低频趋势三窗口持续亏损。R08 保持 `NOT_RUN`。

## 三、验证证据

- 针对性自测 **31/31 OK**（A01–A06 + 复提 C1–C4）、后端全量 **150/150 OK**、`py_compile` OK；935 笔逐笔净盈亏恒等式最大误差 0。
- 第二次空目录复跑 `perp02_recheck_tmp`：逐笔、成本、权益、分组、漏斗、对账 JSON 与两张图**逐字节一致**；summary.json / variant_selection.json / report.md / RECONCILIATION.json / BN_PERP_02_EVIDENCE.json 仅生成时间不同。
- 冻结 CSV 5/5、源数据包 59/59 哈希一致；BN-PERP-01 归档产物未改写。

## 四、复跑命令

```
python backend/perp_research_cli.py all --out-dir docs/perp_research/output_perp02
cd backend && python -m unittest tests.test_perp_research -v
cd backend && python -m unittest discover -s tests -p "test_*.py"
python -m py_compile backend/perp_research_engine.py backend/perp_research_cli.py backend/tests/test_perp_research.py
```

冻结数据与策略参数未改，无需 `fetch`。

## 五、材料索引

- 对接/复提：本文件、`BN_PERP_02_SUBMISSION.md`、`BN_PERP_02_CONCLUSION.md`、`BN_PERP_02_LEADER_BRIEF.md`
- 两项整改证据：`output_perp02/scenario_reconciliation.json`、`output_perp02/window_boundary_check.json`、`output_perp02/RECONCILIATION.json`
- 逐笔与分组：`output_perp02/cost_detail.csv`（935 行）、`attribution_groups.csv`、`trades.csv`、`equity.csv`
- 归因与报告：`output_perp02/BN_PERP_02_EVIDENCE.json`、`result_diff.json`、`bollinger_funnel.json`、`report.md` 及两张图
- 自测与版本：`BN_PERP_02_SELF_TEST_RESULTS.json`（含 C1–C4）、`BN_PERP_02_CANDIDATE_VERSION.json`（候选哈希清单）

## 六、需组长确认

1. 两项整改口径（分组按场景隔离、窗口按 `exit_event_ms`）是否满足复验要求；
2. 复验通过后另行安排提交推送——当前候选仍留本地，不提前入库；
3. R08 维持 `NOT_RUN`，本轮不形成调参或 Demo 决策依据。
