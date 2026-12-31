#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""XAU 行情状态路由（策略侧共用，只过滤入场，不改信号口径）。

背景
----
同一套突破信号在不同的行情状态下期望差别很大：180 天 XAU M5 回测显示
「评分门槛策略」只在下跌方向有正期望，「收盘确认策略」只在强趋势或波动压缩时
有正期望。路由的作用是：当前处于什么走势，就只允许对应策略开仓。

标签口径（必须与离线回测 xau_regime_bt.regime_labels 完全一致）
----------------------------------------------------------------
    趋势强度 = |EMA8 - EMA21| / ATR        >= strong_threshold      -> strong
    波动状态 = ATR / 近 20 根 ATR 均值      <  compressed_threshold  -> compressed
                                            >  expanded_threshold    -> expanded
    方向     = EMA21[i] - EMA21[i-slope_bars] 的符号                 -> up / down / flat
    交易方向 = 调用方传入的 side            1 -> BUY, -1 -> SELL（虚拟维度，非 K 线算出）

全部只用「最后一根已收盘K线」及之前的数据，无未来函数。
索引约定：index=-2 表示最后一根已收盘K线（rates[-1] 为未完成K线）。

安全约定
--------
* 配置缺失时使用 DEFAULT_CONFIG（含已验证规则），不会因为文件丢失而退回无过滤。
* 标签算不出来（数据不足 / ATR 异常）时保守禁入，不放行。
* 规则含 `side` 维度但调用方未传有效方向时保守禁入，不会因漏传而误放行。
* 规则里没列出的策略不做过滤（allow），避免误伤新增策略。
* 只影响新开仓，不触碰任何已有持仓。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "runtime" / "xau_regime_router.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 2,
    "enabled": True,
    # 标签口径参数：改动等于改口径，必须重新跑离线验证
    "strong_threshold": 1.0,
    "compressed_threshold": 0.8,
    "expanded_threshold": 1.3,
    "slope_bars": 5,
    "vol_lookback": 20,
    "min_bars": 60,
    "rules": {
        # 规则 F（2026-12-30，替代原规则 C）
        # 依据 xau_rule_variants.py：全维度优于规则 C
        #   净收益 +424.40 -> +502.40；最大回撤 -104.40 -> -88.80；
        #   最低账户 59.58 -> 85.58；滚动 4/4 段为正；扰动 15/15 为正（最差 +483.40）；
        #   逐月 6/6 为正（最差月 +42.80，原 +8.00）
        # 只做空：规则 C 内 side=+1（做多）n=93 净 -63.60 期望 -0.684；side=-1 净 +488.00
        # 去掉 compressed：vol=compressed n=63 净 -12.60 期望 -0.200
        "gold_score_gate": {
            "any_of": [{"direc": ["down"], "side": [-1]}]
        },
        "gold_trade_candle_confirm": {
            "any_of": [{"trend": ["strong"], "side": [-1]}]
        },
    },
}

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"mtime": None, "data": None}


