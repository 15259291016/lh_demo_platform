"""MT5 连接状态探测、策略状态合并与交易入口闸门（E1 共享逻辑）。

硬约束：
- 本模块 **绝不调用** ``mt5.initialize()`` / ``mt5.login()``，绝不拉起终端；
- 只读 AUTH_STATE、进程表、ExnessService 的只读探测结果和 E2 落盘的状态文件；
- 状态字段、枚举、错误码严格遵循 EXNESS_MT5_RECOVERY_CONTRACT.md（冻结契约）。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# daily_risk 与 exness_service 共用同一份（strategies/common）实现，
# 保证当日锁的读取口径和策略进程完全一致。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "strategies" / "common"))
import daily_risk  # noqa: E402

# 冻结契约 §0 枚举
MT5_STATES = {
    "connected", "offline", "not_logged_in", "recovering",
    "account_mismatch", "unknown",
}
STRATEGY_CONNECTIONS = {"connected", "degraded", "reconnecting", "offline", "unknown"}

# 契约 §1.3：E2 状态文件目录
STATUS_DIR = "exness_strategy_status"

# 契约 §2.1 默认阈值
HEARTBEAT_STALE_SECONDS = 15
# E1 无法精确判断交易时段/周期，采用保守的行情过期阈值（超过即视为关键数据过期）。
DATA_STALE_SECONDS = 300
# 手动下单没有策略上下文时，用 tick 时间判定数据新鲜度（休市/无报价按过期处理）。
TICK_STALE_SECONDS = 900
PROBE_CACHE_TTL = 2.0

GOLD_STRATEGY_IDS = (
    "gold_trade", "gold_trade_guard", "gold_score_gate",
    "gold_box_hedge", "gold_donchian",
)

# Exness 侧全部策略 ID（含 BTC 新策略）；GOLD_STRATEGY_IDS 保留给只看黄金的旧逻辑。
EXNESS_STRATEGY_IDS = GOLD_STRATEGY_IDS + ("btc_trade_guard",)

_TERMINAL_NAMES = {"terminal.exe", "terminal64.exe"}
_probe_lock = threading.Lock()
_probe_cache: dict[str, Any] = {"result": None, "at": 0.0}
_terminal_lock = threading.Lock()
_terminal_cache: dict[str, Any] = {"exists": None, "at": 0.0}


class TradeGateError(Exception):
    """结构化拒绝：由 main.py 的统一异常处理器转成 detail/code/reason/state。"""

    def __init__(self, code: str, detail: str, status: int = 503,
                 reason: str = "", state: str = "") -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status
        self.reason = reason or detail
        self.state = state


# ----------------------------------------------------------------------
# 时间 / 掩码工具
# ----------------------------------------------------------------------

def utc_iso(dt: datetime | None = None) -> str:
    """UTC RFC 3339 时间串（例 2026-12-10T03:44:09+00:00）。"""
    value = dt or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def mask_login(login: Any) -> str:
    """账号只允许脱敏掩码：保留末 4 位。"""
    text = str(login or "").strip()
    if not text:
        return ""
    return "***" + text[-4:] if len(text) > 4 else "***" + text


def _parse_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _age_seconds(value: Any, now: datetime | None = None) -> int | None:
    dt = _parse_dt(value)
    if dt is None:
        return None
    ref = now or datetime.now(timezone.utc)
    return max(0, int((ref - dt).total_seconds()))


# ----------------------------------------------------------------------
# 终端进程只读探测
# ----------------------------------------------------------------------

def terminal_process_exists() -> bool:
    """检查 MT5 终端进程是否存在；不启动任何进程。

    psutil 不可用/扫描失败时返回 True（保守：交给后续 account_info 探测判定），
    避免误把在线终端报成 offline。
    """
    now = time.time()
    with _terminal_lock:
        cached = _terminal_cache.get("exists")
        if cached is not None and now - float(_terminal_cache.get("at", 0)) < PROBE_CACHE_TTL:
            return bool(cached)
    try:
        import psutil

        found = False
        for proc in psutil.process_iter(["name"]):
            try:
                if str(proc.info.get("name") or "").lower() in _TERMINAL_NAMES:
                    found = True
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        found = True
    with _terminal_lock:
        _terminal_cache["exists"] = found
        _terminal_cache["at"] = time.time()
    return found


def invalidate_probe_cache() -> None:
    """登录/登出后调用，避免沿用登录前的探测结果。"""
    with _probe_lock:
        _probe_cache["result"] = None
        _probe_cache["at"] = 0.0
    with _terminal_lock:
        _terminal_cache["exists"] = None
        _terminal_cache["at"] = 0.0


# ----------------------------------------------------------------------
# MT5 只读探测
# ----------------------------------------------------------------------

def _expected_account(exn: Any) -> dict[str, str]:
    cfg = getattr(exn, "runtime_cfg", None) or getattr(exn, "cfg", None) or {}
    login = str(cfg.get("login") or "").strip()
    server = str(cfg.get("server") or "").strip()
    # dry_run 是策略模拟开关，与 MT5 账户类型相互独立，绝不用来推断账户模式。
    mode = str(cfg.get("account_mode") or cfg.get("trade_mode") or "").strip().lower()
    if mode not in ("demo", "real"):
        low = server.lower()
        if "trial" in low or "demo" in low:
            mode = "demo"
        elif "real" in low:
            mode = "real"
        else:
            mode = ""
    return {"login": login, "server": server, "mode": mode}


def _do_probe(exn: Any, auth_state: dict) -> dict[str, Any]:
    checked_at = utc_iso()
    detail: dict[str, Any] = {"terminal_running": terminal_process_exists()}

    def make(state: str, account: str = "unverified", masked: str = "",
             server: str = "", mode: str = "", reason: str = "") -> dict[str, Any]:
        if state not in MT5_STATES:
            state = "unknown"
        return {
            "state": state,
            "account": account,
            "account_login_masked": masked,
            "server": server,
            "trade_mode": mode,
            "checked_at": checked_at,
            "reason": reason,
            "detail": detail,
        }

    # main.AUTH_STATE 是 {"binance": {...}, "exness": {"logged_in": ...}} 的嵌套结构；
    # 也兼容直接传扁平的 exness 子字典（单测/其他调用方）。
    _exness_auth = auth_state.get("exness") if isinstance(auth_state.get("exness"), dict) else auth_state
    if not bool(_exness_auth.get("logged_in")):
        return make("not_logged_in", reason="Exness 未登录，请先登录")
    if not detail["terminal_running"]:
        return make("offline", reason="MT5 终端离线")

    # 关键：只读探测方法，不调用 initialize/login，不拉起 terminal64.exe。
    raw = exn.probe_connection()
    detail["initialized"] = bool(raw.get("initialized"))
    if raw.get("error"):
        detail["probe_error"] = str(raw["error"])

    if not detail["initialized"]:
        return make("offline", reason="后端 MT5 会话未建立，终端可能被重启，请重新登录")
    acc = raw.get("account")
    if not isinstance(acc, dict):
        return make("recovering", reason="无法核验 MT5 账户，等待恢复完成")

    expected = _expected_account(exn)
    detail["expected_login_masked"] = mask_login(expected["login"])
    detail["expected_server"] = expected["server"]
    detail["expected_mode"] = expected["mode"]

    actual_masked = mask_login(acc.get("login"))
    actual_server = str(acc.get("server") or "")
    actual_mode = str(acc.get("trade_mode") or "unknown")
    problems: list[str] = []
    if expected["login"] and str(acc.get("login") or "") != expected["login"]:
        problems.append("账户号与期望不符")
    if expected["server"] and actual_server != expected["server"]:
        problems.append("服务器与期望不符")
    if not expected["mode"]:
        problems.append("期望账户模式无法判定（未配置且服务器名不可推断）")
    elif actual_mode == "unknown":
        problems.append("MT5 返回的账户模式无法判定")
    elif actual_mode != expected["mode"]:
        problems.append(f"账户模式不符（实际 {actual_mode}，期望 {expected['mode']}）")

    if problems:
        return make(
            "account_mismatch", account="mismatch", masked=actual_masked,
            server=actual_server, mode=actual_mode, reason="；".join(problems),
        )
    if not acc.get("trade_connected", True):
        return make(
            "recovering", account="verified", masked=actual_masked,
            server=actual_server, mode=actual_mode,
            reason="MT5 终端交易连接不可用，等待恢复",
        )

    # 关键行情可读性：账户/终端在线 ≠ 策略能读到 K 线。只读探测一次，
    # 结果放进 detail.market 扩展字段，不新增 state 枚举（冻结契约兼容）。
    # 测试替身未提供 probe_market 时跳过，保持既有自测行为。
    probe_market = getattr(exn, "probe_market", None)
    if callable(probe_market):
        try:
            detail["market"] = probe_market()
        except Exception as exc:
            detail["market"] = {
                "readable": False, "symbol": "", "timeframe": "M5",
                "reason": f"{type(exc).__name__}: {exc}",
            }
    return make(
        "connected", account="verified", masked=actual_masked,
        server=actual_server, mode=actual_mode, reason="",
    )


def probe_mt5(exn: Any, auth_state: dict, *, force: bool = False) -> dict[str, Any]:
    """返回冻结契约 §0 的 MT5 状态；2 秒内复用探测结果，避免高频读 MT5。"""
    now = time.time()
    if not force:
        with _probe_lock:
            cached = _probe_cache.get("result")
            if cached is not None and now - float(_probe_cache.get("at", 0)) < PROBE_CACHE_TTL:
                return dict(cached)
    result = _do_probe(exn, auth_state)
    with _probe_lock:
        _probe_cache["result"] = dict(result)
        _probe_cache["at"] = time.time()
    return result


def build_api_health(probe: dict[str, Any], mode: str) -> dict[str, Any]:
    """契约 §1.1：保留 ok/mode，新增 api/mt5/checked_at。"""
    return {
        "ok": True,
        "mode": mode,
        "api": "ok",
        "mt5": probe["state"],
        "checked_at": probe["checked_at"],
    }


def build_exness_health(probe: dict[str, Any]) -> dict[str, Any]:
    """契约 §1.2：保留 ok/platform/mt5_available，新增分状态字段。"""
    return {
        "ok": True,
        "platform": "exness",
        "mt5_available": probe["state"] == "connected",
        "api": "ok",
        "mt5": probe["state"],
        "account": probe["account"],
        "account_login_masked": probe["account_login_masked"],
        "server": probe["server"],
        "trade_mode": probe["trade_mode"],
        "checked_at": probe["checked_at"],
        "reason": probe["reason"],
        "detail": probe["detail"],
    }


# ----------------------------------------------------------------------
# 策略状态文件合并（契约 §1.3）
# ----------------------------------------------------------------------

def _status_path(root_dir: str, name: str) -> Path:
    return Path(root_dir) / "runtime" / STATUS_DIR / f"{name}.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _normalize_connection(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in STRATEGY_CONNECTIONS:
        return text
    # 兼容 E2 早期按 Spec §E1 写的 state 字段（契约 §0 的连接枚举更严格）
    mapping = {
        "ready": "connected", "starting": "unknown", "stopped": "offline",
        "data_unavailable": "degraded", "recovering": "reconnecting",
        "account_mismatch": "unknown",
    }
    return mapping.get(text, "unknown")


def read_strategy_runtime(root_dir: str, name: str, pid: Any) -> dict[str, Any]:
    """读取 E2 状态文件并对当前进程实例做 PID 守卫。

    返回的字段严格为契约 §1.3 白名单，绝不把状态文件里的凭证带出来。
    """
    empty = {
        "connection": "unknown",
        "heartbeat_at": None,
        "data_at": None,
        "data_age_seconds": None,
        "reason": "策略尚未上报状态",
        "daily_lock": {"locked": False, "kind": "", "at": ""},
        "boot_id": None,
        "boot_at": None,
        "positions_unprotected": 0,
    }
    path = _status_path(root_dir, name)
    data = _read_json(path)
    if data is None:
        return empty

    current_pid = int(pid) if pid else None
    file_pid = data.get("pid")
    try:
        file_pid = int(file_pid) if file_pid is not None else None
    except (TypeError, ValueError):
        file_pid = None

    if file_pid is None or current_pid is None or file_pid != current_pid:
        stale = dict(empty)
        stale["reason"] = "状态来自上一个进程（pid 不匹配）"
        return stale

    connection = _normalize_connection(data.get("connection") or data.get("state"))
    reason = str(data.get("reason") or "").strip()
    heartbeat = data.get("heartbeat_at")
    data_at = data.get("data_at")
    now = datetime.now(timezone.utc)
    hb_age = _age_seconds(heartbeat, now)
    data_age = _age_seconds(data_at, now)

    if hb_age is None or hb_age > HEARTBEAT_STALE_SECONDS:
        if connection in ("connected", "degraded"):
            connection = "degraded"
        reason = (reason + "；" if reason else "") + "心跳过期（超过 15 秒）"
    if data_age is not None and data_age > DATA_STALE_SECONDS:
        if connection == "connected":
            connection = "degraded"
        reason = (reason + "；" if reason else "") + "关键数据过期"

    # 当日锁：优先用 E2 上报值；缺失时回落共享 daily_risk 状态，保证跨进程一致。
    raw_lock = data.get("daily_lock")
    lock: dict[str, Any] = raw_lock if isinstance(raw_lock, dict) else {}
    persisted = daily_risk.get_lock(name)
    locked = bool(lock.get("locked")) if "locked" in lock else bool(persisted)
    kind = str(lock.get("kind") or lock.get("locked_kind") or
               (persisted.get("kind", "") if persisted else ""))
    at = str(lock.get("at") or lock.get("locked_at") or
              (persisted.get("at", "") if persisted else ""))
    try:
        unprotected = int(data.get("positions_unprotected") or 0)
    except (TypeError, ValueError):
        unprotected = 0

    return {
        "connection": connection,
        "heartbeat_at": heartbeat if _parse_dt(heartbeat) else None,
        "data_at": data_at if _parse_dt(data_at) else None,
        "data_age_seconds": data_age,
        "reason": reason,
        "daily_lock": {"locked": locked, "kind": kind, "at": at},
        "boot_id": str(data.get("boot_id") or "") or None,
        "boot_at": data.get("boot_at") if _parse_dt(data.get("boot_at")) else None,
        "positions_unprotected": unprotected,
    }


# ----------------------------------------------------------------------
# 交易入口闸门（契约 §1.4）
# ----------------------------------------------------------------------

def _state_error(probe: dict[str, Any]) -> TradeGateError | None:
    state = probe["state"]
    reason = probe["reason"]
    if state in ("not_logged_in", "offline"):
        return TradeGateError("MT5_OFFLINE", "MT5 终端离线或未登录，禁止新开仓",
                              503, reason, state)
    if state == "recovering":
        return TradeGateError("RECOVERING", "MT5 恢复中，禁止新开仓",
                              503, reason, state)
    if state == "unknown":
        return TradeGateError("MT5_OFFLINE", "MT5 状态无法判定，禁止新开仓",
                              503, reason, state)
    if state == "account_mismatch":
        return TradeGateError("ACCOUNT_MISMATCH", "MT5 账户/服务器/模式与期望不符，禁止新开仓",
                              409, reason, state)
    if probe["account"] != "verified":
        return TradeGateError("ACCOUNT_UNVERIFIED", "无法核验 MT5 账户，禁止新开仓",
                              409, reason, state)
    return None


def check_data_freshness(exn: Any, *, symbol: str, root_dir: str,
                         strategy_id: str | None, pid: Any) -> None:
    """数据新鲜度闸门。手动单看 tick，策略单看 E2 心跳/数据时间。"""
    if strategy_id:
        runtime = read_strategy_runtime(root_dir, strategy_id, pid)
        if runtime["connection"] in ("offline", "unknown"):
            raise TradeGateError(
                "DATA_STALE", f"策略 {strategy_id} 未上报有效状态，禁止新开仓",
                409, runtime["reason"], runtime["connection"],
            )
        if runtime["connection"] == "reconnecting":
            raise TradeGateError(
                "RECONCILE_PENDING", f"策略 {strategy_id} 正在重连/对账，禁止新开仓",
                409, runtime["reason"], runtime["connection"],
            )
        age = runtime["data_age_seconds"]
        if age is None or age > DATA_STALE_SECONDS:
            raise TradeGateError(
                "DATA_STALE", f"策略 {strategy_id} 关键数据过期，禁止新开仓",
                409, runtime["reason"], runtime["connection"],
            )
        return

    # 手动下单无策略上下文：先看 tick 新鲜度，再核对关键 K 线可读性。
    # 本次故障特征是 tick 可读但 copy_rates 失败，只看 tick 会误放行开仓。
    try:
        tick = exn.get_tick(symbol)
        age = int(time.time()) - int(tick.get("time") or 0)
    except Exception as exc:
        raise TradeGateError("DATA_STALE", f"行情数据不可用：{exc}", 409,
                             "tick 读取失败", "degraded") from None
    if age < 0 or age > TICK_STALE_SECONDS:
        raise TradeGateError("DATA_STALE", "行情数据过期，禁止新开仓", 409,
                             f"{symbol} tick 已有 {max(0, age)} 秒未更新", "degraded")

    probe_market = getattr(exn, "probe_market", None)
    if callable(probe_market):
        try:
            market = probe_market(symbol=symbol)
        except Exception as exc:
            market = {"readable": False, "reason": f"{type(exc).__name__}: {exc}"}
        if not market.get("readable"):
            raise TradeGateError(
                "DATA_UNAVAILABLE",
                f"关键行情（K线）不可读，禁止新开仓：{market.get('reason', '')}",
                503, market.get("reason", "K线读取失败"), "degraded",
            )


def check_daily_lock(strategy_id: str | None) -> None:
    """当日锁闸门。手动单检查五支黄金策略，任一锁定即拒绝新开仓。"""
    ids = (strategy_id,) if strategy_id else GOLD_STRATEGY_IDS
    locked: list[str] = []
    for sid in ids:
        row = daily_risk.get_lock(sid)
        if row:
            kind = str(row.get("kind", ""))
            locked.append(f"{sid}（{kind}）" if kind else sid)
    if locked:
        raise TradeGateError(
            "DAILY_LOCKED", "当日风控锁定，禁止新开仓（已有持仓仍可平仓）", 423,
            "已锁定策略：" + "、".join(locked), "",
        )


def check_trade_gate(exn: Any, auth_state: dict, root_dir: str, *,
                     symbol: str, strategy_id: str | None = None,
                     pid: Any = None) -> dict[str, Any]:
    """手动 + 策略共用的开仓闸门：MT5 状态 → 账户 → 数据新鲜度 → 当日锁。"""
    probe = probe_mt5(exn, auth_state)
    err = _state_error(probe)
    if err:
        raise err
    check_data_freshness(exn, symbol=symbol, root_dir=root_dir,
                         strategy_id=strategy_id, pid=pid)
    check_daily_lock(strategy_id)
    return probe


def check_start_gate(exn: Any, auth_state: dict) -> dict[str, Any]:
    """策略启动闸门：账户、服务器、账户模式必须与 MT5 实际返回值一致。"""
    probe = probe_mt5(exn, auth_state)
    err = _state_error(probe)
    if err:
        # 启动接口对账户/服务器/模式不符统一用 ACCOUNT_MISMATCH（契约 §1.4）。
        if err.code == "ACCOUNT_MISMATCH":
            raise err
        raise TradeGateError(err.code, err.detail, err.status, err.reason, err.state)
    return probe


def strategy_context_env(probe: dict[str, Any], exn: Any) -> dict[str, str]:
    """启动上下文：把已核验的账户模式/服务器/账号传给子进程（不含密码/path/key）。"""
    expected = _expected_account(exn)
    return {
        "EXNESS_EXPECTED_LOGIN": expected["login"],
        "EXNESS_EXPECTED_SERVER": expected["server"],
        "EXNESS_ACCOUNT_MODE": probe["trade_mode"],
        "EXNESS_ACCOUNT_VERIFIED_AT": probe["checked_at"],
    }
