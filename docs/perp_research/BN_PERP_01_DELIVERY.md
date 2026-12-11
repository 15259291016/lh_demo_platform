# BN-PERP-01 离线研究交付说明

版本 v1.0 · 2026-12-10 · 状态：待项目方 Codex 独立复验  
对应 Spec：`docs/BINANCE_BTC_PERPETUAL_RESEARCH_SPEC.md` v1.0

## 1. 交付范围

本轮完成 01A 数据与成本、01B 策略与研究报告、R01–R07 隔离自测。R08 二期 Demo 按需求负责人确认记 `NOT_RUN`。业务代码留在本地，未提交、未推送。

三条策略均未达到 Demo 入围门槛，因此按 Spec 以同样格式交付结论和亏损原因，不安排 Demo 前向验证。

## 2. 候选版本

候选清单：`docs/perp_research/candidate_version.json`  
Git 基线：`main` HEAD `35cbfa56b5ecf8b7d947679b85835782ff626cda`  
范围：HEAD + 未跟踪候选文件；未提交、未推送。核心新增文件：

- `backend/perp_research_data.py`：官方历史包下载、冻结、校验、manifest。
- `backend/perp_research_engine.py`：仓位、成本、资金费、回放、信号、指标。
- `backend/perp_research_cli.py`：探索、留出、图表、报告命令。
- `backend/tests/test_perp_research.py`：R01–R08 自测。
- `docs/perp_research/research_config.json`：冻结配置。
- `docs/perp_research/data/`：冻结数据和 `manifest.json`。
- `docs/perp_research/output/`：逐笔、权益、图表、汇总、报告。
- `docs/perp_research/SELF_TEST_RESULTS.json`：自测结果。

## 3. 数据与规则口径

### 3.1 数据源

来源：`data.binance.vision` BTCUSDT U 本位永续官方历史包。覆盖预热期 2025-05-01 至研究截止 2026-12-01（不含），其中研究期 2025-06-01 至 2026-12-01（不含），共 18 个完整 UTC 自然月。

冻结结果：

- 成交 K 线：166,752 根 M5。
- 标记价格 K 线：166,752 根 M5。
- 资金费：1,737 条。
- 聚合：55,584 根 M15，13,896 根 H1。
- 重复记录：0。
- 最终缺口：成交与标记价格均为空。

月包缺口：2026-06-29 标记价格 K 线整日缺失，已用官方每日包补齐。补丁来源、哈希、时间均在 `docs/perp_research/data/manifest.json` 记录；探活证据 `docs/acceptance_evidence/bn_perp_01/official_package_probe_20261210.txt`。

资金费档案没有结算时点精确标记价。取价方法：使用不晚于对齐后资金费时间戳的最近一根 M5 标记价格收盘价作为代理。误差会影响资金费归因和临界盈亏单的净收益，不影响价格信号；manifest 中已记录方法与最大锚定滞后。

REST 超时作为接入问题单独记录，不作为离线回测阻塞。若行情与结算负责人提供可访问环境，再按同一候选补拉 REST 证据。

### 3.2 交易规则

`exchangeInfo` 不可达，按需求负责人确认使用显式研究配置：

- 数量步长：0.001 BTC。
- 最小数量：0.001 BTC。
- 最小名义金额：5 USDT。
- 风险预算：入场权益 0.5%。
- 敞口上限：1 倍，并预留双边费用。
- 初始权益：每个策略独立 500 USDT。
- 成本：基础每边手续费 5 bps + 执行损耗 2 bps；压力每边 7.5 bps + 4 bps。
- 资金费：持仓跨越结算点时计入；开平仓同刻按资金费先于成交处理。

规则敏感性已跑：将步长改为 0.01、最小数量 0.01、最小名义 10 USDT 后，策略排名发生变化，因此相关结论在 `summary.json.rule_sensitivity` 标记为待复核。三条策略的基础与压力门槛结论均为未通过，排名变化不改变“无候选入围”的结论。

## 4. 复跑命令

在 `E:\code\python\lh_demo_platform` 下执行：

```bat
set PY=C:\Users\Administrator\.conda\envs\lh-demo-0.1\python.exe
%PY% backend/perp_research_cli.py fetch
%PY% backend/perp_research_cli.py all
cd backend
%PY% -m unittest tests.test_perp_research -v
```

分步命令：

```bat
%PY% backend/perp_research_cli.py explore
%PY% backend/perp_research_cli.py research
```

