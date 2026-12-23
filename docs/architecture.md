# 架构说明

本文是首次接管的源码地图（基线 `0b666c9` 加盘点时工作树），不是上线确认。已修改或未跟踪的实现仅标作工作树观察，不代表发布状态。定位入口见 [AGENTS.md](../AGENTS.md)，按模块找测试见[模块索引](module-index.md)。

<a id="frontend-api"></a>
## 启动与访问边界

- Windows 本地启动入口 [start_all.bat](../start_all.bat) 配置 Node 20 / Python 3.11（Conda `lh-demo-0.1`），从 `backend/` 启动 `uvicorn main:app`（8000），前端 Vite（5176）代理 `/api` 和 `/ws`。日常运维另走 [tools/restart_all.py](../tools/restart_all.py) 与 [Exness 重启规程](EXNESS_RESTART_PROCEDURE.md)，不能当无副作用的健康检查。
- 浏览器 → [App.vue](../frontend/src/App.vue) 选择平台并懒加载页面 → 组件或 Pinia store → [main.py](../backend/main.py) 路由 → 服务、数据库或进程管理器。HTTP 浏览器契约以实际路由和 `schemas*.py` 为准；WebSocket `/ws/account`、`/ws/exness/tick`、`/ws/exness/grid` 由 `main.py` 生产，消费者分别是账户与 Exness store。修改消息字段、鉴权或重连行为须核对两端。
- 当前 `AUTH_STATE` 在 API 进程内按平台保存，不是逐用户独立会话，不应按多进程共享会话或对外部署来假设。Exness HTTP 守卫拦截未登录的数据请求，健康检查例外；工作树另有离线研究配置例外。WebSocket 入口需单独核对，HTTP 中间件不能代表 WS 授权策略。
- FastAPI 启动同步已登记策略并启动事件合约结算 worker，默认还开行情采样；Exness `auto_login` 默认关闭。关闭时尝试停止策略并断开 MT5。导入/启动本身会初始化服务，架构盘点不运行应用。

<a id="binance"></a>
## Binance：账户、纸面账本与策略

- 手动账户、行情和交易 API 由 [binance_service.py](../backend/binance_service.py) 对接 Binance。策略在各自子进程运行：`demo_sma_crossover` / `btc_fast_attack` 为观察信号；`btc_perpetual` / `btc_range` 默认只生成信号，可按独立配置对接 [USD-M Demo 执行适配器](../backend/binance_usdm_testnet.py)。不要把页面市场模式、纸面账本与 USD-M Demo 执行视为同一开关。
- 事件合约 `/api/binance/event-contracts/*` → [event_contracts.py](../backend/event_contracts.py)（报价、纸面账本和结算）及 [event_risk.py](../backend/event_risk.py)（风控）；[event_operations.py](../backend/event_operations.py) 与 [event_diagnosis.py](../backend/event_diagnosis.py) 负责运营读模型和诊断。`event_direction` 子进程和后台 worker 会与 API 路径共享该账本。业务口径见[运营看板规范](BINANCE_EVENT_OPERATIONS_SPEC.md)；本地验证使用独立 `BINANCE_EVENT_DB`，不要复用实际账本。

<a id="exness"></a>
## Exness：交易、风控与文件 IPC

- `/api/exness/*` → [exness_service.py](../backend/exness_service.py) → MT5 Python SDK；部分手动下单、平仓入口可按配置走 [mt5_bridge_client.py](../backend/mt5_bridge_client.py) → [BidemoBridgeEA.mq5](../mt5/BidemoBridgeEA.mq5)。`strategies/gold_trade/` 中策略进程可直接调用 SDK，不应假定它们经过后端文件桥或 HTTP 守卫。
- 文件桥根目录优先级：`EXNESS.bridge_root` → `MT5_BRIDGE_ROOT` → `runtime/mt5_bridge`，部署时与 EA 的 `FILE_COMMON` 子目录对齐。请求 `commands/<command_id>.json` 由临时文件原子替换发布，字段为 `command_id`、`action`、`payload`、`created_at`；EA 按同 ID 写 `results/`，Python 轮询读取后清理回执。超时仅表示没收到回执，不证明未成交；不能假设可直接重试。
- [mt5_health.py](../backend/mt5_health.py) 与 [schemas_exness.py](../backend/schemas_exness.py) 定义后端闸门和响应形状，恢复及错误口径以实现为准；工作树另有尚未纳入 Git 的 `EXNESS_MT5_RECOVERY_CONTRACT.md` 可供对照。策略侧复用 [recovery.py](../strategies/common/recovery.py) 等共享模块；风控、手数和保护配置的消费方同时有 API 与策略进程。
- MT5 `magic` 到策略归属由 [strategy_identity.py](../backend/strategy_identity.py) 解析，[stats_service.py](../backend/stats_service.py) 与 Exness 数据展示消费归属。变更映射须同时核对现有持仓、历史统计和版本/注册数据，不按界面标签反推身份。

<a id="exness-close-all"></a>
### 按品种全平

`POST /api/exness/positions/close-all?symbol=…` 先核对账户，再由 `ExnessService.close_all_by_symbol` 去除首尾空白并拒绝空值。仅在启用文件桥时，由 `Mt5BridgeClient.close_all_by_symbol` 将服务层传入的品种原样放入 `CLOSE_ALL_BY_SYMBOL` 的 `payload.symbol`；否则由服务直接调用 MT5 SDK。客户端返回 EA 回执原文，服务层判断 `ok` 并映射全平响应；超时仍按上面的文件桥规则处理。

