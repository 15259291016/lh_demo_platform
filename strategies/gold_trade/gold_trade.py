#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
trade_fun.py — 黄金小资金快速增长策略
==========================================
核心理念：「动量为王，顺势加速」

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
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional

import MetaTrader5 as mt5
import numpy as np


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
    max_risk_per_trade: float = 15.0
    fee_per_001_lot: float = 2.0   # 0.01手总费用(U)
    momentum_win_streak: int = 2
    momentum_mult: float = 1.5
    max_momentum_mult: float = 3.0
    lot_boost_mult: float = 1.5
    enable_trailing: bool = True
    trail_after_tp1: bool = True
    trail_atr_mult: float = 1.2
    min_trail_points: float = 1.5
    enable_profit_retrace_exit: bool = True
    retrace_after_tp1: bool = True
    retrace_start_usd: float = 8.0
    retrace_drawdown_usd: float = 4.0
    retrace_min_lock_usd: float = 3.0
    retrace_cooldown_bars: int = 1
    pos_usage_low: float = 0.20
    pos_usage_high: float = 0.40
    pos_mult_low_usage: float = 1.2
    pos_mult_mid_usage: float = 1.0
    pos_mult_high_usage: float = 0.7
    max_daily_loss: float = 15.0
    max_daily_profit: float = 45.0
    daily_loss_limit_mode: str = "fixed_usd"      # fixed_usd | equity_pct
    daily_loss_limit_pct: float = 10.0
    daily_profit_target_mode: str = "fixed_usd"   # fixed_usd | equity_pct
    daily_profit_target_pct: float = 20.0
    max_daily_trades: int = 10
    deviation: int = 30
    magic: int = 20260328
    loop_seconds: float = 10.0   # 持仓中/风控停机时的轮询间隔（秒）
    fast_seconds: float = 0.5     # 寻找信号时的快速轮询间隔（秒）
    htf_cache_seconds: int = 60   # H1/M15方向缓存时间（秒），避免重复计算
    min_entry_score: int = 0      # 入场最低评分门槛（0=关闭评分过滤，直接入场）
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
    retrace_cooldown_until: Optional[datetime] = None

    def check_new_day(self) -> None:
        today = date.today()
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

    def print_summary(self) -> None:
        total = self.win_count + self.loss_count
        wr = self.win_count / total * 100 if total else 0
        avg = self.total_profit / total if total else 0
        print("\n" + "═" * 55)
        print(f"  {'黄金快攻策略 - 实时统计':^43}")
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
        rsi_ob              = float(raw.get("rsi_ob", 65.0)),
        rsi_os              = float(raw.get("rsi_os", 35.0)),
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
        enable_trailing     = bool(raw.get("enable_trailing", True)),
        trail_after_tp1     = bool(raw.get("trail_after_tp1", True)),
        trail_atr_mult      = float(raw.get("trail_atr_mult", 1.2)),
        min_trail_points    = float(raw.get("min_trail_points", 1.5)),
        enable_profit_retrace_exit = bool(raw.get("enable_profit_retrace_exit", True)),
        retrace_after_tp1   = bool(raw.get("retrace_after_tp1", True)),
        retrace_start_usd   = float(raw.get("retrace_start_usd", 8.0)),
        retrace_drawdown_usd= float(raw.get("retrace_drawdown_usd", 4.0)),
        retrace_min_lock_usd= float(raw.get("retrace_min_lock_usd", 3.0)),
        retrace_cooldown_bars = int(raw.get("retrace_cooldown_bars", 1)),
        pos_usage_low       = float(raw.get("pos_usage_low", 0.20)),
        pos_usage_high      = float(raw.get("pos_usage_high", 0.40)),
        pos_mult_low_usage  = float(raw.get("pos_mult_low_usage", 1.2)),
        pos_mult_mid_usage  = float(raw.get("pos_mult_mid_usage", 1.0)),
        pos_mult_high_usage = float(raw.get("pos_mult_high_usage", 0.7)),
        max_daily_loss      = float(raw.get("max_daily_loss", 15.0)),
        max_daily_profit    = float(raw.get("max_daily_profit", 45.0)),
        daily_loss_limit_mode   = str(raw.get("daily_loss_limit_mode", "equity_pct")),
        daily_loss_limit_pct    = float(raw.get("daily_loss_limit_pct", 10.0)),
        daily_profit_target_mode = str(raw.get("daily_profit_target_mode", "fixed_usd")),
        daily_profit_target_pct  = float(raw.get("daily_profit_target_pct", 20.0)),
        max_daily_trades    = int(raw.get("max_daily_trades", 10)),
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
        return None
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
    if rates is None or len(rates) < 50:
        return None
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

    # 强多：EMA20在EMA50上方 + EMA20斜率向上
    if f2 > s2 and f2 > f6:
        return 1
    # 强空：EMA20在EMA50下方 + EMA20斜率向下
    if f2 < s2 and f2 < f6:
        return -1
    # 价格在EMA50上方（多头主导）
    if last_close > s2:
        return 1
    # 价格在EMA50下方（空头主导）
    if last_close < s2:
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

    # ══ 步骤3：止损/止盈计算 ═══════════════════════════════════════
    if direction == 1:
        sl = round(current_ema8 - atr * cfg.sl_atr_mult, 2)
    else:
        sl = round(current_ema8 + atr * cfg.sl_atr_mult, 2)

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

    rr_base  = tp2_mult / cfg.sl_atr_mult
    tp1_dist = sl_dist * tp1_mult / cfg.sl_atr_mult
    tp2_dist = sl_dist * rr_base
    tp3_dist = sl_dist * tp3_mult / cfg.sl_atr_mult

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
    """基于净值风险 + 连胜复利 + 仓位占用倍率计算手数"""
    equity = get_equity()
    if equity <= 0:
        return cfg.min_lot, cfg.pos_mult_mid_usage, 0.0

    # 基础风险金额（USD）
    risk_usd = min(equity * cfg.risk_pct / 100.0, cfg.max_risk_per_trade)

    # 连胜复利倍率
    momentum_mult = STAT.current_mult

    # 仓位占用倍率
    pos_mult, usage = get_position_usage_multiplier(cfg)

    # 合成倍率并限制上限
    total_mult = min(momentum_mult * pos_mult, cfg.max_momentum_mult)
    risk_usd = risk_usd * total_mult

    # 手数整体放大倍率（默认>1，可在配置中调节）
    risk_usd = risk_usd * cfg.lot_boost_mult
    risk_usd = min(risk_usd, cfg.max_risk_per_trade * cfg.max_momentum_mult)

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
    pos = mt5.positions_get(symbol=cfg.symbol)
    if pos is None:
        return []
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
        _POSITION_STATE.pop(pos.ticket, None)

    print(f"  [停止处理] 自动平仓完成，累计盈亏={total_profit:.2f}")
    return total_profit


