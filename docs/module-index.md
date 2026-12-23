# 模块索引

读法：先按功能找设计或行为契约，再找实现入口与对应测试。运行形态、数据归属和边界见[架构说明](architecture.md)。测试列为接手导航，不代表本轮执行。

## 公共入口与策略治理

| 功能 | 设计 / 契约 | 主要实现 | 自测定位 |
|---|---|---|---|
| 本地启动与平台登录 | [交付规范](PROJECT_WORKFLOW_AND_DELIVERABLES.md)、[启动与访问](architecture.md#frontend-api) | [start_all.bat](../start_all.bat)、[App.vue](../frontend/src/App.vue)、[auth.js](../frontend/src/stores/auth.js)、[main.py](../backend/main.py) | 隔离环境：健康、登录、平台切换及 WS；不要用现行账户。 |
| 策略列表、启停、日志和 PID | [策略注册说明](../backend/strategy_management/README.md) | [Binance 面板](../frontend/src/components/BinanceStrategyPanel.vue)、[Exness 面板](../frontend/src/components/ExnessPanel.vue) → [registries.py](../backend/strategy_management/registries.py)、[process_manager.py](../backend/strategy_management/process_manager.py) | [test_strategy_process_identity.py](../backend/tests/test_strategy_process_identity.py) |
| 本地注册、策略身份与版本 | [生命周期](architecture.md#strategy-lifecycle)、[版本说明](../versions/README.md) | [注册面板](../frontend/src/components/StrategyRegistryPanel.vue) → [strategy_registry_api.py](../backend/strategy_registry_api.py)、[strategy_registry_store.py](../backend/strategy_registry_store.py)、[strategy_identity.py](../backend/strategy_identity.py)、[strategy_version.py](../tools/strategy_version.py) | [test_strategy_registry.py](../backend/tests/test_strategy_registry.py) |

## Binance

| 功能 | 设计 / 契约 | 主要实现 | 自测定位 |
|---|---|---|---|
| 账户、行情与手动交易 | [Binance 分层](architecture.md#binance) | [BinanceOverview.vue](../frontend/src/components/BinanceOverview.vue)、[account.js](../frontend/src/stores/account.js)、[trade.js](../frontend/src/stores/trade.js) → [binance_service.py](../backend/binance_service.py) | 隔离环境使用只读路径或 mock；区分 testnet 与 mainnet。 |
| BTC 策略及 USD-M Demo 执行 / 统计 | [策略目录](../backend/strategy_management/README.md)、[永续研究规范](BINANCE_BTC_PERPETUAL_RESEARCH_SPEC.md) | [btc_perpetual](../strategies/binance/btc_perpetual/main.py)、[btc_range](../strategies/binance/btc_range/main.py)、[执行适配器](../backend/binance_usdm_testnet.py)、[Demo 统计](../backend/binance_demo_performance.py) | [test_btc_usdm_testnet.py](../backend/tests/test_btc_usdm_testnet.py)、[test_binance_demo_performance.py](../backend/tests/test_binance_demo_performance.py) |
| 事件合约报价、方向、风控与结算 | [事件策略实现说明](BINANCE_EVENT_AGENT_IMPLEMENTATION.md) | [BinanceEventContracts.vue](../frontend/src/components/BinanceEventContracts.vue) → [event_contracts.py](../backend/event_contracts.py)、[event_risk.py](../backend/event_risk.py)、[event_direction](../strategies/binance/event_direction/main.py) | [test_event_contracts.py](../backend/tests/test_event_contracts.py)、[test_event_risk.py](../backend/tests/test_event_risk.py) |
| 事件运营看板、诊断与解释 | [运营 Spec](BINANCE_EVENT_OPERATIONS_SPEC.md)、[验收 Spec](BINANCE_EVENT_OPERATIONS_SELF_ACCEPTANCE_SPEC.md) | [event_operations.py](../backend/event_operations.py)、[event_diagnosis.py](../backend/event_diagnosis.py)、[event_explain.py](../backend/event_explain.py) | [test_event_operations.py](../backend/tests/test_event_operations.py)、[test_event_diagnosis.py](../backend/tests/test_event_diagnosis.py) |
| AI 顾问 | [顾问交接说明](BINANCE_AI_ADVISOR_HANDOFF.md) | [BinanceAiAdvisor.vue](../frontend/src/components/BinanceAiAdvisor.vue) → [ai_advisor.py](../backend/ai_advisor.py) | 按交接说明核对 `/api/binance/advisor/*`，隔离模型凭据。 |

## Exness MT5

| 功能 | 设计 / 契约 | 主要实现 | 自测定位 |
|---|---|---|---|
| 账户、行情、下单和平仓 | [交易及文件 IPC](architecture.md#exness) | [Exness store](../frontend/src/stores/exness.js) → [exness_service.py](../backend/exness_service.py)、[mt5_health.py](../backend/mt5_health.py)、[文件桥客户端](../backend/mt5_bridge_client.py) / [EA](../mt5/BidemoBridgeEA.mq5) | [重启规程](EXNESS_RESTART_PROCEDURE.md)；实际交易或故障演练须有专用环境和明确授权。 |
| 按品种全平（文件桥） | [按品种全平契约](architecture.md#exness-close-all) | [Exness store](../frontend/src/stores/exness.js) → [HTTP 路由](../backend/main.py) → [Exness 服务](../backend/exness_service.py) → [文件桥客户端](../backend/mt5_bridge_client.py) / [EA](../mt5/BidemoBridgeEA.mq5) | 用显式临时桥目录及替身检查 `CLOSE_ALL_BY_SYMBOL` 请求、回执清理和超时；不连接 MT5。 |
| 黄金策略、恢复与保护参数 | [风控分层](architecture.md#exness)、[重启规程](EXNESS_RESTART_PROCEDURE.md) | [黄金策略入口](../strategies/gold_trade/)、[共享模块](../strategies/common/)；策略是否可启停以注册定义为准 | 先核对目标策略和版本，再用隔离配置验证恢复与保护。 |
| 持仓、成交历史与归因 | [策略归属](architecture.md#exness) | [StrategyStats.vue](../frontend/src/components/StrategyStats.vue)、[ExnessPanel.vue](../frontend/src/components/ExnessPanel.vue) → [stats_service.py](../backend/stats_service.py)、[strategy_identity.py](../backend/strategy_identity.py) | 用脱敏成交固定样本比对策略归属；不要拿线上持仓验证。 |

<a id="research"></a>
## 离线研究与证据

| 功能 | 设计 / 证据目录 | 实现与测试 |
|---|---|---|
| Binance 事件研究 | [事件研究入口说明](../backend/strategy_management/EVENT_RESEARCH.md) | [event_research_cli.py](../backend/event_research_cli.py)、[event_portfolio_backtest.py](../backend/event_portfolio_backtest.py)、[test_event_research.py](../backend/tests/test_event_research.py) |
| BTC 永续归因 / 执行回放 | [归因规范](perp_research/BN_PERP_02_ATTRIBUTION_SPEC.md)、[执行验证规范](perp_research/BN_PERP_03_EXECUTION_VALIDATION_SPEC.md) | [perp_research_cli.py](../backend/perp_research_cli.py)、[perp03_exec_cli.py](../backend/perp03_exec_cli.py)、[test_perp_research.py](../backend/tests/test_perp_research.py)、[test_perp03_exec.py](../backend/tests/test_perp03_exec.py) |

`docs/acceptance_evidence/`、`analysis/`、`versions/<策略>/` 是证据、分析产物或快照，不是常驻运行入口。工作树中的新策略、面板与交接材料仍在变动，接手额外功能时先对照 Git 状态及其所属卡片，避免把现有文件误当作已验收发布。
