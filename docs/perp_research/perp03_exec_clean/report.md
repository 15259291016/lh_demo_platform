# BN-PERP-03-EXEC 阶段一工程样本报告

样本日 2026-11-30｜官方 futures/um aggTrades 2,207,220 行｜快攻信号 6 条｜盘口为明确标注的合成数据｜阶段一仅工程验证，R08 NOT_RUN

## 数据口径

- 输入：`docs/perp_research/raw_perp03/BTCUSDT-aggTrades-2026-11-30.zip`，SHA-256 `a73e9ce3202125d982c2285b6b4d08706e7a6abc718262dc8a62498900a89bfa`。
- 缺口：`agg_trade_id` 连续缺口 0，缺口清单见 `gap_report.json`；方向计数 {'MAKER_SELL': 1103783, 'TAKER_BUY': 1103437}。
- 现货流不纳入永续撮合；真实永续 REST/WS 联调 BLOCKED，见 `BLOCKED_live_perpetual.json`。
- 交易规则与费率均为静态假设，来源与依据写入 `exec_config.json`。

## 成本、漏成交与净收益（阶段一合成盘口）

| 情景 | 路径 | 成交信号 | 成交率 | 手续费 U | 成交口径净 U | 按信号净 U |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| base | active | 6 | 1.0 | 1.604636 | -1.462283 | -1.462283 |
| base | passive | 2 | 0.333333 | 0.324549 | -1.491665 | -1.491665 |
| stress | active | 6 | 1.0 | 2.406935 | -2.263982 | -2.263982 |
| stress | passive | 2 | 0.333333 | 0.513899 | -1.664215 | -1.664215 |

三问结论（阶段一）：

- base：手续费节省 1.280087 U；少成交 4 条信号；计入漏成交后按信号净收益变化 -0.029382 U。
- stress：手续费节省 1.893036 U；少成交 4 条信号；计入漏成交后按信号净收益变化 0.599767 U。

## 四类信号拆分

| 情景 | 两类均成交 | 仅主动 | 仅被动 | 均未成交 |
| --- | ---: | ---: | ---: | ---: |
| base | 2 | 4 | 0 | 0 |
| stress | 2 | 4 | 0 | 0 |

## 信号一致性

- 研究 `signals_fast()` 信号 0 条，与运行时 `snapshot()` 过滤路径比对 0 条，不一致 0 条。

## 阶段边界

- 阶段一结论限于工程验证：采集解析、方向、时序、缺口、双路径撮合、排队/部分成交/超时撤余量与逐笔对账可复跑。
- 真实永续盘口与成交流联调通过、费率与撮合规则冻结后，才开始三个连续双月窗口；实际执行降本与策略入围按新样本判断。

## 复跑

```bash
python backend/perp03_exec_cli.py all --out-dir docs/perp_research/output_perp03_exec
cd backend && python -m unittest tests.test_perp03_exec -v
```