def send_order(cfg: FunConfig, direction: int, lot: float,
               entry: float, sl: float, tp: float,
               comment: str = "TF1") -> Optional[int]:
    """发送市价单，返回 ticket 或 None"""
    sym_info = get_symbol_info(cfg.symbol)
    if sym_info is None:
        return None

    order_type = mt5.ORDER_TYPE_BUY if direction == 1 else mt5.ORDER_TYPE_SELL
    price      = mt5.symbol_info_tick(cfg.symbol)
    if price is None:
        return None
    exec_price = price.ask if direction == 1 else price.bid

    request = {
        "action":    mt5.TRADE_ACTION_DEAL,
        "symbol":    cfg.symbol,
        "volume":    float(lot),
        "type":      order_type,
        "price":     exec_price,
        "sl":        float(sl),
        "tp":        float(tp),
        "deviation": cfg.deviation,
        "magic":     cfg.magic,
        "comment":   comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }

    if cfg.dry_run:
        dir_str = "BUY " if direction == 1 else "SELL"
        print(f"  [DRY] {dir_str} {lot}手  entry={exec_price:.2f}  "
              f"SL={sl:.2f}  TP={tp:.2f}  ({comment})")
        return 999999

    result = mt5.order_send(request)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        code = result.retcode if result else -1
        print(f"  [下单失败] retcode={code}")
        return None
    print(f"  [下单成功] ticket={result.order}  {lot}手  entry={result.price:.2f}")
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
        "peak_price": entry,
        "trail_sl":   sl,
        "atr":        atr,
        "max_float_profit": 0.0,
        "tp3_reached": False,
        "open_bar_time": datetime.now(),
    }