<a id="strategy-lifecycle"></a>
## 策略进程、持久化与回退

[models.py](../backend/strategy_management/models.py) / [registries.py](../backend/strategy_management/registries.py) 定义内置 `StrategySpec`、平台和参数模型。[strategy_registry_store.py](../backend/strategy_registry_store.py) 验证并保存本地注册项，[strategy_registry_api.py](../backend/strategy_registry_api.py) 将登记项合入各平台 [process_manager.py](../backend/strategy_management/process_manager.py)。管理器以策略 ID 定位脚本并传入 `--setting`，跟踪进程身份、PID 和日志；回退及版本操作由 [strategy_version.py](../tools/strategy_version.py) 执行。启停接口、注册接口与版本索引职责不同。

| 数据 | 所有权与用法 |
|---|---|
| `setting.json` | 本地连接/策略配置，模板为 [setting.example.json](../setting.example.json)；真实内容不可提交或复制到证据。 |
| `runtime/<platform>_strategy_pids.json`、`logs/<platform>/` | 进程管理器状态和日志；Exness 有旧路径兼容，PID 数字不等价于进程身份。 |
| `runtime/strategy_registry.json` | 注册存储；内置定义仍在后端代码，启动时同步到进程管理器。 |
| `runtime/daily_risk.json`、`trade_sl_tp.json`、`lot_size.json` 等 | 策略与后端共享配置。锁、倍率、流水、持仓跟踪等属于运行状态，不按配置快照回退。 |
| `runtime/binance_event_paper.sqlite3` | 事件合约 SQLite 纸面账本；与策略日志、真实账户数据和离线研究产物分开。 |
| `versions/config.json`、`registry.json`、`<策略>/vNNN/` | 快照范围、版本索引及快照；`active` 不证明进程正在跑该配置。共享模块只记录摘要，具体排除项及回退副作用见[版本说明](../versions/README.md)。 |

## 接手验证与待确认项

**已核对**：启动脚本、依赖清单、配置模板、Vite 代理、FastAPI 启动钩子及 `/api/health?mode=testnet` 的只读探测实现。**未验证**：目标 Conda/nvm 环境、依赖安装、前后端启动、登录/WS、MT5/EA 连通和真实交易。本轮只读项目文件，不启动应用。当前命令行报告 Python 3.14 / Node 24，不能代替脚本目标环境 Python 3.11 / Node 20 的验证。

1. **准备隔离环境**：Windows，Conda 环境 `lh-demo-0.1`，nvm 选 Node 20。核对 [Python 依赖](../backend/requirements.txt)（MT5 为 Windows 包，当前约束 `numpy<2`）与 [前端锁文件](../frontend/package-lock.json)。只在隔离副本安装：目标 Conda 环境 `python -m pip install -r backend/requirements.txt`；`frontend/` 下 `npm ci`。
2. **准备无凭据配置**：在隔离副本用 [setting.example.json](../setting.example.json) 创建 `setting.json`，保留 `DEFAULT_MODE=testnet`，清空各平台凭据，明确 `EXNESS.auto_login=false`，确保两个 BTC 执行配置不启用 `execute_testnet`。不带入账户环境变量、实际 PID/交易状态和账本；`BINANCE_EVENT_DB` 指向隔离临时文件，`BINANCE_EVENT_SAMPLER=0`；首次冒烟不连接外部网络、MT5 终端或 EA 文件桥。禁采样并不关闭结算 worker。
3. **首轮只读冒烟（待执行）**：确认 8000/5176 未被在用服务占用，不停现有进程。在隔离副本 `backend/` 运行 `python -m uvicorn main:app --host 127.0.0.1 --port 8000`；`frontend/` 运行 `npm run dev -- --host 127.0.0.1 --strictPort`。只访问 `http://127.0.0.1:5176/` 和 `/api/health?mode=testnet`，核对页面加载、代理通路及未登录/未连接的预期状态；不登录、不启停策略、不调用订单接口。没有隔离条件就停在静态检查。

| 优先级 | 风险 / 待确认 | 建议 |
|---|---|---|
| P0 | 后端生命周期可能启 worker、登录 MT5 或停策略；实盘账户、持仓和账本边界还未现场确认。 | 由环境负责人先确认隔离副本、端口和数据路径；不复制生产凭据或运行态，不在接管卡运行交易验证。 |
| P1 | 架构盘点时工作树存在未提交源码与交接材料；目标分支、策略版本及 MT5/EA 部署状态未确认。 | 由接手程序与运维确认候选提交、实际运行版本和 EA 路径；在确认后另开隔离联调，不覆盖他人修改。 |
| P2 | MT5 文件桥 `close_all_by_symbol` 有同名重复定义，后定义覆盖前者。 | 治理卡 `task-1797906583311-bp6n`；下轮仅移除被覆盖定义，保留生效版本；合入前须用相同隔离样本复测请求、回执和超时。 |

后续抽取边界时保留对外行为：先用隔离配置和固定输入核对响应、错误、WS 消息及副作用；性能变更按同条件测指标，目标至少改善 20%，不达标则撤销该性能改动。
