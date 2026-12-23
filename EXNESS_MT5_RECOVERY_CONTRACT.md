# Exness MT5 断线检测与恢复 — 状态契约 v1.0（冻结）

配套 Spec：`EXNESS_MT5_RECOVERY_SPEC.md`。本文件是 E1/E2/E3 的接口真相源，任何字段增删改需负责人裁决后同步改这里。**状态中禁止出现 login 密码、path、API key 等凭证**，账号只允许脱敏掩码。

## 0. 统一枚举与错误码

MT5 连接状态（后端健康接口统一用这一套）：

| code | 含义 |
|---|---|
| `connected` | 终端在线、账户已核验、数据可读 |
| `offline` | 终端进程不在 / MT5 连接失败 |
| `not_logged_in` | 后端未登录 Exness，未建立会话 |
| `recovering` | 断线后重连中，账户/持仓/成交尚未核对完成 |
| `account_mismatch` | MT5 实际返回的账户/服务器/模式与期望不符 |
| `unknown` | 无法判定（含状态文件 PID 不匹配） |

策略连接状态（策略运行状态用这一套，比上面多一档降级）：

`connected` / `degraded`（部分关键数据读失败，未达 offender 阈值）/ `reconnecting` / `offline` / `unknown`

统一错误码（后端拒绝请求时返回 `detail` + `code` + `reason` + 可选 `state`）：

| code | HTTP | 含义 |
|---|---|---|
| `MT5_OFFLINE` | 503 | 终端离线 / 未登录 |
| `ACCOUNT_MISMATCH` | 409 | 账户、服务器、交易模式与期望不符 |
| `ACCOUNT_UNVERIFIED` | 409 | 无法核验账户（MT5 返回 None） |
| `RECOVERING` | 503 | 恢复未完成，禁止新开仓 |
| `DATA_STALE` | 409 | 关键数据（行情/成交）过期 |
| `RECONCILE_PENDING` | 409 | 成交对账未完成 |
| `DAILY_LOCKED` | 423 | 当日止损/止盈锁定（保留已有持仓平仓能力） |
| `PARAM_INCOMPLETE` | 422 | 注册参数未填齐（现有行为，保留） |

## 1. E1 后端接口契约

### 1.1 `GET /api/health`（兼容现有客户端）
保留 `ok`、`mode`，新增 `api`、`mt5`、`checked_at`。
**硬约束：本接口不得触发登录、不得调用 `mt5.initialize()` 拉起终端。** 只读缓存探测结果 / AUTH_STATE。

```json
{"ok": true, "mode": "testnet", "api": "ok", "mt5": "connected", "checked_at": "2026-12-10T11:30:00+08:00"}
```

### 1.2 `GET /api/exness/health`（兼容现有 `ok` / `platform` / `mt5_available`）
`mt5_available` 仅当 `mt5 == connected` 为 true，保持老客户端可读。新增分状态字段：

```json
{
  "ok": true, "platform": "exness", "mt5_available": true,
  "api": "ok", "mt5": "connected",
  "account": "verified",
  "account_login_masked": "***0373",
  "server": "Exness-MT5Trial5",
  "trade_mode": "demo",
  "checked_at": "2026-12-10T11:30:00+08:00",
  "reason": "", "detail": {}
}
```

### 1.3 `GET /api/exness/strategies/status`
在现有全部字段（`running`/`identity_unknown`/`pid`/`script`/`log`/`last_log_at`/`last_signal_at`/`stale`/`stale_seconds`）之上增加：

```json
{
  "gold_trade": {
    "connection": "connected",
    "heartbeat_at": "2026-12-10T11:30:00+08:00",
    "data_at": "2026-12-10T11:29:55+08:00",
    "data_age_seconds": 5,
    "reason": "",
    "daily_lock": {"locked": false, "kind": "", "at": ""},
    "boot_id": "9f0c…uuid4",
    "boot_at": "2026-12-10T10:18:42+08:00",
    "positions_unprotected": 1
  }
}
```

状态来源：`runtime/exness_strategy_status/<name>.json`（E2 写，E1 只读合并）。**PID 守卫**：文件里的 `pid` 与进程管理器当前 pid 不一致时，强制 `connection=unknown`、`reason="状态来自上一个进程（pid 不匹配）"`、`heartbeat_at`/`data_at` 置 null，绝不用旧进程的陈旧状态冒充当前进程。文件缺失时 `connection=unknown`、`reason="策略尚未上报状态"`。

### 1.4 交易入口闸门（手动 + 策略共用同一判定）
- `POST /api/exness/trade`：下单前依次校验 MT5 状态 → 账户核验 → 数据新鲜度 → 当日锁。拒绝时返回第 0 节错误码，**不触发平仓**。
- `POST /api/exness/positions/{ticket}/close`、`/positions/close-all`：**不受开仓闸门阻止**，MT5 可读时必须保留平仓/风控能力（Spec 第 12 行）。
- `POST /api/exness/strategies/{name}/start`：在现有注册参数校验之外，增加账户、服务器、账户模式校验；不符返回 `ACCOUNT_MISMATCH` + 具体原因。
- 事件响应头或 body 携带 `strategy_id`、`boot_id`、`ts`，避免上次进程状态被误判。

## 2. E2 策略侧契约

### 2.1 公共模块 `strategies/common/recovery.py`（新建，五策略共用）

