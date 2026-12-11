# BN-PERP-01 第二轮整改复提交接单

2026-12-11 · 候选基线 `main 35cbfa56b5ecf8b7d947679b85835782ff626cda`（HEAD 未变）· 对应 [F06–F09 复验清单](./BN_PERP_01_SECOND_REWORK_HANDOFF.md) 与 [独立复验记录](./BN_PERP_01_REWORK_INDEPENDENT_ACCEPTANCE.md) · [实施 Spec](../BINANCE_BTC_PERPETUAL_RESEARCH_SPEC.md)

候选**全部留在本地工作区，未提交、未推送**。上一候选证据保留在 `prev_round2/`，本轮隔离复跑在 `second_rework_tmp/`。

## 复提内容

| 编号 | 交付结果 | 请重点复验 |
| --- | --- | --- |
| F06 | M15 确认只读取已收盘 H1；01:45 UTC 原空单的未收盘 H1 方向被移除，整点与非整点截断一致 | 用 2026-06-01 01:45 原单核对 bias=-1→0、信号消失；截断未来行情后同信号决策一致 |
| F07 | 低频趋势最长持仓改为 Spec 的 24 小时（288 根 M5 实际时长） | 4h / 24h 前一根 / 24h 边界合成仓位；旧 66 笔 4h 超时 → 新 2 笔均为 24.0h |
| F08 | 波动标签取入场时最近已收盘 M15，逐笔给出 `volatility_label_ms` | 旧 24 笔快攻 + 2 笔布林带用未收盘 M15 → 本轮 0 笔；分行情已重算 |
| F09 | 滑点按真实成交参考价归因；持仓权益含已发生资金费与入场手续费、预估退出费，不重复扣减 | 935 笔净盈亏/费用/滑点/资金费误差为 0；固定价格与跳空样本；回撤由权益序列重算 |

前期 F01–F05（成本、资金费取价、策略基线、KDJ 当根交叉、逐点回撤、空目录复跑）随本轮全量回归再次通过。R08 继续 `NOT_RUN`。

## 复跑命令（工作目录 `E:\code\python\lh_demo_platform`）

```bash
python backend/perp_research_cli.py all
python backend/perp_research_cli.py all --out-dir docs/perp_research/second_rework_tmp
cd backend && python -m unittest tests.test_perp_research -v
cd backend && python -m unittest discover -s tests -p "test_*.py"
```

第一条从当前空输出目录重跑探索期与留出期，选型由本轮探索冻结后驱动留出期；第二条在另一个空目录验证隔离复跑。两次运行的 `trades.csv`、`equity.csv` 与两张 PNG 逐字节一致，JSON/Markdown 仅生成时间不同。`fetch` 仅在需要重建冻结数据时执行，本轮未使用。

自测 **21/21 OK**、后端全量 **140/140 OK**、`py_compile` OK。

## 留出期结果与材料

| 策略 | 笔数 | 基础净收益 | 压力净收益 | 最大回撤 | Demo |
| --- | ---: | ---: | ---: | ---: | --- |
| 低频趋势 | 445 | -202.31 U | -253.71 U | 42.38% | 未通过 |
| 布林带 | 2 | -3.53 U | 0.00 U | 0.71% | 未通过 |
| 永续快攻 | 34 | -3.87 U | -11.84 U | 2.84% | 未通过 |

三条均未达门槛，据实交付。新候选哈希清单见 `candidate_version.json`（哈希已复核一致）；F06–F09 机器可读证据见 `F06_F09_REGRESSION.json`；自测见 `SELF_TEST_RESULTS.json`；逐笔与权益、图表、分行情/双窗/KDJ/规则敏感性见 `output/`；说明与转发话术见 `BN_PERP_01_SECOND_REWORK_DELIVERY.md`。
