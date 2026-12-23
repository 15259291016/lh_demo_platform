# -*- coding: utf-8 -*-
"""阶段记忆入场信号 —— 与 MQL5 `PhaseMemory.mqh` / 训练侧 `phase_signal.py` 逐行对应。

用户原话
--------
"如果说符合了震荡洗盘, 已经达到了洗盘的平均数了, 就代表着拉升的几率很高了,
 前提条件是已经跌了一段时间或者没波动一段时间"
"每个周期(M1、M5、M15...1D)都要有个对应 3 个阶段(上升、下跌、震荡)的各自的最近一次的记忆"

落成可执行定义（不做任何美化）
------------------------------
1. 因果判定当前阶段：窄幅(震荡) / 上升 / 下跌
2. 记忆：每个周期 × 3 类型，各自「最近一次已结束阶段」的持续根数
3. 做多：当前震荡 且 年龄 >= 系数 × 记忆(震荡) 且 上一非震荡阶段是下跌(或此前一直是震荡)
4. 做空：同上，且上一非震荡阶段是上升

与 EA 的唯一口径差异（刻意修正）
--------------------------------
EA 的 `PMBuild` 直接扫描 `CopyRates(..., 0, N)` 返回的整个数组，**包含正在形成的那根**，
所以实盘的 cur_type/cur_age 反映的是「形成中 K 线」的阶段，比回测口径提前一根。
本模块要求调用方**先丢弃形成中那根**（只喂已收盘 K 线），与项目铁律一致，
也使实盘与回测口径统一。

已实测（phase_backtest.py）：7 周期共 74,893 个信号，每笔期望 -0.02840，胜率 48.2%，
方向优势为零。本模块是「照原样实现」，不是可盈利策略。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

PH_UP, PH_DOWN, PH_OSC = 1, -1, 0

K_ATR = 3.15        # 窄幅阈值 = K × ATR
ATR_P = 20
MIN_OSC = 3         # 至少持续 3 根才算震荡
W_DIR = 20          # 方向判定窗口上限
LOOKBACK = 400      # 单根回溯上限（阶段通常远短于此）

D3_BLOCK_SECONDS = 3 * 86400
D1_BARS_FOR_D3 = 401    # 已收盘 D1 根数；EA 取 402 根含形成中那根


@dataclass
class PhaseMem:
    """单个周期的阶段记忆表。"""

    mem_up: Optional[int] = None
    mem_down: Optional[int] = None
    mem_osc: Optional[int] = None
    cur_type: int = PH_OSC
    cur_age: int = 0
    prev_non: Optional[int] = None
    valid: bool = False


def calc_atr(high: Sequence[float], low: Sequence[float], s: int,
             period: int = ATR_P) -> Optional[float]:
    """最近 period 根 (high-low) 的算术平均，含 s。顺序累加，与 EA 一致。"""
    if s - period + 1 < 0:
        return None
    acc = 0.0
    for i in range(s - period + 1, s + 1):
        acc += float(high[i]) - float(low[i])
    atr = acc / period
    if atr <= 0.0 or atr != atr:
        return None
    return atr


def state_causal(close: Sequence[float], high: Sequence[float], low: Sequence[float],
                 atr: float, i: int) -> Optional[tuple[int, int]]:
    """只用 i 及之前的数据判定 i 时刻的阶段。返回 (类型, 年龄) 或 None。"""
    if atr <= 0.0 or atr != atr:
        return None
    thr = K_ATR * atr
    hi = float(high[i])
    lo = float(low[i])
    cnt = 1
    j = i
    lo_bound = max(0, i - LOOKBACK)
    while j - 1 >= lo_bound:
        nh = max(hi, float(high[j - 1]))
        nl = min(lo, float(low[j - 1]))
        if nh - nl > thr:
            break
        hi, lo, j = nh, nl, j - 1
        cnt += 1
    if cnt >= MIN_OSC:
        return PH_OSC, cnt

    # 注意：W 用数组下标夹取，因此「同一日历 K 线在不同的取数窗口里」会得到不同判定。
    # 实盘每轮固定取 bars_for() 根，只看当前时刻，不受影响；
    # 离线回测必须固定取数起点，否则结果不可复现（工作区已按 2025-01-01 固定）。
    w = max(3, min(W_DIR, i))
    if i - w < 0:
        return None
    net = float(close[i]) - float(close[i - w])
    if net > 0.0:
        return PH_UP, w
    if net < 0.0:
        return PH_DOWN, w
    return PH_OSC, w


def build_memory(close: Sequence[float], high: Sequence[float],
                 low: Sequence[float]) -> PhaseMem:
    """单遍前向扫描重建记忆表。

    记忆定义：阶段类型切换时，上一阶段的持续根数记入该类型的记忆。
    全程只用当前及之前的数据。输入必须是**已收盘** K 线。
    """
    pm = PhaseMem()
    prev_type: Optional[int] = None
    prev_age = 0
    n = len(close)

    for i in range(ATR_P, n):
        atr = calc_atr(high, low, i)
        if atr is None:
            continue
        st = state_causal(close, high, low, atr, i)
        if st is None:
            continue
        t, age = st
        if prev_type is not None and t != prev_type:
            if prev_type == PH_UP:
                pm.mem_up = prev_age
            elif prev_type == PH_DOWN:
                pm.mem_down = prev_age
            else:
                pm.mem_osc = prev_age
            if prev_type != PH_OSC:
                pm.prev_non = prev_type
        prev_type, prev_age = t, age
        pm.cur_type = t
        pm.cur_age = age
        pm.valid = True
    return pm


def signal(pm: PhaseMem, mult: float) -> int:
    """+1 做多 / -1 做空 / 0 无信号。"""
    if not pm.valid:
        return 0
    if pm.cur_type != PH_OSC:
        return 0
    if pm.mem_osc is None or pm.mem_osc < 0:
        return 0
    if pm.cur_age < mult * pm.mem_osc:
        return 0
    if pm.prev_non == PH_DOWN or pm.prev_non is None:
        return 1
    if pm.prev_non == PH_UP:
        return -1
    return 0


def exit_hits(pm: PhaseMem, direction: int, mult: float) -> bool:
    """阶段记忆离场判据：当前正处于目标阶段，且年龄 >= 系数 × 该类型记忆时长。

    做多等「上升」走完，做空等「下跌」走完 —— 用户原话「在拉升末期的平均时间卖掉」。
    """
    if not pm.valid:
        return False
    target = PH_UP if direction > 0 else PH_DOWN
    mem = pm.mem_up if direction > 0 else pm.mem_down
    if pm.cur_type != target or mem is None or mem < 0:
        return False
    return pm.cur_age >= mult * mem


def bars_for(tf_name: str) -> int:
    """每个周期取多少根用于重建记忆（与 EA 的 PMBarsFor 一致）。"""
    return {
        "M1": 1500, "M5": 1500, "M15": 1200, "M30": 1000,
        "H1": 800, "H2": 600, "H4": 500, "D1": 400,
        "D3": 134, "W1": 200,
    }.get(tf_name, 500)


def aggregate_d3(d1: Sequence[dict]) -> Optional[list[dict]]:
    """由已收盘 D1 按**固定日历锚点**三根合成一根 D3。

    块号 = 时间 / 3 天，锚在 Unix 纪元，分组只取决于日历，与取数窗口无关。
    （早期实现是「从数组下标 0 开始三根一组」，窗口每过一天滑一格，
    整个 D3 序列错位，同一段行情在不同时刻算出不同结果 —— 已修正。）

    输入每项需含 time/open/high/low/close/tick_volume。返回按时间正序的聚合数组；
    根数不足以重建记忆时返回 None。
    """
    if len(d1) < 30:
        return None
    out: list[dict] = []
    cur = None
    for bar in d1:
        blk = int(bar["time"]) // D3_BLOCK_SECONDS
        if blk != cur:
            cur = blk
            out.append({
                "time": blk * D3_BLOCK_SECONDS,
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "tick_volume": float(bar["tick_volume"]),
            })
        else:
            row = out[-1]
            row["high"] = max(row["high"], float(bar["high"]))
            row["low"] = min(row["low"], float(bar["low"]))
            row["close"] = float(bar["close"])
            row["tick_volume"] += float(bar["tick_volume"])
    if len(out) <= ATR_P + 5:
        return None
    return out