def _num(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and out not in (float("inf"), float("-inf")) else default


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_xau_regime_", suffix=".json")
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


def _normalize(raw: dict | None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # 深拷贝默认值
    if isinstance(raw, dict):
        for key in ("enabled", "strong_threshold", "compressed_threshold",
                    "expanded_threshold", "slope_bars", "vol_lookback", "min_bars"):
            if key in raw:
                cfg[key] = raw[key]
        if isinstance(raw.get("rules"), dict):
            cfg["rules"] = raw["rules"]
    cfg["enabled"] = bool(cfg.get("enabled", True))
    cfg["strong_threshold"] = max(0.0, _num(cfg.get("strong_threshold"), 1.0))
    cfg["compressed_threshold"] = max(0.0, _num(cfg.get("compressed_threshold"), 0.8))
    cfg["expanded_threshold"] = max(0.0, _num(cfg.get("expanded_threshold"), 1.3))
    cfg["slope_bars"] = max(1, int(_num(cfg.get("slope_bars"), 5)))
    cfg["vol_lookback"] = max(2, int(_num(cfg.get("vol_lookback"), 20)))
    cfg["min_bars"] = max(30, int(_num(cfg.get("min_bars"), 60)))
    if not isinstance(cfg.get("rules"), dict):
        cfg["rules"] = {}
    return cfg


def load_config(force: bool = False) -> dict:
    """按 mtime 热加载配置；文件不存在或损坏时回落到默认（含已验证规则）。"""
    with _LOCK:
        try:
            mtime = _PATH.stat().st_mtime
        except OSError:
            mtime = None
        if not force and _CACHE["data"] is not None and _CACHE["mtime"] == mtime:
            return _CACHE["data"]
        raw = None
        if mtime is not None:
            try:
                with open(_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            except (OSError, ValueError):
                raw = None
        cfg = _normalize(raw if isinstance(raw, dict) else None)
        _CACHE["mtime"] = mtime
        _CACHE["data"] = cfg
        return cfg


def save_config(patch: dict) -> dict:
    """写回配置（原子替换）。只接受白名单字段。"""
    with _LOCK:
        cfg = load_config(force=True)
        if isinstance(patch, dict):
            for key in ("enabled", "strong_threshold", "compressed_threshold",
                        "expanded_threshold", "slope_bars", "vol_lookback",
                        "min_bars", "rules"):
                if key in patch:
                    cfg[key] = patch[key]
        cfg = _normalize(cfg)
        _atomic_write(_PATH, cfg)
        _CACHE["mtime"] = _PATH.stat().st_mtime if _PATH.exists() else None
        _CACHE["data"] = cfg
        return cfg


def labels(ema_fast, ema_slow, atr_arr, *, index: int = -2, cfg: dict | None = None) -> dict | None:
    """计算指定K线（默认最后一根已收盘）的行情状态标签；算不出返回 None。"""
    cfg = cfg or load_config()
    n = len(atr_arr)
    i = n + index if index < 0 else index
    lb = cfg["vol_lookback"]
    sb = cfg["slope_bars"]
    if i < max(cfg["min_bars"], lb + 1, sb + 1) or i >= n:
        return None
    a = float(atr_arr[i])
    if not a > 0:
        return None
    strength = abs(float(ema_fast[i]) - float(ema_slow[i])) / a
    avg = float(np.mean(atr_arr[i - lb:i]))
    ratio = a / avg if avg > 0 else 1.0
    slope = float(ema_slow[i]) - float(ema_slow[i - sb])
    return {
        "trend": "strong" if strength >= cfg["strong_threshold"] else "weak",
        "vol": ("compressed" if ratio < cfg["compressed_threshold"]
                else ("expanded" if ratio > cfg["expanded_threshold"] else "normal")),
        "direc": "up" if slope > 0 else ("down" if slope < 0 else "flat"),
        "trend_strength": round(strength, 3),
        "vol_ratio": round(ratio, 3),
        "slope": round(slope, 3),
    }


def _match(cond: dict, lab: dict) -> bool:
    """单个条件：cond 内列出的维度必须全部命中（AND）。

    `side` 是虚拟维度：1 = BUY，-1 = SELL，由调用方传入而非从 K 线算出。
    """
    for dim, allowed in (cond or {}).items():
        if not isinstance(allowed, (list, tuple, set)):
            allowed = [allowed]
        if lab.get(dim) not in allowed:
            return False
    return True


def allow(strategy_id: str, ema_fast, ema_slow, atr_arr, *,
          index: int = -2, side: int | None = None) -> tuple[bool, str, dict | None]:
    """按行情状态判断该策略当前是否允许开仓。

    参数
        side: 交易方向，1 = BUY，-1 = SELL。规则里配了 `side` 维度时必须传，
              否则该条件无法判定 -> 保守禁入（避免因调用方漏传而放行做多）。

    返回 (allowed, reason, labels)。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        return True, "行情路由未启用", None
    rule = (cfg.get("rules") or {}).get(strategy_id)
    if not isinstance(rule, dict):
        return True, "该策略未配置行情路由", None
    conds = rule.get("any_of") or []
    if not conds:
        return True, "路由规则为空", None

    lab = labels(ema_fast, ema_slow, atr_arr, index=index, cfg=cfg)
    if lab is None:
        return False, "行情状态不可用（数据不足或 ATR 异常），保守禁入", None

    needs_side = any("side" in (c or {}) for c in conds)
    if needs_side and side not in (1, -1):
        return False, f"规则含 side 维度但未传入有效方向（side={side!r}），保守禁入", lab
    lab = dict(lab)
    lab["side"] = side

    for cond in conds:
        if _match(cond, lab):
            return True, f"命中路由 {cond}", lab
    desc = (f"trend={lab['trend']} vol={lab['vol']} direc={lab['direc']} "
            f"side={'BUY' if side == 1 else ('SELL' if side == -1 else side)} "
            f"(强度={lab['trend_strength']} 波动比={lab['vol_ratio']})")
    return False, f"未命中路由 {conds}；当前 {desc}", lab
