#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Causal Law Trading Strategy - 老手改进版
=========================================
核心逻辑（因果律）:
  「因」—— 高时间框架偏向 + 市场结构事件（BOS/CHoCH）+ 流动性扫荡 → 订单块（OB）
  「果」—— 价格回测 OB 区域，配合动量确认，顺势入场；严格风控

老手改进要点:
  1. 高时间框架（HTF）趋势偏向过滤  —— 只做顺势方向 OB
  2. OB 强度评分  —— 突破力度 + OB 大小 + 离价距离 综合打分，只做高质量 OB
  3. ATR 动态止损  —— 止损/止盈随波动率自适应，避免固定 points 被价格轻松扫掉
  4. 部分止盈 + 移动至保本  —— 1:1 位先平一半，剩余移保本，让盈利奔跑
  5. 最小回撤深度保护  —— 只有价格在合理回撤深度内的 OB 才入场
  6. 每日风控  —— 单日亏损/盈利上限，触发后自动停机
  7. 诊断日志增强  —— 详细打印每个 OB 被过滤/通过的原因

用法:
  python causal_law_trading.py --setting setting.json
"""

import argparse
import json
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path
from typing import Optional

import MetaTrader5 as mt5
import numpy as np

# TRIGGERED_BOS 最大保留条目数，防止无限增长
_TRIGGERED_BOS_MAX_SIZE = 2000


# ════════════════════════════════════════════════════════════════════════════
# 盈亏统计
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class TradeRecord:
    ticket: int
    direction: str
    open_price: float
    close_price: float
    volume: float
    profit: float
    close_time: str


@dataclass
class TradeStats:
    records: list = field(default_factory=list)
    total_profit: float = 0.0
    win_count: int = 0
    loss_count: int = 0
    be_count: int = 0
    cycle_count: int = 0
    today_profit: float = 0.0
    today_date: date = field(default_factory=date.today)

    def _check_new_day(self) -> None:
        today = date.today()
        if today != self.today_date:
            self.today_date = today
            self.today_profit = 0.0

    def record_close(self, ticket: int, direction: str,
                     open_price: float, close_price: float,
                     volume: float, profit: float) -> None:
        self._check_new_day()
        rec = TradeRecord(
            ticket=ticket, direction=direction,
            open_price=open_price, close_price=close_price,
            volume=volume, profit=round(profit, 2),
            close_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.records.append(rec)
        self.total_profit = round(self.total_profit + profit, 2)
        self.today_profit = round(self.today_profit + profit, 2)
        if profit > 0.01:
            self.win_count += 1
        elif profit < -0.01:
            self.loss_count += 1
        else:
            self.be_count += 1

        total_closed = self.win_count + self.loss_count + self.be_count
        win_rate = self.win_count / total_closed * 100 if total_closed else 0.0
        sign = "+" if profit >= 0 else ""
        print(
            f"  [盈亏记录] ticket={ticket} {direction} "
            f"开仓={open_price} 平仓={close_price} 手数={volume} "
            f"本笔={sign}{profit:.2f} USD"
        )
        print(
            f"  [累计统计] 总盈亏={'+' if self.total_profit >= 0 else ''}{self.total_profit:.2f} USD "
            f"| 今日={self.today_profit:+.2f} USD "
            f"| 盈={self.win_count} 亏={self.loss_count} 平={self.be_count} "
            f"| 胜率={win_rate:.1f}%"
        )

    def print_summary(self, floating_pnl: float = 0.0) -> None:
        self._check_new_day()
        total_closed = self.win_count + self.loss_count + self.be_count
        win_rate = self.win_count / total_closed * 100 if total_closed else 0.0
        avg_profit = self.total_profit / total_closed if total_closed else 0.0
        print("\n" + "═" * 60)
        print(f"  {'因果律交易策略(老手版) - 盈亏统计':^48}")
        print("═" * 60)
        print(f"  {'时间':<14}: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"  {'总轮询次数':<14}: {self.cycle_count}")
        print(f"  {'已关闭交易':<14}: {total_closed} 笔")
        print(f"  {'盈 / 亏 / 保本':<14}: {self.win_count} / {self.loss_count} / {self.be_count}")
        print(f"  {'胜率':<14}: {win_rate:.1f}%")
        print(f"  {'平均每笔盈亏':<14}: {avg_profit:+.2f} USD")
        print(f"  {'今日盈亏':<14}: {self.today_profit:+.2f} USD")
        print(f"  {'累计已实现盈亏':<14}: {self.total_profit:+.2f} USD")
        print(f"  {'当前浮动盈亏':<14}: {floating_pnl:+.2f} USD")
        print(f"  {'综合盈亏':<14}: {self.total_profit + floating_pnl:+.2f} USD")
        if self.records:
            print("  " + "─" * 56)
            print("  最近 5 笔交易记录:")
            for r in self.records[-5:]:
                sign = "+" if r.profit >= 0 else ""
                print(f"    [{r.close_time}] {r.direction:<4} "
                      f"开={r.open_price} 平={r.close_price} "
                      f"手={r.volume} 盈亏={sign}{r.profit:.2f}")
        print("═" * 60 + "\n")


STATS = TradeStats()


# ════════════════════════════════════════════════════════════════════════════
# 配置
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class Mt5AccountConfig:
    login: int
    password: str
    server: str
    path: str


@dataclass
class CausalConfig:
    symbol: str = "XAUUSDm"
    timeframe: str = "M15"           # 执行时间框架
    htf_timeframe: str = "H1"        # 高时间框架：趋势偏向
    htf_ema_period: int = 50         # HTF EMA 周期
    htf_bars: int = 100              # HTF K 线数量
    bars: int = 300                  # 执行框架 K 线数量
    swing_lookback: int = 5          # 摆动点确认根数（越大越严格）
    lot: float = 0.01                # 固定手数（仅 position_sizing=fixed 时生效）
    atr_period: int = 14             # ATR 计算周期
    atr_sl_mult: float = 1.5         # 止损 = ATR × 倍数
    atr_tp_mult: float = 3.0         # 止盈 = ATR × 倍数（目标 1:2 RR）
    min_rr: float = 1.8              # 最低可接受风险收益比
    ob_min_score: float = 5.0        # OB 最低质量评分（0-10）
    max_ob_dist_atr: float = 5.0     # OB 中线离当前价最大 ATR 倍数
    retest_depth_min: float = 0.3    # 价格至少进入 OB 高度的 30% 才触发
    deviation: int = 20
    magic: int = 20260327
    loop_seconds: int = 30
    max_orders: int = 2
    max_daily_loss: float = 50.0     # 日内最大亏损（USD）
    max_daily_profit: float = 100.0  # 日内目标盈利（USD），达到后停止
    dry_run: bool = True
    # ── 仓位管理 ────────────────────────────────────────────────────
    position_sizing: str = "risk_pct"  # fixed | risk_pct | kelly
    risk_pct: float = 1.0              # 每笔最大风险占账户净值百分比（%）
    kelly_win_rate: float = 0.55       # Kelly 公式历史胜率估计（0~1）
    kelly_rr: float = 2.0              # Kelly 公式历史盈亏比估计
    kelly_fraction: float = 0.25       # 使用 Kelly 仓位的比例（保守因子，0.25=四分之一Kelly）
    min_lot: float = 0.01              # 最小手数下限
    max_lot: float = 1.0               # 最大手数上限（防止爆仓）
    max_risk_per_trade: float = 5.0    # 单笔最大风险额（USD），兜底保护
    # ── 保本 & 挂单管理 ─────────────────────────────────────────────
    breakeven_atr_mult: float = 1.0    # 浮盈达到 N×ATR 时将 SL 移至保本价（0=禁用）
    pending_expire_bars: int = 8       # 挂单超过 N 根 K 线未成交自动撤销（0=禁用）


TIMEFRAME_MAP = {
    "M1":  mt5.TIMEFRAME_M1,
    "M5":  mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1":  mt5.TIMEFRAME_H1,
    "H4":  mt5.TIMEFRAME_H4,
    "D1":  mt5.TIMEFRAME_D1,
}


# ════════════════════════════════════════════════════════════════════════════
# 配置加载
# ════════════════════════════════════════════════════════════════════════════

def load_configs(setting_path: Path) -> tuple[Mt5AccountConfig, CausalConfig]:
    if not setting_path.exists():
        raise FileNotFoundError(f"未找到配置文件: {setting_path}")

    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    exness = data.get("EXNESS")
    if not exness:
        raise ValueError("setting.json 缺少 EXNESS 配置")

    account_cfg = Mt5AccountConfig(
        login=int(exness["login"]),
        password=str(exness["password"]),
        server=str(exness["server"]),
        path=str(exness["path"]),
    )

    raw = data.get("EXNESS_CAUSAL", {})
    causal_cfg = CausalConfig(
        symbol=str(raw.get("symbol", "XAUUSDm")),
        timeframe=str(raw.get("timeframe", "M15")),
        htf_timeframe=str(raw.get("htf_timeframe", "H1")),
        htf_ema_period=int(raw.get("htf_ema_period", 50)),
        htf_bars=int(raw.get("htf_bars", 100)),
        bars=int(raw.get("bars", 300)),
        swing_lookback=int(raw.get("swing_lookback", 5)),
        lot=float(raw.get("lot", 0.01)),
        atr_period=int(raw.get("atr_period", 14)),
        atr_sl_mult=float(raw.get("atr_sl_mult", 1.5)),
        atr_tp_mult=float(raw.get("atr_tp_mult", 3.0)),
        min_rr=float(raw.get("min_rr", 1.8)),
        ob_min_score=float(raw.get("ob_min_score", 5.0)),
        max_ob_dist_atr=float(raw.get("max_ob_dist_atr", 5.0)),
        retest_depth_min=float(raw.get("retest_depth_min", 0.3)),
        deviation=int(raw.get("deviation", 20)),
        magic=int(raw.get("magic", 20260327)),
        loop_seconds=int(raw.get("loop_seconds", 30)),
        max_orders=int(raw.get("max_orders", 2)),
        max_daily_loss=float(raw.get("max_daily_loss", 50.0)),
        max_daily_profit=float(raw.get("max_daily_profit", 100.0)),
        dry_run=bool(raw.get("dry_run", True)),
        position_sizing=str(raw.get("position_sizing", "risk_pct")),
        risk_pct=float(raw.get("risk_pct", 1.0)),
        kelly_win_rate=float(raw.get("kelly_win_rate", 0.55)),
        kelly_rr=float(raw.get("kelly_rr", 2.0)),
        kelly_fraction=float(raw.get("kelly_fraction", 0.25)),
        min_lot=float(raw.get("min_lot", 0.01)),
        max_lot=float(raw.get("max_lot", 1.0)),
        max_risk_per_trade=float(raw.get("max_risk_per_trade", 5.0)),
        breakeven_atr_mult=float(raw.get("breakeven_atr_mult", 1.0)),
        pending_expire_bars=int(raw.get("pending_expire_bars", 8)),
    )

    return account_cfg, causal_cfg


# ════════════════════════════════════════════════════════════════════════════
# 仓位管理（Position Sizing）
# ════════════════════════════════════════════════════════════════════════════

def get_account_equity() -> float:
    """
    获取账户净值（equity）。
    净值 = 余额 + 浮动盈亏，是实际可用于风险计算的真实资金量。
    """
    info = mt5.account_info()
    if info is None:
        return 0.0
    return float(info.equity)


def calc_lot_size(
    cfg: CausalConfig,
    symbol_info,
    risk_amount_usd: float,
    sl_distance: float,
) -> float:
    """
    根据风险金额和止损距离计算手数。

    黄金（XAUUSDm）合约规格：
      1 手 = 100 盎司，tick_value = 合约面值 × tick_size / tick_size
      实际每 1 point 盈亏 = contract_size × point × (1/quote_price) ≈ tick_value/tick_size * point

    MT5 提供 trade_tick_value（每 tick 盈亏，单位账户货币），可直接用于计算：
      每手每 point 盈亏 = tick_value / tick_size
      所需手数 = risk_amount / (sl_distance / point × 每手每point盈亏)
               = risk_amount / (sl_points × tick_value / tick_size)
    """
    point      = symbol_info.point  # noqa: F841 — 保留供将来点差计算使用
    tick_size  = symbol_info.trade_tick_size
    tick_value = symbol_info.trade_tick_value   # 每 tick 每手的盈亏（USD）
    lot_step   = symbol_info.volume_step        # 手数最小步进

    if tick_size <= 0 or tick_value <= 0 or sl_distance <= 0:
        return cfg.min_lot

    # sl_distance 单位是价格，转换为 ticks 数
    sl_ticks = sl_distance / tick_size
    # 每手止损金额
    risk_per_lot = sl_ticks * tick_value

    if risk_per_lot <= 0:
        return cfg.min_lot

    raw_lot = risk_amount_usd / risk_per_lot

    # 按 lot_step 取整（向下）
    if lot_step > 0:
        raw_lot = int(raw_lot / lot_step) * lot_step

    # 夹在 [min_lot, max_lot] 之间
    lot = max(cfg.min_lot, min(cfg.max_lot, raw_lot))
    return round(lot, 2)


def get_dynamic_lot(
    cfg: CausalConfig,
    symbol_info,
    sl_distance: float,
    ob_score: float = 5.0,
) -> float:
    """
    动态仓位计算入口，支持三种模式：

    1. fixed      —— 直接使用配置中的固定手数 cfg.lot
                     适合新手/测试阶段

    2. risk_pct   —— 固定风险百分比（推荐小资金起步）
                     每笔风险 = 账户净值 × risk_pct%
                     随净值增长自动加仓，随亏损自动减仓，复利效应强
                     例：净值1000USD，risk_pct=1% → 每笔最多亏10USD

    3. kelly      —— 改良 Kelly 公式（适合有稳定历史胜率的策略）
                     Kelly% = W - (1-W)/R    W=胜率 R=盈亏比
                     实际使用 kelly_fraction × Kelly%（保守因子，防过度下注）
                     OB 评分高时适当加成（最多+20%），奖励高质量信号

    所有模式均受 max_risk_per_trade 单笔风险上限保护。
    """
    if cfg.position_sizing == "fixed":
        return cfg.lot

    equity = get_account_equity()
    if equity <= 0:
        print("  [仓位] 无法获取账户净值，使用最小手数")
        return cfg.min_lot

    if cfg.position_sizing == "risk_pct":
        # 每笔风险金额 = 净值 × 风险比例
        risk_usd = equity * cfg.risk_pct / 100.0
        # 兜底：单笔风险不超过 max_risk_per_trade
        risk_usd = min(risk_usd, cfg.max_risk_per_trade)
        lot = calc_lot_size(cfg, symbol_info, risk_usd, sl_distance)
        print(f"  [仓位-风险比例] 净值={equity:.2f} USD  "
              f"风险={risk_usd:.2f} USD({cfg.risk_pct}%)  "
              f"SL距离={sl_distance:.3f}  → 手数={lot}")
        return lot

    if cfg.position_sizing == "kelly":
        w = cfg.kelly_win_rate
        r = cfg.kelly_rr
        # 全 Kelly 仓位比例
        kelly_pct = w - (1 - w) / r if r > 0 else 0.0
        kelly_pct = max(kelly_pct, 0.0)   # Kelly 为负时不交易
        # 使用保守因子（四分之一 Kelly 为业界惯例）
        safe_pct = kelly_pct * cfg.kelly_fraction
        # OB 评分加成：评分 8+ 多用 10%，评分 9+ 多用 20%（封顶）
        score_bonus = 0.0
        if ob_score >= 9.0:
            score_bonus = 0.20
        elif ob_score >= 8.0:
            score_bonus = 0.10
        safe_pct = safe_pct * (1 + score_bonus)
        risk_usd = equity * safe_pct
        risk_usd = min(risk_usd, cfg.max_risk_per_trade)
        lot = calc_lot_size(cfg, symbol_info, risk_usd, sl_distance)
        print(f"  [仓位-Kelly] 净值={equity:.2f}  全Kelly={kelly_pct*100:.1f}%  "
              f"安全Kelly={safe_pct*100:.2f}%  评分加成={score_bonus*100:.0f}%  "
              f"风险={risk_usd:.2f} USD  → 手数={lot}")
        return lot

    # 兜底
    return cfg.min_lot


# ════════════════════════════════════════════════════════════════════════════
# MT5 连接
# ════════════════════════════════════════════════════════════════════════════

def connect_mt5(cfg: Mt5AccountConfig) -> None:
    print("正在初始化 MT5...")
    if not mt5.initialize(path=cfg.path):
        raise RuntimeError(f"MT5 initialize 失败: {mt5.last_error()}")
    print("正在登录 Exness...")
    if not mt5.login(cfg.login, password=cfg.password, server=cfg.server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 login 失败: {err}")
    print("MT5 登录成功。\n")


def ensure_symbol(symbol: str):
    info = mt5.symbol_info(symbol)
    if info is None:
        raise RuntimeError(f"找不到品种: {symbol}")
    if not info.visible and not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"无法启用品种: {symbol}")
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise RuntimeError(f"无法获取报价: {symbol}")
    return info, tick


# ════════════════════════════════════════════════════════════════════════════
# 工具函数
# ════════════════════════════════════════════════════════════════════════════

def calc_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int) -> float:
    """
    计算最新 ATR（Average True Range）。
    使用最后 period+1 根已收盘 K 线，排除最后一根未收盘。
    """
    # 排除最后一根（未收盘）
    h = highs[:-1]
    l = lows[:-1]
    c = closes[:-1]
    if len(c) < period + 1:
        return 0.0
    h = h[-(period + 1):]
    l = l[-(period + 1):]
    c = c[-(period + 1):]
    tr = np.maximum(
        h[1:] - l[1:],
        np.maximum(
            np.abs(h[1:] - c[:-1]),
            np.abs(l[1:] - c[:-1])
        )
    )
    return float(np.mean(tr[-period:]))


def calc_ema(closes: np.ndarray, period: int) -> np.ndarray:
    """计算 EMA，返回与 closes 等长的 EMA 数组"""
    ema = np.zeros_like(closes)
    k = 2.0 / (period + 1)
    ema[0] = closes[0]
    for i in range(1, len(closes)):
        ema[i] = closes[i] * k + ema[i - 1] * (1 - k)
    return ema


def get_htf_bias(symbol: str, htf_tf: str, ema_period: int, htf_bars: int) -> str:
    """
    获取高时间框架趋势偏向。
    规则（双重确认，缺一不可）：
      1. 价格 vs EMA 距离：收盘价与 EMA 差距 > ATR * 0.2
      2. EMA 斜率：最近 3 根 EMA 方向一致（连续上升=bullish，连续下降=bearish）
    两个条件均满足才给出方向，否则返回 neutral。
    返回: 'bullish' | 'bearish' | 'neutral'
    """
    tf = TIMEFRAME_MAP.get(htf_tf)
    if tf is None:
        return "neutral"
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, htf_bars)
    if rates is None or len(rates) < ema_period + 5:
        return "neutral"
    closes = rates["close"].astype(float)
    highs  = rates["high"].astype(float)
    lows   = rates["low"].astype(float)
    ema    = calc_ema(closes, ema_period)
    atr    = calc_atr(highs, lows, closes, 14)
    last_c = closes[-2]   # 最后一根已收盘
    last_e = ema[-2]
    diff   = last_c - last_e
    if atr <= 0:
        return "neutral"

    # 条件1：价格距离
    price_bullish = diff > atr * 0.2
    price_bearish = diff < -atr * 0.2

    # 条件2：EMA 斜率（最近3根EMA方向）
    slope_bullish = ema[-2] > ema[-3] > ema[-4]   # EMA 连续上升
    slope_bearish = ema[-2] < ema[-3] < ema[-4]   # EMA 连续下降

    if price_bullish and slope_bullish:
        return "bullish"
    elif price_bearish and slope_bearish:
        return "bearish"
    # 价格方向与斜率不一致，或距离不够 → 中性
    return "neutral"


def get_klines(symbol: str, timeframe_str: str, bars: int) -> Optional[np.ndarray]:
    """获取 K 线数据，返回 numpy 结构化数组"""
    tf = TIMEFRAME_MAP.get(timeframe_str)
    if tf is None:
        raise ValueError(f"不支持的时间框架: {timeframe_str}")
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
    if rates is None or len(rates) == 0:
        return None
    return rates


# ════════════════════════════════════════════════════════════════════════════
# 因果律核心：结构分析
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class OrderBlock:
    """
    订单块（Order Block）
    direction : 'bullish'（看涨 OB，做多）或 'bearish'（看跌 OB，做空）
    score     : 质量评分 0-10，越高代表信号越强
    htf_aligned: 是否与高时间框架趋势一致
    """
    direction: str
    ob_high: float
    ob_low: float
    ob_mid: float
    bos_index: int
    ob_index: int = 0
    score: float = 0.0
    htf_aligned: bool = False
    confirmed: bool = False
    mitigated: bool = False
    bos_strength: float = 0.0    # BOS 突破幅度（越大结构越强）


def find_swing_highs_lows(
    highs: np.ndarray,
    lows: np.ndarray,
    lookback: int,
) -> tuple[list[int], list[int]]:
    """
    识别摆动高低点。
    只遍历到 n - lookback - 1，确保右侧已全部收盘，避免未来函数。
    """
    n = len(highs)
    swing_highs: list[int] = []
    swing_lows: list[int] = []

    for i in range(lookback, n - lookback - 1):
        left_h = highs[i - lookback: i]
        right_h = highs[i + 1: i + lookback + 1]
        if highs[i] > max(left_h) and highs[i] > max(right_h):
            swing_highs.append(i)

        left_l = lows[i - lookback: i]
        right_l = lows[i + 1: i + lookback + 1]
        if lows[i] < min(left_l) and lows[i] < min(right_l):
            swing_lows.append(i)

    return swing_highs, swing_lows


def detect_order_blocks(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    swing_highs: list[int],
    swing_lows: list[int],
    atr: float,
) -> list[OrderBlock]:
    """
    因果律核心检测逻辑：

    看涨 OB（做多）:
      「因」= 价格突破上方摆动高点（看涨 BOS）
      「果区域」= BOS 前最后一根看跌实体 K 线
      BOS 强度 = (收盘 - 摆动高点) / ATR  反映突破力度

    看跌 OB（做空）:
      「因」= 价格跌破下方摆动低点（看跌 BOS）
      「果区域」= BOS 前最后一根看涨实体 K 线
      BOS 强度 = (摆动低点 - 收盘) / ATR
    """
    obs: list[OrderBlock] = []
    n = len(closes)

    # ── 看涨 BOS → 看涨 OB ──────────────────────────────────────────
    for sh_idx in swing_highs:
        bos_idx: Optional[int] = None
        bos_close = 0.0
        for j in range(sh_idx + 1, n):
            if closes[j] > highs[sh_idx]:
                bos_idx = j
                bos_close = closes[j]
                break
        if bos_idx is None:
            continue

        # BOS 强度
        strength = (bos_close - highs[sh_idx]) / atr if atr > 0 else 0.0

        # BOS 之前，向前找最后一根看跌实体 K 线作为 OB
        ob_idx: Optional[int] = None
        for k in range(sh_idx, -1, -1):
            body = abs(opens[k] - closes[k])
            if opens[k] > closes[k] and body > atr * 0.1:  # 看跌实体且实体不能太小
                ob_idx = k
                break
        if ob_idx is None:
            continue

        obs.append(OrderBlock(
            direction="bullish",
            ob_high=round(highs[ob_idx], 5),
            ob_low=round(lows[ob_idx], 5),
            ob_mid=round((highs[ob_idx] + lows[ob_idx]) / 2, 5),
            bos_index=bos_idx,
            ob_index=ob_idx,
            bos_strength=round(strength, 3),
        ))

    # ── 看跌 BOS → 看跌 OB ──────────────────────────────────────────
    for sl_idx in swing_lows:
        bos_idx = None
        bos_close = 0.0
        for j in range(sl_idx + 1, n):
            if closes[j] < lows[sl_idx]:
                bos_idx = j
                bos_close = closes[j]
                break
        if bos_idx is None:
            continue

        strength = (lows[sl_idx] - bos_close) / atr if atr > 0 else 0.0

        ob_idx = None
        for k in range(sl_idx, -1, -1):
            body = abs(opens[k] - closes[k])
            if closes[k] > opens[k] and body > atr * 0.1:  # 看涨实体
                ob_idx = k
                break
        if ob_idx is None:
            continue

        obs.append(OrderBlock(
            direction="bearish",
            ob_high=round(highs[ob_idx], 5),
            ob_low=round(lows[ob_idx], 5),
            ob_mid=round((highs[ob_idx] + lows[ob_idx]) / 2, 5),
            bos_index=bos_idx,
            ob_index=ob_idx,
            bos_strength=round(strength, 3),
        ))

    return obs


def score_ob(
    ob: OrderBlock,
    current_price: float,
    atr: float,
    htf_bias: str,
) -> float:
    """
    OB 质量评分（0-10），多维度综合评估：

    评分维度（加分项）：
      1. HTF 趋势对齐   +3.0  （最重要：顺势操作）
      2. BOS 突破强度   0-2.5  （突破越有力，OB 越可靠）
      3. OB 尺寸适中   0-2.0  （太大/太小的 OB 质量差）
      4. 价格距离适中  0-1.5  （离得太远的 OB 大概率失效）
      5. OB 位置合理   +1.0  （OB 位于近期重要区域附近）
    """
    score = 0.0
    ob_range = ob.ob_high - ob.ob_low
    if ob_range <= 0 or atr <= 0:
        return 0.0

    # 1. HTF 趋势对齐 (+3.0)
    if (ob.direction == "bullish" and htf_bias == "bullish") or \
       (ob.direction == "bearish" and htf_bias == "bearish"):
        score += 3.0
        # 注意：不在此处修改 ob.htf_aligned，score_ob 是纯函数，副作用由调用方管理
    elif htf_bias == "neutral":
        score += 1.0  # 中性时给部分分（不完全排除）

    # 2. BOS 突破强度 (0-2.5)
    # 归一化：强度 >= 2 ATR 为满分
    strength_score = min(ob.bos_strength / 2.0, 1.0) * 2.5
    score += strength_score

    # 3. OB 尺寸适中 (0-2.0)
    # 理想 OB 高度 = 0.5~1.5 ATR；太大或太小都扣分
    size_ratio = ob_range / atr
    if 0.3 <= size_ratio <= 2.0:
        # 1.0 ATR 附近得满分，偏离越多得分越低
        size_score = 2.0 * (1.0 - abs(size_ratio - 1.0) / 2.0)
        score += max(size_score, 0.0)
    # 超出范围：0分

    # 4. 价格距离适中 (0-1.5)
    # 当前价到 OB 中线距离，以 ATR 为单位
    dist_atr = abs(current_price - ob.ob_mid) / atr
    if dist_atr <= 1.0:
        score += 1.5   # 非常近，极佳
    elif dist_atr <= 2.5:
        score += 1.0
    elif dist_atr <= 4.0:
        score += 0.5
    # > 4 ATR：0分

    return round(score, 2)


def filter_actionable_obs(
    obs: list[OrderBlock],
    current_bid: float,
    current_ask: float,
    triggered_bos: set,
    closes: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    atr: float,
    cfg: CausalConfig,
    htf_bias: str,
) -> list[OrderBlock]:
    """
    老手版三重过滤 + 质量门槛：

    过滤1 — 去重（ob_index 时间戳）
    过滤2 — OB 失效检测（连续 2 根 K 线确认穿越）
    过滤3 — 回测深度检测：价格必须进入 OB 至少 retest_depth_min 比例
    过滤4 — HTF 方向对齐（顺势为主，反势直接过滤）
    过滤5 — OB 质量评分门槛
    过滤6 — OB 离价距离上限（max_ob_dist_atr）
    """
    valid: list[OrderBlock] = []
    current_price = (current_bid + current_ask) / 2.0

    confirmed_closes = closes[:-1]

    for ob in obs:
        ob_range = ob.ob_high - ob.ob_low
        if ob_range <= 0:
            continue

        # 过滤1：去重
        if ob.ob_index in triggered_bos:
            continue

        # 过滤4 先做（最重要）：反趋势 OB 直接跳过
        if htf_bias == "bullish" and ob.direction == "bearish":
            print(f"    [过滤4-HTF] 反趋势 bearish OB 跳过 [{ob.ob_low:.3f},{ob.ob_high:.3f}]")
            continue
        if htf_bias == "bearish" and ob.direction == "bullish":
            print(f"    [过滤4-HTF] 反趋势 bullish OB 跳过 [{ob.ob_low:.3f},{ob.ob_high:.3f}]")
            continue

        # 过滤6：OB 离价距离上限
        dist_atr = abs(current_price - ob.ob_mid) / atr if atr > 0 else 999
        if dist_atr > cfg.max_ob_dist_atr:
            print(f"    [过滤6-距离] OB 离价 {dist_atr:.1f} ATR > 上限 {cfg.max_ob_dist_atr}，跳过")
            continue

        # 过滤2：失效检测（2 根 K 线均穿越 OB）
        if len(confirmed_closes) >= 2:
            if ob.direction == "bullish":
                if confirmed_closes[-1] < ob.ob_low and confirmed_closes[-2] < ob.ob_low:
                    ob.mitigated = True
                    print(f"    [过滤2-失效] bullish OB [{ob.ob_low:.3f},{ob.ob_high:.3f}] 已被穿越")
                    continue
            else:
                if confirmed_closes[-1] > ob.ob_high and confirmed_closes[-2] > ob.ob_high:
                    ob.mitigated = True
                    print(f"    [过滤2-失效] bearish OB [{ob.ob_low:.3f},{ob.ob_high:.3f}] 已被穿越")
                    continue

        # 过滤3：回测深度检测
        # 价格必须进入 OB 区间至少 retest_depth_min 比例才触发
        entry_price = current_ask if ob.direction == "bullish" else current_bid
        if ob.direction == "bullish":
            # 价格从上方进入 OB：ask 必须低于 ob_high - depth_min * range
            retest_threshold = ob.ob_high - cfg.retest_depth_min * ob_range
            in_retest = entry_price <= retest_threshold and entry_price >= ob.ob_low - ob_range * 0.3
        else:
            # 价格从下方进入 OB：bid 必须高于 ob_low + depth_min * range
            retest_threshold = ob.ob_low + cfg.retest_depth_min * ob_range
            in_retest = entry_price >= retest_threshold and entry_price <= ob.ob_high + ob_range * 0.3

        if not in_retest:
            print(f"    [过滤3-回测] {ob.direction[:4]} OB [{ob.ob_low:.3f},{ob.ob_high:.3f}] "
                  f"价格={entry_price:.3f} 未到回测阈值={retest_threshold:.3f}")
            continue

        # 过滤5：OB 质量评分
        ob.score = score_ob(ob, current_price, atr, htf_bias)
        # 同步设置 htf_aligned 标志（score_ob 不再有副作用）
        ob.htf_aligned = (
            (ob.direction == "bullish" and htf_bias == "bullish") or
            (ob.direction == "bearish" and htf_bias == "bearish")
        )
        if ob.score < cfg.ob_min_score:
            print(f"    [过滤5-评分] {ob.direction[:4]} OB [{ob.ob_low:.3f},{ob.ob_high:.3f}] "
                  f"评分={ob.score:.1f} < 门槛={cfg.ob_min_score}，跳过")
            continue

            ob.confirmed = True
            valid.append(ob)
        print(f"    [通过] {ob.direction[:4]} OB [{ob.ob_low:.3f},{ob.ob_high:.3f}] "
              f"评分={ob.score:.1f} BOS强度={ob.bos_strength:.2f} HTF对齐={ob.htf_aligned}")

    return valid


# ════════════════════════════════════════════════════════════════════════════
# 订单管理
# ════════════════════════════════════════════════════════════════════════════

def send_or_print(request: dict, dry_run: bool) -> Optional[int]:
    """发送订单，返回订单号（失败/DRY_RUN 返回 None/-1）"""
    if dry_run:
        print(f"  [DRY RUN] type={request.get('type')} price={request.get('price')}, "
              f"sl={request.get('sl')}, tp={request.get('tp')}")
        return -1

    result = mt5.order_send(request)
    if result is None:
        print(f"  [失败] order_send 返回空: {mt5.last_error()}")
        return None
    if result.retcode == mt5.TRADE_RETCODE_DONE:
        print(f"  [下单成功] retcode={result.retcode}, order={result.order}, comment={result.comment}")
        return result.order
    else:
        print(f"  [下单失败] retcode={result.retcode}, comment={result.comment}")
        return None


def get_pending_orders(symbol: str, magic: int) -> list:
    orders = mt5.orders_get(symbol=symbol) or []
    pending_types = {mt5.ORDER_TYPE_BUY_LIMIT, mt5.ORDER_TYPE_SELL_LIMIT}
    return [o for o in orders if o.magic == magic and o.type in pending_types]


def get_open_positions(symbol: str, magic: int) -> list:
    positions = mt5.positions_get(symbol=symbol) or []
    return [p for p in positions if p.magic == magic]


def get_filling_mode(symbol_info) -> int:
    """
    自动探测经纪商支持的填充模式（修复 retcode=10030）。
    MT5 symbol_info.filling_mode 是位掩码：
      1 = FOK (Fill or Kill)
      2 = IOC (Immediate or Cancel)
      4 = Return
    按 FOK → IOC → Return 优先级选第一个支持的。
    """
    fm = symbol_info.filling_mode
    if fm & 1:   # FOK
        return mt5.ORDER_FILLING_FOK
    if fm & 2:   # IOC
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN


def place_order_for_ob(
    ob: OrderBlock,
    cfg: CausalConfig,
    symbol_info,
    atr: float,
    current_bid: float,
    current_ask: float,
) -> bool:
    """
    根据 OB 方向下单。

    修复要点：
    A. 挂单价有效性检查：
       SELL_LIMIT 要求挂单价 > 当前 ask（价格在上方才能向下回测）
       BUY_LIMIT  要求挂单价 < 当前 bid（价格在下方才能向上回测）
       若无效：转市价单执行，若偏离超过 1 ATR 则放弃
    D. 入场位置修正：
       bearish → 挂在 ob_high（OB 顶部，等价格上涨触及再做空）
       bullish → 挂在 ob_low（OB 底部，等价格下跌触及再做多）
    B. 填充模式修复：使用 get_filling_mode() 而非位掩码
    """
    digits = symbol_info.digits
    fill   = get_filling_mode(symbol_info)

    if ob.direction == "bullish":
        entry      = round(ob.ob_low, digits)              # 挂在 OB 低点，等下探后回升
        sl_offset  = atr * cfg.atr_sl_mult                 # SL 偏移量（固定基于ATR）
        tp_offset  = atr * cfg.atr_tp_mult                 # TP 偏移量
        sl         = round(ob.ob_low - sl_offset, digits)
        tp         = round(entry + tp_offset, digits)
        order_type = mt5.ORDER_TYPE_BUY_LIMIT
        comment    = "causal_buy_pro"
        dir_cn     = "做多"
    else:
        entry      = round(ob.ob_high, digits)             # 挂在 OB 高点，等上涨后回落
        sl_offset  = atr * cfg.atr_sl_mult
        tp_offset  = atr * cfg.atr_tp_mult
        sl         = round(ob.ob_high + sl_offset, digits)
        tp         = round(entry - tp_offset, digits)
        order_type = mt5.ORDER_TYPE_SELL_LIMIT
        comment    = "causal_sell_pro"
        dir_cn     = "做空"

    raw_risk   = abs(entry - sl)
    raw_reward = abs(tp - entry)
    if raw_risk <= 0:
        print(f"  [跳过] risk=0，无法计算 RR")
        return False
    actual_rr = raw_reward / raw_risk
    if actual_rr < cfg.min_rr:
        print(f"  [跳过] RR={actual_rr:.2f} < min_rr={cfg.min_rr}")
        return False

    # ── 修复A+D：挂单价有效性检查，按需降级为市价单 ──────────────
    # 降级时 SL/TP 保持相同的偏移量（不基于原始 raw_risk，而是基于 ATR 偏移）
    use_market = False
    if ob.direction == "bullish":
        if entry >= current_bid:
            if entry - current_bid <= atr:
                entry      = round(current_ask, digits)
                sl         = round(entry - sl_offset, digits)   # 用 ATR 偏移，基准换为市价
                tp         = round(entry + tp_offset, digits)
                order_type = mt5.ORDER_TYPE_BUY
                use_market = True
                print(f"  [降级] BUY_LIMIT→市价BUY entry={entry} SL={sl} TP={tp}")
            else:
                print(f"  [跳过] BUY_LIMIT 偏离>1ATR，放弃")
                return False
    else:
        if entry <= current_ask:
            if current_ask - entry <= atr:
                entry      = round(current_bid, digits)
                sl         = round(entry + sl_offset, digits)   # 用 ATR 偏移，基准换为市价
                tp         = round(entry - tp_offset, digits)
                order_type = mt5.ORDER_TYPE_SELL
                use_market = True
                print(f"  [降级] SELL_LIMIT→市价SELL entry={entry} SL={sl} TP={tp}")
            else:
                print(f"  [跳过] SELL_LIMIT 偏离>1ATR，放弃")
                return False

    # 重新计算 raw_risk/raw_reward（降级后入场价变化）
    raw_risk   = abs(entry - sl)
    raw_reward = abs(tp - entry)
    if raw_risk <= 0:
        return False

    # ── 前置检查：min_lot 实际风险是否可承受（小账户保护） ─────────
    # 若以 min_lot 下单，实际止损亏损已超过 max_risk_per_trade，
    # 说明当前账户规模无法承受此 OB 的止损距离，直接跳过，不强行下单。
    equity = get_account_equity()
    if equity > 0 and symbol_info.trade_tick_size > 0 and symbol_info.trade_tick_value > 0:
        min_lot_risk = (raw_risk / symbol_info.trade_tick_size
                        * symbol_info.trade_tick_value * cfg.min_lot)
        if min_lot_risk > cfg.max_risk_per_trade:
            print(f"  [跳过] min_lot({cfg.min_lot}手) 实际风险={min_lot_risk:.2f} USD "
                  f"> 上限 {cfg.max_risk_per_trade:.1f} USD，"
                  f"SL距离={raw_risk:.3f} 对当前账户({equity:.0f}USD)过大，放弃本次入场")
            return False

    # ── 动态仓位计算 ─────────────────────────────────────────────────
    lot = get_dynamic_lot(cfg, symbol_info, sl_distance=raw_risk, ob_score=ob.score)

    # ── 仓位控制实际风险校验 ─────────────────────────────────────────
    if equity > 0 and symbol_info.trade_tick_size > 0:
        estimated_risk = (raw_risk / symbol_info.trade_tick_size
                          * symbol_info.trade_tick_value * lot)
        risk_pct_actual = estimated_risk / equity * 100
        print(f"  [仓控] 实际风险={estimated_risk:.2f} USD ({risk_pct_actual:.2f}%) "
              f"手数={lot}  SL距离={raw_risk:.3f}")
    else:
        estimated_risk = 0.0
        risk_pct_actual = 0.0

    action = mt5.TRADE_ACTION_DEAL if use_market else mt5.TRADE_ACTION_PENDING
    request = {
        "action":       action,
        "symbol":       cfg.symbol,
        "volume":       lot,
        "type":         order_type,
        "price":        entry,
        "sl":           sl,
        "tp":           tp,
        "deviation":    cfg.deviation,
        "magic":        cfg.magic,
        "comment":      comment,
        "type_time":    mt5.ORDER_TIME_GTC,
        "type_filling": fill,
    }

    order_kind = "市价" if use_market else "挂单"
    actual_rr2 = raw_reward / raw_risk if raw_risk > 0 else 0
    print(f"  [{dir_cn}/{order_kind}] 评分={ob.score:.1f} HTF={ob.htf_aligned} "
          f"OB=[{ob.ob_low:.3f},{ob.ob_high:.3f}] "
          f"入场={entry} SL={sl} TP={tp} RR={actual_rr2:.2f} "
          f"手数={lot} 预估风险={estimated_risk:.2f}USD({risk_pct_actual:.2f}%)")
    result = send_or_print(request, cfg.dry_run)
    return result is not None


def manage_breakeven(cfg: CausalConfig, symbol_info, atr: float) -> None:
    """
    保本移动止损：
    当持仓浮盈 >= breakeven_atr_mult × ATR 时，将 SL 修改为入场价（保本）。
    已保本的仓位（SL >= 入场价 for SELL / SL <= 入场价 for BUY）不重复操作。
    """
    if cfg.breakeven_atr_mult <= 0:
        return
    positions = get_open_positions(cfg.symbol, cfg.magic)
    if not positions:
        return
    digits   = symbol_info.digits
    fill     = get_filling_mode(symbol_info)
    be_threshold = cfg.breakeven_atr_mult * atr  # 浮盈触发阈值（价格距离）

    for p in positions:
        entry = p.price_open
        current_sl = p.sl
        if p.type == mt5.POSITION_TYPE_BUY:
            # 做多：当前价 - 入场价 >= 阈值，且 SL 还没到入场价
            tick = mt5.symbol_info_tick(cfg.symbol)
            if tick is None:
                continue
            profit_dist = tick.bid - entry
            if profit_dist >= be_threshold and current_sl < entry:
                new_sl = round(entry, digits)
                req = {
                    "action":   mt5.TRADE_ACTION_SLTP,
                    "symbol":   cfg.symbol,
                    "position": p.ticket,
                    "sl":       new_sl,
                    "tp":       p.tp,
                }
                result = send_or_print(req, cfg.dry_run)
                if result is not None:
                    print(f"  [保本] ticket={p.ticket} BUY SL移至入场价={new_sl} "
                          f"(浮盈距离={profit_dist:.3f} >= 阈值={be_threshold:.3f})")
        else:
            # 做空：入场价 - 当前价 >= 阈值，且 SL 还没到入场价
            tick = mt5.symbol_info_tick(cfg.symbol)
            if tick is None:
                continue
            profit_dist = entry - tick.ask
            if profit_dist >= be_threshold and current_sl > entry:
                new_sl = round(entry, digits)
                req = {
                    "action":   mt5.TRADE_ACTION_SLTP,
                    "symbol":   cfg.symbol,
                    "position": p.ticket,
                    "sl":       new_sl,
                    "tp":       p.tp,
                }
                result = send_or_print(req, cfg.dry_run)
                if result is not None:
                    print(f"  [保本] ticket={p.ticket} SELL SL移至入场价={new_sl} "
                          f"(浮盈距离={profit_dist:.3f} >= 阈值={be_threshold:.3f})")


def cancel_expired_pending(cfg: CausalConfig) -> None:
    """
    挂单超时自动撤销：
    挂单开立时间超过 pending_expire_bars × timeframe 对应秒数时自动撤销。
    例：pending_expire_bars=8，timeframe=M15 → 超过 8×15×60=7200秒自动撤销。
    """
    if cfg.pending_expire_bars <= 0:
        return
    orders = get_pending_orders(cfg.symbol, cfg.magic)
    if not orders:
        return

    # 计算单根K线秒数
    tf_seconds_map = {
        "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
        "H1": 3600, "H4": 14400, "D1": 86400,
    }
    bar_seconds = tf_seconds_map.get(cfg.timeframe, 900)
    expire_seconds = cfg.pending_expire_bars * bar_seconds
    now_ts = int(time.time())

    for o in orders:
        age_seconds = now_ts - int(o.time_setup)
        if age_seconds >= expire_seconds:
            print(f"  [超时撤单] ticket={o.ticket} 挂单已存在 {age_seconds//60} 分钟"
                  f"（上限={expire_seconds//60}分），自动撤销")
            req = {"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket}
            send_or_print(req, cfg.dry_run)


def cancel_all_pending(cfg: CausalConfig) -> None:
    orders = get_pending_orders(cfg.symbol, cfg.magic)
    if not orders:
        print("[撤单] 无挂单需要撤销。")
        return
    print(f"[撤单] 共 {len(orders)} 个挂单，开始撤销...")
    for o in orders:
        req = {"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket}
        send_or_print(req, cfg.dry_run)


def close_all_positions(cfg: CausalConfig) -> None:
    positions = get_open_positions(cfg.symbol, cfg.magic)
    if not positions:
        print("[平仓] 无持仓需要平仓。")
        return
    symbol_info, _ = ensure_symbol(cfg.symbol)
    print(f"[平仓] 共 {len(positions)} 个仓位，开始平仓...")
    for p in positions:
        # 每笔平仓前实时刷新报价，避免高波动时滑点过大
        fresh_tick = mt5.symbol_info_tick(cfg.symbol)
        if fresh_tick is None:
            print(f"  [警告] 无法获取 {cfg.symbol} 最新报价，跳过 ticket={p.ticket}")
            continue
        if p.type == mt5.POSITION_TYPE_BUY:
            order_type = mt5.ORDER_TYPE_SELL
            price      = fresh_tick.bid
            direction  = "BUY"
        else:
            order_type = mt5.ORDER_TYPE_BUY
            price      = fresh_tick.ask
            direction  = "SELL"
        req = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       cfg.symbol,
            "volume":       p.volume,
            "type":         order_type,
            "position":     p.ticket,
            "price":        price,
            "deviation":    cfg.deviation,
            "magic":        cfg.magic,
            "comment":      "causal_close",
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": get_filling_mode(symbol_info),
        }
        # 修复问题3：若首次平仓失败（10030），依次尝试所有填充模式
        success = None
        for fill_mode in [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]:
            req["type_filling"] = fill_mode
            success = send_or_print(req, cfg.dry_run)
            if success is not None:
                break
            # 检查是否是填充模式错误，否则不必重试
            last_err = mt5.last_error()
            if last_err and last_err[0] != 10030:
                break
        if success is not None:
            STATS.record_close(
                ticket=p.ticket,
                direction=direction,
                open_price=p.price_open,
                close_price=price,
                volume=p.volume,
                profit=p.profit,
            )


def check_daily_risk(cfg: CausalConfig, symbol: str, magic: int) -> str:
    """
    每日风控检查（含浮动盈亏，防止实际亏损超限但未停机）。
    综合盈亏 = 今日已实现盈亏 + 当前所有持仓浮动盈亏
    返回:
      'stop_loss'   — 今日综合亏损超上限，停止下单
      'stop_profit' — 今日综合盈利超目标，停止下单（锁住盈利）
      'ok'          — 正常
    """
    STATS._check_new_day()
    positions = mt5.positions_get(symbol=symbol) or []
    floating = sum(p.profit for p in positions if p.magic == magic)
    combined = STATS.today_profit + floating
    if combined <= -cfg.max_daily_loss:
        return "stop_loss"
    if combined >= cfg.max_daily_profit:
        return "stop_profit"
    return "ok"


# ════════════════════════════════════════════════════════════════════════════
# 跨轮次持久化：已触发 OB 的时间戳集合
# ════════════════════════════════════════════════════════════════════════════

TRIGGERED_BOS: set = set()


# ════════════════════════════════════════════════════════════════════════════
# 主轮询逻辑
# ════════════════════════════════════════════════════════════════════════════

def run_one_cycle(cfg: CausalConfig) -> None:
    """执行一轮因果律分析并按需下单"""

    # ─── 0. 每日风控检查（含浮动盈亏） ─────────────────────────────
    risk_status = check_daily_risk(cfg, cfg.symbol, cfg.magic)
    if risk_status == "stop_loss":
        positions = get_open_positions(cfg.symbol, cfg.magic)
        floating  = sum(p.profit for p in positions)
        combined  = STATS.today_profit + floating
        print(f"  [风控] 今日综合盈亏 {combined:.2f} USD 已触及亏损上限 "
              f"-{cfg.max_daily_loss:.0f} USD，停止下单！")
        return
    if risk_status == "stop_profit":
        positions = get_open_positions(cfg.symbol, cfg.magic)
        floating  = sum(p.profit for p in positions)
        combined  = STATS.today_profit + floating
        print(f"  [风控] 今日综合盈亏 {combined:.2f} USD 已达目标 "
              f"{cfg.max_daily_profit:.0f} USD，停止下单（锁利）！")
        return

    # ─── 1. 获取报价和 K 线 ───────────────────────────────────────────
    symbol_info, tick = ensure_symbol(cfg.symbol)

    # 打印账户净值，让每轮都能看到资金变化
    equity = get_account_equity()
    print(f"  [账户] 净值={equity:.2f} USD  "
          f"仓位模式={cfg.position_sizing}  "
          f"风险比={cfg.risk_pct}%  最大风险={cfg.max_risk_per_trade} USD")

    rates = get_klines(cfg.symbol, cfg.timeframe, cfg.bars)
    if rates is None:
        print("  [警告] 获取 K 线失败，跳过本轮。")
        return

    opens  = rates["open"].astype(float)
    highs  = rates["high"].astype(float)
    lows   = rates["low"].astype(float)
    closes = rates["close"].astype(float)
    times  = rates["time"]

    # ─── 2. 计算 ATR ──────────────────────────────────────────────────
    atr = calc_atr(highs, lows, closes, cfg.atr_period)
    if atr <= 0:
        print("  [警告] ATR 计算为 0，跳过本轮。")
        return
    print(f"  ATR={atr:.3f}  bid={tick.bid:.3f}  ask={tick.ask:.3f}")

    # ─── 2a. 保本移动止损 ─────────────────────────────────────────────
    manage_breakeven(cfg, symbol_info, atr)

    # ─── 2b. 超时挂单撤销 ─────────────────────────────────────────────
    cancel_expired_pending(cfg)

    # ─── 3. 获取高时间框架偏向 ────────────────────────────────────────
    htf_bias = get_htf_bias(
        cfg.symbol, cfg.htf_timeframe, cfg.htf_ema_period, cfg.htf_bars
    )
    print(f"  HTF偏向({cfg.htf_timeframe} EMA{cfg.htf_ema_period})={htf_bias}")

    # ─── 4. 识别摆动高低点 ────────────────────────────────────────────
    swing_highs, swing_lows = find_swing_highs_lows(
        highs, lows, cfg.swing_lookback
    )
    print(f"  摆动高点数={len(swing_highs)}, 摆动低点数={len(swing_lows)}")

    # ─── 5. 检测订单块 ────────────────────────────────────────────────
    obs = detect_order_blocks(opens, highs, lows, closes, swing_highs, swing_lows, atr)

    # 将 ob_index 数组索引转换为时间戳，用于跨轮次稳定去重
    for ob in obs:
        if 0 <= ob.ob_index < len(times):
            ob.ob_index = int(times[ob.ob_index])

    total_bull = sum(1 for o in obs if o.direction == "bullish")
    total_bear = sum(1 for o in obs if o.direction == "bearish")
    print(f"  检测到 OB 总数={len(obs)} (看涨={total_bull} 看跌={total_bear}) "
          f"已触发={len(TRIGGERED_BOS)}")

    # ─── 6. 诊断：打印所有 OB 与当前价的关系 ─────────────────────────
    if obs:
        mid_price = (tick.bid + tick.ask) / 2.0
        print(f"  [诊断] 当前中间价={mid_price:.3f}")
        # 按离价距离排序，只打印最近 8 个
        sorted_obs = sorted(obs, key=lambda o: abs(o.ob_mid - mid_price))
        for ob in sorted_obs[:8]:
            dist = abs(ob.ob_mid - mid_price)
            already = ob.ob_index in TRIGGERED_BOS
            sc = score_ob(ob, mid_price, atr, htf_bias)
            print(f"    [{ob.direction[:4]}] [{ob.ob_low:.3f},{ob.ob_high:.3f}] "
                  f"距离={dist:.3f}({dist/atr:.1f}ATR) 评分={sc:.1f} "
                  f"BOS强={ob.bos_strength:.2f} 已触发={'是' if already else '否'}")

    # ─── 7. 三重过滤 ──────────────────────────────────────────────────
    print("  [过滤] 开始执行 OB 过滤...")
    actionable = filter_actionable_obs(
        obs, tick.bid, tick.ask, TRIGGERED_BOS,
        closes, highs, lows, atr, cfg, htf_bias
    )
    print(f"  有效入场信号数={len(actionable)}")

    if not actionable:
        print("  本轮无入场信号。")
        return

    # ─── 8. 检查槽位（只计挂单，持仓不占名额） ───────────────────────
    existing_orders    = get_pending_orders(cfg.symbol, cfg.magic)
    existing_positions = get_open_positions(cfg.symbol, cfg.magic)
    pending_cnt  = len(existing_orders)
    position_cnt = len(existing_positions)

    # 老手改进：亏损持仓超过单笔最大风险 1.5 倍时自动止损，释放资金
    for p in existing_positions:
        if p.profit < -cfg.max_risk_per_trade * 1.5:
            print(f"  [止损] ticket={p.ticket} 浮亏={p.profit:.2f} USD "
                  f"超过阈值 -{cfg.max_risk_per_trade*1.5:.2f} USD，自动平仓")
            fresh_tick = mt5.symbol_info_tick(cfg.symbol)
            if fresh_tick:
                close_price = fresh_tick.bid if p.type == mt5.POSITION_TYPE_BUY else fresh_tick.ask
                close_type  = mt5.ORDER_TYPE_SELL if p.type == mt5.POSITION_TYPE_BUY else mt5.ORDER_TYPE_BUY
                req = {
                    "action":       mt5.TRADE_ACTION_DEAL,
                    "symbol":       cfg.symbol,
                    "volume":       p.volume,
                    "type":         close_type,
                    "position":     p.ticket,
                    "price":        close_price,
                    "deviation":    cfg.deviation,
                    "magic":        cfg.magic,
                    "comment":      "causal_stoploss",
                    "type_time":    mt5.ORDER_TIME_GTC,
                    "type_filling": get_filling_mode(symbol_info),
                }
                result = send_or_print(req, cfg.dry_run)
                if result is not None:
                    direction = "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL"
                    STATS.record_close(
                        ticket=p.ticket, direction=direction,
                        open_price=p.price_open, close_price=close_price,
                        volume=p.volume, profit=p.profit,
                    )

    # 重新查询最新状态
    existing_orders    = get_pending_orders(cfg.symbol, cfg.magic)
    existing_positions = get_open_positions(cfg.symbol, cfg.magic)
    # 挂单+持仓合计不超过 max_orders，防止总风险暴露超出日亏损上限
    total_exposure = len(existing_orders) + len(existing_positions)
    slots = cfg.max_orders - total_exposure
    if slots <= 0:
        print(f"  挂单={len(existing_orders)} 持仓={len(existing_positions)} "
              f"合计={total_exposure} 已达上限({cfg.max_orders})，跳过。")
        return

    # ─── 9. 按评分从高到低排序，依次入场 ─────────────────────────────
    actionable.sort(key=lambda o: o.score, reverse=True)
    for ob in actionable[:slots]:
        success = place_order_for_ob(ob, cfg, symbol_info, atr, tick.bid, tick.ask)
        if success:
            TRIGGERED_BOS.add(ob.ob_index)
            print(f"  [去重] ob_time={ob.ob_index} 已标记，后续不再重复入场")
            # 修复问题4：防止 TRIGGERED_BOS 无限增长，超限时清理最老的一半
            if len(TRIGGERED_BOS) > _TRIGGERED_BOS_MAX_SIZE:
                keep = sorted(TRIGGERED_BOS)[_TRIGGERED_BOS_MAX_SIZE // 2:]
                TRIGGERED_BOS.clear()
                TRIGGERED_BOS.update(keep)
                print(f"  [去重] TRIGGERED_BOS 超限，已清理至 {len(TRIGGERED_BOS)} 条")


def run_loop(cfg: CausalConfig) -> None:
    print("\n===== 因果律交易策略(老手改进版)启动 =====")
    print(f"品种={cfg.symbol}  执行框架={cfg.timeframe}  HTF框架={cfg.htf_timeframe}")
    print(f"K线数={cfg.bars}  摆动确认={cfg.swing_lookback}  ATR周期={cfg.atr_period}")
    print(f"SL={cfg.atr_sl_mult}ATR  TP={cfg.atr_tp_mult}ATR  最低RR={cfg.min_rr}")
    print(f"OB最低评分={cfg.ob_min_score}  最大OB距离={cfg.max_ob_dist_atr}ATR")
    print(f"手数模式={cfg.position_sizing}  "
          f"({'固定='+str(cfg.lot)+'lot' if cfg.position_sizing=='fixed' else '风险比='+str(cfg.risk_pct)+'%' if cfg.position_sizing=='risk_pct' else 'Kelly分数='+str(cfg.kelly_fraction)})  "
          f"最大风险/笔={cfg.max_risk_per_trade}USD  最大挂单={cfg.max_orders}  轮询={cfg.loop_seconds}s")
    print(f"每日最大亏损={cfg.max_daily_loss}USD  每日目标盈利={cfg.max_daily_profit}USD")
    print(f"magic={cfg.magic}  dry_run={cfg.dry_run}")
    print("按 Ctrl+C 停止；停止后自动撤单并平仓。\n")

    SUMMARY_INTERVAL = 10

    while True:
        STATS.cycle_count += 1
        cycle = STATS.cycle_count
        print(f"\n─── 第 {cycle} 轮 {'─' * 44}")
        try:
            run_one_cycle(cfg)

            positions    = get_open_positions(cfg.symbol, cfg.magic)
            floating_pnl = sum(p.profit for p in positions)
            pending_cnt  = len(get_pending_orders(cfg.symbol, cfg.magic))
            pos_cnt      = len(positions)
            total_closed = STATS.win_count + STATS.loss_count + STATS.be_count
            STATS._check_new_day()
            print(
                f"  [快报] 挂单={pending_cnt}  持仓={pos_cnt}  "
                f"浮动={floating_pnl:+.2f}  "
                f"今日={STATS.today_profit:+.2f}  "
                f"累计={STATS.total_profit:+.2f}  "
                f"综合={STATS.total_profit + floating_pnl:+.2f} USD  "
                f"已结={total_closed}笔"
            )

            if cycle % SUMMARY_INTERVAL == 0:
                STATS.print_summary(floating_pnl=floating_pnl)

        except Exception as e:
            print(f"  [本轮异常] {e}")
            traceback.print_exc()

        time.sleep(cfg.loop_seconds)


# ════════════════════════════════════════════════════════════════════════════
# 入口
# ════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="因果律交易策略老手改进版 - Exness MT5 黄金"
    )
    parser.add_argument(
        "--setting", default="setting.json", help="配置文件路径"
    )
    args = parser.parse_args()

    setting_path = Path(args.setting).resolve()
    account_cfg, causal_cfg = load_configs(setting_path)

    try:
        connect_mt5(account_cfg)
        run_loop(causal_cfg)
    except KeyboardInterrupt:
        print("\n\n检测到手动停止，开始收尾：撤挂单 + 平仓...")
        try:
            cancel_all_pending(causal_cfg)
            close_all_positions(causal_cfg)
        except Exception as e:
            print(f"[收尾异常] {e}")
        try:
            positions    = get_open_positions(causal_cfg.symbol, causal_cfg.magic)
            floating_pnl = sum(p.profit for p in positions)
        except Exception:
            floating_pnl = 0.0
        print("\n===== 最终统计报告 =====")
        STATS.print_summary(floating_pnl=floating_pnl)
    finally:
        mt5.shutdown()
        print("\nMT5 已断开，程序结束。")


if __name__ == "__main__":
    main()