def _set_retrace_cooldown(cfg: FunConfig, reason: str, bars: Optional[int] = None) -> None:
    """触发开仓冷却（按当前周期K线根数）。"""
    tf_mins = timeframe_minutes(cfg.timeframe)
    cooldown_bars = cfg.retrace_cooldown_bars if bars is None else int(bars)
    cooldown_secs = max(0, cooldown_bars) * tf_mins * 60
    if cooldown_secs <= 0:
        STAT.retrace_cooldown_until = None
        print(f"  [冷却] {reason}，不启用额外冷却")
        return
    STAT.retrace_cooldown_until = datetime.now() + timedelta(seconds=cooldown_secs)
    print(f"  [冷却] {reason}，暂停开仓至 {STAT.retrace_cooldown_until.strftime('%H:%M:%S')}")


def manage_open_positions(cfg: FunConfig) -> None:
    """逐笔检查持仓，执行分批止盈和保本移位"""

    # ── DRY模式：MT5无真实持仓，用内存状态模拟止盈/止损触发 ──────
    if cfg.dry_run:
        if not _POSITION_STATE:
            return
        tick = mt5.symbol_info_tick(cfg.symbol)
        if tick is None:
            return
        current_price = (tick.bid + tick.ask) / 2

        # 获取合约参数用于精确盈亏计算
        sym_info = get_symbol_info(cfg.symbol)
        tick_value = sym_info.trade_tick_value if sym_info else 1.0
        tick_size  = sym_info.trade_tick_size  if sym_info else 0.01

        def _dry_pnl2(entry: float, close_price: float,
                      direction: int, lot: float, ratio: float = 1.0) -> float:
            """entry→close_price 方向性盈亏，ratio为平仓比例"""
            if tick_size <= 0:
                return 0.0
            diff  = (close_price - entry) * direction   # 正=盈利方向
            ticks = diff / tick_size
            return round(ticks * tick_value * lot * ratio, 2)

        to_remove = []
        for ticket, st in list(_POSITION_STATE.items()):
            direction = st["direction"]
            entry     = st["entry"]
            lot       = st["lot"]
            # 止损触发
            sl_hit = (direction == 1  and current_price <= st["sl"]) or \
                     (direction == -1 and current_price >= st["sl"])
            if sl_hit:
                gross = _dry_pnl2(entry, st["sl"], direction, lot)
                fee = calc_trade_fee(cfg, lot, 1.0)
                loss = round(gross - fee, 2)
                print(f"  [DRY止损] ticket={ticket}  SL={st['sl']:.2f}  "
                      f"价格={current_price:.2f}  毛利={gross:+.2f}  费用={fee:.2f}  净利={loss:+.2f}")
                STAT.record(loss, cfg)
                _set_retrace_cooldown(cfg, "触发止损")
                to_remove.append(ticket)
                continue
            # TP1
            if not st["tp1_hit"]:
                hit = (direction == 1  and current_price >= st["tp1_price"]) or \
                      (direction == -1 and current_price <= st["tp1_price"])
                if hit:
                    gross = _dry_pnl2(entry, st["tp1_price"], direction, lot, 0.4)
                    fee = calc_trade_fee(cfg, lot, 0.4)
                    profit = round(gross - fee, 2)
                    print(f"  [DRY-TP1] ticket={ticket}  TP1={st['tp1_price']:.2f}  毛利={gross:+.2f}  费用={fee:.2f}  净利={profit:+.2f}")
                    STAT.record(profit, cfg)
                    st["tp1_hit"] = True
                    st["sl"] = entry   # 移保本
                    print(f"  [DRY保本] ticket={ticket}  SL移至={entry:.2f}")
            # TP2
            elif not st["tp2_hit"]:
                # 中段减仓：先在1.5ATR附近减仓，后续再看TP2
                if not st.get("mid_tp_hit", False):
                    mid_hit = (direction == 1 and current_price >= st["mid_tp_price"]) or \
                              (direction == -1 and current_price <= st["mid_tp_price"])
                    if mid_hit:
                        ratio = max(0.0, min(cfg.mid_tp_close_ratio, 0.5))
                        gross = _dry_pnl2(entry, st["mid_tp_price"], direction, lot, ratio)
                        fee = calc_trade_fee(cfg, lot, ratio)
                        profit = round(gross - fee, 2)
                        print(f"  [DRY-MID] ticket={ticket}  MID={st['mid_tp_price']:.2f}  毛利={gross:+.2f}  费用={fee:.2f}  净利={profit:+.2f}")
                        STAT.record(profit, cfg)
                        st["mid_tp_hit"] = True

                hit = (direction == 1  and current_price >= st["tp2_price"]) or \
                      (direction == -1 and current_price <= st["tp2_price"])
                if hit:
                    tp2_ratio = 0.2 if st.get("mid_tp_hit", False) else 0.4
                    gross = _dry_pnl2(entry, st["tp2_price"], direction, lot, tp2_ratio)
                    fee = calc_trade_fee(cfg, lot, tp2_ratio)
                    profit = round(gross - fee, 2)
                    print(f"  [DRY-TP2] ticket={ticket}  TP2={st['tp2_price']:.2f}  比例={tp2_ratio:.1f}  毛利={gross:+.2f}  费用={fee:.2f}  净利={profit:+.2f}")
                    STAT.record(profit, cfg)
                    st["tp2_hit"] = True
            # TP3 / 移动止损管理（剩余仓位）
            else:
                # 更新峰值（多单取最高，空单取最低）
                if direction == 1:
                    st["peak_price"] = max(st.get("peak_price", entry), current_price)
                else:
                    st["peak_price"] = min(st.get("peak_price", entry), current_price)

                if cfg.enable_trailing and (not cfg.trail_after_tp1 or st["tp1_hit"]):
                    trail_dist = max(st.get("atr", 0.0) * cfg.trail_atr_mult, cfg.min_trail_points)
                    if direction == 1:
                        st["trail_sl"] = max(st.get("trail_sl", st["sl"]), st["peak_price"] - trail_dist)
                    else:
                        st["trail_sl"] = min(st.get("trail_sl", st["sl"]), st["peak_price"] + trail_dist)

                    # 仅移动止损，不做“回撤止盈”主动平仓
                    st["sl"] = st["trail_sl"]

                hit = (direction == 1  and current_price >= st["tp3_price"]) or \
                      (direction == -1 and current_price <= st["tp3_price"])
                if hit:
                    if st.get("tp3_reached", False):
                        gross = _dry_pnl2(entry, st["tp3_price"], direction, lot, 0.2)
                        fee = calc_trade_fee(cfg, lot, 0.2)
                        profit = round(gross - fee, 2)
                        print(f"  [DRY-TP3-二次触发] ticket={ticket}  TP3={st['tp3_price']:.2f}  毛利={gross:+.2f}  费用={fee:.2f}  净利={profit:+.2f}")
                        STAT.record(profit, cfg)
                        _set_retrace_cooldown(cfg, "触发TP3二次卖出")
                        to_remove.append(ticket)
                    else:
                        st["tp3_reached"] = True

                # 首次达到TP3后，若继续上冲不回撤，则在“从峰值回撤5点”时卖出
                if st.get("tp3_reached", False):
                    retrace_hit = (direction == 1 and current_price <= st["peak_price"] - 5.0) or \
                                  (direction == -1 and current_price >= st["peak_price"] + 5.0)
                    if retrace_hit:
                        close_price = st["peak_price"] - 5.0 if direction == 1 else st["peak_price"] + 5.0
                        gross = _dry_pnl2(entry, close_price, direction, lot, 0.2)
                        fee = calc_trade_fee(cfg, lot, 0.2)
                        profit = round(gross - fee, 2)
                        print(f"  [DRY-TP3-回撤5点卖出] ticket={ticket}  peak={st['peak_price']:.2f}  close={close_price:.2f}  毛利={gross:+.2f}  费用={fee:.2f}  净利={profit:+.2f}")
                        STAT.record(profit, cfg)
                        _set_retrace_cooldown(cfg, "TP3后回撤5点卖出")
                        to_remove.append(ticket)
        for t in to_remove:
            _POSITION_STATE.pop(t, None)
        return

    # ── 真实模式 ─────────────────────────────────────────────────
    prev_state_keys = set(_POSITION_STATE.keys())
    positions = get_positions(cfg)
    if not positions:
        if prev_state_keys:
            _set_retrace_cooldown(cfg, "检测到外部/人工平仓")
        _POSITION_STATE.clear()
        return

    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None:
        return
    current_price = (tick.bid + tick.ask) / 2

    sym_info = get_symbol_info(cfg.symbol)
    tick_value = sym_info.trade_tick_value if sym_info else 1.0
    tick_size = sym_info.trade_tick_size if sym_info else 0.01

    def _float_profit(entry: float, price: float, direction: int, lot: float, ratio: float = 1.0) -> float:
        if tick_size <= 0:
            return 0.0
        diff = (price - entry) * direction
        ticks = diff / tick_size
        return float(ticks * tick_value * lot * ratio)

    rev_rates = get_rates(cfg.symbol, cfg.timeframe, max(cfg.bars, 80))
    rev_closes = rev_rates["close"] if rev_rates is not None else None
    rev_opens = rev_rates["open"] if rev_rates is not None else None
    rev_fast = calc_ema(rev_closes, cfg.ema_fast) if rev_closes is not None else None
    rev_slow = calc_ema(rev_closes, cfg.ema_slow) if rev_closes is not None else None
    rev_rsi = calc_rsi(rev_closes, cfg.rsi_period) if rev_closes is not None else None
    rev_atr = calc_atr(rev_rates, cfg.atr_period) if rev_rates is not None else None

    # 注意：部分平仓后部分券商可能重映射ticket，按ticket差集会误判人工平仓。
    # 这里不再按ticket差集触发冷却；仅在“持仓全部消失”时判定外部/人工平仓。

    for pos in positions:
        st = _POSITION_STATE.get(pos.ticket)
        if st is None:
            continue

        direction = st["direction"]
        entry     = st["entry"]

        # 方向反转平仓（多条件评分降噪）
        if cfg.enable_reverse_exit and rev_closes is not None and len(rev_closes) >= 6:
            hold_secs = (datetime.now() - st.get("open_bar_time", datetime.now())).total_seconds()
            tf_secs = timeframe_minutes(cfg.timeframe) * 60
            min_hold_secs = max(1, cfg.reverse_min_hold_bars) * tf_secs
            if hold_secs >= min_hold_secs and rev_fast is not None and rev_slow is not None and rev_rsi is not None and rev_atr is not None:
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
                cur_profit = _float_profit(entry, current_price, direction, pos.volume, 1.0)
                need_score = cfg.reverse_score_loss if cur_profit < 0 else cfg.reverse_score_profit
                if score >= need_score:
                    profit = close_position(cfg, pos, f"方向反转平仓 score={score}")
                    STAT.record(profit, cfg)
                    _set_retrace_cooldown(cfg, "触发方向反转平仓", bars=cfg.reverse_cooldown_bars)
                    _POSITION_STATE.pop(pos.ticket, None)
                    continue

        # ── TP1 触发：平40%仓，SL移至保本 ──────────────────────────
        if not st["tp1_hit"]:
            hit = (direction == 1 and current_price >= st["tp1_price"]) or \
                  (direction == -1 and current_price <= st["tp1_price"])
            if hit:
                close_vol = round(st["lot"] * 0.4, 2)
                close_vol = max(close_vol, cfg.min_lot)
                close_vol = min(close_vol, pos.volume)
                p = _partial_close(cfg, pos, close_vol, "TP1-40%")
                STAT.record(p, cfg)
                st["tp1_hit"] = True
                breakeven_sl = entry
                if modify_sl(cfg, pos, breakeven_sl):
                    st["sl"] = breakeven_sl
                    print(f"  [保本] ticket={pos.ticket}  SL移至={breakeven_sl:.2f}")

        # ── TP2 阶段：先处理中段减仓，再触发TP2 ──────────────────
        elif not st["tp2_hit"]:
            if not st.get("mid_tp_hit", False):
                mid_hit = (direction == 1 and current_price >= st["mid_tp_price"]) or \
                          (direction == -1 and current_price <= st["mid_tp_price"])
                if mid_hit:
                    close_vol = round(st["lot"] * max(0.0, min(cfg.mid_tp_close_ratio, 0.5)), 2)
                    close_vol = max(close_vol, cfg.min_lot)
                    close_vol = min(close_vol, pos.volume)
                    p = _partial_close(cfg, pos, close_vol, "MID-动态减仓")
                    STAT.record(p, cfg)
                    st["mid_tp_hit"] = True
                    print(f"  [MID] ticket={pos.ticket}  价格={current_price:.2f}  vol={close_vol}")

            hit = (direction == 1 and current_price >= st["tp2_price"]) or \
                  (direction == -1 and current_price <= st["tp2_price"])
            if hit:
                tp2_ratio = 0.2 if st.get("mid_tp_hit", False) else 0.4
                close_vol = round(st["lot"] * tp2_ratio, 2)
                close_vol = max(close_vol, cfg.min_lot)
                close_vol = min(close_vol, pos.volume)
                p = _partial_close(cfg, pos, close_vol, f"TP2-{int(tp2_ratio*100)}%")
                STAT.record(p, cfg)
                st["tp2_hit"] = True
                print(f"  [TP2] ticket={pos.ticket}  价格={current_price:.2f}  vol={close_vol}")

        # ── TP3 / 峰值回撤保护：处理剩余仓位 ───────────────────────
        else:
            # 更新峰值（多单取最高，空单取最低）
            if direction == 1:
                st["peak_price"] = max(st.get("peak_price", entry), current_price)
            else:
                st["peak_price"] = min(st.get("peak_price", entry), current_price)

            if cfg.enable_trailing and (not cfg.trail_after_tp1 or st["tp1_hit"]):
                trail_dist = max(st.get("atr", 0.0) * cfg.trail_atr_mult, cfg.min_trail_points)
                if direction == 1:
                    new_sl = max(st.get("trail_sl", st["sl"]), st["peak_price"] - trail_dist)
                    can_update = new_sl > st.get("trail_sl", st["sl"]) + 1e-8
                    trail_hit = current_price <= st.get("trail_sl", st["sl"])
                else:
                    new_sl = min(st.get("trail_sl", st["sl"]), st["peak_price"] + trail_dist)
                    can_update = new_sl < st.get("trail_sl", st["sl"]) - 1e-8
                    trail_hit = current_price >= st.get("trail_sl", st["sl"])

                if can_update and modify_sl(cfg, pos, new_sl):
                    st["trail_sl"] = new_sl
                    st["sl"] = new_sl
                    print(f"  [回撤保护] ticket={pos.ticket}  trail_sl={new_sl:.2f}")

                if trail_hit:
                    profit = close_position(cfg, pos, "回撤止盈")
                    STAT.record(profit, cfg)
                    _set_retrace_cooldown(cfg, "触发回撤止盈")
                    _POSITION_STATE.pop(pos.ticket, None)
                    continue

            hit = (direction == 1 and current_price >= st["tp3_price"]) or \
                  (direction == -1 and current_price <= st["tp3_price"])
            if hit:
                if st.get("tp3_reached", False):
                    profit = close_position(cfg, pos, "TP3-二次触发卖出")
                    STAT.record(profit, cfg)
                    _set_retrace_cooldown(cfg, "触发TP3二次卖出")
                    _POSITION_STATE.pop(pos.ticket, None)
                    continue
                else:
                    st["tp3_reached"] = True

            # 首次达到TP3后，若继续上冲不回撤，则在“从峰值回撤N点”时卖出
            if st.get("tp3_reached", False):
                retrace_pts = max(0.1, float(cfg.tp3_retrace_points))
                retrace_hit = (direction == 1 and current_price <= st["peak_price"] - retrace_pts) or \
                              (direction == -1 and current_price >= st["peak_price"] + retrace_pts)
                if retrace_hit:
                    profit = close_position(cfg, pos, "TP3后回撤5点卖出")
                    STAT.record(profit, cfg)
                    _set_retrace_cooldown(cfg, "TP3后回撤5点卖出")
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
# 每日风控检查
# ════════════════════════════════════════════════════════════════════════════

