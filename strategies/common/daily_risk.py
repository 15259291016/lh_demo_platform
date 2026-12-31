#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单日止盈止损统一风控模块（策略进程与后端共用）
=========================================================

设计要点
--------
1. 参数只在前端界面维护，落盘到 ``runtime/daily_risk.json``。
   策略每轮读取（按 mtime 缓存），界面上改完无需重启策略即可生效。
2. 判定口径：当日「已实现盈亏 + 当前浮动盈亏」。
   已实现按 MT5 成交历史（出场分腿）统计，浮动取该策略当前持仓的 profit 之和。
3. 触发后由策略自行市价强平，并写入 ``runtime/daily_risk_state.json``
   做当日锁定；下一交易日 07:00 依据交易日标签自动失效。
4. 本模块不做任何下单动作，只负责「配置 + 判定 + 状态记录」，
   平仓由各策略用自己的下单通道完成（保证下单参数与策略一致）。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timedelta
from typing import Any, Iterable

import trading_day  # 交易日边界（每日 07:00 切日）
import strategy_base  # 策略基类：全局止盈止损开关（setting.json GLOBAL_TP_SL，启动时读取一次）

# ── 路径 ────────────────────────────────────────────────────────────────
# 本文件位于 <root>/strategies/common/daily_risk.py
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(_ROOT, "runtime")
CONFIG_PATH = os.path.join(RUNTIME_DIR, "daily_risk.json")
STATE_PATH = os.path.join(RUNTIME_DIR, "daily_risk_state.json")
START_BALANCE_PATH = os.path.join(RUNTIME_DIR, "daily_risk_start_balance.json")

# ── 默认策略清单 ────────────────────────────────────────────────────────
# enabled 默认关闭以外的策略不受影响；金额单位 USD，mode 支持 usd / principal_pct
DEFAULT_STRATEGIES: dict[str, dict] = {
    "gold_trade": {
        "label": "黄金快攻",
        "section": "EXNESS_FUN",
        "enabled": True,
        "mode": "usd",
        "target": 45.0,
        "stop": 100.0,
    },
    "gold_box_hedge": {
        "label": "箱体对冲",
        "section": "EXNESS_HEDGE_BOX",
        "enabled": True,
        "mode": "usd",
        "target": 80.0,
        "stop": 60.0,
    },
    # 严格唐奇安策略默认不加账户级止盈止损，避免任何非唐奇安的提前出场。
    "gold_donchian": {
        "label": "唐奇安严格突破",
        "section": "EXNESS_DONCHIAN",
        "enabled": False,
        "mode": "usd",
        "target": 0.0,
        "stop": 0.0,
    },
    # 评分门槛实验：默认关闭单日风控，避免提前出场干扰评分效果验证
    "gold_score_gate": {
        "label": "评分门槛实验",
        "section": "EXNESS_FUN",
        "enabled": False,
        "mode": "usd",
        "target": 0.0,
        "stop": 0.0,
    },
    # 黄金快攻护栏版：与母本当前生效值一致（按本金 60%/20%）
    "gold_trade_guard": {
        "label": "黄金快攻护栏版",
        "section": "gold_trade_guard_params",
        "enabled": True,
        "mode": "principal_pct",
        "target": 60.0,
        "stop": 20.0,
    },
    # USOIL 阶段记忆+振幅法：默认关闭单日风控，避免非策略因素提前出场改变已实测口径。
    # 需要账户级保护时在前端「单日止盈止损」面板开启；触发后强平并锁当日。
    "usoil_volrisk": {
        "label": "USOIL 阶段记忆+振幅法",
        "section": "",
        "enabled": False,
        "mode": "usd",
        "target": 0.0,
        "stop": 0.0,
    },
    # BTC 快攻护栏版：新策略上线先关闭单日风控，观察信号与护栏表现；
    # 需要时在前端「单日止盈止损」面板启用。BTC 波动远大于黄金，阈值须按实测再定。
    "btc_trade_guard": {
        "label": "BTC快攻护栏版",
        "section": "btc_trade_guard_params",
        "enabled": False,
        "mode": "principal_pct",
        "target": 60.0,
        "stop": 20.0,
    },
}

VALID_MODES = ("usd", "principal_pct")


