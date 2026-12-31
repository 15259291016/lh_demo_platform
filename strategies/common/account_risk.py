#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""账户级总亏损熔断（策略进程与后端共用）
=========================================================

设计要点
--------
1. 账户级风控优先于策略级：一旦锁定，所有策略禁止新开仓。
2. 触发/解除由后端写入 ``runtime/account_risk_state.json``，
   策略进程每轮只读该文件 → 单一写入方，避免多进程抢占。
3. 默认只阻断新开仓（block_new_entries），绝不自动平仓。
4. 状态绑定 ``server:login`` 与日期：账户身份改变不复用旧账户锁；
   换日默认仍需人工复核（manual_resume_required）。
5. 所有写入采用临时文件 + 原子替换。

本模块不做下单，只负责配置 / 状态读写 / 判定。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from typing import Any

import trading_day  # 交易日边界（每日 07:00 切日）

# 本文件位于 <root>/strategies/common/account_risk.py
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(_ROOT, "runtime")
CONFIG_PATH = os.path.join(RUNTIME_DIR, "account_risk.json")
STATE_PATH = os.path.join(RUNTIME_DIR, "account_risk_state.json")

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "mode": "principal_pct",
    "daily_loss_limit": 2.0,      # 日亏损占日初本金 %（principal_pct）或 USD（usd）
    "max_floating_loss": 1.0,
    "max_consecutive_losses": 5,
    "action": "block_new_entries",
    "close_positions": False,      # 恒为 False：不允许自动平仓
    "manual_resume_required": True,
}
VALID_MODES = ("usd", "principal_pct")
_LOCK = threading.Lock()


# ── 通用工具 ────────────────────────────────────────────────────────────
def today_str() -> str:
    """当前交易日标签（每日 07:00 切日，见 trading_day）。"""
    return trading_day.day_str()


def _now_str() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp_acct_", suffix=".json")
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


def _read_json(path: str) -> dict | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def account_key(login: Any, server: Any) -> str:
    return f"{server}:{login}"


# ── 配置 ────────────────────────────────────────────────────────────────
def load_config() -> dict:
    raw = _read_json(CONFIG_PATH) or {}
    cfg = dict(DEFAULT_CONFIG)
    for k in DEFAULT_CONFIG:
        if k in raw:
            cfg[k] = raw[k]
    mode = str(cfg.get("mode", "principal_pct")).lower().strip()
    if mode not in VALID_MODES:
        mode = "principal_pct"
    cfg["mode"] = mode
    # 安全红线：无论配置写什么，都不允许自动平仓。
    cfg["close_positions"] = False
    if str(cfg.get("action", "")).lower() not in ("block_new_entries",):
        cfg["action"] = "block_new_entries"
    for key in ("daily_loss_limit", "max_floating_loss", "max_consecutive_losses"):
        cfg[key] = max(0.0, _num(cfg.get(key, 0.0)))
    cfg["enabled"] = bool(cfg.get("enabled", False))
    cfg["manual_resume_required"] = bool(cfg.get("manual_resume_required", True))
    return cfg


def save_config(patch: dict) -> dict:
    with _LOCK:
        cfg = load_config()
        for k in DEFAULT_CONFIG:
            if k in (patch or {}):
                cfg[k] = patch[k]
        cfg["close_positions"] = False  # 强制红线
        mode = str(cfg.get("mode", "principal_pct")).lower().strip()
        cfg["mode"] = mode if mode in VALID_MODES else "principal_pct"
        cfg["action"] = "block_new_entries"
        for key in ("daily_loss_limit", "max_floating_loss", "max_consecutive_losses"):
            cfg[key] = max(0.0, _num(cfg.get(key, 0.0)))
        cfg["enabled"] = bool(cfg.get("enabled", False))
        cfg["manual_resume_required"] = bool(cfg.get("manual_resume_required", True))
        _atomic_write(CONFIG_PATH, cfg)
        return cfg


# ── 状态（账户身份绑定 + 换日规则）──────────────────────────────────────
def load_state() -> dict:
    return _read_json(STATE_PATH) or {}


def get_lock(login: Any, server: Any) -> dict | None:
    """返回当前账户生效的熔断锁；账户身份不符或跨日规则不满足时返回 None。"""
    state = load_state()
    row = state.get("lock")
    if not isinstance(row, dict) or not row.get("locked"):
        return None
    if str(row.get("account_key", "")) != account_key(login, server):
        return None  # 账户身份改变，不复用旧账户锁
    # 换日：默认要求人工复核解锁，不自动放行
    if str(row.get("date", "")) != today_str():
        cfg = load_config()
        if cfg.get("manual_resume_required", True):
            return row  # 仍锁定，需人工 resume
        return None
    return row