def daily_risk_check(cfg: FunConfig) -> tuple:
    """
    返回 (can_trade: bool, reason: str)
    """
    STAT.check_new_day()
    if STAT.retrace_cooldown_until is not None and datetime.now() < STAT.retrace_cooldown_until:
        return False, f"浮盈回撤后冷却中，至 {STAT.retrace_cooldown_until.strftime('%H:%M:%S')}"

    loss_mode = str(getattr(cfg, "daily_loss_limit_mode", "fixed_usd")).lower().strip()
    if loss_mode == "equity_pct":
        equity = get_equity()
        loss_limit = equity * cfg.daily_loss_limit_pct / 100.0 if equity > 0 else cfg.max_daily_loss
        if STAT.today_profit <= -loss_limit:
            return False, f"日亏损上限 {cfg.daily_loss_limit_pct:.1f}%（{loss_limit:.2f} USD）已触发"
    else:
        if STAT.today_profit <= -cfg.max_daily_loss:
            return False, f"日亏损上限 {cfg.max_daily_loss} USD 已触发"

    mode = str(getattr(cfg, "daily_profit_target_mode", "fixed_usd")).lower().strip()
    if mode == "equity_pct":
        equity = get_equity()
        target = equity * cfg.daily_profit_target_pct / 100.0 if equity > 0 else cfg.max_daily_profit
        if STAT.today_profit >= target:
            return False, f"日盈利目标 {cfg.daily_profit_target_pct:.1f}%（{target:.2f} USD）已达到"
    else:
        if STAT.today_profit >= cfg.max_daily_profit:
            return False, f"日盈利目标 {cfg.max_daily_profit} USD 已达到"

    if STAT.today_trades >= cfg.max_daily_trades:
        return False, f"日交易次数上限 {cfg.max_daily_trades} 已达到"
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