```python
class RecoveryMonitor:
    def __init__(self, strategy_id, status_path, *, heartbeat_seconds=5.0,
                 stale_seconds=15.0, fail_limit=3,
                 backoff_seconds=(1, 2, 4, 8, 16, 30),
                 expected_login=None, expected_server=None, expected_mode=None): ...

    def note_heartbeat(self): ...                # 主循环每轮调用
    def note_data_ok(self, kind: str): ...       # kind: bars / deals / positions / tick
    def note_data_fail(self, kind: str, err: str): ...  # 连续失败计数
    def verify_account(self, account_info) -> tuple[bool, str]: ...  # 账户/服务器/模式核对
    def can_open(self) -> tuple[bool, str, str]: ...  # -> (allow, code, reason)
    def reconnect(self) -> bool: ...             # 退避重连 + 核对账户/持仓/成交
    def publish(self, *, daily_lock=None, positions_unprotected=0, extra=None): ...
    @property
    def connection(self) -> str: ...
```

可配置默认值：`heartbeat_seconds=5`、`stale_seconds=15`、`fail_limit=3`，退避序列 `1,2,4,8,16,30`（秒）。这些值允许由 runtime 配置覆盖，但首轮默认值固定。

判定约定：
- **关键读取失败**：`bars`（K 线返回 None 或 0 根）、`deals`（成交历史读取失败/None）、`positions`、`account_info`。达 `fail_limit` 次连续失败 → `can_open()` 返回 False。
- **无新 K 线 ≠ 读取失败**：K 线非空但最后一根时间未推进，属正常等待，不计数、不标故障；休市期间同理。
- 关键请求错误一旦确认影响账户校验或执行 → **立即**阻止新开仓（不等 fail_limit）。
- 恢复后先接管已有持仓（按账户+品种+magic 核对），再允许开仓；成交结果不明时先对账，防止重发订单。
- 当日锁状态跨断线、重连、进程重启保留（沿用 `runtime/daily_risk_state.json`，不覆盖）。

### 2.2 状态文件 `runtime/exness_strategy_status/<name>.json`

策略进程每 5 秒原子写一次（先写临时文件再 rename，避免半截 JSON）：

```json
{
  "strategy_id": "gold_trade",
  "boot_id": "9f0c…uuid4",
  "boot_at": "2026-12-10T10:18:42+08:00",
  "pid": 9108,
  "heartbeat_at": "2026-12-10T11:30:00+08:00",
  "data_at": "2026-12-10T11:29:55+08:00",
  "connection": "connected",
  "reason": "",
  "read_failures": 0,
  "daily_lock": {"locked": false, "kind": "", "at": ""},
  "positions_unprotected": 0,
  "account": {"login_masked": "***0373", "server": "Exness-MT5Trial5", "mode": "demo", "verified": true}
}
```

`boot_id` 在策略进程启动时生成一次，进程内保持不变；事件日志 `runtime/exness_strategy_status/events.jsonl` 每行 `{"strategy_id","boot_id","ts","event","level","detail"}`，append 写入。

### 2.3 五策略接入点
| 策略 | 主循环 | K 线 | 成交历史 |
|---|---|---|---|
| gold_trade | `run_loop` ~1927 | `get_rates` ~442 | `sync_today_from_history` ~1655 |
| gold_trade_guard | `run_loop` ~2087 | `get_rates` ~589 | ~1809 |
| gold_score_gate | `run_loop` ~2551 | `get_rates` ~717 | ~2279 |
| gold_box_hedge | `run` ~764 | `get_rates` ~175 | ~718 |
| gold_donchian | `run` ~500 | `get_rates` ~122 | ~456 |

接入方式统一为：主循环每轮 `note_heartbeat()`；`get_rates` 成功/失败包 `note_data_ok/Fail("bars")`；成交同步包 `note_data_ok/Fail("deals")`；开仓前 `can_open()` 闸门；每 5 秒 `publish()`；检测 offline 时 `reconnect()`。禁止改动各策略的入场/出场信号逻辑与 magic。

## 3. E3 前端契约

- `frontend/src/stores/exness.js`：`loadStrategies()` 读取新字段并存 `strategyRuntime`；新增 `loadHealth()` 调 `/api/health` + `/api/exness/health`，存 `apiHealth`、`mt5Health`。
- `frontend/src/components/ExnessPanel.vue`：
  - 黄金策略控制表增加“连接/数据”列：显示连接状态徽标、`data_age_seconds`、异常 `reason`；`positions_unprotected > 0` 显示“持仓无服务器端 SL/TP，策略侧保护可能无法执行”提示。
  - 当日锁定与连接异常同时显示，不互相覆盖。
  - 手动下单前校验 `mt5.mt5 === "connected"` 且无策略 `DAILY_LOCKED`，否则阻止并用 Toast 显示具体原因（不静默失败）。
- 所有文案使用 Spec 术语：终端离线 / 恢复中 / 账户不匹配 / 数据过期 / 当日锁定 / 保护可能失效。

## 4. 兼容与验收红线

1. 现有客户端只读 `ok`/`mode`/`mt5_available`/`running`/`pid` 的应用不受影响。
2. 状态 JSON 不得含 login 密码、MT5 path、API key。
3. 平仓能力在任何连接状态下保留（只要 MT5 可读）。
4. 当日锁跨终端断线与策略进程重启保留。
5. 演练必须用 demo 账户（277920373 / Exness-MT5Trial5），不得连真实账户。
6. E4 只准备脚本、演练数据与验收记录模板，**不得在联调前实际关闭 MT5 终端或中断实时策略**；实际演练须负责人确认窗口后执行。