def is_locked(login: Any, server: Any) -> bool:
    return get_lock(login, server) is not None


def evaluate_and_lock(*, login: Any, server: Any, realized: float, floating: float,
                      principal: float, consecutive_losses: int = 0) -> dict:
    """按当前聚合盈亏判定是否触发熔断；触发则持久化锁定，返回最新锁状态。

    由后端在聚合完全策略后调用（单一写入方）。触发后不改变任何持仓。
    """
    cfg = load_config()
    result = {
        "ok": True, "triggered": False, "already_locked": False,
        "cfg_enabled": cfg.get("enabled", False), "lock": None,
    }
    if not cfg.get("enabled", False):
        result["lock"] = get_lock(login, server)
        return result
    if is_locked(login, server):
        result["already_locked"] = True
        result["lock"] = get_lock(login, server)
        return result

    realized = _num(realized)
    floating = _num(floating)
    principal = max(0.0, _num(principal))
    mode = cfg.get("mode", "principal_pct")

    def threshold(pct_or_usd: float) -> float:
        if mode == "principal_pct":
            return principal * max(0.0, pct_or_usd) / 100.0
        return max(0.0, pct_or_usd)

    daily_limit = threshold(cfg.get("daily_loss_limit", 0.0))
    float_limit = threshold(cfg.get("max_floating_loss", 0.0))
    max_consec = int(cfg.get("max_consecutive_losses", 0) or 0)

    reasons: list[str] = []
    if daily_limit > 0 and realized <= -daily_limit:
        reasons.append(f"已实现亏损 {realized:.2f} 超过日亏限额 {daily_limit:.2f} USD")
    if float_limit > 0 and floating <= -float_limit:
        reasons.append(f"浮动亏损 {floating:.2f} 超过浮亏限额 {float_limit:.2f} USD")
    if max_consec > 0 and consecutive_losses >= max_consec:
        reasons.append(f"连续亏损 {consecutive_losses} 笔达到上限 {max_consec}")

    if not reasons:
        result["lock"] = None
        return result

    row = {
        "locked": True,
        "account_key": account_key(login, server),
        "login": str(login),
        "server": str(server),
        "date": today_str(),
        "reason": "；".join(reasons),
        "realized": round(realized, 2),
        "floating": round(floating, 2),
        "principal": round(principal, 2),
        "consecutive_losses": consecutive_losses,
        "at": _now_str(),
        "action": cfg.get("action", "block_new_entries"),
        "close_positions": False,
    }
    with _LOCK:
        state = load_state()
        state["lock"] = row
        state.setdefault("audit", []).append(row)
        state["audit"] = state["audit"][-50:]  # 保留最近 50 条
        _atomic_write(STATE_PATH, state)
    result["triggered"] = True
    result["lock"] = row
    return result


def manual_resume(login: Any, server: Any, *, note: str = "") -> dict:
    """人工解除熔断（审计留痕）。账户身份必须匹配。"""
    with _LOCK:
        state = load_state()
        row = state.get("lock")
        if not isinstance(row, dict) or not row.get("locked"):
            return {"ok": True, "cleared": False, "reason": "当前无熔断锁"}
        if str(row.get("account_key", "")) != account_key(login, server):
            return {"ok": False, "cleared": False, "reason": "账户身份不符，拒绝解除"}
        state.setdefault("audit", []).append({
            **row, "resumed": True, "resume_note": note, "resumed_at": _now_str(),
        })
        state["audit"] = state["audit"][-50:]
        state["lock"] = {}
        _atomic_write(STATE_PATH, state)
    return {"ok": True, "cleared": True, "name": "account", "at": _now_str()}


def view(login: Any, server: Any) -> dict:
    """给前端的只读视图。"""
    cfg = load_config()
    lock = get_lock(login, server)
    state = load_state()
    return {
        "ok": True,
        "enabled": cfg.get("enabled", False),
        "config": cfg,
        "locked": lock is not None,
        "lock": lock,
        "account_key": account_key(login, server),
        "today": today_str(),
        "audit_tail": (state.get("audit") or [])[-10:],
    }