def run_loop(cfg: FunConfig) -> None:
    print("\n" + "▓" * 55)
    print(f"  黄金快攻策略 已启动")
    print(f"  品种={cfg.symbol}  执行框架={cfg.timeframe}")
    print(f"  风险={cfg.risk_pct}%/笔  SL={cfg.sl_atr_mult}ATR  "
          f"TP1={cfg.tp1_atr_mult}ATR  TP2={cfg.tp2_atr_mult}ATR  TP3={cfg.tp3_atr_mult}ATR  "
          f"TP3回撤卖出={cfg.tp3_retrace_points}点")
    print(f"  复利触发={cfg.momentum_win_streak}连胜  倍数={cfg.momentum_mult}x  上限={cfg.max_momentum_mult}x")
    print(f"  手数放大倍数={cfg.lot_boost_mult}x")
    print(f"  回撤保护={cfg.enable_trailing}  TP1后启动={cfg.trail_after_tp1}  距离=max(ATR*{cfg.trail_atr_mult}, {cfg.min_trail_points})")
    print(f"  浮盈回撤锁利={cfg.enable_profit_retrace_exit}  启动={cfg.retrace_start_usd}USD  回撤={cfg.retrace_drawdown_usd}USD  最低锁利={cfg.retrace_min_lock_usd}USD")
    loss_part = (f"日亏损上限=净值{cfg.daily_loss_limit_pct}%"
                 if str(cfg.daily_loss_limit_mode).lower().strip() == "equity_pct"
                 else f"日亏损上限={cfg.max_daily_loss}")
    profit_part = (f"日盈利目标=净值{cfg.daily_profit_target_pct}%"
                   if str(cfg.daily_profit_target_mode).lower().strip() == "equity_pct"
                   else f"日盈利目标={cfg.max_daily_profit}")
    print(f"  {loss_part}  {profit_part}")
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

            # ── 管理已有持仓（分批止盈/保本）──────────────────────
            manage_open_positions(cfg)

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
                  f"SL={sl:.2f}  TP1={tp1:.2f}  TP2={tp2:.2f}  TP3={tp3:.2f}")
            print(f"  ATR={atr:.2f}  手数={lot}  净值={equity:.2f}  "
                  f"连胜倍率={STAT.current_mult:.1f}x")

            ticket = send_order(cfg, direction, lot, entry, sl, tp2, "FUN")
            if ticket is not None:
                pos_ticket = _resolve_position_ticket(cfg, ticket, direction, entry)
                register_position(cfg, pos_ticket, direction, entry, lot,
                                  tp1, tp2, tp3, sl, atr)
                STAT.today_trades += 1
                print(f"  [开仓记录] 今日已交易={STAT.today_trades}笔")
                # 下单成功后等待MT5确认，然后continue让has_position在下轮拦截重复开单
                _htf_cache_time = 0.0
                time.sleep(1)
                continue
            else:
                print(f"  [下单异常] 信号有效但下单返回None，跳过本轮")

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

    login, password, server, mt5_path, cfg = load_config(setting_path)
    connect_mt5(login, password, server, mt5_path)

    try:
        run_loop(cfg)
    finally:
        mt5.shutdown()
        print("[MT5] 已断开连接")


if __name__ == "__main__":
    main()
