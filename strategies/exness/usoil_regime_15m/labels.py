# -*- coding: utf-8 -*-
"""三分类标签定义：未来 horizon 分钟是 拉升 / 洗盘 / 下跌。

离线训练与线上推理共用本模块，口径必须完全一致，否则模型上线即错配。

判定顺序（互斥，命中即返回）：
1. 拉升：净涨幅 >= rally_min 且 路径效率 >= eff_min
2. 下跌：净跌幅 >= decline_min 且 路径效率 >= eff_min
3. 洗盘：区间高度 <= band（窄幅震荡）
4. 其余：ambiguous —— 既不干脆也不窄幅，训练时应丢弃，
   不要硬塞进洗盘，否则模型学到的边界是扭曲的。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

RALLY = "rally"
WASH = "wash"
DECLINE = "decline"
AMBIGUOUS = "ambiguous"

# 模型输出的三个类别，顺序固定（概率向量按此顺序）
CLASSES: tuple[str, str, str] = (RALLY, WASH, DECLINE)


@dataclass(frozen=True)
class LabelSpec:
    """标签口径。单位为美元，与品种报价精度一致。"""

    rally_min: float = 0.25
    decline_min: float = 0.25
    eff_min: float = 0.40
    band: float = 0.25

    @classmethod
    def from_config(cls, cfg: dict) -> "LabelSpec":
        return cls(
            rally_min=float(cfg.get("label_rally_min", 0.25)),
            decline_min=float(cfg.get("label_decline_min", 0.25)),
            eff_min=float(cfg.get("label_eff_min", 0.40)),
            band=float(cfg.get("label_band", 0.25)),
        )


def window_stats(highs, lows, closes) -> dict[str, float]:
    """窗口统计量。三个数组必须等长且覆盖同一段已收盘 K 线。"""
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows, dtype=float)
    closes = np.asarray(closes, dtype=float)
    if not (len(highs) == len(lows) == len(closes)) or len(closes) < 2:
        raise ValueError("窗口至少需要 2 根 K 线，且三个数组等长")

    net = float(closes[-1] - closes[0])
    rng = float(np.max(highs) - np.min(lows))
    path = float(np.abs(np.diff(closes)).sum())
    eff = abs(net) / path if path > 0 else 0.0
    return {"net": net, "range": rng, "eff": eff, "path": path}


def label_window(net: float, rng: float, eff: float, spec: LabelSpec) -> str:
    """按互斥顺序给窗口打标签。"""
    if net >= spec.rally_min and eff >= spec.eff_min:
        return RALLY
    if net <= -spec.decline_min and eff >= spec.eff_min:
        return DECLINE
    if rng <= spec.band:
        return WASH
    return AMBIGUOUS


def label_bars(highs, lows, closes, spec: LabelSpec) -> str:
    """直接从窗口 K 线打标签。"""
    st = window_stats(highs, lows, closes)
    return label_window(st["net"], st["range"], st["eff"], spec)


def label_series(highs, lows, closes, horizon: int, spec: LabelSpec) -> list[str]:
    """对整段序列按固定步长切不重叠窗口打标签（离线训练用）。

    只产出完整窗口，尾部不足 horizon 的部分丢弃，避免残缺窗口污染标签。
    """
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows, dtype=float)
    closes = np.asarray(closes, dtype=float)
    out: list[str] = []
    for s in range(0, len(closes) - horizon + 1, horizon):
        sl = slice(s, s + horizon)
        out.append(label_bars(highs[sl], lows[sl], closes[sl], spec))
    return out
