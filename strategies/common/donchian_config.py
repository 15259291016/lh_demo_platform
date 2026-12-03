#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""严格唐奇安突破策略的独立运行配置。

配置由前端「策略」页维护，落盘到 runtime/donchian.json；策略每轮按 mtime 热加载。
默认且强制安全值为 dry_run=True：想切换真实下单必须同时提交 allow_live=True
与 live_confirmation="LIVE"，避免误触即发真单。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "runtime" / "donchian.json"

VALID_TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")
DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "updated_at": "",
    "strategy": "gold_donchian",
    "label": "唐奇安严格突破",
    "symbol": "XAUUSDm",
    "timeframe": "M5",
    "donchian_period": 20,
    "magic": 20260410,
    "deviation": 30,
    "loop_seconds": 1.0,
    "dry_run": True,
    # 严格口径：只认已收盘K线相对前 N 根通道的突破；反向突破立即平仓并反手。
    "use_closed_bar_only": True,
    "reverse_on_opposite": True,
    "max_positions": 1,
    "allow_extra_indicator_filters": False,
}

_CACHE: dict[str, Any] = {"mtime": None, "data": None}


def _num(value: Any, default: float, lo: float, hi: float, integer: bool = False) -> float | int:
    try:
        out = float(value)
    except (TypeError, ValueError):
        out = default
    out = max(lo, min(out, hi))
    if integer:
        return int(round(out))
    return round(out, 2)


def normalize(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    cfg = dict(DEFAULT_CONFIG)
    tf = str(src.get("timeframe", cfg["timeframe"])).upper().strip()
    cfg["timeframe"] = tf if tf in VALID_TIMEFRAMES else cfg["timeframe"]
    cfg["symbol"] = str(src.get("symbol", cfg["symbol"])).strip() or cfg["symbol"]
    cfg["donchian_period"] = _num(src.get("donchian_period", 20), 20, 2, 200, integer=True)
    cfg["magic"] = _num(src.get("magic", 20260410), 20260410, 1, 2_147_483_647, integer=True)
    cfg["deviation"] = _num(src.get("deviation", 30), 30, 0, 500, integer=True)
    cfg["loop_seconds"] = _num(src.get("loop_seconds", 1.0), 1.0, 0.2, 60.0)
    cfg["dry_run"] = bool(src.get("dry_run", True))
    cfg["updated_at"] = str(src.get("updated_at", "") or "")
    # 这些是策略定义，不允许从配置改成带过滤器的版本。
    cfg["use_closed_bar_only"] = True
    cfg["reverse_on_opposite"] = True
    cfg["max_positions"] = 1
    cfg["allow_extra_indicator_filters"] = False
    return cfg


def default_config() -> dict[str, Any]:
    return normalize({})


def load_config(force: bool = False) -> dict[str, Any]:
    """读取配置；文件不存在或损坏时返回安全默认值，不自动覆盖坏文件。"""
    try:
        mtime = _PATH.stat().st_mtime_ns
    except OSError:
        mtime = None
        if not force and _CACHE["data"] is not None:
            return _CACHE["data"]
        cfg = default_config()
        _CACHE.update({"mtime": mtime, "data": cfg})
        return cfg

    if not force and _CACHE["data"] is not None and _CACHE["mtime"] == mtime:
        return _CACHE["data"]

    try:
        raw = json.loads(_PATH.read_text(encoding="utf-8"))
        cfg = normalize(raw)
    except (OSError, json.JSONDecodeError, TypeError):
        cfg = default_config()
    _CACHE.update({"mtime": mtime, "data": cfg})
    return cfg


def _atomic_write(cfg: dict[str, Any]) -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(_PATH.parent), prefix=".tmp_donchian_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _PATH)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """合并保存。切真实下单必须显式 allow_live + 口令，否则强行保持模拟。"""
    if not isinstance(patch, dict):
        raise ValueError("配置格式错误")
    current = load_config(force=True)
    merged = dict(current)
    for key in ("symbol", "timeframe", "donchian_period", "deviation", "loop_seconds"):
        if key in patch:
            merged[key] = patch[key]

    requested_live = "dry_run" in patch and not bool(patch["dry_run"])
    allow_live = bool(patch.get("allow_live"))
    confirmation = str(patch.get("live_confirmation") or "").strip().upper()
    # 从模拟切到真实需要双重确认；已经处于真实模式的后续参数修改不重复弹确认。
    if requested_live and bool(current["dry_run"]) and not (allow_live and confirmation == "LIVE"):
        raise ValueError("启用真实下单需要二次确认，请重新确认后再保存")
    merged["dry_run"] = not requested_live
    merged["version"] = 1
    merged["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    out = normalize(merged)
    # normalize 会清掉 updated_at 之外的字段，再写回时间
    out["updated_at"] = merged["updated_at"]
    _atomic_write(out)
    _CACHE.update({"mtime": _PATH.stat().st_mtime_ns, "data": out})
    return out