# ══════════════════════════════════════════════════════════════════════
# 通用工具
# ══════════════════════════════════════════════════════════════════════
def today_str() -> str:
    """当前交易日标签（每日 07:00 切日，见 trading_day）。"""
    return trading_day.day_str()


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ensure_runtime() -> None:
    os.makedirs(RUNTIME_DIR, exist_ok=True)


def _atomic_write(path: str, payload: dict) -> None:
    """先写临时文件再替换，避免读写竞争读到半截文件。"""
    _ensure_runtime()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp_dr_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _read_json(path: str) -> dict | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# ══════════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════════
_CFG_CACHE: dict[str, Any] = {"sig": None, "data": None}


def _normalize_entry(name: str, raw: dict | None, fallback: dict | None = None) -> dict:
    src = raw if isinstance(raw, dict) else {}
    base = fallback if isinstance(fallback, dict) else {}
    mode = str(src.get("mode", base.get("mode", "usd"))).lower().strip()
    if mode not in VALID_MODES:
        mode = "usd"
    return {
        "label": str(src.get("label", base.get("label", name))),
        "section": str(src.get("section", base.get("section", ""))),
        "enabled": bool(src.get("enabled", base.get("enabled", False))),
        "mode": mode,
        "target": max(0.0, _num(src.get("target", base.get("target", 0.0)))),
        "stop": max(0.0, _num(src.get("stop", base.get("stop", 0.0)))),
    }


def default_config() -> dict:
    return {
        "version": 1,
        "updated_at": "",
        "strategies": {k: dict(v) for k, v in DEFAULT_STRATEGIES.items()},
    }


def load_config(force: bool = False) -> dict:
    """读取配置。文件不存在时返回默认值（不自动落盘，避免覆盖用户设置）。"""
    try:
        st = os.stat(CONFIG_PATH)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None

    if not force and _CFG_CACHE["sig"] == sig and _CFG_CACHE["data"] is not None:
        return _CFG_CACHE["data"]

    raw = _read_json(CONFIG_PATH) or {}
    strategies_raw = raw.get("strategies")
    if not isinstance(strategies_raw, dict):
        strategies_raw = {}

    names = list(DEFAULT_STRATEGIES.keys())
    for extra in strategies_raw.keys():
        if extra not in names:
            names.append(extra)

    strategies = {
        name: _normalize_entry(name, strategies_raw.get(name), DEFAULT_STRATEGIES.get(name))
        for name in names
    }

    data = {
        "version": int(_num(raw.get("version", 1), 1)),
        "updated_at": str(raw.get("updated_at", "") or ""),
        "strategies": strategies,
    }
    _CFG_CACHE["sig"] = sig
    _CFG_CACHE["data"] = data
    return data


def save_config(entries: dict[str, dict]) -> dict:
    """保存配置（前端调用）。entries: {name: {enabled, mode, target, stop}}"""
    current = load_config(force=True)
    merged = {k: dict(v) for k, v in current["strategies"].items()}

    for name, patch in (entries or {}).items():
        if not isinstance(patch, dict):
            continue
        base = merged.get(name) or DEFAULT_STRATEGIES.get(name) or {"label": name}
        merged[name] = _normalize_entry(name, {**base, **patch}, base)

    payload = {
        "version": int(current.get("version", 1)),
        "updated_at": _now_str(),
        "strategies": merged,
    }
    _atomic_write(CONFIG_PATH, payload)
    load_config(force=True)
    return payload


def get_entry(name: str) -> dict | None:
    return load_config().get("strategies", {}).get(name)


def resolve_amount(entry: dict, principal: float, key: str) -> float:
    """把配置项换算成 USD 金额。principal_pct 模式下基准取不到则返回 0（视为未设限）。"""
    value = max(0.0, _num(entry.get(key, 0.0)))
    if str(entry.get("mode", "usd")).lower() == "principal_pct":
        if principal <= 0 or value <= 0:
            return 0.0
        return round(principal * value / 100.0, 2)
    return round(value, 2)


# ══════════════════════════════════════════════════════════════════════
# 本金基准
# ══════════════════════════════════════════════════════════════════════
_DAILY_BALANCE_CACHE: tuple[tuple, float] | None = None
_CAPTURED_START_BALANCES: set[tuple] = set()
_START_BALANCE_LOCK = threading.Lock()


