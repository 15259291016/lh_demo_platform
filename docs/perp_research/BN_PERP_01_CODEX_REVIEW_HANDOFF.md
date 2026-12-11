# BN-PERP-01 独立复验交接说明（给项目方 Codex）

版本 v1.0 · 2026-12-10 · 状态：待独立复验
对应 Spec：`docs/BINANCE_BTC_PERPETUAL_RESEARCH_SPEC.md` v1.0

本文件是给独立复验人的交接说明，不参与回测计算。候选范围与文件哈希以
`docs/perp_research/candidate_version.json` 为准（17 项，复核 17/17 一致）。

## 1. 复验对象与基线

- 任务：BN-PERP-01｜Binance BTCUSDT 永续策略对照回测。
- Git 基线：`main` HEAD `35cbfa56b5ecf8b7d947679b85835782ff626cda`。
- 业务代码留在本地，未提交、未推送；仅新增研究模块，不改运行策略。
- 候选清单：`docs/perp_research/candidate_version.json`。
- 候选补丁：本轮为未跟踪新增文件，无 diff 补丁；按清单逐文件核对 SHA-256。

## 2. 文件材料清单

### 2.1 代码与配置（参与复跑）

| 文件 | SHA-256 |
| --- | --- |
| `backend/perp_research_data.py` | `1f6ae5902684d0903f2f7768bc9529a7fab3b024387c33b91a46111341412666` |
| `backend/perp_research_engine.py` | `9cd093095d710c16f2e9deb3b76c46f496d09abd33fed53c74d76a83d8dba2bc` |
| `backend/perp_research_cli.py` | `8ddf668feba30c798cc05c1c626a52cf8c4a518f994b7ad92edc9cf68551d4f6` |
| `backend/tests/test_perp_research.py` | `46b043a7606eb8d68f3aa6bff52bece0e8f0d53bdad3a773e86b47e2d87e2e8d` |
| `docs/perp_research/research_config.json` | `c948c7b98112a5659b752eac8e093fc52bb7419da94d7591c9f266d1c9b79c12` |

### 2.2 冻结数据与产物（核对对象）

| 文件 | 说明 | SHA-256 |
| --- | --- | --- |
| `docs/perp_research/data/manifest.json` | 来源、覆盖、行数、缺口、资金费取价、规则 | `f8bc94b09a1b13197fbce72d85689c7ffc77ffd4a68c22df54600ea913e4b7b7` |
| `docs/perp_research/output/summary.json` | 汇总、门槛、KDJ、规则敏感性 | `56d73bb2db33108b4d873373d2e35122d3bd2f05324295805067b7fba06d3e58` |
| `docs/perp_research/output/variant_selection.json` | 探索期布林带变体冻结 | `4e443c7d207337e7d3a06a5b54625b2ac64f4aabfd00fc42262767e42a242179` |
| `docs/perp_research/output/trades.csv` | 逐笔交易与成本明细 | `9aecad8e6e063f81a4f337f3ffba3e47a1a5e9ded6b6f89e3d756dc0cfa40141` |
| `docs/perp_research/output/equity.csv` | 权益与回撤曲线数据 | `2dc4fdf21356240966f3881d56dd3bd8351603527f80a4fe56ae4a00082cd4d1` |
| `docs/perp_research/output/equity_drawdown.png` | 代码生成权益/回撤图 | `38deef5d0cc9465fff62dea58684218a51893b8f111fa5c423c294a84592b815` |
| `docs/perp_research/output/cost_breakdown.png` | 代码生成成本拆分图 | `71764960b2bfe98fa68e5e1f8dad5805c4bbfea4a6d7599ee7b44e6caee61d81` |
| `docs/perp_research/output/report.md` | 分行情/分窗口对照报告 | `f7a34ea355f08d0c3bd2fdbe28e624a8496f962de21a34c98542aece66f87b1b` |
| `docs/perp_research/SELF_TEST_RESULTS.json` | R01–R08 自测表 | `3f557ae5b675a2b83e7de7bde921488b5a4bc02353cd6ce5e74f7d16442e885a` |
| `docs/perp_research/BN_PERP_01_DELIVERY.md` | 交付说明 | `30e124146c57e3e2d1c3af2ef9590aca2e1b48f4f505d67fa932e2fefe25774d` |
| `docs/BN_PERP_01_HANDOFF_AND_OUTREACH.md` | 口径确认与排期交接 | `524a7a8d42326d41220a014d1682e1d408f85dcf07158d92340d344d741fb420` |
| `docs/acceptance_evidence/bn_perp_01/official_package_probe_20261210.txt` | 官方包文件级探活证据 | `7dc9438f8cdae7e94f51708d163d613c25e8a24fa6ff38f81f3e14f36a17921a` |

