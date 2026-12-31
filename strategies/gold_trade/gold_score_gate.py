#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gold_score_gate.py — 评分门槛实验策略（方案 A）
==========================================
与 gold_trade 完全隔离的独立策略，母本逻辑一致，唯一差异：
  - 入场评分门槛 min_entry_score 默认 3（母本为 0，即不过滤）
  - 每笔成交把当时的入场评分写入 runtime/gold_score_gate_scores.jsonl，
    用于事后按评分分组统计胜率，验证门槛是否真的有效。
  - 独立 magic / 独立状态文件 / 独立 runtime 配置，母本冻结不受影响。

默认 dry_run=true，验证有效后再由用户确认切真实。

策略逻辑：
  1. 多时间框架动量共振
     M5 RSI + M15 EMA 趋势 + H1 大方向三层过滤，
     三层方向一致时才触发信号，拒绝逆势。

  2. 突破入场（非等待回调）
     价格突破近期高点/低点 + 成交量放大时立即市价入场，
     捕捉趋势初段最强动量，而非等回调错过主升浪。

  3. 激进复利仓位
     基础仓位 = 净值 × risk_pct%（默认3%）
     连续盈利加成：连赢N笔后仓位乘以 momentum_mult（默认1.5x）
     连续亏损降档：连亏后回到基础仓位，保护本金。

  4. 三档止盈策略（让盈利奔跑）
     TP1 = 1.0 ATR（平仓40%，锁定基础利润）
     TP2 = 2.0 ATR（平仓40%，主要利润区）
     TP3 = 3.5 ATR（剩余20%，趋势延伸奖励）
     触发TP1后SL移至保本，永不把盈利变亏损。

  5. 快速止损
     SL = 0.8 ATR，比普通策略更紧，单笔亏损小，
     配合高胜率信号和快速止盈，期望值为正。

  6. 每日目标管理
     达到日盈利目标后停止（避免过度交易回吐），
     触及日亏损上限后停机（保护本金）。

资金增长逻辑：
  300 USD × 3% 风险 × RR2.0 × 胜率60% → 理论每日期望 +2~5%
  复利加成使盈利期加速，亏损期自动降速保护。

用法:
  python trade_fun.py --setting setting.json
