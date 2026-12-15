# BN-PERP-03-EXEC 阶段一｜组长对接文档

日期：2026-12-15｜基线：`8263c4f`｜阶段：阶段一工程验证｜R08：`NOT_RUN`

## 1. 结论摘要

BN-PERP-03-EXEC 阶段一已完成并按 12/14 提验节点具备工程验收条件。当前只完成**采集与撮合的工程验证**，不形成策略结论、不触发 Demo 门槛评估、不作为调参依据。

候选版本留在本地，**未提交、未推送**；远端归档仍停在 BN-PERP-02 的 `8263c4f`。阶段二需等真实 U 本位永续 REST/WS 联调通过、费率与撮合规则冻结后再启动。

一句话汇报：

> 阶段一做完了：官方历史 aggTrades 的解析、方向和时序全部通过；合成盘口下主动吃单、被动排队、部分成交、超时撤余量都能复现并逐笔对平。但真实永续实时通道仍 `BLOCKED`，样本只有 1 天、6 条合成信号，被动侧仅 2 笔成交，所以现在只能判工程通过，不能判策略收益。

## 2. 阶段一已交付

| 模块 | 内容 | 证据 |
| --- | --- | --- |
| D01 采集 | 官方 `futures/um` 历史 aggTrades 日包 `BTCUSDT-aggTrades-2026-11-30.zip`，共 2,207,220 行；ID 连续缺口 0、时序反转 0、重复 0；方向计数 MAKER_SELL 1,103,783 / TAKER_BUY 1,103,437 | `output_perp03_exec/input_manifest.json`、`gap_report.json` |
| D01 A01 | 断线、重复、缺序、快照恢复、按官方顺序接续差量、补录分开记账 | `output_perp03_exec/SELF_TEST_RESULTS.json`；真实联调 `BLOCKED_live_perpetual.json` |
| D02 撮合 | 同一组信号重放主动吃单与被动挂单；覆盖全成交、部分成交后超时撤余量、错误主动方向、提交前消息、触价无有效成交、超时无成交 | `perp03_exec_engine.py`、`signal_fills.csv` |
| D03 对账 | 逐信号提交/成交/退出/状态，以及四类拆分（均成交/仅主动/仅被动/均未）可重算；金额差 < 0.01 U | `output_perp03_exec/reconciliation.json` |
| D04 复现 | 空目录复跑，逐笔、对账、清单、缺口、BLOCKED、报告逐字节一致；summary 仅生成时间不同 | `output_perp03_exec/SELF_TEST_RESULTS.json` |
| 自测 | 针对性 6/6 通过；A01–A04 全 PASS；后端全量 156/156 通过 | `SELF_TEST_RESULTS.json` |

候选文件与哈希清单见 `BN_PERP_03_EXEC_CANDIDATE_VERSION.json`，共 15 个文件；原始数据与静态规则/费率假设见 `exec_config.json`。

## 3. 三问的阶段一回答

口径：官方历史 aggTrades 驱动主动侧；被动侧是**明确标注的合成盘口**；样本日 2026-11-30 的真实快攻信号为 0，因此按 Spec 使用 6 条合成信号。退出模型两条路径共用主动吃单。以下不是策略收益结论。

| 问题 | base | stress |
| --- | --- | --- |
| 省了多少手续费 | 1.28 U | 1.89 U |
| 漏了多少成交 | 6 → 2，少 4 条 | 6 → 2，少 4 条 |
| 计入漏成交后净收益是否改善 | -0.029 U，未改善 | +0.600 U，样本内改善 |
| 被动成交率 | 2/6 = 33.3% | 2/6 = 33.3% |

必须同时说明的限制：

- 样本只有 1 天、6 条合成信号，被动侧仅 2 笔成交，**证据不足**。
- 22.9% 只是固定成交条件下的盈亏平衡成本参考，不是实测降本比例，也不是收益提升承诺。
- stress 的 +0.600 U 只在样本内成立，不能外推；base 计入漏成交后没有改善。
- 因此阶段一不触发 Demo 门槛评估，不形成调参依据。

## 4. 数据源与假设边界

- 真实 U 本位永续 REST：`fapi.binance.com` 的 ping、exchangeInfo、depth 均遇到 502/超时；`fstream.binance.com` WebSocket 超时。已标 `BLOCKED`，证据在 `BLOCKED_live_perpetual.json`。
- 可达的 `data-stream.binance.vision/ws/` 实测返回现货 BTCUSDT（约 47,xxx），`/fws/` 返回 404；现货流**不纳入**永续撮合。
- 官方历史 `futures/um` aggTrades 日包可用，但没有逐笔 orderbook 深度快照；因此被动排队、价差、深度使用合成盘口，并在配置中标注 `source_tag_synthetic`。
- 价格步长、数量步长、最小数量、最小名义金额、费率与延迟因实时接口不可用，采用静态研究假设，来源与依据写在 `exec_config.json`。这些值不是从交易所实时校验得到。

## 5. 需组长确认的事项

1. **是否接受阶段一工程验收口径**：官方历史 aggTrades 驱动主动侧 + 合成盘口驱动被动侧，并如实标注真实永续通道缺口与合成性质。
2. **是否同意提验/后续提交**：当前候选留本地未提交；若阶段一工程验收通过，再决定是否提交归档。
3. **是否协调阶段二前置条件**：可达的 U 本位永续 REST/WS 通道、账户或官方费率依据、最新 exchangeInfo 规则。
4. **是否调整分工**：D01–D04 当前均由我落地；如需策略开发同事接 D02–D03，按组长决定后再对接接口。

## 6. 后续计划

- 阶段一：已于 2026-12-14 完成并具备提验条件，早于 12/18 节点。
- 阶段二前置：真实永续 REST/WS 联调通过 → 冻结费率、延迟与队列规则 → 用冻结后新采集行情重放。
- 阶段二样本：按 Spec 取三个连续双月窗口，完整窗口最早 2027 年中；在此之前不强行给策略入围结论。
- 全程保持 `R08 = NOT_RUN`，直到真实联调和阶段二样本条件满足。

## 7. 对接材料索引

- 接手对接单：`BN_PERP_03_EXECUTION_HANDOFF.md`
- 一页结论：`BN_PERP_03_EXEC_CONCLUSION.md`
- 候选版本：`BN_PERP_03_EXEC_CANDIDATE_VERSION.json`
- 配置与假设：`exec_config.json`
- 阶段一输出目录：`output_perp03_exec/`
- 汇报话术：`BN_PERP_03_EXEC_STAGE1_REPORT_TALK.md`