原始压缩包在 `docs/perp_research/raw/`（trades/marks/funding/marks_daily），每个文件的
下载 URL、字节数和 SHA-256 均记在 `manifest.json.packages` 与 `daily_gap_patches`。

## 3. 复跑命令

环境：Python `C:/Users/Administrator/.conda/envs/lh-demo-0.1/python.exe`，工作目录
`E:\code\python\lh_demo_platform`。

```bat
cd /d E:\code\python\lh_demo_platform
set PY=C:\Users\Administrator\.conda\envs\lh-demo-0.1\python.exe
%PY% backend/perp_research_cli.py fetch
%PY% backend/perp_research_cli.py all
cd backend
%PY% -m unittest tests.test_perp_research -v
%PY% -m unittest discover -s tests -p "test_*.py"
```

分步命令：`%PY% backend/perp_research_cli.py explore`、`research`。

注意：`fetch` 会重新下载并覆盖 `raw/` 与冻结数据，`all` 会覆盖 `output/`。
若要逐字节核对冻结产物，先复制一份基线，再跑端到端复跑；或只跑校验与单测，
不执行 `fetch`/`all`。

## 4. 复验核对点

### 4.1 数据口径

- 来源：`data.binance.vision` BTCUSDT U 本位永续官方历史包。
- 覆盖：预热 2025-05-01 至研究截止 2026-12-01（不含），研究期 2025-06-01 至 2026-12-01。
- 冻结行数：M5 成交 166,752、M5 标记 166,752、资金费 1,737、M15 55,584、H1 13,896。
- 重复 0；最终缺口 0。月包缺 2026-06-29 标记价格整日，已用官方每日包补齐，来源/哈希在 manifest。
- 资金费无结算时点精确标记价，取不晚于结算时点的最近一根 M5 标记价收盘价代理；最大锚定滞后见 manifest。

### 4.2 成本与规则

- 500 USDT 初始权益，每策略独立；1 倍敞口上限；同一策略最多一笔持仓。
- 基础每边 5 bps 手续费 + 2 bps 执行损耗；压力每边 7.5 bps + 4 bps。
- 显式研究规则：数量步长 0.001 BTC、最小数量 0.001 BTC、最小名义 5 USDT、风险预算 0.5%。
- 资金费：持仓跨越结算点计入；开平仓同刻按资金费先于成交处理。

### 4.3 门槛与预期结果

门槛：至少 30 笔、至少 2 个双月窗口为正、基础与压力均正、基础按市值回撤不超过 10%、去掉最佳两笔后仍为正。

| 策略 | 笔数 | 正窗口 | 基础净收益 | 压力净收益 | 最大回撤 | 去掉最佳两笔 | 门槛 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 低频趋势 | 646 | 0 | -316.99 | -388.44 | 64.26% | -325.40 | 未通过 |
| 布林带回归（选定变体） | 639 | 0 | -316.33 | -382.55 | 63.30% | -319.70 | 未通过 |
| 永续快攻 | 1,094 | 0 | -387.30 | -441.11 | 78.55% | -395.06 | 未通过 |

成本合计（USDT）：低频 164.11 / 65.64 / -0.20；布林 162.62 / 65.05 / -0.03；快攻 230.58 / 92.23 / -0.16（手续费 / 执行损耗 / 资金费）。

KDJ 对照：过滤 377 笔本会亏损的交易，避免亏损 248.61 USDT；错过 80 笔盈利交易，少赚 22.54 USDT；未转为净盈利。

规则敏感性：基准排名 `[bollinger, lowfreq_trend, fast_attack]`，粗化规则排名
`[lowfreq_trend, bollinger, fast_attack]`，`ranking_changed=true`，标为待复核；
不改变“三条都未入围”的结论。

### 4.4 自测

R01–R07 PASS，R08 `NOT_RUN`。后端全量回归 127/127 OK，`py_compile` OK。
自测命令：`cd backend && python -m unittest tests.test_perp_research -v`。

## 5. 已知限制（不作为复验失败项）

- `fapi.binance.com` REST 在当前环境约 10 秒超时/502，作为接入问题单独记录，不阻塞离线回测。
- `exchangeInfo` 不可达，使用有来源和采集日期的显式研究配置近似，已在 manifest 与报告标注。
- 资金费标记价为代理值，影响资金费归因与临界盈亏单，不影响价格信号。
- R08 二期 Demo 按需求负责人确认本轮 `NOT_RUN`，达到入围门槛后另排。

## 6. 风险提示

加密永续合约存在高波动、资金费反转、流动性变化和执行偏差风险；本轮仅离线研究，
不涉及主网下单，历史回测不代表未来收益。

> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，
> 投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，
> 必要时咨询持牌专业机构。过往表现不预示未来收益。
