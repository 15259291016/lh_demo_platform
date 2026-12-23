# -*- coding: utf-8 -*-
"""25 维波动率特征 —— 与训练侧 volfeat.features_at / MQL5 BuildFeatures 逐位对应。

为什么单独一份实现
------------------
EA 侧的 `BuildFeatures` 用 MQL5 顺序累加（`acc += ...`），训练侧的 volfeat 用 numpy。
两者的浮点求和顺序不同，会有 1e-16 量级差异。这里**刻意采用与 EA 相同的顺序累加**，
因为目标是复现实盘行为，而不是复现训练时的字节。

关键口径（错一个就等于换模型）
------------------------------
1. ATR 不是 Wilder ATR，也不是 true range，而是「最近 p 根 (high-low) 的算术平均，含 s」。
2. 特征写入顺序是**按窗口交织**：net5, eff5, rng5, net15, eff15, rng15, ...
   `model_params.json` 里的 `feature_names` 是**审计标签**，按量分组排列
   （net5, net15, ..., eff5, eff15, ...），与实际数值顺序**不一致**。
   系数是按实际数值顺序训练的，所以推理必须按交织顺序喂。
   任何"按 feature_names 名字对齐特征"的实现都会静默错位 —— 本文件用
   `FEATURE_ORDER` 明确写出真实顺序来杜绝这种写法。
3. 全部只用 s 及之前的数据，不含任何未来信息。
"""
from __future__ import annotations

from math import log as _log, sqrt as _sqrt
from typing import Optional, Sequence

ATR_PERIOD = 20
MIN_BARS = 240
WINDOWS = (5, 15, 30, 60, 120, 240)
PARK_WINDOWS = (15, 60, 240)
N_FEATURES = 25

# 真实写入顺序（与系数一一对应）
FEATURE_ORDER: tuple[str, ...] = tuple(
    name
    for k in WINDOWS
    for name in (f"net{k}", f"eff{k}", f"rng{k}")
) + tuple(f"park{k}" for k in PARK_WINDOWS) + (
    "vol15_60", "vol5_60", "vol_burst", "rng_atr",
)

assert len(FEATURE_ORDER) == N_FEATURES


def calc_atr(high: Sequence[float], low: Sequence[float], s: int,
             period: int = ATR_PERIOD) -> Optional[float]:
    """最近 period 根 (high-low) 的算术平均，含 s。顺序累加，与 EA 一致。

    窗口不足或结果非正时返回 None（调用方必须当作「不可交易」）。
    """
    if s - period + 1 < 0:
        return None
    acc = 0.0
    for i in range(s - period + 1, s + 1):
        acc += float(high[i]) - float(low[i])
    atr = acc / period
    if atr <= 0.0 or atr != atr:  # 非正或 NaN
        return None
    return atr


def build_features(close: Sequence[float], high: Sequence[float],
                   low: Sequence[float], volume: Sequence[float],
                   s: int, atr: Optional[float] = None) -> Optional[list[float]]:
    """s 时刻的 25 维特征。只依赖 [s-240, s]。窗口不足或 ATR 无效返回 None。"""
    if s < MIN_BARS:
        return None
    a = atr if atr is not None else calc_atr(high, low, s)
    if a is None:
        return None

    f: list[float] = []
    for k in WINDOWS:
        net = float(close[s]) - float(close[s - k])
        path = 0.0
        hi = float(high[s - k])
        lo = float(low[s - k])
        for i in range(s - k + 1, s + 1):
            path += abs(float(close[i]) - float(close[i - 1]))
            if float(high[i]) > hi:
                hi = float(high[i])
            if float(low[i]) < lo:
                lo = float(low[i])
        f.append(net / a)
        f.append(abs(net) / path if path > 0.0 else 0.0)
        f.append((hi - lo) / a)

    for k in PARK_WINDOWS:
        acc = 0.0
        cnt = 0
        for i in range(s - k, s + 1):
            lo_ = float(low[i])
            hi_ = float(high[i])
            if lo_ > 0.0:
                lg = _log(hi_ / lo_)
                acc += lg * lg
                cnt += 1
        f.append(_sqrt((acc / cnt) / (4.0 * _log(2.0))) if cnt >= 3 else 0.0)

    v5 = 0.0
    v15 = 0.0
    v60 = 0.0
    for i in range(s - 4, s + 1):
        v5 += float(volume[i])
    for i in range(s - 14, s + 1):
        v15 += float(volume[i])
    for i in range(s - 59, s + 1):
        v60 += float(volume[i])

    f.append(v15 / (v60 / 4.0) if v60 > 0.0 else 1.0)
    f.append(v5 / (v60 / 12.0) if v60 > 0.0 else 1.0)
    f.append(float(volume[s]) / (v60 / 60.0) if v60 > 0.0 else 1.0)
    f.append((float(high[s]) - float(low[s])) / a)

    if len(f) != N_FEATURES:
        raise AssertionError(f"特征维度 {len(f)} != {N_FEATURES}")
    return f
