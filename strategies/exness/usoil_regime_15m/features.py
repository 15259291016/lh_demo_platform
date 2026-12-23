# -*- coding: utf-8 -*-
"""特征工程：全部只用「信号K线及之前」的已收盘数据。

铁律：任何特征都不得引用 rates[-1]（当前未收盘K线）或未来数据，
否则线上预测会用到当时还不存在的信息，回测/实盘立刻失真。

调用方必须先把 K 线切到「最后一根已收盘」为止，再传入本模块。
"""
from __future__ import annotations

import numpy as np

# 特征名顺序固定：模型训练、落盘、推理都按这个顺序，禁止增删不改代码
FEATURE_NAMES: tuple[str, ...] = (
    "net_5", "net_15", "net_30", "net_60",
    "rng_5", "rng_15", "rng_30", "rng_60",
    "eff_5", "eff_15", "eff_30",
    "atr_15_ratio", "vol_15_ratio",
    "body_ratio", "close_pos_60", "wash_minutes", "dir_15",
)

MIN_BARS = 61  # 60 分钟窗口 + 当前K线


def _net(closes: np.ndarray, n: int) -> float:
    return float(closes[-1] - closes[-1 - n])


def _rng(highs: np.ndarray, lows: np.ndarray, n: int) -> float:
    return float(np.max(highs[-n:]) - np.min(lows[-n:]))


def _eff(closes: np.ndarray, n: int) -> float:
    seg = closes[-(n + 1):]
    path = float(np.abs(np.diff(seg)).sum())
    if path <= 0:
        return 0.0
    return float(abs(seg[-1] - seg[0]) / path)


def _wash_minutes(highs: np.ndarray, lows: np.ndarray, band: float,
                  max_lookback: int = 120) -> float:
    """当前已窄幅震荡多少分钟：自信号K线向前扩张，直到区间高度超过 band。"""
    hi = float(highs[-1])
    lo = float(lows[-1])
    count = 1
    start = max(len(highs) - 1 - max_lookback, 0)
    for i in range(len(highs) - 2, start - 1, -1):
        nh = max(hi, float(highs[i]))
        nl = min(lo, float(lows[i]))
        if nh - nl > band:
            break
        hi, lo = nh, nl
        count += 1
    return float(count)


def build_features(opens, highs, lows, closes, volumes, *, band: float) -> dict[str, float]:
    """构造特征字典。

    所有入参数组的最后一根必须是「最新已收盘K线」。
    长度不足或出现非有限值时抛错，由调用方决定跳过本根K线。
    """
    opens = np.asarray(opens, dtype=float)
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows, dtype=float)
    closes = np.asarray(closes, dtype=float)
    volumes = np.asarray(volumes, dtype=float)

    n = len(closes)
    if not (len(opens) == len(highs) == len(lows) == len(volumes) == n):
        raise ValueError("OHLCV 数组长度不一致")
    if n < MIN_BARS:
        raise ValueError(f"K线数量不足：需要 >= {MIN_BARS}，实际 {n}")

    bar_range = highs - lows
    mean_bar_range_60 = float(np.mean(bar_range[-60:]))
    rng_15 = _rng(highs, lows, 15)

    vol_15 = float(np.sum(volumes[-15:]))
    vol_60_avg15 = float(np.sum(volumes[-60:])) / 4.0

    last_range = float(bar_range[-1])
    body_ratio = float((closes[-1] - opens[-1]) / last_range) if last_range > 0 else 0.0

    rng_60 = _rng(highs, lows, 60)
    lo_60 = float(np.min(lows[-60:]))
    close_pos_60 = float((closes[-1] - lo_60) / rng_60) if rng_60 > 0 else 0.5

    net_15 = _net(closes, 15)

    feats = {
        "net_5": _net(closes, 5),
        "net_15": net_15,
        "net_30": _net(closes, 30),
        "net_60": _net(closes, 60),
        "rng_5": _rng(highs, lows, 5),
        "rng_15": rng_15,
        "rng_30": _rng(highs, lows, 30),
        "rng_60": rng_60,
        "eff_5": _eff(closes, 5),
        "eff_15": _eff(closes, 15),
        "eff_30": _eff(closes, 30),
        "atr_15_ratio": rng_15 / mean_bar_range_60 if mean_bar_range_60 > 0 else 0.0,
        "vol_15_ratio": vol_15 / vol_60_avg15 if vol_60_avg15 > 0 else 0.0,
        "body_ratio": body_ratio,
        "close_pos_60": close_pos_60,
        "wash_minutes": _wash_minutes(highs, lows, band),
        "dir_15": float(np.sign(net_15)),
    }

    missing = [k for k in FEATURE_NAMES if k not in feats]
    if missing:
        raise RuntimeError(f"特征缺失: {missing}")
    bad = [k for k in FEATURE_NAMES if not np.isfinite(feats[k])]
    if bad:
        raise ValueError(f"特征含非有限值: {bad}")
    return feats


def to_vector(feats: dict[str, float]) -> np.ndarray:
    """按 FEATURE_NAMES 固定顺序转成模型输入向量。"""
    return np.asarray([float(feats[name]) for name in FEATURE_NAMES], dtype=float).reshape(1, -1)
