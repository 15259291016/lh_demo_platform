# AGENTS.md

## 架构总览

`lh_demo_platform` 是本地双平台量化交易看板：Vue 3 / Pinia / Vite → HTTP、WebSocket → FastAPI → Binance 或 Exness MT5。策略由后端按平台管理为独立 Python 进程，不在 API 进程内运行；部分 Exness 手动交易经 MT5 EA 文件桥，策略进程可直接调用 MT5 SDK。Binance 事件合约是独立的纸面账本，不等同于真实订单。

- Web 入口：[frontend/src/main.js](frontend/src/main.js)、[App.vue](frontend/src/App.vue)；HTTP/WS 入口：[backend/main.py](backend/main.py)；本地启动：[start_all.bat](start_all.bat)。
- 策略入口在 `strategies/`，注册与进程管理在 `backend/strategy_management/`；`runtime/` 保存配置和运行态，`versions/` 保存策略快照，两者不可互相覆盖。
- 接手先读[项目交付规范](docs/PROJECT_WORKFLOW_AND_DELIVERABLES.md)，再按下表定位。数据边界和运行副作用见[架构说明](docs/architecture.md)，入口和测试见[模块索引](docs/module-index.md)。自测使用隔离配置与数据，未经确认不要启动、重启或调用交易接口触碰现有账户和持仓；不记录凭据。

## 功能实现索引

| 功能 | Web 入口 | 后端 / 策略入口 | 设计或契约 |
|---|---|---|---|
| 平台登录、切换及实时行情 | [App.vue](frontend/src/App.vue)、[auth.js](frontend/src/stores/auth.js) | [main.py](backend/main.py)、[vite.config.js](frontend/vite.config.js) | [访问与实时通道](docs/architecture.md#frontend-api) |
| Binance 账户、订单与 BTC 策略 | [BinanceOverview.vue](frontend/src/components/BinanceOverview.vue)、[BinanceStrategyPanel.vue](frontend/src/components/BinanceStrategyPanel.vue) | [binance_service.py](backend/binance_service.py)、[strategies/binance/](strategies/binance/) | [策略目录](backend/strategy_management/README.md)、[BTC 永续研究规范](docs/BINANCE_BTC_PERPETUAL_RESEARCH_SPEC.md) |
| Binance 事件合约纸面账本与诊断 | [BinanceEventContracts.vue](frontend/src/components/BinanceEventContracts.vue) | [event_contracts.py](backend/event_contracts.py)、[event_operations.py](backend/event_operations.py) | [运营看板规范](docs/BINANCE_EVENT_OPERATIONS_SPEC.md) |
| Exness 手动交易、保护及统计 | [ExnessPanel.vue](frontend/src/components/ExnessPanel.vue)、[exness.js](frontend/src/stores/exness.js) | [exness_service.py](backend/exness_service.py)、[stats_service.py](backend/stats_service.py)、[strategies/common/](strategies/common/) | [Exness 分层与文件 IPC](docs/architecture.md#exness)、[重启规程](docs/EXNESS_RESTART_PROCEDURE.md) |
| Exness 按品种全平（文件桥） | [exness.js](frontend/src/stores/exness.js) | [main.py](backend/main.py) → [exness_service.py](backend/exness_service.py) → [mt5_bridge_client.py](backend/mt5_bridge_client.py) / [EA](mt5/BidemoBridgeEA.mq5) | [按品种全平契约](docs/architecture.md#exness-close-all) |
| 策略启停、注册与版本 | [StrategyRegistryPanel.vue](frontend/src/components/StrategyRegistryPanel.vue) | [process_manager.py](backend/strategy_management/process_manager.py)、[strategy_registry_api.py](backend/strategy_registry_api.py)、[strategy_version.py](tools/strategy_version.py) | [生命周期](docs/architecture.md#strategy-lifecycle)、[版本说明](versions/README.md) |
| 离线研究与回放 | 无常驻 Web 入口 | [perp_research_cli.py](backend/perp_research_cli.py)、[perp03_exec_cli.py](backend/perp03_exec_cli.py)、[event_research_cli.py](backend/event_research_cli.py) | [研究实现索引](docs/module-index.md#research) |

架构文档默认每 1–2 周集中治理，日常改动只登记候选；死链、契约破坏或定位阻塞做最小即时修复，明确梳理和有证据的性能瓶颈可提前启动。重构不得改变用户流程、数据或接口；相关指标先测基线，同条件复测，性能提升不足 20% 则不保留性能改造。