def _snapshot_value(entry) -> float | None:
    """读取单个账户快照值，兼容旧格式（纯数字）与新格式（含 start_balance 的对象）。"""
    if isinstance(entry, dict):
        v = entry.get("start_balance")
    else:
        v = entry
    try:
        num = float(v)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _write_account_snapshot(day: str, server: str, login: int,
                            balance: float, source: str = "mt5.account_info.balance") -> None:
    """原子写入单个账户快照，保留同一天其它账户的记录（多账户隔离）。"""
    saved = _read_json(START_BALANCE_PATH) or {}
    accounts = saved.get("accounts", {}) if saved.get("date") == day else {}
    if not isinstance(accounts, dict):
        accounts = {}
    accounts[f"{server}:{login}"] = {
        "start_balance": round(max(0.0, balance), 2),
        "currency": "USD",
        "source": source,
        "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    _atomic_write(START_BALANCE_PATH, {"date": day, "accounts": accounts})


def capture_start_balance(account) -> None:
    """项目本次启动首次连接该账户时，保存当天的风控基准（按 server:login 隔离）。"""
    day = today_str()
    key = (account.login, account.server)
    with _START_BALANCE_LOCK:
        if key in _CAPTURED_START_BALANCES:
            return
        saved = _read_json(START_BALANCE_PATH) or {}
        accounts = saved.get("accounts", {}) if saved.get("date") == day else {}
        account_key = f"{account.server}:{account.login}"
        existing_entry = accounts.get(account_key) if isinstance(accounts, dict) else None
        existing = _snapshot_value(existing_entry)
        if existing is None:
            # 已有记录且有效时不覆盖，避免重启把日初基准改成盘中余额
            _write_account_snapshot(day, str(account.server), int(account.login),
                                    float(account.balance), "mt5.account_info.balance")
        elif not isinstance(existing_entry, dict) or not all(
            existing_entry.get(field) for field in ("currency", "source", "captured_at")
        ):
            # 兼容旧版多账户快照，只补元数据，不改变已经捕获的日初本金。
            _write_account_snapshot(day, str(account.server), int(account.login),
                                    existing, str((existing_entry or {}).get(
                                        "source", "mt5.account_info.balance")))
        _CAPTURED_START_BALANCES.add(key)


def day_opening_balance(mt5) -> float:
    """用当前余额减去本交易日的账面变动，还原本交易日开盘（07:00）时的余额。"""
    global _DAILY_BALANCE_CACHE
    now = datetime.now()
    start = trading_day.day_start(now)
    day_label = trading_day.day_str(now)
    before = mt5.account_info()
    if before is None:
        raise RuntimeError("读取账户余额失败")
    key = (before.login, before.server, day_label)
    startup = _read_json(START_BALANCE_PATH) or {}
    if startup.get("date") == day_label:
        accts = startup.get("accounts", {})
        if isinstance(accts, dict):
            value = _snapshot_value(accts.get(f"{before.server}:{before.login}"))
            if value is not None:
                return value
    cached = _DAILY_BALANCE_CACHE
    if cached is not None and cached[0] == key:
        return cached[1]

    start_ts = int(start.timestamp())
    # 略向前取 5 分钟，避免刚成交尚未落库的分腿被漏掉；余额一致性由下方守卫保证。
    end_ts = int((now + timedelta(minutes=5)).timestamp())
    deals = mt5.history_deals_get(start_ts, end_ts)
    after = mt5.account_info()
    if (deals is None or after is None or
            (after.login, after.server, after.balance) != (before.login, before.server, before.balance)
            or trading_day.day_str() != day_label):
        raise RuntimeError("读取期间账户或余额发生变化，或当日成交不可用")
    # 信用额度单独记在 account.credit，不属于 account.balance。
    delta = sum(d.profit + d.commission + d.swap + getattr(d, "fee", 0.0)
                for d in deals if d.type != mt5.DEAL_TYPE_CREDIT and start_ts <= d.time <= end_ts)
    value = round(max(0.0, before.balance - delta), 2)
    _DAILY_BALANCE_CACHE = (key, value)
    _ensure_runtime()
    # 保留同交易日其它账户快照，只覆盖当前账户；来源标记为反推。
    _write_account_snapshot(day_label, str(before.server),
                            int(before.login), value, "derived_from_deals")
    with _START_BALANCE_LOCK:
        _CAPTURED_START_BALANCES.add((before.login, before.server))
    return value


def strategy_day_balance(mt5) -> float:
    try:
        return day_opening_balance(mt5)
    except RuntimeError:
        return 0.0


def principal_from_deals(deals: Iterable[dict], current_balance: float) -> float:
    """推算本金基准：最近一次入金/出金之后的基准余额。

    deals 每项需含 {kind: "balance"|"trade", time: int, net: float}。
    该账户历史净入金可能为负（出入金混用），因此不能用净入金直接当本金。
    """
    balance_flows: list[dict] = []
    trade_times: list[tuple[int, float]] = []
    for d in deals or []:
        kind = str(d.get("kind", "trade"))
        if kind == "balance":
            balance_flows.append(d)
        else:
            trade_times.append((int(_num(d.get("time", 0))), _num(d.get("net", 0.0))))

    if not balance_flows:
        return round(max(0.0, _num(current_balance)), 2)

    last = max(balance_flows, key=lambda d: int(_num(d.get("time", 0))))
    last_time = int(_num(last.get("time", 0)))
    after = sum(net for ts, net in trade_times if ts >= last_time)
    base = _num(current_balance) - after
    if base <= 0:
        return round(max(0.0, _num(current_balance)), 2)
    return round(base, 2)


# ══════════════════════════════════════════════════════════════════════
# 判定
# ══════════════════════════════════════════════════════════════════════
GLOBAL_DISABLED_STATUS = "global_disabled"
GLOBAL_DISABLED_REASON = "全局止盈止损已关闭（调试，setting.json → GLOBAL_TP_SL.enabled=false）"


def global_tp_sl_enabled() -> bool:
    """全局止盈止损开关（StrategyBase 启动时从 setting.json 读入，仅启动时生效）。

    兜底：若某个进程没有显式调用 ``StrategyBase.load()``（例如尚未接线的策略脚本），
    首次使用时读一次默认 ``setting.json``，之后不再重读 —— 仍然是
    「每个进程只读一次、不热加载」，不会因为漏接而让开关失效。
    显式 ``load(setting_path)`` 之后调用会覆盖这个兜底值。
    """
    base = strategy_base.StrategyBase
    if not base.is_loaded():
        base.load()
    return base.tp_sl_enabled()


def evaluate(
    name: str,
    realized: float = 0.0,
    floating: float = 0.0,
    principal: float = 0.0,
) -> dict:
    """计算某策略当日状态。纯函数，不访问 MT5。

    status: disabled / global_disabled / ok / target / stop
    """
    entry = get_entry(name) or _normalize_entry(name, None, DEFAULT_STRATEGIES.get(name))
    target_usd = resolve_amount(entry, principal, "target")
    stop_usd = resolve_amount(entry, principal, "stop")
    total = round(_num(realized) + _num(floating), 2)

    # 全局调试开关：enabled=false 时单日止盈止损一律不判定、不锁、不显示锁。
    if not global_tp_sl_enabled():
        return {
            "name": name,
            "label": entry.get("label", name),
            "section": entry.get("section", ""),
            "enabled": bool(entry.get("enabled", False)),
            "mode": entry.get("mode", "usd"),
            "target": _num(entry.get("target", 0.0)),
            "stop": _num(entry.get("stop", 0.0)),
            "target_usd": target_usd,
            "stop_usd": stop_usd,
            "realized": round(_num(realized), 2),
            "floating": round(_num(floating), 2),
            "total": total,
            "status": GLOBAL_DISABLED_STATUS,
            "reason": GLOBAL_DISABLED_REASON,
            "locked": False,
            "locked_at": "",
            "locked_kind": "",
        }

    status = "ok"
    reason = ""
    if not entry.get("enabled", False):
        status = "disabled"
        reason = "未启用单日止盈止损"
    elif (entry["mode"] == "principal_pct" and principal <= 0
          and (entry["target"] > 0 or entry["stop"] > 0)):
        status = "balance_unavailable"
        reason = "当日期初余额不可用，等待后重试"
    else:
        # 止损优先判定：同一轮同时满足时按风险侧处理
        if stop_usd > 0 and total <= -stop_usd:
            status = "stop"
            reason = f"触及单日止损 {stop_usd:.2f} USD（今日 {total:+.2f}）"
        elif target_usd > 0 and total >= target_usd:
            status = "target"
            reason = f"达到单日止盈 {target_usd:.2f} USD（今日 {total:+.2f}）"

    lock = get_lock(name)
    return {
        "name": name,
        "label": entry.get("label", name),
        "section": entry.get("section", ""),
        "enabled": bool(entry.get("enabled", False)),
        "mode": entry.get("mode", "usd"),
        "target": _num(entry.get("target", 0.0)),
        "stop": _num(entry.get("stop", 0.0)),
        "target_usd": target_usd,
        "stop_usd": stop_usd,
        "realized": round(_num(realized), 2),
        "floating": round(_num(floating), 2),
        "total": total,
        "status": status,
        "reason": lock.get("reason", "") if lock else reason,
        "locked": bool(lock),
        "locked_at": lock.get("at", "") if lock else "",
        "locked_kind": lock.get("kind", "") if lock else "",
    }


# ══════════════════════════════════════════════════════════════════════
# 当日锁定状态
# ══════════════════════════════════════════════════════════════════════
def load_state() -> dict:
    data = _read_json(STATE_PATH) or {}
    return data if isinstance(data, dict) else {}


def get_lock(name: str) -> dict | None:
    """返回今日生效的锁定记录；跨日自动失效。

    全局止盈止损关闭（调试）时忽略已有锁定：返回 None，不再拦开仓。
    状态文件里的记录不删除，重新启用后当日原锁定仍然有效。
    """
    if not global_tp_sl_enabled():
        return None
    row = load_state().get(name)
    if not isinstance(row, dict):
        return None
    if str(row.get("date", "")) != today_str():
        return None
    if not row.get("triggered"):
        return None
    return row


def mark_triggered(name: str, kind: str, reason: str, realized: float, floating: float) -> dict:
    if not global_tp_sl_enabled():
        # 全局调试关闭：不写当日锁（策略调用方理论上不会走到这里，兜底防止误写）
        return {
            "date": today_str(), "triggered": False, "kind": "",
            "reason": GLOBAL_DISABLED_REASON,
            "realized": round(_num(realized), 2), "floating": round(_num(floating), 2),
            "total": round(_num(realized) + _num(floating), 2), "at": _now_str(),
        }
    state = load_state()
    row = {
        "date": today_str(),
        "triggered": True,
        "kind": kind,
        "reason": reason,
        "realized": round(_num(realized), 2),
        "floating": round(_num(floating), 2),
        "total": round(_num(realized) + _num(floating), 2),
        "at": _now_str(),
    }
    state[name] = row
    # 清理历史日期残留，避免文件无限增长
    keep = {k: v for k, v in state.items()
            if isinstance(v, dict) and str(v.get("date", "")) == today_str()}
    _atomic_write(STATE_PATH, keep)
    return row


def clear_state(name: str) -> bool:
    """解除当日锁定（界面「恢复交易」按钮）。"""
    state = load_state()
    if name not in state:
        return False
    state.pop(name, None)
    _atomic_write(STATE_PATH, state)
    return True


def clear_all_states() -> None:
    _atomic_write(STATE_PATH, {})


# ══════════════════════════════════════════════════════════════════════
# 成交聚合（供策略侧算当日已实现）
# ══════════════════════════════════════════════════════════════════════
def realized_today(deals: Iterable[dict], magic: int, day: str | None = None) -> tuple[float, int]:
    """按出场分腿统计当日已实现盈亏。

    deals 每项需含 {entry: int, magic: int, time: int, net: float}
    返回 (净盈亏, 平仓笔数)
    """
    day = day or today_str()
    total = 0.0
    count = 0
    for d in deals or []:
        if int(_num(d.get("magic", -1), -1)) != int(magic):
            continue
        if int(_num(d.get("entry", 0))) not in (1, 3):
            continue
        ts = int(_num(d.get("time", 0)))
        if not ts:
            continue
        if datetime.fromtimestamp(ts).strftime("%Y-%m-%d") != day:
            continue
        total += _num(d.get("net", 0.0))
        count += 1
    return round(total, 2), count