"""

import argparse
import json
import os
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional

import MetaTrader5 as mt5
import numpy as np

# 单日止盈止损共享模块（与后端共用同一份配置）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))
import daily_risk  # noqa: E402
import strategy_base  # noqa: E402  基类：全局止盈止损开关（启动时读 setting.json，不热加载）
import trading_day  # 交易日边界（每日 07:00 切日，与风控同口径）  # noqa: E402
import trade_sl_tp  # 单笔止损止盈共享模块（与后端共用同一份配置）  # noqa: E402
import trailing_stop  # 动态止损（保本 + 移动跟踪，只收紧不放宽）  # noqa: E402
import lot_size  # 手数模式（自动计算 / 用户自定义）  # noqa: E402
import hot_config  # 独立配置 / setting.json 交易参数热读取  # noqa: E402
import recovery  # Exness MT5 断线检测与恢复（E2，五策略共用）  # noqa: E402
import xau_regime  # 行情状态路由：只在验证过的走势里开仓  # noqa: E402

# ── E2 恢复监控（惰性初始化：真正启动策略进程时才创建） ──────────────
STRATEGY_ID = "gold_score_gate"
_ROOT = Path(__file__).resolve().parents[2]
_RECOVERY: Optional[recovery.RecoveryMonitor] = None
_CFG_HOLDER: dict = {}  # 热更新后钩子始终读到最新 cfg


# ════════════════════════════════════════════════════════════════════════════
# 配置
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class FunConfig:
    symbol: str = "XAUUSDm"
    timeframe: str = "M5"
    mid_timeframe: str = "M15"
    htf_timeframe: str = "H1"
    # 多周期K线价差诊断（格式：M1,M3,M5...）
    tf_spread_timeframes: str = "M1,M3,M5"
    bars: int = 200
    ema_fast: int = 8
    ema_slow: int = 21
    htf_ema: int = 50
    rsi_period: int = 14
    rsi_ob: float = 80.0           # RSI超买门槛（80才算真正超买，避免过滤强势行情）
    rsi_os: float = 20.0           # RSI超卖门槛（20才算真正超卖）
    atr_period: int = 14
    breakout_bars: int = 10
    volume_mult: float = 1.3
    risk_pct: float = 3.0
    sl_atr_mult: float = 0.8
    tp1_atr_mult: float = 0.8
    tp2_atr_mult: float = 1.6
    tp3_atr_mult: float = 2.8
    tp3_retrace_points: float = 5.0
    mid_tp_atr_mult: float = 1.5
    mid_tp_close_ratio: float = 0.2
    min_lot: float = 0.01
    max_lot: float = 0.5
    max_risk_per_trade: float = 15.0   # 已废弃：手数改按净值百分比计算，见 calc_lot()
    fee_per_001_lot: float = 2.0   # 0.01手总费用(U)
    momentum_win_streak: int = 2
    momentum_mult: float = 1.5
    max_momentum_mult: float = 3.0
    lot_boost_mult: float = 1.5
    close_cooldown_bars: int = 1   # 外部/人工平仓、反向信号平仓后的开仓冷却（按K线根数）
    pos_usage_low: float = 0.20
    pos_usage_high: float = 0.40
    pos_mult_low_usage: float = 1.2
    pos_mult_mid_usage: float = 1.0
    pos_mult_high_usage: float = 0.7
    # 单日止盈/止损不再放在这里：统一由 runtime/daily_risk.json（前端「单日止盈止损」面板）维护
    # 日交易次数上限已移除：出场只由单日止盈止损 / 单笔止损止盈 / 反向信号控制
    deviation: int = 30
    magic: int = 20260411
    loop_seconds: float = 10.0   # 持仓中/风控停机时的轮询间隔（秒）
    fast_seconds: float = 0.5     # 寻找信号时的快速轮询间隔（秒）
    htf_cache_seconds: int = 60   # H1/M15方向缓存时间（秒），避免重复计算
    min_entry_score: int = 3      # 入场最低评分门槛（满分7分）
    signal_diag_interval_seconds: float = 15.0  # 无信号时诊断打印节流
    enable_adaptive_targets: bool = True
    min_expected_profit_usd_mult: float = 2.0   # 期望毛利至少为费用的倍数
    enable_range_filter: bool = True
    range_trend_threshold: float = 0.7
    range_width_atr_mult: float = 2.2
    enable_reverse_exit: bool = True
    reverse_rsi_long_exit: float = 45.0
    reverse_rsi_short_exit: float = 55.0
    reverse_body_atr_mult: float = 0.6
    reverse_min_hold_bars: int = 2
    reverse_score_loss: int = 2
    reverse_score_profit: int = 3
    reverse_cooldown_bars: int = 0
    dry_run: bool = True


TIMEFRAME_MAP = {
    "M1":  mt5.TIMEFRAME_M1,
    "M2":  mt5.TIMEFRAME_M2,
    "M3":  mt5.TIMEFRAME_M3,
    "M4":  mt5.TIMEFRAME_M4,
    "M5":  mt5.TIMEFRAME_M5,
    "M6":  mt5.TIMEFRAME_M6,
    "M10": mt5.TIMEFRAME_M10,
    "M12": mt5.TIMEFRAME_M12,
    "M15": mt5.TIMEFRAME_M15,
    "M20": mt5.TIMEFRAME_M20,
    "M30": mt5.TIMEFRAME_M30,
    "H1":  mt5.TIMEFRAME_H1,
    "H2":  mt5.TIMEFRAME_H2,
    "H3":  mt5.TIMEFRAME_H3,
    "H4":  mt5.TIMEFRAME_H4,
    "H6":  mt5.TIMEFRAME_H6,
    "H8":  mt5.TIMEFRAME_H8,
    "H12": mt5.TIMEFRAME_H12,
    "D1":  mt5.TIMEFRAME_D1,
    "W1":  mt5.TIMEFRAME_W1,
    "MN1": mt5.TIMEFRAME_MN1,
}


def timeframe_minutes(tf_str: str) -> int:
    tf_str = str(tf_str).upper().strip()
    mapping = {
        "M1": 1, "M2": 2, "M3": 3, "M4": 4, "M5": 5, "M6": 6,
        "M10": 10, "M12": 12, "M15": 15, "M20": 20, "M30": 30,
        "H1": 60, "H2": 120, "H3": 180, "H4": 240, "H6": 360,
        "H8": 480, "H12": 720, "D1": 1440, "W1": 10080, "MN1": 43200,
    }
    return mapping.get(tf_str, 5)


# ════════════════════════════════════════════════════════════════════════════
# 仓位倍率持久化：重启后不把连胜复利倍率打回 1.0x
# ════════════════════════════════════════════════════════════════════════════

_MOMENTUM_PATH = Path(__file__).resolve().parents[2] / "runtime" / "gold_score_gate_momentum.json"
_SCORES_PATH = Path(__file__).resolve().parents[2] / "runtime" / "gold_score_gate_scores.jsonl"
_SCORE_CONFIG_PATH = Path(__file__).resolve().parents[2] / "runtime" / "gold_score_gate.json"
STRATEGY_NAME = "gold_score_gate"
DEFAULT_MAGIC = 20260411
DEFAULT_MIN_SCORE = 3


# 独立配置里允许覆盖的交易参数（止盈止损 / RSI / 手数 / 倍率 / 信号过滤等全部参数）。
# 独立配置里出现的键会覆盖 EXNESS_FUN 继承值，使本策略与 gold_trade 完全解耦；
# 未出现的键仍继承，避免漏配导致参数归零。
_OVERRIDABLE_KEYS = (
    "symbol", "timeframe", "mid_timeframe", "htf_timeframe", "tf_spread_timeframes",
    "bars", "ema_fast", "ema_slow", "htf_ema", "breakout_bars", "volume_mult",
    "rsi_ob", "rsi_os", "rsi_period", "atr_period",
    "risk_pct", "sl_atr_mult",
    "tp1_atr_mult", "tp2_atr_mult", "tp3_atr_mult",
    "mid_tp_atr_mult", "mid_tp_close_ratio", "tp3_retrace_points",
    "min_lot", "max_lot", "max_risk_per_trade", "fee_per_001_lot",
    "momentum_win_streak", "momentum_mult", "max_momentum_mult", "lot_boost_mult",
    "close_cooldown_bars", "retrace_cooldown_bars",
    "pos_usage_low", "pos_usage_high",
    "pos_mult_low_usage", "pos_mult_mid_usage", "pos_mult_high_usage",
    "deviation", "loop_seconds", "fast_seconds", "htf_cache_seconds",
    "enable_adaptive_targets", "min_expected_profit_usd_mult",
    "enable_range_filter", "range_trend_threshold", "range_width_atr_mult",
    "enable_reverse_exit", "reverse_body_atr_mult", "reverse_min_hold_bars",
    "reverse_cooldown_bars", "reverse_rsi_long_exit", "reverse_rsi_short_exit",
    "reverse_score_loss", "reverse_score_profit",
    "signal_diag_interval_seconds",
)


def load_score_config() -> dict:
    """读取本策略独立配置。

    评分门槛 / dry_run / magic 是必有的；此外允许独立配置里携带
    _OVERRIDABLE_KEYS 里列出的止盈止损等交易参数，用来覆盖母本继承值，
    使本策略真正独立于 gold_trade。
    """
    fallback = {"min_entry_score": DEFAULT_MIN_SCORE, "dry_run": True, "magic": DEFAULT_MAGIC}
    try:
        raw = json.loads(_SCORE_CONFIG_PATH.read_text(encoding="utf-8"))
        cfg = {
            "min_entry_score": max(0, min(7, int(raw.get("min_entry_score", DEFAULT_MIN_SCORE)))),
            "dry_run": bool(raw.get("dry_run", True)),
            "magic": int(raw.get("magic", DEFAULT_MAGIC)),
        }
        for k in _OVERRIDABLE_KEYS:
            if k in raw:
                cfg[k] = raw[k]
        return cfg
    except Exception:
        return fallback


# ── B 方案止损参数（入场价锚定 + 移动止损 + 保本）──────────────────
# 不写进 FunConfig：母本 gold_trade.py 保持冻结，这里用独立读取的字典承载，
# 改 runtime/gold_score_gate.json 即可热生效，下一轮巡检读取新值。
_B_PLAN_DEFAULTS = {
    "sl_max_atr_mult": 3.0,        # 止损距离上限（×ATR），超出则放弃该信号
    "trail_atr_mult": 1.0,         # 跟踪线 = EMA8 ∓ ATR × 此倍率
    "trail_min_gap_atr": 0.3,      # 跟踪线离现价至少留这么多（×ATR），防止贴脸被扫
    "breakeven_atr_mult": 1.5,     # 浮盈达到 N×ATR 时把止损移到保本
    "breakeven_offset_atr": 0.2,   # 保本时留在开仓价外侧的缓冲（×ATR）
    "partial_tp_enabled": True,    # 三档止盈是否真的分档平仓
}
_B_PLAN_CACHE: dict = {"mtime": 0.0, "data": dict(_B_PLAN_DEFAULTS)}


def load_b_plan() -> dict:
    """读取 B 方案止损参数（带 mtime 缓存，避免每个循环都读盘）。"""
    try:
        _mt = _SCORE_CONFIG_PATH.stat().st_mtime
        if _mt != _B_PLAN_CACHE["mtime"]:
            raw = json.loads(_SCORE_CONFIG_PATH.read_text(encoding="utf-8"))
            plan = dict(_B_PLAN_DEFAULTS)
            for k in plan:
                if k in raw:
                    plan[k] = raw[k]
            _B_PLAN_CACHE["data"] = plan
            _B_PLAN_CACHE["mtime"] = _mt
    except Exception:
        pass
    return _B_PLAN_CACHE["data"]


# ── 持仓中插针平仓（针对 12-04 21:30 那类一笔吃掉整波回撤的事件）─────
# 与母本的「开仓前插针禁入」互补：这里管的是已持仓时突然出现的反向插针。
# 只拦逆持仓方向的插针——顺势大K线是盈利机会，不该平。
# 独立配置、mtime 缓存热生效，改 runtime/gold_score_gate.json 下一轮巡检生效。
_EXIT_SPIKE_DEFAULTS = {
    "enabled": True,
    "min_points": 15.0,          # 逆行插针绝对下限（点）
    "atr_mult": 3.0,             # 逆行插针相对 ATR 倍率
    "lookback_m1": 2,            # 检查最近 N 根已收盘 M1
    "cooldown_minutes": 15,      # 触发后禁开仓冷却（分钟）
    "min_hold_seconds": 60,      # 开仓后至少持有这么久才检查，避免刚开仓就被同根K线打掉
    "only_in_profit": False,     # True=仅在浮盈时启动保护（避免把已亏损单在无意义位置平掉）
}
_EXIT_SPIKE_CACHE: dict = {"mtime": 0.0, "data": dict(_EXIT_SPIKE_DEFAULTS)}
_EXIT_SPIKE_LAST_LOG: float = 0.0   # 日志节流，避免每轮刷屏


def load_exit_spike() -> dict:
    """读取持仓插针平仓参数（带 mtime 缓存）。"""
    try:
        _mt = _SCORE_CONFIG_PATH.stat().st_mtime
        if _mt != _EXIT_SPIKE_CACHE["mtime"]:
            raw = json.loads(_SCORE_CONFIG_PATH.read_text(encoding="utf-8"))
            plan = dict(_EXIT_SPIKE_DEFAULTS)
            block = raw.get("exit_spike")
            if isinstance(block, dict):
                for k in plan:
                    if k in block:
                        plan[k] = block[k]
            _EXIT_SPIKE_CACHE["data"] = plan
            _EXIT_SPIKE_CACHE["mtime"] = _mt
    except Exception:
        pass
    return _EXIT_SPIKE_CACHE["data"]


def check_exit_spike(cfg: "FunConfig", direction: int, entry_price: float,
                     opened_at: Optional[datetime], atr: float,
                     unrealized: float = 0.0) -> tuple:
    """持仓中检测逆持仓方向的 M1 插针。

    返回 (是否触发平仓, 原因字符串)。
    判定口径：最近 lookback_m1 根已收盘 M1 里，逆着持仓方向的最大单根振幅
    （多单看 high-close 的向下插针，空单看 close-low 的向上插针）
    ≥ max(min_points, atr_mult × ATR) 即触发。

    只检测逆方向：顺势大K线是盈利机会，不触发。
    """
    global _EXIT_SPIKE_LAST_LOG
    p = load_exit_spike()
    if not bool(p.get("enabled")):
        return False, ""
    # 仅浮盈时保护：浮亏单不启动插针平仓（默认关闭，插针会扩大亏损必须拦）
    if bool(p.get("only_in_profit", False)) and unrealized <= 0:
        return False, ""

    # 开仓保护期：太年轻的单不检查，避免同根K线的正常波动被误判为插针
    min_hold = float(p.get("min_hold_seconds", 60) or 0)
    if opened_at is not None and min_hold > 0:
        try:
            if (datetime.now() - opened_at).total_seconds() < min_hold:
                return False, ""
        except Exception:
            pass

    try:
        n = max(1, int(p.get("lookback_m1", 2)))
        mp = float(p.get("min_points", 15.0))
        am = float(p.get("atr_mult", 3.0))
    except (TypeError, ValueError):
        return False, ""
    # 显式 None/0 判断：0 是合法值（表示关掉该项），不能被 or 吞掉
    limit = max(mp if mp > 0 else float("inf"), (am if am > 0 else 0.0) * max(atr, 0.0))
    if not (0 < limit < float("inf")):
        return False, ""

    rates = get_rates(cfg.symbol, "M1", max(50, n + 2))
    if rates is None:
        return False, ""
    worst = 0.0
    worst_bar = None
    for b in rates[-(n + 1):-1]:   # 排除当前未完成K线
        hi, lo, op, cl = float(b["high"]), float(b["low"]), float(b["open"]), float(b["close"])
        # 逆行幅度 = 逆持仓方向K线的整根振幅（12-04 21:30 是 55.81 点光头大阳线，
        # 影线只有 2.54 点——只看影线会完全漏掉，必须用整根 high-low）。
        # 方向过滤：多单只认阴线（向下），空单只认阳线（向上），
        # 避免把顺势大K线误判为插针。
        adverse = 0.0
        if direction == 1 and cl < op:
            adverse = hi - lo
        elif direction == -1 and cl > op:
            adverse = hi - lo
        if adverse > worst:
            worst, worst_bar = adverse, b
    if worst < limit:
        return False, ""

    now_ts = time.time()
    if now_ts - _EXIT_SPIKE_LAST_LOG >= 2.0:
        _EXIT_SPIKE_LAST_LOG = now_ts
        print(f"  [持仓插针] {'多单' if direction == 1 else '空单'} 逆行插针 {worst:.1f}点 "
              f"≥ 阈值 {limit:.1f}点（{n}根M1内），触发保护平仓")
    return True, f"逆行插针{worst:.1f}点≥{limit:.1f}点"


def append_score_record(record: dict) -> None:
    """把一条成交的评分记录追加到 JSONL（开仓与平仓各一条，按 ticket 关联）。"""
    try:
        _SCORES_PATH.parent.mkdir(parents=True, exist_ok=True)
        row = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **record}
        with _SCORES_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"  [警告] 评分流水写入失败: {exc}")


def _record_score_close(ticket: int, profit: float, reason: str) -> None:
    """平仓时把结果写回评分流水（按 ticket 与 open 事件关联）。"""
    st = _POSITION_STATE.get(ticket, {})
    append_score_record({
        "event": "close", "ticket": int(ticket),
        "score": int(st.get("entry_score", 0)),
        "net": round(float(profit), 2), "reason": reason,
    })


def _accumulate_score_close(ticket: int, profit: float, reason: str,
                            final: bool = False) -> None:
    """分档平仓先累加，最后一档才落一条汇总 close。

    原实现每平一档就写一条 close，同一次交易在流水里出现多条，
    按笔统计胜率时会被重复计数（一次交易算成两次盈利），实验样本失真。
    final=True 表示该仓位已全部离场，此时写一条带明细的 close。
    """
    st = _POSITION_STATE.get(int(ticket))
    if st is None:
        _record_score_close(ticket, profit, reason)
        return
    st["closed_net"] = round(float(st.get("closed_net", 0.0)) + float(profit), 2)
    st.setdefault("closed_parts", []).append(
        {"reason": reason, "net": round(float(profit), 2)}
    )
    if not final:
        return
    parts = st["closed_parts"]
    append_score_record({
        "event": "close", "ticket": int(ticket),
        "score": int(st.get("entry_score", 0)),
        "net": st["closed_net"],
        "reason": "+".join(str(p["reason"]) for p in parts),
        "parts": parts,
    })
    st["close_recorded"] = True


def _finalize_external_closes(cfg: FunConfig) -> int:
    """策略之外发生的平仓（服务器止损/人工/强平）补写评分流水 close。

    这类平仓走的是「对账」分支，原来只校准了金额和笔数，
    评分流水里留下有 open 无 close 的残缺记录，按笔统计时会被当成未平仓。
    用成交历史里该 position 的净盈亏补一条，返回补写条数。
    """
    if not _POSITION_STATE:
        return 0
    pending = {int(k): v for k, v in _POSITION_STATE.items()
               if not v.get("close_recorded")}
    if not pending:
        return 0
    try:
        rounds = get_strategy_rounds(cfg)
    except Exception:
        return 0
    if rounds is None:
        return 0
    by_pid = {int(r["position_id"]): r for r in rounds}
    written = 0
    for tk, st in pending.items():
        r = by_pid.get(tk)
        if not r or not r.get("closed"):
            continue
        net = round(float(r["net"]), 2)
        parts = st.get("closed_parts") or []
        append_score_record({
            "event": "close", "ticket": int(tk),
            "score": int(st.get("entry_score", 0)),
            "net": net,
            "reason": "外部平仓（对账补录）",
            "parts": parts,
        })
        st["close_recorded"] = True
        written += 1
    return written


def _load_momentum_state() -> dict:
    """读取上次保存的连胜倍率；文件缺失/损坏时安全回落到 1.0x。"""
    fallback = {"current_mult": 1.0, "win_streak": 0, "loss_streak": 0}
    try:
        raw = json.loads(_MOMENTUM_PATH.read_text(encoding="utf-8"))
        mult = float(raw.get("current_mult", 1.0))
        if not (1.0 <= mult <= 100.0):
            mult = 1.0
        return {
            "current_mult": mult,
            "win_streak": max(0, int(raw.get("win_streak", 0) or 0)),
            "loss_streak": max(0, int(raw.get("loss_streak", 0) or 0)),
        }
    except Exception:
        return fallback


def _save_momentum_state() -> None:
    """原子落盘，避免策略进程重启时读到半截 JSON。"""
    tmp = ""
    try:
        payload = {
            "current_mult": round(float(STAT.current_mult), 3),
            "win_streak": int(STAT.win_streak),
            "loss_streak": int(STAT.loss_streak),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _MOMENTUM_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(_MOMENTUM_PATH.parent),
                                   prefix=".tmp_momentum_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _MOMENTUM_PATH)
    except Exception as exc:
        print(f"  [警告] 仓位倍率持久化失败: {exc}")
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


# ════════════════════════════════════════════════════════════════════════════
# 统计状态
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class TradeStat:
    total_profit: float = 0.0
    today_profit: float = 0.0
    today_date: date = field(default_factory=date.today)
    today_trades: int = 0
    win_streak: int = 0
    loss_streak: int = 0
    win_count: int = 0
    loss_count: int = 0
    today_win_count: int = 0
    today_loss_count: int = 0
    cycle_count: int = 0
    current_mult: float = 1.0
    cooldown_until: Optional[datetime] = None

    def check_new_day(self) -> None:
        today = trading_day.day_start().date()
        if today != self.today_date:
            self.today_date = today
            self.today_profit = 0.0
            self.today_trades = 0
            self.today_win_count = 0
            self.today_loss_count = 0

    def record(self, profit: float, cfg: FunConfig) -> None:
        self.check_new_day()
        self.total_profit = round(self.total_profit + profit, 2)
        self.today_profit = round(self.today_profit + profit, 2)
        # today_trades 在开仓时已计数，record 只统计盈亏不重复计数
        if profit > 0.01:
            self.win_count += 1
            self.today_win_count += 1
            self.win_streak += 1
            self.loss_streak = 0
            if self.win_streak >= cfg.momentum_win_streak:
                self.current_mult = min(
                    self.current_mult * cfg.momentum_mult,
                    cfg.max_momentum_mult
                )
        else:
            self.loss_count += 1
            self.today_loss_count += 1
            self.loss_streak += 1
            self.win_streak = 0
            if self.loss_streak >= 2:
                self.current_mult = 1.0
        sign = "+" if profit >= 0 else ""
        total = self.win_count + self.loss_count
        wr = self.win_count / total * 100 if total else 0
        print(f"  [结果] {sign}{profit:.2f} USD  "
              f"今日={self.today_profit:+.2f}  累计={self.total_profit:+.2f}  "
              f"胜率={wr:.0f}%  连胜={self.win_streak}  仓位倍数={self.current_mult:.1f}x")
        _save_momentum_state()

    def print_summary(self) -> None:
        total = self.win_count + self.loss_count
        wr = self.win_count / total * 100 if total else 0
        avg = self.total_profit / total if total else 0
        print("\n" + "═" * 55)
        print(f"  {'评分门槛策略 - 实时统计':^43}")
        print("═" * 55)
        print(f"  时间       : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"  轮询次数   : {self.cycle_count}")
        today_total = self.today_win_count + self.today_loss_count
        today_wr = self.today_win_count / today_total * 100 if today_total else 0
        print(f"  今日交易   : {self.today_trades} 笔")
        print(f"  今日盈/亏  : {self.today_win_count} / {self.today_loss_count}")
        print(f"  今日胜率   : {today_wr:.1f}%")
        print(f"  总盈/亏    : {self.win_count} / {self.loss_count}")
        print(f"  总胜率     : {wr:.1f}%")
        print(f"  平均每笔   : {avg:+.2f} USD")
        print(f"  今日盈亏   : {self.today_profit:+.2f} USD")
        print(f"  累计盈亏   : {self.total_profit:+.2f} USD")
        print(f"  当前仓位倍数: {self.current_mult:.1f}x  连胜={self.win_streak}  连亏={self.loss_streak}")
        print("═" * 55 + "\n")


STAT = TradeStat()
_momentum = _load_momentum_state()
STAT.current_mult = _momentum["current_mult"]
STAT.win_streak = _momentum["win_streak"]
STAT.loss_streak = _momentum["loss_streak"]

_LAST_SIGNAL_DIAG_TS: float = 0.0


# ════════════════════════════════════════════════════════════════════════════
# 配置加载
# ════════════════════════════════════════════════════════════════════════════

def load_config(setting_path: Path) -> tuple:
    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    exness = data.get("EXNESS", {})
    raw    = data.get("EXNESS_FUN", {})
    login    = int(exness.get("login", 0))
    password = str(exness.get("password", ""))
    server   = str(exness.get("server", ""))
    path     = str(exness.get("path", ""))
    # 方案 A：门槛/模拟开关/magic 由本策略独立配置决定，母本 setting.json 不受影响
    scfg = load_score_config()
    raw = {**raw, "min_entry_score": scfg["min_entry_score"],
           "dry_run": scfg["dry_run"], "magic": scfg["magic"]}
    # 独立配置里显式给出的止盈止损/RSI/手数等参数，覆盖 EXNESS_FUN 继承值，
    # 使本策略的止盈止损与黄金快攻解耦。
    for k in _OVERRIDABLE_KEYS:
        if k in scfg:
            raw[k] = scfg[k]
    cfg = FunConfig(
        symbol              = str(raw.get("symbol", "XAUUSDm")),
        timeframe           = str(raw.get("timeframe", "M5")),
        mid_timeframe       = str(raw.get("mid_timeframe", "M15")),
        htf_timeframe       = str(raw.get("htf_timeframe", "H1")),
        tf_spread_timeframes= str(raw.get("tf_spread_timeframes", "M1,M3,M5")),
        bars                = int(raw.get("bars", 200)),
        ema_fast            = int(raw.get("ema_fast", 8)),
        ema_slow            = int(raw.get("ema_slow", 21)),
        htf_ema             = int(raw.get("htf_ema", 50)),
        rsi_period          = int(raw.get("rsi_period", 14)),
        rsi_ob              = float(raw.get("rsi_ob", 80.0)),   # 与 FunConfig 声明保持一致
        rsi_os              = float(raw.get("rsi_os", 20.0)),
        atr_period          = int(raw.get("atr_period", 14)),
        breakout_bars       = int(raw.get("breakout_bars", 10)),
        volume_mult         = float(raw.get("volume_mult", 1.3)),
        risk_pct            = float(raw.get("risk_pct", 3.0)),
        sl_atr_mult         = float(raw.get("sl_atr_mult", 0.8)),
        tp1_atr_mult        = float(raw.get("tp1_atr_mult", 1.0)),
        tp2_atr_mult        = float(raw.get("tp2_atr_mult", 2.0)),
        tp3_atr_mult        = float(raw.get("tp3_atr_mult", 2.8)),
        tp3_retrace_points  = float(raw.get("tp3_retrace_points", 5.0)),
        mid_tp_atr_mult     = float(raw.get("mid_tp_atr_mult", 1.5)),
        mid_tp_close_ratio  = float(raw.get("mid_tp_close_ratio", 0.2)),
        min_lot             = float(raw.get("min_lot", 0.01)),
        max_lot             = float(raw.get("max_lot", 0.5)),
        max_risk_per_trade  = float(raw.get("max_risk_per_trade", 15.0)),
        fee_per_001_lot      = float(raw.get("fee_per_001_lot", 2.0)),
        momentum_win_streak = int(raw.get("momentum_win_streak", 2)),
        momentum_mult       = float(raw.get("momentum_mult", 1.5)),
        max_momentum_mult   = float(raw.get("max_momentum_mult", 3.0)),
        lot_boost_mult      = float(raw.get("lot_boost_mult", 1.5)),
        close_cooldown_bars = int(raw.get("close_cooldown_bars",
                                          raw.get("retrace_cooldown_bars", 1))),
        pos_usage_low       = float(raw.get("pos_usage_low", 0.20)),
        pos_usage_high      = float(raw.get("pos_usage_high", 0.40)),
        pos_mult_low_usage  = float(raw.get("pos_mult_low_usage", 1.2)),
        pos_mult_mid_usage  = float(raw.get("pos_mult_mid_usage", 1.0)),
        pos_mult_high_usage = float(raw.get("pos_mult_high_usage", 0.7)),
        deviation           = int(raw.get("deviation", 30)),
        magic               = int(raw.get("magic", 20260328)),
        loop_seconds        = float(raw.get("loop_seconds", 10.0)),
        fast_seconds        = float(raw.get("fast_seconds", 0.5)),
        htf_cache_seconds   = int(raw.get("htf_cache_seconds", 60)),
        min_entry_score     = int(raw.get("min_entry_score", 0)),
        signal_diag_interval_seconds = float(raw.get("signal_diag_interval_seconds", 15.0)),
        enable_adaptive_targets = bool(raw.get("enable_adaptive_targets", True)),
        min_expected_profit_usd_mult = float(raw.get("min_expected_profit_usd_mult", 2.0)),
        enable_range_filter = bool(raw.get("enable_range_filter", True)),
        range_trend_threshold = float(raw.get("range_trend_threshold", 0.7)),
        range_width_atr_mult = float(raw.get("range_width_atr_mult", 2.2)),
        enable_reverse_exit = bool(raw.get("enable_reverse_exit", True)),
        reverse_rsi_long_exit = float(raw.get("reverse_rsi_long_exit", 45.0)),
        reverse_rsi_short_exit = float(raw.get("reverse_rsi_short_exit", 55.0)),
        reverse_body_atr_mult = float(raw.get("reverse_body_atr_mult", 0.6)),
        reverse_min_hold_bars = int(raw.get("reverse_min_hold_bars", 2)),
        reverse_score_loss = int(raw.get("reverse_score_loss", 2)),
        reverse_score_profit = int(raw.get("reverse_score_profit", 3)),
        reverse_cooldown_bars = int(raw.get("reverse_cooldown_bars", 0)),
        dry_run             = bool(raw.get("dry_run", True)),
    )
    return login, password, server, path, cfg


# ════════════════════════════════════════════════════════════════════════════
# E2 恢复监控接入（不改动任何信号 / 手数 / magic / 止盈止损逻辑）
# ════════════════════════════════════════════════════════════════════════════
def _rec_note_ok(kind: str) -> None:
    if _RECOVERY is not None:
        _RECOVERY.note_data_ok(kind)


def _rec_note_fail(kind: str, err: str, *, pending=None) -> None:
    if _RECOVERY is not None:
        _RECOVERY.note_data_fail(kind, err, pending=pending)


def _rec_note_terminal(retcode: int, order=None) -> bool:
    if _RECOVERY is not None:
        return _RECOVERY.note_order_terminal(retcode, order)
    return False


def _rec_log_limited(code: str, reason: str, message: str) -> None:
    if _RECOVERY is not None:
        _RECOVERY.log_throttled(code, reason, message)
    else:
        print(message)


def _relink_mt5(login, password, server, path) -> bool:
    """重建 MT5 连接（凭据只在进程内存中，不进入状态文件）。"""
    try:
        mt5.shutdown()
    except Exception:
        pass
    try:
        connect_mt5(login, password, server, path)
        return mt5.account_info() is not None
    except Exception as exc:
        print(f"[恢复] 重连 MT5 失败: {exc}")
        return False


def _setup_recovery(login, password, server, path, cfg) -> None:
    """创建唯一监控实例，注册账户/持仓/成交/行情钩子并上报首帧状态。"""
    global _RECOVERY
    exp_login = os.environ.get("EXNESS_EXPECTED_LOGIN") or login
    exp_server = os.environ.get("EXNESS_EXPECTED_SERVER") or server
    exp_mode = os.environ.get("EXNESS_ACCOUNT_MODE") or None
    mon = recovery.RecoveryMonitor(
        STRATEGY_ID,
        _ROOT / "runtime" / "exness_strategy_status" / f"{STRATEGY_ID}.json",
        expected_login=exp_login,
        expected_server=exp_server,
        expected_mode=exp_mode,
    )
    mon.set_position_filter(symbol=cfg.symbol, magic=cfg.magic)
    mon.set_reconnect_hook(lambda: _relink_mt5(login, password, server, path))
    mon.set_account_hook(lambda: mt5.account_info())
    _CFG_HOLDER.clear()
    _CFG_HOLDER["cfg"] = cfg
    mon.set_positions_hook(lambda: _rec_positions(_CFG_HOLDER["cfg"], mon))
    mon.set_deals_hook(lambda: _rec_sync_deals(_CFG_HOLDER["cfg"], mon))
    mon.set_bars_hook(lambda: _rec_market_ok(_CFG_HOLDER["cfg"], mon))
    mon.set_daily_lock_hook(lambda: daily_risk.get_lock(STRATEGY_ID))
    mon.set_unprotected_hook(lambda: _rec_unprotected(_CFG_HOLDER["cfg"], mon))
    mon.set_log_hook(lambda msg: print(msg))
    _RECOVERY = mon

    try:
        mon.verify_account(mt5.account_info())
    except Exception as exc:
        mon.note_data_fail("account_info", str(exc))
    mon.publish(force=True)


def _rec_positions(cfg, mon):
    """按账户（当前登录）+ 品种 + magic 归属持仓。"""
    try:
        rows = mt5.positions_get(symbol=cfg.symbol)
    except Exception as exc:
        mon.note_data_fail("positions", str(exc))
        return None
    if rows is None:
        mon.note_data_fail("positions", str(mt5.last_error()))
        return None
    mon.note_data_ok("positions")
    return [p for p in rows if int(p.magic) == int(cfg.magic)]


def _rec_unprotected(cfg, mon) -> int:
    rows = _rec_positions(cfg, mon)
    if rows is None:
        return 0
    return sum(1 for p in rows
               if not float(getattr(p, "sl", 0) or 0)
               and not float(getattr(p, "tp", 0) or 0))


def _rec_sync_deals(cfg, mon):
    """恢复期补读成交：保留统计口径，并把成交行交给恢复模块核实原委托。"""
    result = sync_today_from_history(cfg, force=True)
    if not result.get("read_ok", False):
        # 读取失败已由 get_strategy_rounds 登记，保持 fail-closed
        return {"ok": False, "deals": []}
    return {"ok": True, "deals": result.get("deals") or []}


def _rec_market_ok(cfg, mon) -> bool:
    rates = get_rates(cfg.symbol, cfg.timeframe, 60)
    return rates is not None and len(rates) > 0


_RECOVERABLE_CODES = frozenset({
    "MT5_OFFLINE", "RECOVERING", "ACCOUNT_UNVERIFIED", "RECONCILE_PENDING",
    "DATA_STALE", "HEARTBEAT_EXPIRED",
})


def _rec_loop_tick(cfg) -> None:
    """主循环每轮：心跳 → 账户复核/状态上报 → 断线闸门与退避重连。"""
    mon = _RECOVERY
    if mon is None:
        return
    _CFG_HOLDER["cfg"] = cfg   # cfg 可能被热更新换成新对象
    mon.note_heartbeat()
    if mon.should_publish():
        try:
            mon.verify_account(mt5.account_info())
        except Exception as exc:
            mon.note_data_fail("account_info", str(exc))
        mon.publish(daily_lock=daily_risk.get_lock(STRATEGY_ID))
    allow, code, _why = mon.can_open()
    if not allow and code in _RECOVERABLE_CODES:
        mon.reconnect()


# ════════════════════════════════════════════════════════════════════════════
# MT5 工具
# ════════════════════════════════════════════════════════════════════════════

def connect_mt5(login: int, password: str, server: str, path: str) -> None:
    if not mt5.initialize(path=path):
        raise RuntimeError(f"MT5 初始化失败: {mt5.last_error()}")
    if not mt5.login(login, password=password, server=server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 登录失败: {err}")
    info = mt5.account_info()
    print(f"[MT5] 已连接  账户={info.login}  净值={info.equity:.2f} {info.currency}  "
          f"杠杆=1:{info.leverage}")


def get_equity() -> float:
    info = mt5.account_info()
    return info.equity if info else 0.0


def get_margin_usage_ratio() -> float:
    info = mt5.account_info()
    if info is None:
        return 0.0
    equity = float(info.equity or 0.0)
    margin = float(info.margin or 0.0)
    if equity <= 0:
        return 1.0
    return max(0.0, margin / equity)


def get_rates(symbol: str, tf_str: str, bars: int) -> Optional[np.ndarray]:
    tf = TIMEFRAME_MAP.get(tf_str)
    if tf is None:
        _rec_note_fail("bars", f"不支持的周期 {tf_str}")
        return None
    try:
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
    except Exception as exc:
        _rec_note_fail("bars", str(exc))
        return None
    if rates is None or len(rates) == 0:
        # 契约：bars 返回 None 或 0 根才是读取失败；非空未推进属等待新K线。
        _rec_note_fail("bars", f"copy_rates_from_pos 返回空: {mt5.last_error()}")
        return None
    if len(rates) < 50:
        # 数据有效但不足本策略信号门槛，不记为连接故障。
        _rec_note_ok("bars")
        return None
    _rec_note_ok("bars")
    return rates


def _parse_tf_list(tf_csv: str) -> list:
    """把 'M1,M3,M5' 解析为 ['M1','M3','M5']，并过滤不支持周期。"""
    if not tf_csv:
        return []
    out = []
    for raw in str(tf_csv).split(","):
        tf = raw.strip().upper()
        if not tf:
            continue
        if tf in TIMEFRAME_MAP:
            out.append(tf)
    return out


def get_multi_tf_spreads(symbol: str, tf_csv: str) -> list:
    """
    计算多周期K线价差（使用最近一根已完成K线）
    返回: [(tf, oc_spread, hl_spread), ...]
      oc_spread = close - open
      hl_spread = high - low
    """
    result = []
    for tf in _parse_tf_list(tf_csv):
        rates = get_rates(symbol, tf, 60)
        if rates is None or len(rates) < 2:
            continue
        bar = rates[-2]  # 已完成K线
        oc_spread = float(bar["close"] - bar["open"])
        hl_spread = float(bar["high"] - bar["low"])
        result.append((tf, oc_spread, hl_spread))
    return result


def get_tick(symbol: str):
    return mt5.symbol_info_tick(symbol)


def get_symbol_info(symbol: str):
    return mt5.symbol_info(symbol)


# ════════════════════════════════════════════════════════════════════════════
# 技术指标
# ════════════════════════════════════════════════════════════════════════════

def calc_ema(closes: np.ndarray, period: int) -> np.ndarray:
    ema = np.zeros(len(closes))
    k = 2.0 / (period + 1)
    ema[0] = closes[0]
    for i in range(1, len(closes)):
        ema[i] = closes[i] * k + ema[i - 1] * (1 - k)
    return ema


def calc_rsi(closes: np.ndarray, period: int) -> np.ndarray:
    delta = np.diff(closes)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_gain = np.zeros(len(closes))
    avg_loss = np.zeros(len(closes))
    avg_gain[period] = gain[:period].mean()
    avg_loss[period] = loss[:period].mean()
    for i in range(period + 1, len(closes)):
        avg_gain[i] = (avg_gain[i - 1] * (period - 1) + gain[i - 1]) / period
        avg_loss[i] = (avg_loss[i - 1] * (period - 1) + loss[i - 1]) / period
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = np.where(avg_loss == 0, 100.0, avg_gain / avg_loss)
    rsi = 100 - (100 / (1 + rs))
    rsi[:period] = 50.0
    return rsi


def calc_atr(rates: np.ndarray, period: int) -> np.ndarray:
    high  = rates["high"]
    low   = rates["low"]
    close = rates["close"]
    tr = np.maximum(high - low,
         np.maximum(np.abs(high - np.roll(close, 1)),
                    np.abs(low  - np.roll(close, 1))))
    tr[0] = high[0] - low[0]
    atr = np.zeros(len(tr))
    atr[period - 1] = tr[:period].mean()
    for i in range(period, len(tr)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


# ════════════════════════════════════════════════════════════════════════════
# 价格规律拟合模块
# ════════════════════════════════════════════════════════════════════════════

def calc_regression(closes: np.ndarray, period: int = 20) -> tuple:
    """
    线性回归通道
    返回 (slope, std, current_deviation)
      slope > 0 = 上升趋势  slope < 0 = 下降趋势
      current_deviation < -0.5*std = 价格在均值下方（多头回踩买点）
      current_deviation > +0.5*std = 价格在均值上方（空头反弹卖点）
    """
    y = closes[-period:]
    x = np.arange(period, dtype=float)
    # 最小二乘
    xm = x.mean()
    ym = y.mean()
    slope = ((x - xm) * (y - ym)).sum() / ((x - xm) ** 2).sum()
    intercept = ym - slope * xm
    fitted = slope * x + intercept
    residuals = y - fitted
    std = residuals.std() if residuals.std() > 0 else 1e-9
    current_dev = residuals[-1]
    return slope, std, current_dev


def calc_momentum_score(closes: np.ndarray, period: int = 10) -> float:
    """
    动量一致性得分 [-1, +1]
    正值 = 上涨K线占多数（多头动量）
    负值 = 下跌K线占多数（空头动量）
    """
    if len(closes) < period + 1:
        return 0.0
    # 用已完成K线（排除最新未完成K线）
    y = closes[-period-2:-1]   # 取period+1根已完成K线
    rets = np.diff(y)          # 得到period个涨跌
    pos = float((rets > 0).sum())
    neg = float((rets < 0).sum())
    total = pos + neg
    if total == 0:
        return 0.0
    return (pos - neg) / total  # 归一化到[-1, +1]


def get_volatility_state(atr_arr: np.ndarray, lookback: int = 20) -> str:
    """
    波动率状态：
      'compressed' — ATR低于均值70%，蓄力中，即将爆发
      'expanded'   — ATR高于均值150%，已放大，追入风险高
      'normal'     — 正常波动
    """
    if len(atr_arr) < lookback + 1:
        return 'normal'
    avg = atr_arr[-lookback:-1].mean()
    if avg <= 0:
        return 'normal'
    ratio = atr_arr[-1] / avg
    if ratio < 0.7:
        return 'compressed'
    if ratio > 1.5:
        return 'expanded'
    return 'normal'


def get_session_score() -> int:
    """
    交易时段得分
    欧美盘（北京15:00~24:00）+2，亚盘后段（12:00~15:00）+1，其他+0
    注意：黄金亚盘末段（12-15点）也有一定波动
    """
    hour = datetime.now().hour
    if 15 <= hour <= 23:
        return 2   # 欧美盘主力时段
    if 0 <= hour <= 2:
        return 2   # 美盘延续
    if 12 <= hour <= 14:
        return 1   # 亚盘末段，有一定波动
    if 8 <= hour <= 11:
        return 0   # 亚盘安静时段
    return 1       # 其他时段


# 方案 A：最近一次入场评分（信号函数算出 → 下单时写入流水）
_LAST_ENTRY_SCORE: int = 0
_LAST_ENTRY_DETAIL: str = ""


def calc_entry_score(closes: np.ndarray, atr_arr: np.ndarray,
                     direction: int, cfg: "FunConfig") -> tuple:
    """
    综合入场评分（满分7分，分越高越优质）

    评分项：
      +2  交易时段（欧美盘 +2，其他 +1/0）
      +1  线性回归斜率同向
      +1  价格在回归通道有利位置（回踩/反弹到位）
      +2  动量一致性强（>0.4 加2，>0.2 加1）
      +1  波动率蓄力中（compressed → 加1；expanded → -1）

    返回 (score: int, detail: str)
    """
    score = 0
    parts = []

    # ① 交易时段
    sess = get_session_score()
    score += sess
    parts.append(f"时段+{sess}")

    # ② 线性回归斜率
    slope, std, dev = calc_regression(closes, period=30)
    if direction == 1 and slope > 0:
        score += 1
        parts.append("回归↑+1")
    elif direction == -1 and slope < 0:
        score += 1
        parts.append("回归↓+1")
    else:
        parts.append("回归逆0")

    # ③ 价格在回归通道有利位置
    if direction == 1 and dev < -0.3 * std:
        score += 1
        parts.append("通道低位+1")
    elif direction == -1 and dev > 0.3 * std:
        score += 1
        parts.append("通道高位+1")
    else:
        parts.append("通道中性0")

    # ④ 动量一致性
    mom = calc_momentum_score(closes, period=12)
    if direction == 1 and mom >= 0.4:
        score += 2
        parts.append(f"动量强+2({mom:.2f})")
    elif direction == 1 and mom >= 0.2:
        score += 1
        parts.append(f"动量中+1({mom:.2f})")
    elif direction == -1 and mom <= -0.4:
        score += 2
        parts.append(f"动量强+2({mom:.2f})")
    elif direction == -1 and mom <= -0.2:
        score += 1
        parts.append(f"动量中+1({mom:.2f})")
    else:
        parts.append(f"动量弱0({mom:.2f})")

    # ⑤ 波动率状态
    vol_state = get_volatility_state(atr_arr, lookback=20)
    if vol_state == 'compressed':
        score += 1
        parts.append("蓄力+1")
    elif vol_state == 'expanded':
        score -= 1
        parts.append("过热-1")
    else:
        parts.append("波动正常0")

    detail = "  ".join(parts)
    return score, detail


# ════════════════════════════════════════════════════════════════════════════
# 信号生成
# ════════════════════════════════════════════════════════════════════════════

def get_htf_bias(cfg: FunConfig) -> int:
    """
    H1 大方向：+1 多 / -1 空 / 0 无明确方向
    使用双EMA（快线EMA20+慢线EMA50）判断，避免单一慢线滞后问题
    只要价格在EMA20上方就认为多头，避免过度过滤
    """
    rates = get_rates(cfg.symbol, cfg.htf_timeframe, cfg.bars)
    if rates is None:
        return 0
    closes = rates["close"]
    ema_fast = calc_ema(closes, 20)   # 快线EMA20，响应更及时
    ema_slow = calc_ema(closes, cfg.htf_ema)  # 慢线EMA50，大趋势

    # 用已完成K线
    f2 = ema_fast[-2]
    s2 = ema_slow[-2]
    f6 = ema_fast[-6]
    last_close = closes[-2]

    # 2026-12-31 修复：价格位置优先于EMA排列。旧逻辑EMA排列先判，
    # 急涨急跌穿越EMA50后仍按滞后的排列给方向（如 2026-12-31 下午金价
    # 3509->3579 强涨中H1持续-1，两笔逆势空单各止损-5.00）。
    # 180天H1回测：新旧判定不一致的170个分歧点上（占3.9%，全部是
    # EMA排列与价格大幅冲突的关键节点），旧方向未来4根跟随率仅41.8%，
    # 价格位置口径58.2%；按旧方向持仓累计-258点/0.01手口径，按价格位置
    # 方向+258点。缓冲带内（价格贴近EMA50）才沿用原EMA排列逻辑。
    atr_arr = calc_atr(rates, cfg.atr_period)
    buf = float(atr_arr[-2]) * 0.25
    if not np.isfinite(buf) or buf <= 0:
        buf = 0.0
    # 价格显著在EMA50上方（多头主导，否决滞后的EMA排列）
    if last_close > s2 + buf:
        return 1
    # 价格显著在EMA50下方（空头主导）
    if last_close < s2 - buf:
        return -1
    # 缓冲带内：EMA20在EMA50上方 + EMA20斜率向上
    if f2 > s2 and f2 > f6:
        return 1
    # 缓冲带内：EMA20在EMA50下方 + EMA20斜率向下
    if f2 < s2 and f2 < f6:
        return -1
    # 极端模糊区间：以EMA20为最后判断
    if last_close >= f2:
        return 1
    return -1


def get_mid_trend(cfg: FunConfig) -> int:
    """M15 中级趋势：EMA8 > EMA21 = 多 / EMA8 < EMA21 = 空"""
    rates = get_rates(cfg.symbol, cfg.mid_timeframe, cfg.bars)
    if rates is None:
        return 0
    closes = rates["close"]
    fast = calc_ema(closes, cfg.ema_fast)
    slow = calc_ema(closes, cfg.ema_slow)
    # 用已完成K线判断，不要求当根金叉，持续方向即可
    if fast[-2] > slow[-2]:
        return 1
    if fast[-2] < slow[-2]:
        return -1
    return 0


def get_m5_signal(cfg: FunConfig) -> tuple:
    global _LAST_SIGNAL_DIAG_TS
    """
    M5 信号：突破确认 + 回踩/跟进入场
    每步打印诊断日志，便于定位不触发原因
    返回 (direction, entry, sl, tp1, tp2, tp3, atr, lot) 或 None
    """
    rates = get_rates(cfg.symbol, cfg.timeframe, cfg.bars)
    if rates is None:
        return None

    closes  = rates["close"]
    highs   = rates["high"]
    lows    = rates["low"]

    atr_arr = calc_atr(rates, cfg.atr_period)
    rsi_arr = calc_rsi(closes, cfg.rsi_period)
    fast    = calc_ema(closes, cfg.ema_fast)
    slow    = calc_ema(closes, cfg.ema_slow)

    atr = atr_arr[-2]
    rsi = rsi_arr[-2]
    if atr <= 0:
        return None

    # ══ 步骤1：突破确认（唐奇安通道）═════════════════════════════
    # 近 n 根K线最高/低 vs 再前 n 根K线最高/低（两段等长，不重叠）
    n = cfg.breakout_bars
    # 突破窗口：最近n根已完成K线（不含当前未完成K线）
    bk_highs = highs[-n:-1]
    bk_lows  = lows[-n:-1]
    # 参考窗口：再往前n根K线
    ref_highs = highs[-(2 * n):-n]
    ref_lows  = lows[-(2 * n):-n]
    swing_high = ref_highs.max()
    swing_low  = ref_lows.min()
    bull_breakout = bk_highs.max() > swing_high
    bear_breakout = bk_lows.min()  < swing_low

    tick = get_tick(cfg.symbol)
    if tick is None:
        return None
    current_price = (tick.bid + tick.ask) / 2
    current_ema8  = fast[-1]
    current_ema21 = slow[-1]
    ema_bull = fast[-2] > slow[-2]
    ema_bear = fast[-2] < slow[-2]

    # 诊断日志（无信号时节流；有信号时仍会打印）
    now_ts = time.time()
    should_diag = (now_ts - _LAST_SIGNAL_DIAG_TS) >= max(1.0, cfg.signal_diag_interval_seconds)
    ts = datetime.now().strftime('%H:%M:%S')
    if should_diag:
        _LAST_SIGNAL_DIAG_TS = now_ts
        print(f"  [{ts}] M5诊断 价格={current_price:.2f} EMA8={current_ema8:.2f} "
              f"EMA21={current_ema21:.2f} RSI={rsi:.1f} ATR={atr:.2f}")
        print(f"    突破确认: 多={bull_breakout}(近高{bk_highs.max():.2f}>参考{swing_high:.2f}) "
              f"空={bear_breakout}(近低{bk_lows.min():.2f}<参考{swing_low:.2f})")
        print(f"    EMA方向: 多头={ema_bull} 空头={ema_bear} "
              f"结构多={current_price>current_ema21} 结构空={current_price<current_ema21}")

    # ══ 步骤2：方向判断 ════════════════════════════════════════════
    direction = 0
    entry     = 0.0

    # 做多：向上突破 + 价格在EMA21上方 + EMA多头排列
    if bull_breakout and rsi < cfg.rsi_ob and current_price > current_ema21 and ema_bull:
        # 入场位：价格在EMA8附近（-0.5ATR ~ +4ATR）
        # 放宽上限到4ATR，避免单边强势行情中价格已大幅偏离EMA8时被误过滤
        dist_from_ema8 = current_price - current_ema8
        if -atr * 0.5 <= dist_from_ema8 <= atr * 4.0:
            direction = 1
            entry     = tick.ask
            print(f"    做多条件: 全部通过  dist_from_EMA8={dist_from_ema8:.2f}  EMA排列={'+' if ema_bull else '-'}")
            _LAST_SIGNAL_DIAG_TS = now_ts
        else:
            if should_diag:
                print(f"    做多条件: 价格偏离EMA8过远({dist_from_ema8:.2f} 需在[-{atr*0.5:.2f}, {atr*4.0:.2f}])")
    elif not bull_breakout:
        if should_diag:
            print(f"    做多条件: 无向上突破")
    elif rsi >= cfg.rsi_ob:
        if should_diag:
            print(f"    做多条件: RSI({rsi:.1f})已超买(>={cfg.rsi_ob})")
    elif current_price <= current_ema21:
        if should_diag:
            print(f"    做多条件: 价格({current_price:.2f})跌破EMA21({current_ema21:.2f})")
    elif not ema_bull:
        if should_diag:
            print("    做多条件: EMA未多头排列")

    # 做空：向下突破 + 价格在EMA21下方 + EMA空头排列
    if direction == 0:
        if bear_breakout and rsi > cfg.rsi_os and current_price < current_ema21 and ema_bear:
            dist_from_ema8 = current_ema8 - current_price
            # 放宽上限到4ATR，与做多逻辑对称
            if -atr * 0.5 <= dist_from_ema8 <= atr * 4.0:
                direction = -1
                entry     = tick.bid
                print(f"    做空条件: 全部通过  dist_from_EMA8={dist_from_ema8:.2f}  EMA排列={'+' if ema_bear else '-'}")
                _LAST_SIGNAL_DIAG_TS = now_ts
            else:
                if should_diag:
                    print(f"    做空条件: 价格偏离EMA8过远({dist_from_ema8:.2f})")
        elif not bear_breakout:
            if should_diag:
                print(f"    做空条件: 无向下突破")
        elif rsi <= cfg.rsi_os:
            if should_diag:
                print(f"    做空条件: RSI({rsi:.1f})已超卖(<={cfg.rsi_os})")
        elif current_price >= current_ema21:
            if should_diag:
                print(f"    做空条件: 价格({current_price:.2f})在EMA21({current_ema21:.2f})上方")
        elif not ema_bear:
            if should_diag:
                print("    做空条件: EMA未空头排列")

    if direction == 0:
        return None

    # 箱体/震荡过滤：趋势弱且区间窄时禁入
    if cfg.enable_range_filter:
        trend_strength_now = abs(current_ema8 - current_ema21) / max(atr, 1e-8)
        lookback = min(20, len(highs) - 2)
        if lookback >= 8:
            rng_high = float(np.max(highs[-(lookback+1):-1]))
            rng_low = float(np.min(lows[-(lookback+1):-1]))
            rng_width = rng_high - rng_low
            is_range = (trend_strength_now < cfg.range_trend_threshold) and (rng_width < atr * cfg.range_width_atr_mult)
            if is_range:
                print(f"  [过滤] 箱体震荡，禁入  trend={trend_strength_now:.2f}  range={rng_width:.2f} < ATR*{cfg.range_width_atr_mult:.1f}={atr*cfg.range_width_atr_mult:.2f}")
                return None

    # ══ 步骤3：止损/止盈计算（B 方案：入场价锚定）═════════════════
    # 旧逻辑把止损锚在 EMA8，而入场允许偏离 EMA8 达 ±4ATR，导致同一参数下
    # 实际止损距离在 0.69~2.15 ATR 之间漂移（实测差 3 倍），止盈又按 sl_dist
    # 等比放大，胜率被"入场时价格离 EMA8 多远"随机决定。改为锚在入场价：
    # 止损距离恒定 = sl_atr_mult × ATR，并设上限防止异常波动时止损过远。
    _plan = load_b_plan()
    _atr = max(float(atr), 1e-8)
    sl_dist_target = _atr * float(cfg.sl_atr_mult)
    sl_dist_cap = _atr * float(_plan["sl_max_atr_mult"])
    if sl_dist_target > sl_dist_cap:
        print(f"  [过滤] 止损距离 {sl_dist_target:.2f} 超过上限 {sl_dist_cap:.2f}（ATR={_atr:.2f}），放弃")
        return None
    if sl_dist_target <= 0:
        return None

    if direction == 1:
        sl = round(entry - sl_dist_target, 2)
    else:
        sl = round(entry + sl_dist_target, 2)

    sl_dist = abs(entry - sl)
    if sl_dist <= 0:
        return None

    # 盘面自适应目标：根据波动扩张/趋势状态动态调整TP
    tp1_mult = cfg.tp1_atr_mult
    tp2_mult = cfg.tp2_atr_mult
    tp3_mult = cfg.tp3_atr_mult

    if cfg.enable_adaptive_targets and len(atr_arr) >= 30:
        atr_avg = float(np.mean(atr_arr[-30:-2])) if len(atr_arr[-30:-2]) > 0 else atr
        atr_ratio = atr / atr_avg if atr_avg > 1e-8 else 1.0
        trend_strength = abs(current_ema8 - current_ema21) / max(atr, 1e-8)

        # 震荡：目标收紧；强趋势扩张：目标放大
        if atr_ratio < 0.9 and trend_strength < 0.8:
            tp1_mult, tp2_mult, tp3_mult = 0.8, 1.4, 2.2
        elif atr_ratio > 1.2 and trend_strength > 1.2:
            tp1_mult, tp2_mult, tp3_mult = 1.0, 2.2, 3.8

    # 止盈按 ATR 固定，不再乘 sl_dist/sl_atr_mult：
    # 旧写法会把止盈距离绑死在止损距离上，止损一放宽止盈就被推到不可能到的地方。
    tp1_dist = _atr * tp1_mult
    tp2_dist = _atr * tp2_mult
    tp3_dist = _atr * tp3_mult

    if direction == 1:
        tp1 = round(entry + tp1_dist, 2)
        tp2 = round(entry + tp2_dist, 2)
        tp3 = round(entry + tp3_dist, 2)
    else:
        tp1 = round(entry - tp1_dist, 2)
        tp2 = round(entry - tp2_dist, 2)
        tp3 = round(entry - tp3_dist, 2)

    # ══ 步骤4：规律拟合评分 ════════════════════════════════════════
    score, detail = calc_entry_score(closes, atr_arr, direction, cfg)
    global _LAST_ENTRY_SCORE, _LAST_ENTRY_DETAIL
    _LAST_ENTRY_SCORE = score
    _LAST_ENTRY_DETAIL = detail
    print(f"  [评分] {score}分/{cfg.min_entry_score}分门槛  {detail}")
    if score < cfg.min_entry_score:
        print(f"  [过滤] 评分不足({score}<{cfg.min_entry_score})，放弃")
        return None

    lot, pos_mult, usage = calc_lot(cfg, sl_dist)

    # 成本门槛过滤：期望毛利需覆盖费用并留缓冲（按合约tick换算为USD）
    sym_info2 = get_symbol_info(cfg.symbol)
    tick_value2 = sym_info2.trade_tick_value if sym_info2 else 1.0
    tick_size2 = sym_info2.trade_tick_size if sym_info2 else 0.01
    expected_gross_tp1 = 0.0
    if tick_size2 > 0:
        expected_gross_tp1 = abs(tp1 - entry) / tick_size2 * tick_value2 * max(lot, 0.0) * 0.4
    fee_est_tp1 = calc_trade_fee(cfg, lot, 0.4)
    need_profit = fee_est_tp1 * cfg.min_expected_profit_usd_mult
    if expected_gross_tp1 < need_profit:
        print(f"  [过滤] 成本门槛未通过  期望毛利TP1={expected_gross_tp1:.2f} < 费用阈值={need_profit:.2f}")
        return None

    # ── 行情状态路由（只拦新开仓，不动已有持仓）──────────────────────
    # 规则 F（2026-12-30）：只在「下跌方向」且「只做空」时开仓。
    # 180 天 XAU M5 验证：规则 C 内做多 side=+1 净 -63.60 期望 -0.684；
    # 只做空后净收益 +424.40 -> +502.40，最大回撤 -104.40 -> -88.80。
    # 标签口径见 strategies/common/xau_regime.py。
    _route_ok, _route_why, _route_lab = xau_regime.allow(
        STRATEGY_ID, fast, slow, atr_arr, side=direction)
    if not _route_ok:
        print(f"  [路由] {_route_why}")
        return None
    print(f"  [路由] 放行 {_route_why}")

    print(f"  [通过] 方向={'BUY' if direction==1 else 'SELL'}  手数={lot}  "
          f"占用率={usage*100:.1f}%  仓位倍率={pos_mult:.2f}x  "
          f"SL={sl:.2f}  TP1={tp1:.2f}  TP2={tp2:.2f}  TP3={tp3:.2f}")
    return direction, entry, sl, tp1, tp2, tp3, atr, lot


# ════════════════════════════════════════════════════════════════════════════
# 仓位计算
# ════════════════════════════════════════════════════════════════════════════

def get_position_usage_multiplier(cfg: FunConfig) -> tuple:
    """按仓位占用率返回倍率与占用率。"""
    usage = get_margin_usage_ratio()
    if usage < cfg.pos_usage_low:
        return cfg.pos_mult_low_usage, usage
    if usage < cfg.pos_usage_high:
        return cfg.pos_mult_mid_usage, usage
    return cfg.pos_mult_high_usage, usage


def calc_lot(cfg: FunConfig, sl_dist: float) -> tuple:
    """计算手数。

    手数模式由 runtime/lot_size.json 控制（前端「手数设置」面板）：
      - fixed：直接用用户填的固定手数，忽略风险比例 / 复利 / 占用倍率
      - auto ：按净值风险 + 连胜复利 + 仓位占用倍率计算（原有逻辑）
    """
    if lot_size.get_entry("gold_score_gate").get("mode") == "fixed":
        sym = get_symbol_info(cfg.symbol)
        lot = lot_size.resolve_lot("gold_score_gate", sym, cfg.min_lot) or cfg.min_lot
        return lot, 1.0, 0.0

    equity = get_equity()
    if equity <= 0:
        return cfg.min_lot, cfg.pos_mult_mid_usage, 0.0

    # 基础风险金额（USD）：按净值百分比算，不再用固定的 15 USD 截断，
    # 否则净值超过 500 后 risk_pct 调多少都不影响手数。
    base_risk = equity * cfg.risk_pct / 100.0

    # 连胜复利倍率
    momentum_mult = STAT.current_mult

    # 仓位占用倍率
    pos_mult, usage = get_position_usage_multiplier(cfg)

    if base_risk <= 0:
        return cfg.min_lot, pos_mult, usage

    # 合成倍率并限制上限，再乘整体放大倍率
    total_mult = min(momentum_mult * pos_mult, cfg.max_momentum_mult)
    risk_usd = base_risk * total_mult * cfg.lot_boost_mult

    # 安全上限按净值比例推导（默认倍率下最高 13.5% 净值，正常不会触发），
    # 防止 risk_pct / 放大倍数被误填成极大值时一次下单压满账户。
    risk_usd = min(risk_usd, equity * 0.20)

    sym_info = get_symbol_info(cfg.symbol)
    if sym_info is None:
        return cfg.min_lot, pos_mult, usage

    # 风险手数 = 风险金额 / (止损tick数 × 每手每tick价值)
    trade_tick = sym_info.trade_tick_value
    tick_size = sym_info.trade_tick_size

    if tick_size <= 0 or trade_tick <= 0:
        return cfg.min_lot, pos_mult, usage

    sl_ticks = sl_dist / tick_size
    lot = risk_usd / (sl_ticks * trade_tick)

    step = sym_info.volume_step
    if step > 0:
        lot = round(lot / step) * step

    lot = max(cfg.min_lot, min(lot, cfg.max_lot))
    return round(lot, 2), pos_mult, usage


def get_positions(cfg: FunConfig):
    """获取本策略所有持仓"""
    try:
        pos = mt5.positions_get(symbol=cfg.symbol)
    except Exception as exc:
        _rec_note_fail("positions", str(exc))
        return []
    if pos is None:
        _rec_note_fail("positions", str(mt5.last_error()))
        return []
    _rec_note_ok("positions")
    return [p for p in pos if p.magic == cfg.magic]


def calc_trade_fee(cfg: FunConfig, lot: float, ratio: float = 1.0) -> float:
    """按手数估算交易成本（0.01手对应 fee_per_001_lot）。"""
    eff_lot = max(0.0, float(lot) * float(ratio))
    return round((eff_lot / 0.01) * cfg.fee_per_001_lot, 2)


def has_position(cfg: FunConfig) -> bool:
    # DRY模式下MT5无真实持仓，改用内存状态判断，防止重复开仓
    if cfg.dry_run:
        return len(_POSITION_STATE) > 0
    return len(get_positions(cfg)) > 0


def close_all_positions(cfg: FunConfig, reason: str = "manual-stop") -> float:
    """平掉本策略当前全部持仓，返回累计盈亏。"""
    positions = get_positions(cfg)
    if not positions:
        print("  [停止处理] 当前无持仓，无需平仓")
        return 0.0

    print(f"  [停止处理] 检测到 {len(positions)} 个持仓，开始自动平仓...")
    total_profit = 0.0
    for pos in positions:
        p = close_position(cfg, pos, reason)
        total_profit += p
        STAT.record(p, cfg)
        _accumulate_score_close(pos.ticket, p, reason, final=True)
        _POSITION_STATE.pop(pos.ticket, None)

    print(f"  [停止处理] 自动平仓完成，累计盈亏={total_profit:.2f}")
    return total_profit


def send_order(cfg: FunConfig, direction: int, lot: float,
               entry: float, sl: float, tp: float,
               comment: str = "TF1") -> Optional[int]:
    """发送市价单，返回 ticket 或 None。

    sl/tp 入参只作为手数换算的风险距离参考，不直接写入订单。
    服务器端止损/止盈改由「单笔止盈止损」配置（runtime/trade_sl_tp.json）决定：
    开启且 server_sl_tp=true 时，按下单成交价换算成价格距离挂到单子上，
    这样策略进程断线/崩溃时券商侧仍有保护；关闭则不挂（由本地轮询判定）。
    """
    # E2 开仓闸门：连接/数据/对账/账户任一异常都阻止本轮新开仓（不影响平仓）
    if _RECOVERY is not None:
        allow, code, why = _RECOVERY.can_open()
        if not allow:
            _rec_log_limited("OPEN_BLOCK", f"{code}:{why}",
                             f"  [恢复闸门] 阻止开仓 code={code} reason={why}")
            return None

    sym_info = get_symbol_info(cfg.symbol)
    if sym_info is None:
        return None

    order_type = mt5.ORDER_TYPE_BUY if direction == 1 else mt5.ORDER_TYPE_SELL
    price      = mt5.symbol_info_tick(cfg.symbol)
    if price is None:
        return None
    exec_price = price.ask if direction == 1 else price.bid

    # 单笔止损/止盈 → 服务器端价格
    _sltp = trade_sl_tp.get_entry("gold_score_gate")
    if not _sltp.get("enabled") or not _sltp.get("server_sl_tp"):
        print("  [开仓拦截] 本策略服务器硬 SL/TP 未启用")
        return None
    _srv_sl, _srv_tp = trade_sl_tp.server_levels(_sltp, direction, exec_price,
                                                 float(lot), sym_info)
    if _srv_sl <= 0 or _srv_tp <= 0:
        print("  [开仓拦截] 无法按当前平台参数计算有效的服务器硬 SL/TP")
        return None

    request = {
        "action":    mt5.TRADE_ACTION_DEAL,
        "symbol":    cfg.symbol,
        "volume":    float(lot),
        "type":      order_type,
        "price":     exec_price,
        "deviation": cfg.deviation,
        "magic":     cfg.magic,
        "comment":   comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }

    _limit_txt = (f"止损={_srv_sl:.2f} 止盈={_srv_tp:.2f}" if (_srv_sl or _srv_tp)
                  else "无服务器止损/止盈")

    if cfg.dry_run:
        # 模拟单给唯一递增 ticket：固定 999999 会让后开的仓覆盖前一笔的状态
        _dry_tk = _DRY_SEQ["next"]
        _DRY_SEQ["next"] += 1
        dir_str = "BUY " if direction == 1 else "SELL"
        print(f"  [DRY] {dir_str} {lot}手  entry={exec_price:.2f}  "
              f"{_limit_txt}  ({comment})  ticket={_dry_tk}")
        return _dry_tk

    result = mt5.order_send(request)
    if result is None:
        # 空回执：无法证明委托结果，沿用对账拦截
        _rec_note_fail("execution", "order_send 返回 None", pending=None)
        _rec_log_limited("ORDER_SEND_FAIL", "order_send 返回 None",
                         "  [下单失败] ret=None")
        return None
    code = result.retcode
    if code in recovery.HARD_REJECT_RETCODES:
        # 明确拒单：终结本次请求，不新增待确认委托，也不自动重发
        _rec_note_terminal(code, getattr(result, "order", None))
        _rec_log_limited("ORDER_REJECTED_TERMINAL", f"retcode={code}",
                         f"  [明确拒单] retcode={code}，不新增待确认委托")
        return None
    if code != mt5.TRADE_RETCODE_DONE:
        # 超时 / 部分成交 / 其他未确认返回值：继续按原规则对账
        _rec_note_fail("execution", f"order_send 未确认 retcode={code}",
                       pending=getattr(result, "order", None))
        _rec_log_limited("ORDER_SEND_FAIL", f"retcode={code}",
                         f"  [下单失败] retcode={code}")
        return None
    _rec_note_ok("execution")
    print(f"  [下单成功] ticket={result.order}  {lot}手  entry={result.price:.2f}  {_limit_txt}")
    return result.order


def close_position(cfg: FunConfig, pos, comment: str = "close") -> float:
    """平仓单个持仓，返回扣除费用后的净盈亏"""
    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    close_type = mt5.ORDER_TYPE_SELL if direction == 1 else mt5.ORDER_TYPE_BUY
    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None:
        return 0.0
    price = tick.bid if direction == 1 else tick.ask

    if cfg.dry_run:
        fee = calc_trade_fee(cfg, pos.volume, 1.0)
        profit = round(pos.profit - fee, 2)
        print(f"  [DRY平仓] ticket={pos.ticket}  毛利={pos.profit:+.2f}  费用={fee:.2f}  净利={profit:+.2f}  ({comment})")
        return profit

    request = {
        "action":    mt5.TRADE_ACTION_DEAL,
        "symbol":    cfg.symbol,
        "volume":    pos.volume,
        "type":      close_type,
        "position":  pos.ticket,
        "price":     price,
        "deviation": cfg.deviation,
        "magic":     cfg.magic,
        "comment":   comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    result = mt5.order_send(request)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        code = result.retcode if result else -1
        print(f"  [平仓失败] ticket={pos.ticket}  retcode={code}")
        return 0.0
    gross = float(pos.profit)
    fee = calc_trade_fee(cfg, pos.volume, 1.0)
    profit = round(gross - fee, 2)
    print(f"  [平仓成功] ticket={pos.ticket}  毛利={gross:+.2f}  费用={fee:.2f}  净利={profit:+.2f}  ({comment})")
    return profit


def modify_sl(cfg: FunConfig, pos, new_sl: float) -> bool:
    """修改止损（移保本/追踪）"""
    if cfg.dry_run:
        print(f"  [DRY] 修改SL ticket={pos.ticket}  new_sl={new_sl:.2f}")
        return True
    # 服务器端已有更有利的止损（动态止损 trailing_stop / 人工设置）时，绝不放宽
    _dir = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    _cur_sl = float(pos.sl or 0.0)
    if _cur_sl > 0 and (_cur_sl - float(new_sl)) * _dir > 0:
        return False
    request = {
        "action":   mt5.TRADE_ACTION_SLTP,
        "symbol":   cfg.symbol,
        "position": pos.ticket,
        "sl":       new_sl,
        "tp":       pos.tp,
    }
    result = mt5.order_send(request)
    return result is not None and result.retcode == mt5.TRADE_RETCODE_DONE


# ════════════════════════════════════════════════════════════════════════════
# 持仓状态跟踪（三档止盈）
# ════════════════════════════════════════════════════════════════════════════

# ticket -> {"tp1_hit": bool, "tp2_hit": bool, "tp1_price": float,
#             "tp2_price": float, "tp3_price": float, "sl": float,
#             "direction": int, "entry": float, "lot": float}
_POSITION_STATE: dict = {}
# 模拟持仓心跳时间戳（模块级，供 manage_open_positions 使用）
_DRY_HB: dict = {"last": 0.0}
# 模拟单 ticket 递增（避免所有 DRY 仓共用 999999 互相覆盖状态）
_DRY_SEQ: dict = {"next": 900001}
# 真实持仓心跳时间戳
_LIVE_HB: dict = {"last": 0.0}
_LIVE_HB_INTERVAL: float = 15.0
_CLOSING: dict = {}          # ticket -> 最近一次发平仓的时间，防重复下单
_SLTP_PATCH: dict = {}       # ticket -> 最近一次补挂服务器止损的时间，防刷单


def register_position(cfg: FunConfig, ticket: int, direction: int, entry: float, lot: float,
                      tp1: float, tp2: float, tp3: float, sl: float,
                      atr: float) -> None:
    _POSITION_STATE[ticket] = {
        "tp1_hit":   False,
        "tp2_hit":   False,
        "tp1_price": tp1,
        "tp2_price": tp2,
        "tp3_price": tp3,
        "mid_tp_price": round(entry + atr * cfg.mid_tp_atr_mult, 2) if direction == 1 else round(entry - atr * cfg.mid_tp_atr_mult, 2),
        "mid_tp_hit": False,
        "sl":        sl,
        "direction": direction,
        "entry":     entry,
        "lot":       lot,
        "remaining_lot": lot,   # 三档止盈部分平仓后的剩余手数（模拟模式用）
        "peak_price": entry,
        "trail_sl":   sl,
        "breakeven_done": False,
        "atr":        atr,
        "max_float_profit": 0.0,
        "tp3_reached": False,
        "open_bar_time": datetime.now(),
        # 评分流水：分档平仓先累加，全部离场时才落一条 close
        "closed_net": 0.0,
        "closed_parts": [],
        "close_recorded": False,
    }


def recover_position_states(cfg: FunConfig) -> int:
    """进程重启后接管本策略已有的持仓，避免持仓失去止盈/追踪管理。

    说明：重启前的三档止盈进度无法还原，这里按当前价与理论价位的关系
    保守推定（已经走过的档位直接标记为已触发，不会在重启瞬间强行市价平仓），
    剩余的止损/止盈仍由服务器端 SL/TP 兜底。
    """
    if cfg.dry_run:
        return 0
    positions = get_positions(cfg)
    if not positions:
        return 0

    rates = get_rates(cfg.symbol, cfg.timeframe, max(cfg.bars, 80))
    atr_arr = calc_atr(rates, cfg.atr_period) if rates is not None else None
    atr_now = float(atr_arr[-1]) if atr_arr is not None and len(atr_arr) else 1.0
    if not (atr_now > 0):
        atr_now = 1.0
    ema8_now = 0.0
    if rates is not None:
        try:
            ema8_now = float(calc_ema(rates["close"], cfg.ema_fast)[-1])
        except Exception:
            ema8_now = 0.0

    tick = mt5.symbol_info_tick(cfg.symbol)
    cur = (tick.bid + tick.ask) / 2 if tick is not None else 0.0

    restored = 0
    for p in positions:
        if p.ticket in _POSITION_STATE:
            continue
        direction = 1 if p.type == mt5.ORDER_TYPE_BUY else -1
        entry = float(p.price_open)
        tp1 = round(entry + direction * atr_now * cfg.tp1_atr_mult, 2)
        tp2 = round(entry + direction * atr_now * cfg.tp2_atr_mult, 2)
        tp3 = round(entry + direction * atr_now * cfg.tp3_atr_mult, 2)
        # B 方案：止损锚在入场价（与开仓同一口径）。
        # 旧逻辑按「当前」EMA8 重算，价格若已越过止损线，重启后这条线会落到
        # 价格另一侧，一恢复就立刻平仓。改用入场价 + 固定 ATR 距离后不会跳变。
        _sl_d = min(atr_now * float(cfg.sl_atr_mult),
                    atr_now * float(load_b_plan()["sl_max_atr_mult"]))
        sl = round(entry - direction * _sl_d, 2)
        _srv_sl = float(p.sl or 0.0)
        if _srv_sl > 0:
            # 服务器上已有保护时取对持仓更有利的一个，不让重启把保护放宽
            sl = max(sl, _srv_sl) if direction == 1 else min(sl, _srv_sl)

        register_position(cfg, int(p.ticket), direction, entry, float(p.volume),
                          tp1=tp1, tp2=tp2, tp3=tp3, sl=sl, atr=atr_now)

        st = _POSITION_STATE[int(p.ticket)]
        if cur > 0:
            passed1 = (cur >= tp1) if direction == 1 else (cur <= tp1)
            passed2 = (cur >= tp2) if direction == 1 else (cur <= tp2)
            st["tp1_hit"] = bool(passed1)
            st["tp2_hit"] = bool(passed1 and passed2)
            st["peak_price"] = max(entry, cur) if direction == 1 else min(entry, cur)

        restored += 1
        print(f"  [恢复] 接管持仓 ticket={p.ticket} {'BUY' if direction == 1 else 'SELL'} "
              f"vol={p.volume} entry={entry:.2f} 现价={cur:.2f} "
              f"浮盈={float(p.profit):+.2f}（服务器止损由单笔风控补挂）")
    return restored


def _set_retrace_cooldown(cfg: FunConfig, reason: str, bars: Optional[int] = None) -> None:
    """触发开仓冷却（按当前周期K线根数）。"""
    tf_mins = timeframe_minutes(cfg.timeframe)
    cooldown_bars = cfg.close_cooldown_bars if bars is None else int(bars)
    cooldown_secs = max(0, cooldown_bars) * tf_mins * 60
    if cooldown_secs <= 0:
        STAT.cooldown_until = None
        print(f"  [冷却] {reason}，不启用额外冷却")
        return
    STAT.cooldown_until = datetime.now() + timedelta(seconds=cooldown_secs)
    print(f"  [冷却] {reason}，暂停开仓至 {STAT.cooldown_until.strftime('%H:%M:%S')}")


def _ensure_server_levels(cfg: FunConfig, pos, entry: dict, sym_info) -> bool:
    """给「开了单笔风控但服务器端没有止损位」的存量仓补挂一次 SL/TP。

    只处理 sl 与 tp 都为 0 的仓位（说明从未挂过），人工设过保护的不动；
    每张票 30 秒最多尝试一次，避免券商拒单时刷日志。
    返回是否真的补挂成功（调用方据此刷新持仓快照）。
    """
    if cfg.dry_run or sym_info is None:
        return False
    if float(pos.sl or 0) > 0 or float(pos.tp or 0) > 0:
        return False
    now = time.time()
    if now - float(_SLTP_PATCH.get(pos.ticket, 0.0)) < 30.0:
        return False
    _SLTP_PATCH[pos.ticket] = now

    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    sl, tp = trade_sl_tp.server_levels(entry, direction, float(pos.price_open),
                                       float(pos.volume), sym_info)
    if not sl and not tp:
        return False
    req = {
        "action":   mt5.TRADE_ACTION_SLTP,
        "symbol":   cfg.symbol,
        "position": int(pos.ticket),
        "sl":       float(sl),
        "tp":       float(tp),
        "magic":    cfg.magic,
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        code = getattr(res, "retcode", -1)
        print(f"  [单笔风控] 补挂服务器止损失败 ticket={pos.ticket} retcode={code}")
        return False
    print(f"  [单笔风控] 已为存量仓补挂止损 ticket={pos.ticket} sl={sl:.2f} tp={tp:.2f}")
    return True


def align_server_levels(cfg: FunConfig, pos_ticket: int) -> bool:
    """成交后按「实际开仓价」重算并重挂 SL/TP。

    下单时的 SL/TP 是按策略计算价（请求价）算的，一旦出现滑点，
    实际盈亏金额就会偏离配置（例如要 -20 变成 -22.25）。
    这里用 pos.price_open 重新换算一次，把金额口径对齐。
    """
    if cfg.dry_run or not pos_ticket:
        return False

    entry = trade_sl_tp.get_entry("gold_score_gate")
    if not bool(entry.get("enabled")) or not bool(entry.get("server_sl_tp")):
        return False

    found = mt5.positions_get(ticket=int(pos_ticket))
    if not found:
        return False
    pos = found[0]

    sym_info = get_symbol_info(cfg.symbol)
    if sym_info is None:
        return False

    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    sl, tp = trade_sl_tp.server_levels(
        entry, direction, float(pos.price_open), float(pos.volume), sym_info
    )
    if not sl and not tp:
        return False

    cur_sl = float(pos.sl or 0.0)
    cur_tp = float(pos.tp or 0.0)
    point = float(getattr(sym_info, "point", 0.01) or 0.01)
    tol = max(point * 2, 0.02)
    if abs(cur_sl - sl) <= tol and abs(cur_tp - tp) <= tol:
        return False

    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": cfg.symbol,
        "position": int(pos_ticket),
        "sl": float(sl),
        "tp": float(tp),
        "magic": cfg.magic,
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"  [单笔风控] 按成交价重挂失败 ticket={pos_ticket} retcode={getattr(res, 'retcode', -1)}")
        return False

    print(
        f"  [单笔风控] 按成交价重挂 ticket={pos_ticket} 开仓={float(pos.price_open):.2f} "
        f"止损 {cur_sl:.2f}→{sl:.2f}  止盈 {cur_tp:.2f}→{tp:.2f}"
    )
    _SLTP_PATCH[int(pos_ticket)] = time.time()
    return True


# ── B 方案：移动止损（保本 + EMA8 跟踪）──────────────────────────
# 原实现里 modify_sl() 有定义但从未被调用，trail_sl / peak_price 只写不读，
# 所以"EMA8 止损"实际是一条静止的固定线：趋势走完了止损还留在原地，
# 浮盈回吐没有任何机制拦截。这里把它接上。
_TRAIL_CACHE: dict = {"bar": -1, "ema": 0.0, "atr": 0.0, "ts": 0.0}
_TRAIL_REFRESH_SECS: float = 5.0


def _trail_context(cfg: FunConfig) -> tuple:
    """取 EMA8 与 ATR（5 秒节流 + 同一根K线复用），供移动止损使用。"""
    now = time.time()
    if now - float(_TRAIL_CACHE["ts"]) < _TRAIL_REFRESH_SECS and _TRAIL_CACHE["ema"] > 0:
        return float(_TRAIL_CACHE["ema"]), float(_TRAIL_CACHE["atr"])

    rates = get_rates(cfg.symbol, cfg.timeframe, max(cfg.bars, 80))
    if rates is None or len(rates) < 30:
        return float(_TRAIL_CACHE["ema"]), float(_TRAIL_CACHE["atr"])
    try:
        bar = int(rates["time"][-1])
    except Exception:
        bar = -1
    if bar != _TRAIL_CACHE["bar"] or _TRAIL_CACHE["ema"] <= 0:
        ema = calc_ema(rates["close"], cfg.ema_fast)
        atr_arr = calc_atr(rates, cfg.atr_period)
        _TRAIL_CACHE["bar"] = bar
        _TRAIL_CACHE["ema"] = float(ema[-1]) if ema is not None and len(ema) else 0.0
        _TRAIL_CACHE["atr"] = (float(atr_arr[-1])
                               if atr_arr is not None and len(atr_arr) else 0.0)
    _TRAIL_CACHE["ts"] = now
    return float(_TRAIL_CACHE["ema"]), float(_TRAIL_CACHE["atr"])


def _compute_trail_sl(cfg: FunConfig, st: dict, close_px: float) -> Optional[float]:
    """算出应该移到哪里的止损价；不需要移动时返回 None。

    规则按顺序叠加，止损只朝对持仓有利的方向走：
      ① 保本：浮盈 >= breakeven_atr_mult × ATR → 移到开仓价外侧一点
      ② 跟踪：EMA8 ∓ trail_atr_mult × ATR，趋势推进时同步上移
    跟踪线不允许越过现价，否则会变成"移完立刻触发"，等同自杀。
    """
    if close_px <= 0:
        return None
    d = int(st.get("direction") or 0)
    entry = float(st.get("entry") or 0.0)
    cur_sl = float(st.get("sl") or 0.0)
    if d == 0 or entry <= 0 or cur_sl <= 0:
        return None

    plan = load_b_plan()
    ema8, atr_now = _trail_context(cfg)
    if ema8 <= 0 or atr_now <= 0:
        return None

    new_sl = cur_sl

    # ① 保本
    if not st.get("breakeven_done"):
        if (close_px - entry) * d >= atr_now * float(plan["breakeven_atr_mult"]):
            be = round(entry + d * atr_now * float(plan["breakeven_offset_atr"]), 2)
            if (d == 1 and be > new_sl) or (d == -1 and be < new_sl):
                new_sl = be
                st["breakeven_done"] = True

    # ② EMA8 跟踪
    # 只在保本已触发后才启用：价格还在 EMA8 附近时，跟踪线（EMA8∓1ATR）会比
    # 初始 1.5ATR 止损更贴近现价，开仓就套用等于自己把止损缩到 1ATR，反而更容易被扫。
    # 另需最小间距：跟踪线贴在现价上（哪怕差 0.1）一个 tick 就出局，间距不够就不动。
    if st.get("breakeven_done"):
        trail = round(ema8 - d * atr_now * float(plan["trail_atr_mult"]), 2)
        gap = atr_now * float(plan.get("trail_min_gap_atr", 0.3))
        gap_ok = ((close_px - trail) >= gap) if d == 1 else ((trail - close_px) >= gap)
        if gap_ok and ((d == 1 and trail > new_sl) or (d == -1 and trail < new_sl)):
            new_sl = trail

    if abs(new_sl - cur_sl) < 0.02:
        return None
    return new_sl


def _try_partial_tp(cfg: FunConfig, pos, st: dict, price: float, direction: int) -> bool:
    """三档止盈真正落地：TP1 平 40%、TP2 平 30%、TP3 平剩余。

    原实现里 _partial_close() 从未被调用，TP1/TP2/TP3 实际是装饰品，
    出场只剩策略止损/单笔金额止盈/反向信号三条。返回是否发生了平仓。
    """
    if not bool(load_b_plan().get("partial_tp_enabled", True)):
        return False

    lot0 = float(st.get("lot") or 0.0)
    remain = float(st.get("remaining_lot", lot0) or 0.0)
    if lot0 <= 0 or remain <= 0:
        return False
    sym = get_symbol_info(cfg.symbol)
    step = float(getattr(sym, "volume_step", 0.01) or 0.01)
    if step <= 0:
        step = 0.01

    # 能分出几档就只用前几档，最后一档一律平掉剩余，避免出现永远轮不到的空档：
    #   0.01 手 → 1 档（到止盈1 全平，原实现取整全为 0，止盈整条失效）
    #   0.02 手 → 2 档（止盈1 平一半，止盈2 全平，原实现止盈3 永远到不了）
    #   0.03 手以上 → 正常三档
    all_steps = (
        ("tp1_price", "tp1_hit",     0.40, "止盈1"),
        ("tp2_price", "tp2_hit",     0.30, "止盈2"),
        ("tp3_price", "tp3_reached", 1.00, "止盈3"),
    )
    n_steps = max(1, int(round(lot0 / step + 1e-9)))
    steps = all_steps[:min(3, n_steps)]
    if len(steps) < 3 and not st.get("tp_merge_logged"):
        st["tp_merge_logged"] = True
        if len(steps) == 2:
            print(f"  [止盈档位] {lot0}手/步长{step} → 2 档：止盈1 平一半，止盈2 全平"
                  f"（止盈3 已并入）")
        else:
            print(f"  [止盈档位] {lot0}手/步长{step} → 1 档：止盈1 全平"
                  f"（止盈2/3 已并入）")

    for idx, (key, hit_key, ratio, name) in enumerate(steps):
        if st.get(hit_key):
            continue
        px = float(st.get(key) or 0.0)
        if px <= 0:
            continue
        reached = (price >= px) if direction == 1 else (price <= px)
        if not reached:
            continue

        is_last = (idx == len(steps) - 1)
        if is_last:
            vol = remain
        else:
            vol = round(round(lot0 * ratio / step) * step, 2)
            vol = min(vol, round(remain - step, 2))

        # 不足最小手数：本档合并到下一档处理，避免下单被拒
        if vol < step or vol <= 0:
            st[hit_key] = True
            continue

        if vol >= remain - step * 0.5:
            net = close_position(cfg, pos, name)
            STAT.record(net, cfg)
            _accumulate_score_close(pos.ticket, net, name, final=True)
            _POSITION_STATE.pop(pos.ticket, None)
            print(f"  [{name}] ticket={pos.ticket} 触发价={px:.2f} 剩余全平 净利={net:+.2f}")
            return True

        net = _partial_close(cfg, pos, vol, name)
        STAT.record(net, cfg)
        _accumulate_score_close(pos.ticket, net, name, final=False)
        st[hit_key] = True
        st["remaining_lot"] = round(remain - vol, 2)
        print(f"  [{name}] ticket={pos.ticket} 触发价={px:.2f} "
              f"平 {vol}/{lot0} 手 净利≈{net:+.2f} 剩余={st['remaining_lot']}")
        return True

    return False


def manage_open_positions(cfg: FunConfig) -> None:
    """持仓巡检。

    负责四件事：
      1. 双止损：策略止损价（EMA8±ATR）与单笔配置止损/止盈都生效，
         两个止损同时触发时取离场更近的那个；只平触发的那一笔
      2. 持仓心跳：每 15 秒输出一次浮盈与止损位，避免长时间静默
      3. 方向反转平仓：信号层面的离场，可用 enable_reverse_exit 关闭
      4. 持仓消失对账：服务器/人工平仓后把已实现盈亏并入当日统计

    整体强平仍由单日止盈止损统一管理，见 check_daily_target_stop()。
    """

    # ── DRY 模式：内存持仓也做完整出场判定 ───────────────────────
    # 模拟模式早期只打印浮盈、从不判定出场，导致持仓永远不平，
    # 既没有平仓盈亏也没有胜率，实验结论无从得出。这里补齐：
    #   策略止损（EMA8±ATR 价触及 → 全平）→ 三档止盈（TP1 平 40% / TP2 平 30% / TP3 平剩余）
    if cfg.dry_run:
        if not _POSITION_STATE:
            return
        tick = mt5.symbol_info_tick(cfg.symbol)
        if tick is None:
            return
        price = (tick.bid + tick.ask) / 2.0
        sym = get_symbol_info(cfg.symbol)
        tick_value = sym.trade_tick_value if sym else 1.0
        tick_size = sym.trade_tick_size if sym else 0.01
        if tick_size <= 0:
            return

        for _tk, _st in list(_POSITION_STATE.items()):
            _lot = float(_st.get("lot") or 0.0)
            if _lot <= 0:
                _POSITION_STATE.pop(_tk, None)
                continue
            _remain = float(_st.get("remaining_lot", _lot))
            if _remain <= 0.0001:
                _POSITION_STATE.pop(_tk, None)
                continue

            _dir = int(_st["direction"])
            _sl = float(_st.get("sl") or 0.0)

            # B 方案：先更新移动止损（保本 + EMA8 跟踪），再判定是否触发
            _new_sl = _compute_trail_sl(cfg, _st, price)
            if _new_sl is not None:
                print(f"  [DRY移动止损] ticket={_tk} {_sl:.2f} → {_new_sl:.2f}")
                _st["sl"] = _new_sl
                _sl = _new_sl

            def _pnl(vol: float, st=_st, lot=_lot) -> float:
                ticks = (price - float(st["entry"])) * int(st["direction"]) / tick_size
                return round(ticks * tick_value * lot * (vol / lot), 2)

            # 持仓插针保护：与真实模式同一套判定，DRY 也能验证效果
            _sp_unreal = round((price - float(_st["entry"])) * _dir / tick_size * tick_value * _remain, 2)
            _sp_hit, _sp_reason = check_exit_spike(
                cfg, _dir, float(_st["entry"]),
                _st.get("open_bar_time"), float(_st.get("atr") or 0.0),
                unrealized=_sp_unreal)
            if _sp_hit:
                _gross = _pnl(_remain)
                _fee = calc_trade_fee(cfg, _remain, 1.0)
                _net = round(_gross - _fee, 2)
                print(f"  [DRY平仓-插针保护] ticket={_tk} {_sp_reason} "
                      f"开仓={float(_st['entry']):.2f} 现价={price:.2f} 净利={_net:+.2f}")
                STAT.record(_net, cfg)
                _accumulate_score_close(_tk, _net, "插针保护", final=True)
                _POSITION_STATE.pop(_tk, None)
                _sp = load_exit_spike()
                _cool_min = max(0, int(float(_sp.get("cooldown_minutes", 15))))
                _set_retrace_cooldown(cfg, "持仓插针保护平仓（模拟）",
                                      bars=max(1, int(_cool_min * 60.0 / max(1, timeframe_minutes(cfg.timeframe)))))
                continue

            # ① 策略止损：优先判定，触发即全平
            _stop_hit = bool(
                _sl > 0 and ((_dir == 1 and price <= _sl) or (_dir == -1 and price >= _sl))
            )
            if _stop_hit:
                _gross = _pnl(_remain)
                _fee = calc_trade_fee(cfg, _remain, 1.0)
                _net = round(_gross - _fee, 2)
                print(f"  [DRY平仓-策略止损] ticket={_tk} vol={_remain} "
                      f"开仓={float(_st['entry']):.2f} 现价={price:.2f} 止损={_sl:.2f} "
                      f"净利={_net:+.2f}")
                STAT.record(_net, cfg)
                _accumulate_score_close(_tk, _net, "策略止损", final=True)
                _POSITION_STATE.pop(_tk, None)
                _set_retrace_cooldown(cfg, "策略止损触发（模拟）", bars=cfg.close_cooldown_bars)
                continue

            # ② 三档止盈：TP1 40% / TP2 30% / TP3 剩余全平
            for _px_key, _hit_key, _ratio, _name in (
                ("tp1_price", "tp1_hit", 0.40, "止盈1"),
                ("tp2_price", "tp2_hit", 0.30, "止盈2"),
                ("tp3_price", "tp3_reached", 1.00, "止盈3"),
            ):
                _px = float(_st.get(_px_key) or 0.0)
                if _px <= 0 or _st.get(_hit_key):
                    continue
                _reached = (price >= _px) if _dir == 1 else (price <= _px)
                if not _reached:
                    continue
                _vol = _remain if _ratio >= 1.0 else min(_remain, round(_lot * _ratio, 2))
                if _vol <= 0:
                    _st[_hit_key] = True
                    continue
                _gross = _pnl(_vol)
                _fee = calc_trade_fee(cfg, _vol, 1.0)
                _net = round(_gross - _fee, 2)
                _remain = round(_remain - _vol, 2)
                _st["remaining_lot"] = _remain
                _st[_hit_key] = True
                print(f"  [DRY平仓-{_name}] ticket={_tk} vol={_vol}/{_lot} "
                      f"开仓={float(_st['entry']):.2f} 目标={_px:.2f} 现价={price:.2f} "
                      f"净利={_net:+.2f}")
                STAT.record(_net, cfg)
                _accumulate_score_close(_tk, _net, _name, final=(_remain <= 0.0001))
                if _remain <= 0.0001:
                    _POSITION_STATE.pop(_tk, None)
                    break

        # 心跳：每 15 秒输出一次剩余持仓浮盈
        _hb_now = time.time()
        if _hb_now - _DRY_HB["last"] >= 15.0:
            _DRY_HB["last"] = _hb_now
            for _tk, _st in list(_POSITION_STATE.items()):
                ticks = (price - _st["entry"]) * _st["direction"] / tick_size
                _f = round(ticks * tick_value * float(_st.get("remaining_lot", _st["lot"])), 2)
                print(f"  [DRY持仓] ticket={_tk} 价格={price:.2f} 开仓={_st['entry']:.2f} "
                      f"手数={_st.get('remaining_lot', _st['lot'])} 浮盈≈{_f:+.2f} "
                      f"止损={_st.get('sl', 0):.2f} "
                      f"| 今日已实现={STAT.today_profit:+.2f}")
        return

    # ── 真实模式 ────────────────────────────────────────────────
    positions = get_positions(cfg)
    if not positions:
        if _POSITION_STATE:
            # 持仓全部消失：服务器/人工平仓，必须对账，否则日风控额度会被重置
            try:
                sync_today_from_history(cfg, force=True)
                print(f"  [对账] 持仓已全部离场，今日已实现 {STAT.today_profit:+.2f} USD")
            except Exception as exc:
                print(f"  [对账] 读取成交历史失败: {exc}")
            _fw = _finalize_external_closes(cfg)
            if _fw:
                print(f"  [流水] 外部平仓补写 {_fw} 条 close 记录")
            _set_retrace_cooldown(cfg, "检测到外部/人工平仓")
        _POSITION_STATE.clear()
        return

    tick = mt5.symbol_info_tick(cfg.symbol)
    current_price = ((tick.bid + tick.ask) / 2.0) if tick is not None else 0.0

    # ── 双止损：策略止损价 + 单笔配置止损/止盈，谁先触发谁平 ──────
    _sltp = trade_sl_tp.get_entry("gold_score_gate")
    _sltp_on = bool(_sltp.get("enabled"))
    _sym_now = get_symbol_info(cfg.symbol)
    _patched = False
    _closed_any = False
    for pos in list(positions):
        # 刚发过平仓请求的票，等持仓列表刷新，别重复下单
        if time.time() - float(_CLOSING.get(pos.ticket, 0.0)) < 5.0:
            continue
        # 存量仓没挂服务器止损（例如刚把 server_sl_tp 打开）→ 补挂一次
        if _sltp_on and _ensure_server_levels(cfg, pos, _sltp, _sym_now):
            _patched = True

        direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
        _close_px = 0.0
        if tick is not None:
            _close_px = float(tick.bid) if direction == 1 else float(tick.ask)

        # 止损点 0：持仓中插针保护——逆持仓方向的M1插针立即市价平仓 + 冷却
        # 与开仓前禁入互补，专治 12-04 21:30 那类一笔吃掉整波回撤的极端插针
        _st_for_spike = _POSITION_STATE.get(int(pos.ticket), {})
        _spike_atr = float(_st_for_spike.get("atr") or 0.0)
        if _spike_atr <= 0:
            # 重启接管的存量仓可能没有 atr 快照，从 M5 现算（与信号同一周期口径）
            try:
                _atr_rates = get_rates(cfg.symbol, cfg.timeframe, cfg.bars)
                if _atr_rates is not None:
                    _spike_atr = float(calc_atr(_atr_rates, cfg.atr_period)[-2])
            except Exception:
                _spike_atr = 0.0
        _sp_hit, _sp_reason = check_exit_spike(
            cfg, direction, float(pos.price_open),
            _st_for_spike.get("open_bar_time"), _spike_atr,
            unrealized=float(getattr(pos, "profit", 0.0) or 0.0))
        if _sp_hit:
            print(f"  [持仓插针平仓] ticket={pos.ticket} {_sp_reason}")
            _CLOSING[pos.ticket] = time.time()
            _profit = close_position(cfg, pos, "插针保护")
            STAT.record(_profit, cfg)
            _accumulate_score_close(pos.ticket, _profit, "插针保护", final=True)
            _POSITION_STATE.pop(pos.ticket, None)
            _closed_any = True
            _sp = load_exit_spike()
            _cool_min = max(0, int(float(_sp.get("cooldown_minutes", 15))))
            _set_retrace_cooldown(
                cfg, "持仓插针保护平仓",
                bars=max(1, int(_cool_min * 60.0 / max(1, timeframe_minutes(cfg.timeframe)))))
            continue

        # 止损点 A：策略自己的止损价（B 方案：入场价锚定 + 移动止损）
        _st = _POSITION_STATE.get(int(pos.ticket), {})
        # 先推移动止损（保本 / EMA8 跟踪），再判定触发——顺序反了会用上一根K线
        # 的旧止损线去判断，趋势单会在该保本的时候被打掉
        _new_sl = _compute_trail_sl(cfg, _st, _close_px)
        if _new_sl is not None and _st:
            _old_sl = float(_st.get("sl") or 0.0)
            _srv_sl = float(pos.sl or 0.0)
            if _srv_sl > 0 and (_srv_sl - _new_sl) * direction > 0:
                # 服务器端已有更有利止损（动态止损/人工），不放宽也不刷日志
                pass
            elif modify_sl(cfg, pos, _new_sl):
                print(f"  [移动止损] ticket={pos.ticket} {_old_sl:.2f} → {_new_sl:.2f}")
                _st["sl"] = _new_sl
                _st["trail_sl"] = _new_sl
            else:
                print(f"  [移动止损] ticket={pos.ticket} 改单失败，保持 {_old_sl:.2f}")
        _sl_price = float(_st.get("sl") or 0.0)
        _strategy_hit = bool(
            _close_px > 0 and _sl_price > 0
            and ((direction == 1 and _close_px <= _sl_price)
                 or (direction == -1 and _close_px >= _sl_price))
        )
        _strategy_dist = abs(float(pos.price_open) - _sl_price) if _sl_price > 0 else 0.0

        # 止损点 B：单策略配置的止损/止盈（金额口径）
        _res = (trade_sl_tp.evaluate(_sltp, float(pos.profit), float(pos.volume), _sym_now)
                if _sltp_on else {"status": "off", "reason": ""})
        _cfg_stop_hit = _res["status"] == "stop"
        _cfg_target_hit = _res["status"] == "target"

        # 两个止损同时触发时，取离开仓价更近的那个（它先被触发）
        if _strategy_hit and _cfg_stop_hit:
            _cfg_dist = trade_sl_tp.price_distance(_sltp, float(pos.volume), _sym_now, "stop")
            if _cfg_dist > 0 and _cfg_dist < _strategy_dist:
                _strategy_hit = False
            else:
                _cfg_stop_hit = False

        if _strategy_hit:
            _kind = "策略止损"
            _reason = f"策略止损价 {_sl_price:.2f} 已触及（现价 {_close_px:.2f}）"
        elif _cfg_stop_hit:
            _kind, _reason = "单笔止损", _res["reason"]
        elif _cfg_target_hit:
            _kind, _reason = "单笔止盈", _res["reason"]
        else:
            # 没触发止损/单笔风控 → 检查三档止盈（真实分档平仓）
            if _try_partial_tp(cfg, pos, _st, _close_px, direction):
                _closed_any = True
            continue

        print(f"  [{_kind}] ticket={pos.ticket} {_reason}")
        _CLOSING[pos.ticket] = time.time()
        _profit = close_position(cfg, pos, _kind)
        STAT.record(_profit, cfg)
        _accumulate_score_close(pos.ticket, _profit, _kind, final=True)
        _POSITION_STATE.pop(pos.ticket, None)
        _closed_any = True
        if _kind in ("策略止损", "单笔止损"):
            _set_retrace_cooldown(cfg, f"{_kind}触发", bars=cfg.close_cooldown_bars)

    if _closed_any:
        positions = get_positions(cfg)
        if not positions:
            _fw = _finalize_external_closes(cfg)
            if _fw:
                print(f"  [流水] 外部平仓补写 {_fw} 条 close 记录")
            _POSITION_STATE.clear()
            print(f"  [双止损] 持仓已清空，今日已实现 {STAT.today_profit:+.2f} USD")
            return

    # 补挂成功后重取一次，心跳才能显示真实止损价
    if _patched:
        positions = get_positions(cfg) or positions

    # ── 持仓心跳 ────────────────────────────────────────────────
    _hb_now = time.time()
    if _hb_now - _LIVE_HB["last"] >= _LIVE_HB_INTERVAL:
        _LIVE_HB["last"] = _hb_now
        for pos in positions:
            dir_txt = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
            _sl_txt = f"{float(pos.sl):.2f}" if float(pos.sl or 0) > 0 else "无（仅本地判定）"
            print(f"  [持仓] {dir_txt} {pos.volume}手 ticket={pos.ticket} "
                  f"开仓={float(pos.price_open):.2f} 现价={current_price:.2f} "
                  f"浮盈={float(pos.profit):+.2f} 止损={_sl_txt} "
                  f"| 今日已实现={STAT.today_profit:+.2f}")

    # ── 方向反转平仓（信号离场，非固定止损）────────────────────
    if not cfg.enable_reverse_exit:
        return

    rev_rates = get_rates(cfg.symbol, cfg.timeframe, max(cfg.bars, 80))
    if rev_rates is None:
        return
    rev_closes = rev_rates["close"]
    rev_opens = rev_rates["open"]
    if rev_closes is None or len(rev_closes) < 6:
        return
    rev_fast = calc_ema(rev_closes, cfg.ema_fast)
    rev_slow = calc_ema(rev_closes, cfg.ema_slow)
    rev_rsi = calc_rsi(rev_closes, cfg.rsi_period)
    rev_atr = calc_atr(rev_rates, cfg.atr_period)

    tf_secs = timeframe_minutes(cfg.timeframe) * 60
    min_hold_secs = max(1, cfg.reverse_min_hold_bars) * tf_secs

    for pos in positions:
        direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
        hold_secs = time.time() - float(pos.time)
        if hold_secs < min_hold_secs:
            continue

        close_p = rev_closes[-2]
        open_p = rev_opens[-2] if rev_opens is not None else close_p
        body = abs(close_p - open_p)
        atr_now = max(1e-8, rev_atr[-2])
        rsi_now = rev_rsi[-2]
        fast_now = rev_fast[-2]
        slow_now = rev_slow[-2]

        # 结构反转
        struct_rev = (direction == 1 and close_p < slow_now and fast_now < slow_now) or \
                     (direction == -1 and close_p > slow_now and fast_now > slow_now)
        # 动量反转
        momentum_rev = (direction == 1 and rsi_now <= cfg.reverse_rsi_long_exit) or \
                       (direction == -1 and rsi_now >= cfg.reverse_rsi_short_exit)
        # 波动确认
        vol_rev = body >= atr_now * cfg.reverse_body_atr_mult

        score = int(struct_rev) + int(momentum_rev) + int(vol_rev)
        need_score = cfg.reverse_score_loss if float(pos.profit) < 0 else cfg.reverse_score_profit
        if score >= need_score:
            profit = close_position(cfg, pos, f"方向反转平仓 score={score}")
            STAT.record(profit, cfg)
            _accumulate_score_close(pos.ticket, profit, "方向反转平仓", final=True)
            _set_retrace_cooldown(cfg, "触发方向反转平仓", bars=cfg.reverse_cooldown_bars)
            _POSITION_STATE.pop(pos.ticket, None)


def _partial_close(cfg: FunConfig, pos, volume: float, comment: str) -> float:
    """部分平仓（MT5需要发送减仓单），返回本次净盈亏估算值。"""
    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    close_type = mt5.ORDER_TYPE_SELL if direction == 1 else mt5.ORDER_TYPE_BUY
    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None:
        return 0.0
    price = tick.bid if direction == 1 else tick.ask

    if cfg.dry_run:
        print(f"  [DRY部分平仓] ticket={pos.ticket}  vol={volume}  ({comment})")
        return 0.0

    request = {
        "action":    mt5.TRADE_ACTION_DEAL,
        "symbol":    cfg.symbol,
        "volume":    volume,
        "type":      close_type,
        "position":  pos.ticket,
        "price":     price,
        "deviation": cfg.deviation,
        "magic":     cfg.magic,
        "comment":   comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    result = mt5.order_send(request)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        sym_info = get_symbol_info(cfg.symbol)
        tick_value = sym_info.trade_tick_value if sym_info else 1.0
        tick_size = sym_info.trade_tick_size if sym_info else 0.01
        entry = float(getattr(pos, "price_open", price))
        gross = 0.0
        if tick_size > 0:
            gross = ((price - entry) * direction / tick_size) * tick_value * volume
        fee = calc_trade_fee(cfg, volume, 1.0)
        net = round(gross - fee, 2)
        print(f"  [部分平仓] ticket={pos.ticket}  vol={volume}  毛利={gross:+.2f}  费用={fee:.2f}  净利={net:+.2f}  ({comment})")
        return net
    return 0.0


# ════════════════════════════════════════════════════════════════════════════
# 成交对账（日风控的可信数据源）
# ════════════════════════════════════════════════════════════════════════════
# 服务器端止盈/止损、人工平仓、EA 平仓都不会经过本进程的 STAT.record，
# 若只看内存计数，日亏损上限/日盈利目标会永远按「今天没亏」来判断而失效。
# 因此真实模式下统一用 MT5 成交历史（history_deals_get）反算今日已实现盈亏。

_DAY_SYNC: dict = {"ts": 0.0}
_DAY_SYNC_INTERVAL: float = 10.0   # 普通对账最小间隔（秒）；force=True 时忽略


def _deal_net(d) -> float:
    """单条成交的净额 = 盈亏 + 手续费 + 库存费 + 其他费用。"""
    return (float(getattr(d, "profit", 0.0) or 0.0)
            + float(getattr(d, "commission", 0.0) or 0.0)
            + float(getattr(d, "swap", 0.0) or 0.0)
            + float(getattr(d, "fee", 0.0) or 0.0))


def get_strategy_rounds(cfg: FunConfig, days_back: int = 10, deals_out=None) -> Optional[list]:
    """按 position_id 聚合本策略成交，返回回合列表（升序）。

    每项: {position_id, net, closed, open_date, close_date, close_ts}
    - net 只在 fully closed（出场量 >= 入场量）时才是已实现盈亏
    - 与 backend/stats_service.py 的算法保持一致，保证看板与风控口径相同
    - 读取失败返回 None（区分于「确实没有成交」的空列表）
    """
    now = datetime.now()
    try:
        deals = mt5.history_deals_get(now - timedelta(days=days_back), now + timedelta(minutes=5))
    except Exception as exc:
        _rec_note_fail("deals", str(exc))
        return None
    if deals is None:
        _rec_note_fail("deals", f"history_deals_get 返回 None: {mt5.last_error()}")
        return None
    _rec_note_ok("deals")
    if deals_out is not None:
        deals_out.extend(deals)   # 供恢复模块按 order 核实原委托，不改变统计口径
    if len(deals) == 0:
        return []

    grouped: dict = {}
    for d in deals:
        # 过滤入金/出金/信用等余额类记录
        if int(getattr(d, "type", -1)) not in (mt5.DEAL_TYPE_BUY, mt5.DEAL_TYPE_SELL):
            continue
        if int(getattr(d, "magic", 0) or 0) != int(cfg.magic):
            continue
        grouped.setdefault(int(d.position_id), []).append(d)

    rounds = []
    for pid, rows in grouped.items():
        ins  = [r for r in rows if int(r.entry) in (0, 2)]   # 入场 / 反向入场
        outs = [r for r in rows if int(r.entry) in (1, 3)]   # 出场 / 反向平仓
        if not ins and not outs:
            continue

        in_vol  = sum(float(r.volume) for r in ins)
        out_vol = sum(float(r.volume) for r in outs)
        closed = bool(outs) and (in_vol <= 0 or out_vol + 1e-9 >= in_vol)

        open_ts  = min(int(r.time) for r in ins) if ins else min(int(r.time) for r in rows)
        close_ts = max(int(r.time) for r in outs) if outs else None

        # 出场是否由服务器 SL 触发（动态止损的保本/跟踪 SL 也走这里）
        _sl_reason = int(getattr(mt5, "DEAL_REASON_SL", 4))
        sl_exit = any(int(getattr(r, "reason", -1)) == _sl_reason for r in outs)

        rounds.append({
            "position_id": pid,
            "net": round(sum(_deal_net(r) for r in rows), 2) if closed else 0.0,
            "closed": closed,
            "sl_exit": sl_exit,
            "open_date": date.fromtimestamp(open_ts),
            "close_date": date.fromtimestamp(close_ts) if close_ts else None,
            "open_ts": open_ts,
            "close_ts": close_ts or 0,
        })

    rounds.sort(key=lambda r: (r["close_ts"], r["position_id"]))
    return rounds


def get_principal(cfg: FunConfig) -> float:
    return daily_risk.strategy_day_balance(mt5)


def sync_today_from_history(cfg: FunConfig, force: bool = False) -> dict:
    """用 MT5 成交历史校准今日已实现盈亏、胜负笔数、连胜连亏与今日开仓数。

    dry_run 模式没有真实成交，直接返回内存统计。
    返回 {"today_net", "wins", "losses", "opened", "synced"}
    """
    STAT.check_new_day()
    deals_cap = []   # 本次读取的原始成交行，供恢复模块核实原委托
    idle = {
        "today_net": STAT.today_profit,
        "wins": STAT.today_win_count,
        "losses": STAT.today_loss_count,
        "opened": STAT.today_trades,
        "synced": False,
        "read_ok": True,
        "deals": deals_cap,
    }
    if cfg.dry_run:
        return idle

    now_ts = time.time()
    if not force and now_ts - _DAY_SYNC["ts"] < _DAY_SYNC_INTERVAL:
        return idle

    try:
        rounds = get_strategy_rounds(cfg, deals_out=deals_cap)
    except Exception as exc:
        print(f"  [对账] 读取成交历史失败: {exc}")
        return {**idle, "read_ok": False}

    if rounds is None:
        print("  [对账] 读取成交历史失败（返回 None），沿用内存统计")
        return {**idle, "read_ok": False}

    # 保护：历史为空但内存里已有今日盈亏/成交，说明数据未就绪或读取异常，
    # 此时若用 0 覆盖，会把已亏损额度「洗白」导致日上限失效。
    if not rounds and (abs(STAT.today_profit) > 0.01 or STAT.today_trades > 0):
        print("  [对账] 成交历史返回空，但内存已有今日记录，本次跳过覆盖")
        return idle

    _DAY_SYNC["ts"] = now_ts
    # 本交易日起点（每日 07:00）；按时间戳过滤，跨零点不丢、跨 07:00 才切日。
    day_start_ts = trading_day.day_start_ts()

    today_closed = [r for r in rounds if r["closed"] and r["close_ts"] >= day_start_ts]
    today_net = round(sum(r["net"] for r in today_closed), 2)
    # 保本/跟踪 SL 触发的盈利离场不算策略的胜：
    # 不计入今日胜数、不进连胜、也不打断已有连胜（盈亏金额仍计入日风控）。
    # 判定只看「是否由服务器 SL 平掉且盈利」——SL 能被盈利击穿，说明它一定被
    # 保本或跟踪上移过，无论出自策略自带逻辑（TP1 保本 / EMA 跟踪）还是统一
    # 兜底模块 trailing_stop，一律按「不是策略自己止盈的胜」处理。
    def _is_trail_win(r) -> bool:
        return r["net"] > 0.01 and bool(r.get("sl_exit"))

    wins   = sum(1 for r in today_closed if r["net"] > 0.01 and not _is_trail_win(r))
    losses = sum(1 for r in today_closed if r["net"] < -0.01)
    opened = sum(1 for r in rounds if r["open_ts"] >= day_start_ts)

    prev_net = STAT.today_profit
    STAT.today_profit = today_net
    STAT.today_win_count = wins
    STAT.today_loss_count = losses
    if opened > 0:
        STAT.today_trades = opened

    # 连胜/连亏按最近回合重算（影响仓位倍数与复利触发）
    win_streak = loss_streak = 0
    for r in reversed([x for x in rounds if x["closed"]]):
        if r["net"] > 0.01:
            if _is_trail_win(r):
                continue          # 动态止损离场的盈利：不算胜、不进连胜、也不打断
            if loss_streak:
                break
            win_streak += 1
        elif r["net"] < -0.01:
            if win_streak:
                break
            loss_streak += 1
        else:
            break
    STAT.win_streak = win_streak
    STAT.loss_streak = loss_streak
    if loss_streak >= 2 and STAT.current_mult > 1.0:
        STAT.current_mult = 1.0
        print(f"  [对账] 连亏{loss_streak}笔，仓位倍数重置为 1.0x")
    _save_momentum_state()

    if abs(today_net - prev_net) >= 0.01:
        print(f"  [对账] 今日已实现盈亏 {prev_net:+.2f} -> {today_net:+.2f} USD"
              f"（已平仓 {len(today_closed)} 笔：盈{wins}/亏{losses}）")

    return {
        "today_net": today_net,
        "wins": wins,
        "losses": losses,
        "opened": opened,
        "synced": True,
        "read_ok": True,
        "deals": deals_cap,
    }


# ════════════════════════════════════════════════════════════════════════════
# 每日风控检查
# ════════════════════════════════════════════════════════════════════════════

def _today_status(cfg: FunConfig) -> dict:
    """汇总当前策略今日盈亏并判定是否触及单日止盈/止损（不执行平仓）。"""
    realized = float(STAT.today_profit)
    if cfg.dry_run:
        floating = 0.0
    else:
        floating = sum(float(p.profit) for p in get_positions(cfg))

    entry = daily_risk.get_entry("gold_score_gate") or {}
    principal = 0.0
    if str(entry.get("mode", "")).lower() == "principal_pct":
        principal = get_principal(cfg)
    return daily_risk.evaluate(
        "gold_score_gate", realized=realized, floating=floating, principal=principal
    )


def check_daily_target_stop(cfg: FunConfig) -> dict:
    """单日止盈止损：触及阈值即市价强平并当日锁单。返回判定结果。"""
    res = _today_status(cfg)
    if res["status"] not in ("target", "stop"):
        return res

    kind = res["status"]
    label = "单日止盈" if kind == "target" else "单日止损"
    print("\n" + "!" * 64)
    print(f"  [{label}] 触发：{res['reason']}")
    print(f"  已实现={res['realized']:+.2f}  浮动={res['floating']:+.2f}  合计={res['total']:+.2f}")
    print("!" * 64)

    closed = close_all_positions(cfg, f"{label}强平")
    daily_risk.mark_triggered("gold_score_gate", kind, res["reason"], res["realized"], res["floating"])
    print(f"  [强平完成] 本次平仓盈亏合计={closed:+.2f}，今日停止开仓")
    return res


def daily_risk_check(cfg: FunConfig) -> tuple:
    """返回 (can_trade: bool, reason: str)

    单日止盈止损的配置由前端界面维护（runtime/daily_risk.json），
    策略每轮读取，改完即时生效，无需重启。
    """
    STAT.check_new_day()
    # 真实模式先对账：服务器/人工平仓不会走 STAT.record
    sync_today_from_history(cfg)

    # 当日已触发过止盈或止损：直接停止（次日 0 点按日期自动解除）
    lock = daily_risk.get_lock("gold_score_gate")
    if lock:
        kind_txt = "止盈" if lock.get("kind") == "target" else "止损"
        return False, f"今日已触发单日{kind_txt}（{lock.get('at', '')}）：{lock.get('reason', '')}"

    # 触及阈值则强平并锁单
    res = check_daily_target_stop(cfg)
    if res["status"] in ("target", "stop", "balance_unavailable"):
        return False, res["reason"]

    if STAT.cooldown_until is not None and datetime.now() < STAT.cooldown_until:
        return False, f"平仓冷却中，至 {STAT.cooldown_until.strftime('%H:%M:%S')}"

    return True, ""


# ════════════════════════════════════════════════════════════════════════════
# 主循环
# ════════════════════════════════════════════════════════════════════════════

def _resolve_position_ticket(cfg: FunConfig, order_ticket: int, direction: int, entry: float) -> int:
    """尽量将下单返回的order ticket映射为真实position ticket。"""
    positions = get_positions(cfg)
    if not positions:
        return order_ticket
    # 若order ticket本身就是持仓ticket，直接返回
    for p in positions:
        if p.ticket == order_ticket:
            return order_ticket

    target_type = mt5.ORDER_TYPE_BUY if direction == 1 else mt5.ORDER_TYPE_SELL
    candidates = [p for p in positions if p.type == target_type]
    if not candidates:
        return order_ticket

    # 取开仓价最接近本次entry的持仓
    best = min(candidates, key=lambda p: abs(float(getattr(p, "price_open", entry)) - entry))
    return int(best.ticket)


def run_loop(cfg: FunConfig, cfg_reloader: "hot_config.StrategyConfigReloader | None" = None) -> None:
    print("\n" + "▓" * 55)
    print(f"  评分门槛策略(方案A) 已启动")
    print(f"  ★ 入场评分门槛={cfg.min_entry_score}分（满分7分；母本gold_trade为0=不过滤）")
    print(f"  ★ 评分流水={_SCORES_PATH}")
    print(f"  品种={cfg.symbol}  执行框架={cfg.timeframe}")
    print(f"  风险=净值×{cfg.risk_pct}%/笔（决定手数，不再被固定金额截断）")
    _lotc = lot_size.get_entry("gold_score_gate")
    if _lotc.get("mode") == "fixed":
        print(f"  手数模式=自定义（固定 {_lotc.get('fixed_lot')} 手，忽略风险比例与复利）")
    else:
        print("  手数模式=自动（净值 × 风险% × 复利 × 占用倍率）")
    print(f"  复利触发={cfg.momentum_win_streak}连胜  倍数={cfg.momentum_mult}x  上限={cfg.max_momentum_mult}x  当前={STAT.current_mult:.1f}x（重启已恢复）")
    print(f"  手数放大倍数={cfg.lot_boost_mult}x")
    _sl_entry = trade_sl_tp.get_entry("gold_score_gate")
    print(f"  {trade_sl_tp.describe(_sl_entry)}")
    print(f"  {trailing_stop.describe(trailing_stop.get_entry('gold_score_gate'))}")
    _esp = load_exit_spike()
    if _esp.get("enabled"):
        print(f"  ★ 持仓插针保护=启用 逆行M1≥{_esp.get('min_points')}点或≥{_esp.get('atr_mult')}×ATR"
              f"（最近{_esp.get('lookback_m1')}根）→ 市价平仓+冷却{_esp.get('cooldown_minutes')}分钟"
              f"（持有<{_esp.get('min_hold_seconds')}秒不检查）")
    else:
        print("  持仓插针保护=未启用")
    print(f"  出场顺序：持仓插针保护（逆行插针先平）→ 策略止损 / 单笔止损止盈（先触发先平）"
          f"→ 单日止损止盈（强平全部）→ 反向信号")

    _dr = daily_risk.get_entry("gold_score_gate") or {}
    _dr_mode = str(_dr.get("mode", "usd")).lower().strip()
    _principal = get_principal(cfg) if _dr_mode == "principal_pct" else 0.0
    if _dr_mode == "principal_pct" and _principal > 0:
        print(f"  本金基准={_principal:.2f} USD（单日止盈止损按此比例计算）")
    _t_usd = daily_risk.resolve_amount(_dr, _principal, "target")
    _s_usd = daily_risk.resolve_amount(_dr, _principal, "stop")
    if _dr.get("enabled", False):
        if _dr_mode == "principal_pct":
            print(f"  单日止盈={_t_usd:.2f} USD（本金{_dr.get('target')}%）  "
                  f"单日止损={_s_usd:.2f} USD（本金{_dr.get('stop')}%）")
        else:
            print(f"  单日止盈={_t_usd:.2f} USD  单日止损={_s_usd:.2f} USD")
    else:
        print("  单日止盈止损=未启用")
    _lock = daily_risk.get_lock("gold_score_gate")
    if _lock:
        print(f"  [锁定] 今日已触发：{_lock.get('reason', '')}（次日自动解除，或在前端点恢复交易）")
    print(f"  轮询间隔: 寻信号={cfg.fast_seconds}s  持仓中={cfg.loop_seconds}s  HTF缓存={cfg.htf_cache_seconds}s")
    print(f"  DRY_RUN={cfg.dry_run}")
    print("▓" * 55 + "\n")

    # ── HTF/MTF 缓存，避免每轮重复拉取K线 ───────────────────────
    _htf_bias: int = 0
    _mid_trend: int = 0
    _htf_cache_time: float = 0.0

    # 节流打印：记录上次打印各类等待信息的时间，避免日志刷屏
    _last_warn_time: dict = {}

    def _throttle_print(key: str, msg: str, interval: float = 15.0) -> None:
        """同一 key 每 interval 秒最多打印一次。"""
        now_t = time.time()
        if now_t - _last_warn_time.get(key, 0.0) >= interval:
            print(msg)
            _last_warn_time[key] = now_t

    while True:
        try:
            STAT.cycle_count += 1
            ts = datetime.now().strftime('%H:%M:%S')

            # ── E2：心跳 / 状态上报 / 开仓闸门与断线重连 ──────────
            _rec_loop_tick(cfg)

            # ── 配置热读取：runtime/gold_score_gate.json 或 setting.json 改后下一轮生效 ──
            if cfg_reloader is not None:
                cfg = cfg_reloader.refresh(cfg)

            # ── 管理已有持仓（分批止盈/保本）──────────────────────
            manage_open_positions(cfg)
            # ── 动态止损：浮盈达标后保本，再跟随价格移动（只收紧不放宽）──
            trailing_stop.manage("gold_score_gate", cfg.symbol, cfg.magic)

            # ── 每日风控 ──────────────────────────────────────────
            can_trade, reason = daily_risk_check(cfg)
            if not can_trade:
                _throttle_print("risk", f"[风控] 今日停止交易: {reason}", interval=60.0)
                if STAT.cycle_count % 60 == 1:
                    STAT.print_summary()
                time.sleep(cfg.loop_seconds)
                continue

            # ── 已有持仓则用慢速轮询等待止盈 ─────────────────────
            if has_position(cfg):
                time.sleep(cfg.loop_seconds)
                continue

            # ── 刷新 HTF/MTF 缓存（每 htf_cache_seconds 秒才重算）─
            now = time.time()
            if now - _htf_cache_time >= cfg.htf_cache_seconds:
                new_htf = get_htf_bias(cfg)
                new_mid = get_mid_trend(cfg)
                # 改进：只有对应数据有效时才更新，保留上次有效值，不用0覆盖
                if new_htf != 0:
                    _htf_bias = new_htf
                if new_mid != 0:
                    _mid_trend = new_mid
                # 只有两者至少一个成功获取才推进缓存时间，否则下轮立即重试
                if new_htf != 0 or new_mid != 0:
                    _htf_cache_time = now
                print(f"[{ts}] 刷新方向缓存  H1={_htf_bias}(新={new_htf})  M15={_mid_trend}(新={new_mid})")

            # ── HTF/M15 仅作参考（不做硬拦截）───────────────────
            if _htf_bias == 0:
                _throttle_print("htf0", f"[{ts}] H1方向不明，继续按M5扫描...")

            if _mid_trend == 0:
                _throttle_print("mid0", f"[{ts}] M15方向不明，继续按M5扫描...")

            if _htf_bias + _mid_trend == 0:
                _throttle_print(
                    "conflict",
                    f"[{ts}] H1({_htf_bias}) 与 M15({_mid_trend}) 方向相反，按M5执行",
                )

            # ── M5 信号：快速轮询，发现信号立即下单 ──────────────
            # 每5轮打印一次方向状态，方便实时追踪
            if STAT.cycle_count % 5 == 1:
                print(f"[{ts}] H1={_htf_bias}  M15={_mid_trend}  扫描M5信号...")

                # 多周期K线价差诊断（开收差、最高最低差）
                tf_spreads = get_multi_tf_spreads(cfg.symbol, cfg.tf_spread_timeframes)
                if tf_spreads:
                    spread_txt = "  ".join(
                        [f"{tf}(收-开={oc:+.2f}, 高-低={hl:.2f})" for tf, oc, hl in tf_spreads]
                    )
                    print(f"  [多周期价差] {spread_txt}")
                else:
                    print("  [多周期价差] 无可用数据")

            signal = get_m5_signal(cfg)
            if signal is None:
                _throttle_print(
                    "nosig",
                    f"[{ts}] H1={_htf_bias} M15={_mid_trend}  等待M5信号...",
                )
                time.sleep(cfg.fast_seconds)   # ← 快速等待，不错过信号
                continue

            direction, entry, sl, tp1, tp2, tp3, atr, lot = signal

            # H1方向仅作参考，不再强制拦截信号
            if direction != _htf_bias:
                _throttle_print(
                    "sigconflict",
                    f"[{ts}] M5方向({direction}) 与H1({_htf_bias}) 冲突，按M5执行",
                )

            # ── 信号触发，立即下单（不 sleep）────────────────────
            dir_str = "BUY" if direction == 1 else "SELL"
            equity  = get_equity()
            print(f"\n[{datetime.now().strftime('%H:%M:%S')}] "
                  f"★ 信号! {dir_str}  entry={entry:.2f}  "
                  f"（参考距离={abs(entry - sl):.2f}，不下止损单）")
            print(f"  ATR={atr:.2f}  手数={lot}  净值={equity:.2f}  "
                  f"连胜倍率={STAT.current_mult:.1f}x")

            ticket = send_order(cfg, direction, lot, entry, sl, 0.0, "FUN")
            if ticket is not None:
                pos_ticket = _resolve_position_ticket(cfg, ticket, direction, entry)
                register_position(cfg, pos_ticket, direction, entry, lot,
                                  tp1, tp2, tp3, sl, atr)
                # 有滑点时，按实际成交价把 SL/TP 重挂一次，保证金额口径 = 配置值
                align_server_levels(cfg, pos_ticket)
                STAT.today_trades += 1
                # 方案 A：把本次入场评分落到流水，ticket 作为开/平仓关联键
                _POSITION_STATE.setdefault(pos_ticket, {})["entry_score"] = _LAST_ENTRY_SCORE
                _POSITION_STATE[pos_ticket]["entry_score_detail"] = _LAST_ENTRY_DETAIL
                append_score_record({
                    "event": "open", "ticket": int(pos_ticket),
                    "score": _LAST_ENTRY_SCORE, "detail": _LAST_ENTRY_DETAIL,
                    "direction": direction, "entry": entry, "lot": lot,
                })
                print(f"  [开仓记录] 今日已交易={STAT.today_trades}笔  评分={_LAST_ENTRY_SCORE}")
                # 下单成功后等待MT5确认，然后continue让has_position在下轮拦截重复开单
                _htf_cache_time = 0.0
                time.sleep(1)
                continue
            else:
                print(f"  [下单异常] 信号有效但下单返回None，跳过本轮")
                # 下单失败必须退避：信号持续成立时（如周末休市 retcode 10018），
                # 不 sleep 会全速自旋刷日志。2026-12-26 本日志因此涨到 52 GB
                # 并写满 E 盘，导致全部策略与后端崩溃。
                time.sleep(cfg.loop_seconds)

            # ── 每50轮打印一次统计 ───────────────────────────────
            if STAT.cycle_count % 50 == 0:
                STAT.print_summary()

        except KeyboardInterrupt:
            print("\n[停止] 用户中断")
            close_all_positions(cfg, reason="manual-stop")
            STAT.print_summary()
            break
        except Exception as exc:
            print(f"[错误] {exc}")
            traceback.print_exc()
            time.sleep(cfg.loop_seconds)   # 出错后用慢速等待，避免快速连续报错


# ════════════════════════════════════════════════════════════════════════════
# 入口
# ════════════════════════════════════════════════════════════════════════════

def resolve_setting_path(raw_path: str) -> Path:
    """优先使用传入路径；不存在时自动回退到项目根目录 setting.json。"""
    p = Path(raw_path)
    if p.exists():
        return p

    fallback = Path(__file__).resolve().parents[2] / "setting.json"
    if fallback.exists():
        print(f"[提示] 未找到 {p}，自动使用 {fallback}")
        return fallback

    raise FileNotFoundError(f"找不到配置文件: {p}，且回退路径不存在: {fallback}")


def main() -> None:
    parser = argparse.ArgumentParser(description="黄金小资金快速增长策略")
    parser.add_argument("--setting", default="setting.json",
                        help="配置文件路径（默认 setting.json）")
    args = parser.parse_args()

    setting_path = resolve_setting_path(args.setting)

    # 基类：全局止盈止损开关只在进程启动时读一次 setting.json（不热加载）
    strategy_base.StrategyBase.load(setting_path)
    print(f"[全局止盈止损] {strategy_base.StrategyBase.describe()}")

    login, password, server, mt5_path, cfg = load_config(setting_path)
    cfg_reloader = hot_config.StrategyConfigReloader(
        "评分门槛", setting_path, load_config, extra_paths=[_SCORE_CONFIG_PATH]
    )
    connect_mt5(login, password, server, mt5_path)
    _setup_recovery(login, password, server, mt5_path, cfg)

    # 启动即对账：重启后今日已发生的盈亏必须继承，否则日风控额度被重置
    if not cfg.dry_run:
        try:
            boot = sync_today_from_history(cfg, force=True)
            print(f"[风控] 启动对账完成：今日已实现盈亏 {boot['today_net']:+.2f} USD，"
                  f"今日开仓 {boot['opened']} 笔")
        except Exception as exc:
            print(f"[风控] 启动对账失败（不影响运行）: {exc}")

    # 重启后接管已有持仓，便于心跳监控与反向信号平仓
    try:
        n = recover_position_states(cfg)
        if n:
            print(f"[恢复] 已接管 {n} 个持仓")
            # 接管的仓位也按实际开仓价对齐一次 SL/TP，避免沿用旧口径
            for _p in get_positions(cfg):
                try:
                    align_server_levels(cfg, _p.ticket)
                except Exception as _exc:
                    print(f"  [单笔风控] 对齐 SL/TP 失败 ticket={_p.ticket}: {_exc}")
    except Exception as exc:
        print(f"[恢复] 接管持仓失败（不影响运行）: {exc}")

    # 当日止盈/止损已触发过的，重启后仍保持停止状态
    _lock = daily_risk.get_lock("gold_score_gate")
    if _lock:
        kind_txt = "止盈" if _lock.get("kind") == "target" else "止损"
        print(f"[风控] 今日已触发单日{kind_txt}，保持停止交易：{_lock.get('reason', '')}")
        print("[风控] 如需继续交易，请在前端「单日止盈止损」面板点『恢复交易』")

    try:
        run_loop(cfg, cfg_reloader)
    finally:
        mt5.shutdown()
        print("[MT5] 已断开连接")


if __name__ == "__main__":
    main()
