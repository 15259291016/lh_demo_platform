#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USOIL 15 分钟状态预测策略的独立运行配置。

配置落盘 runtime/usoil_regime_15m.json，策略每轮按 mtime 热加载。
默认且强制安全值为 dry_run=True：想切真实下单必须同时提交 allow_live=True
与 live_confirmation="LIVE"，避免误触即发真单。

标签口径参数（label_*）同时供离线训练与线上推理使用，两边必须一致，
因此这四个值只允许整体调整，不允许线上偷偷改口径。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "runtime" / "usoil_regime_15m.json"

VALID_TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")
VALID_PREDICTORS = ("stub", "model")

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "updated_at": "",
    "strategy": "usoil_regime_15m",
    "label": "USOIL 15分钟状态预测",
    "symbol": "USOILm",
    "timeframe": "M1",
    # 预测窗口：未来多少分钟的行情状态
    "horizon_minutes": 15,
    # 每次取多少根 K 线（需覆盖 60 分钟特征窗口 + 余量）
    "bars": 240,
    # magic 20261219：20261218 已归 usoil_volrisk（承接其 EA 实盘成交）。
    # 本策略是 dry_run 演示版，从未下过单，改 magic 无历史影响。
    "magic": 20261219,
    "deviation": 30,
    "loop_seconds": 5.0,
    # 数据陈旧保护：最新已收盘K线距今超过该分钟数就拒绝决策（终端重同步历史时会出现）
    "max_staleness_minutes": 5,
    "dry_run": True,
    # 预测器：stub=占位规则（不是模型）；model=加载 model_path 指向的真实模型
    "predictor": "stub",
    "model_path": "",
    # 决策阈值：拉升概率 >= p_rally_threshold 才做多；下跌同理做空
    "p_rally_threshold": 0.55,
    "p_decline_threshold": 0.55,
    # 预测为洗盘时是否平掉已有仓位（False=只不开新仓，保持原仓）
    "flat_on_wash": False,
    "max_positions": 1,
    # 止损止盈点数（0 = 不设置，演示阶段默认不设）
    "sl_points": 0,
    "tp_points": 0,
    # 标签口径（美元）：与离线训练保持一致
    "label_rally_min": 0.25,
    "label_decline_min": 0.25,
    "label_eff_min": 0.40,
    "label_band": 0.25,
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
    return round(out, 4)


def normalize(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    cfg = dict(DEFAULT_CONFIG)

    tf = str(src.get("timeframe", cfg["timeframe"])).upper().strip()
    cfg["timeframe"] = tf if tf in VALID_TIMEFRAMES else cfg["timeframe"]
    cfg["symbol"] = str(src.get("symbol", cfg["symbol"])).strip() or cfg["symbol"]
    cfg["horizon_minutes"] = _num(src.get("horizon_minutes", 15), 15, 1, 240, integer=True)
    cfg["bars"] = _num(src.get("bars", 240), 240, 80, 2000, integer=True)
    cfg["magic"] = _num(src.get("magic", 20261219), 20261219, 1, 2_147_483_647, integer=True)
    cfg["deviation"] = _num(src.get("deviation", 30), 30, 0, 500, integer=True)
    cfg["loop_seconds"] = _num(src.get("loop_seconds", 5.0), 5.0, 0.2, 300.0)
    cfg["max_staleness_minutes"] = _num(src.get("max_staleness_minutes", 5), 5, 1, 1440)
    cfg["dry_run"] = bool(src.get("dry_run", True))
    cfg["updated_at"] = str(src.get("updated_at", "") or "")

    pred = str(src.get("predictor", cfg["predictor"])).lower().strip()
    cfg["predictor"] = pred if pred in VALID_PREDICTORS else cfg["predictor"]
    cfg["model_path"] = str(src.get("model_path", "") or "").strip()

    cfg["p_rally_threshold"] = _num(src.get("p_rally_threshold", 0.55), 0.55, 0.0, 1.0)
    cfg["p_decline_threshold"] = _num(src.get("p_decline_threshold", 0.55), 0.55, 0.0, 1.0)
    cfg["flat_on_wash"] = bool(src.get("flat_on_wash", False))
    cfg["max_positions"] = _num(src.get("max_positions", 1), 1, 1, 10, integer=True)
    cfg["sl_points"] = _num(src.get("sl_points", 0), 0, 0, 100000, integer=True)
    cfg["tp_points"] = _num(src.get("tp_points", 0), 0, 0, 100000, integer=True)

    cfg["label_rally_min"] = _num(src.get("label_rally_min", 0.25), 0.25, 0.01, 50.0)
    cfg["label_decline_min"] = _num(src.get("label_decline_min", 0.25), 0.25, 0.01, 50.0)
    cfg["label_eff_min"] = _num(src.get("label_eff_min", 0.40), 0.40, 0.0, 1.0)
    cfg["label_band"] = _num(src.get("label_band", 0.25), 0.25, 0.01, 50.0)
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
    fd, tmp = tempfile.mkstemp(dir=str(_PATH.parent), prefix=".tmp_usoil_regime_", suffix=".json")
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
    for key in (
        "symbol", "timeframe", "horizon_minutes", "bars", "deviation", "loop_seconds",
        "max_staleness_minutes", "predictor", "model_path", "p_rally_threshold",
        "p_decline_threshold", "flat_on_wash", "sl_points", "tp_points",
        "label_rally_min", "label_decline_min", "label_eff_min", "label_band",
    ):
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
    out["updated_at"] = merged["updated_at"]
    _atomic_write(out)
    _CACHE.update({"mtime": _PATH.stat().st_mtime_ns, "data": out})
    return out