`explore` 在读取留出结果前冻结布林带变体，选择结果写入 `docs/perp_research/output/variant_selection.json`。本轮选择 `noregime_nokdj`（探索期样本最多、单笔期望相对最高，但整体仍为负）。

## 5. 留出期结果与结论

留出期：2026-06-01 至 2026-12-01，三个连续双月窗口。基础成本结果：

| 策略 | 笔数 | 净收益 | 压力净收益 | 最大回撤 | 去掉最佳两笔 | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 低频趋势 | 646 | -316.99 | -388.44 | 64.26% | -325.40 | 未入围 |
| 布林带回归（选定变体） | 639 | -316.33 | -382.55 | 63.30% | -319.70 | 未入围 |
| 永续快攻 | 1,094 | -387.30 | -441.11 | 78.55% | -395.06 | 未入围 |

三条策略均未满足：至少 30 笔、至少 2 个双月窗口为正、基础与压力均正、基础按市值回撤不超过 10%、去掉最佳两笔后仍为正。

分行情摘要（净收益 USDT）：

- 低频趋势：TREND +21.57（133 笔），RANGE -119.81（217 笔），UNKNOWN -140.11（296 笔）。
- 布林带回归：RANGE -123.11，TREND -45.26，UNKNOWN -147.96。
- 永续快攻：TREND -67.08，RANGE -116.01，UNKNOWN -204.21。

成本合计：

- 低频趋势：手续费 164.11，执行损耗 65.64，资金费 -0.20。
- 布林带回归：手续费 162.62，执行损耗 65.05，资金费 -0.03。
- 永续快攻：手续费 230.58，执行损耗 92.23，资金费 -0.16。

主要亏损原因：

1. 信号质量不足是主因：三条策略的毛盈亏为负，成本只是进一步放大亏损。
2. 交易频率过高：1,094 笔快攻和 600+ 笔另两条策略带来显著双边费用和执行损耗。
3. 行情归因中 UNKNOWN 与 RANGE 亏损集中；低频趋势只在 TREND 小幅为正，样本不足以支持入围。
4. 资金费影响很小，不是本轮主要亏损来源。
5. 规则敏感性改变策略排名，但三条都未过门槛，结论仍为无候选入围。

KDJ 对照（基于探索期选定变体的无 KDJ 基线）：

- KDJ 过滤掉 377 笔本会亏损的交易，避免亏损 248.61 USDT。
- 同时错过 80 笔盈利交易，少赚 22.54 USDT。
- 在该样本上 KDJ 有减少亏损的效果，但没有把策略转为净盈利。

## 6. 自测结果

命令：`cd backend && python -m unittest tests.test_perp_research -v`  
结果：7 PASS / 0 FAIL / 1 NOT_RUN。明细见 `docs/perp_research/SELF_TEST_RESULTS.json`。  
后端全量回归：`cd backend && python -m unittest discover -s tests -p "test_*.py"`，127/127 OK。

| 编号 | 状态 | 摘要 |
| --- | --- | --- |
| R01 | PASS | 去重、缺口定位；月包缺口与官方每日包补丁记录完整 |
| R02 | PASS | 收盘信号、下一根开盘成交、同根止损优先 |
| R03 | PASS | 多空、跳空、资金费边界手算对账 |
| R04 | PASS | 数量步长、最小数量、最小名义、敞口上限 |
| R05 | PASS | 固定样本重跑三条基线与有无 KDJ 对照一致 |
| R06 | PASS | 探索/留出、逐笔、权益、图表、报告齐全，未入围原因明确 |
| R07 | PASS | 官方历史包校验后离线可执行，REST 问题单独记录 |
| R08 | NOT_RUN | 二期 Demo 本轮不启动 |

## 7. 提验材料索引

- 候选版本：`candidate_version.json`
- 数据清单：`data/manifest.json`
- 变体冻结：`output/variant_selection.json`
- 汇总与门槛：`output/summary.json`
- 逐笔交易：`output/trades.csv`
- 权益曲线：`output/equity.csv`
- 权益与回撤图：`output/equity_drawdown.png`
- 成本拆分图：`output/cost_breakdown.png`
- Markdown 对照报告：`output/report.md`
- 自测结果：`SELF_TEST_RESULTS.json`
- 官方包探活证据：`docs/acceptance_evidence/bn_perp_01/official_package_probe_20261210.txt`

风险提示：加密永续合约存在高波动、资金费反转、流动性变化和执行偏差风险；本轮仅离线研究，不涉及主网下单，历史回测不代表未来收益。

> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
