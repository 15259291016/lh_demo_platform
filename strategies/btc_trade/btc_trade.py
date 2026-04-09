#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
btc_trade.py -- BTC 波动捕手策略
H4大方向 + H1突破信号，两档止盈 + 移动止损追踪
配置节: setting.json -> EXNESS_BTC
用法: python btc_trade.py --setting setting.json
"""
import argparse, json, time, traceback
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path
from typing import Optional
import MetaTrader5 as mt5
import numpy as np

@dataclass
class BtcConfig:
    symbol: str = "BTCUSDm"
    timeframe: str = "H1"
    htf_timeframe: str = "H4"
    bars: int = 200
    ema_fast: int = 13
    ema_slow: int = 34
    htf_ema_fast: int = 21
    htf_ema_slow: int = 55
    rsi_period: int = 14
    rsi_ob: float = 75.0
    rsi_os: float = 25.0
    atr_period: int = 14
    breakout_bars: int = 8
    risk_pct: float = 2.0
    sl_atr_mult: float = 1.5
    tp1_atr_mult: float = 2.0
    tp2_atr_mult: float = 4.0
    mid_tp_atr_mult: float = 3.0
    mid_tp_close_ratio: float = 0.2
    trail_atr_mult: float = 1.5
    min_lot: float = 0.01
    max_lot: float = 1.0
    max_risk_per_trade: float = 50.0
    momentum_win_streak: int = 2
    momentum_mult: float = 1.3
    max_momentum_mult: float = 2.0
    lot_boost_mult: float = 1.8
    max_daily_loss: float = 60.0
    max_daily_profit: float = 150.0
    daily_loss_limit_mode: str = "fixed_usd"      # fixed_usd | equity_pct
    daily_loss_limit_pct: float = 10.0
    daily_profit_target_mode: str = "fixed_usd"   # fixed_usd | equity_pct
    daily_profit_target_pct: float = 20.0
    max_daily_trades: int = 6
    deviation: int = 50
    magic: int = 20260329
    loop_seconds: float = 30.0
    fast_seconds: float = 5.0
    htf_cache_seconds: int = 300
    min_entry_score: int = 2
    dry_run: bool = True
    # ── 加仓参数 ──────────────────────────────────────────
    max_add_times: int = 2          # 最多加仓次数
    add_trigger_atr: float = 1.0    # 盈利达到N×ATR时触发加仓
    add_lot_ratio: float = 0.5      # 加仓手数 = 首仓手数 × 此比例
    max_total_lots: float = 0.15    # 同品种所有持仓总手数上限

TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}

@dataclass
class BtcStat:
    total_profit: float = 0.0
    today_profit: float = 0.0
    today_date: date = field(default_factory=date.today)
    today_trades: int = 0
    win_streak: int = 0
    loss_streak: int = 0
    win_count: int = 0
    loss_count: int = 0
    cycle_count: int = 0
    current_mult: float = 1.0

    def check_new_day(self):
        today = date.today()
        if today != self.today_date:
            self.today_date = today
            self.today_profit = 0.0
            self.today_trades = 0

    def record(self, profit, cfg):
        self.check_new_day()
        self.total_profit = round(self.total_profit + profit, 2)
        self.today_profit = round(self.today_profit + profit, 2)
        self.today_trades += 1
        if profit > 0.01:
            self.win_count += 1; self.win_streak += 1; self.loss_streak = 0
            if self.win_streak >= cfg.momentum_win_streak:
                self.current_mult = min(self.current_mult * cfg.momentum_mult, cfg.max_momentum_mult)
        else:
            self.loss_count += 1; self.loss_streak += 1; self.win_streak = 0
            if self.loss_streak >= 2:
                self.current_mult = 1.0
        total = self.win_count + self.loss_count
        wr = self.win_count / total * 100 if total else 0
        sign = "+" if profit >= 0 else ""
        print(f"  [结果] {sign}{profit:.2f} USD  今日={self.today_profit:+.2f}  累计={self.total_profit:+.2f}  胜率={wr:.0f}%")

    def print_summary(self):
        total = self.win_count + self.loss_count
        wr = self.win_count / total * 100 if total else 0
        print("\n" + "="*55)
        print("  BTC 波动捕手策略 - 统计")
        print(f"  今日盈亏={self.today_profit:+.2f}  累计={self.total_profit:+.2f}  胜率={wr:.1f}%")
        print(f"  交易={self.win_count+self.loss_count}  倍数={self.current_mult:.1f}x")
        print("="*55 + "\n")

STAT = BtcStat()

def load_config(setting_path):
    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    exness = data.get("EXNESS", {})
    raw = data.get("EXNESS_BTC", {})
    login = int(exness.get("login", 0))
    password = str(exness.get("password", ""))
    server = str(exness.get("server", ""))
    path = str(exness.get("path", ""))
    cfg = BtcConfig(
        symbol=str(raw.get("symbol", "BTCUSDm")),
        timeframe=str(raw.get("timeframe", "H1")),
        htf_timeframe=str(raw.get("htf_timeframe", "H4")),
        bars=int(raw.get("bars", 200)),
        ema_fast=int(raw.get("ema_fast", 13)),
        ema_slow=int(raw.get("ema_slow", 34)),
        htf_ema_fast=int(raw.get("htf_ema_fast", 21)),
        htf_ema_slow=int(raw.get("htf_ema_slow", 55)),
        rsi_period=int(raw.get("rsi_period", 14)),
        rsi_ob=float(raw.get("rsi_ob", 75.0)),
        rsi_os=float(raw.get("rsi_os", 25.0)),
        atr_period=int(raw.get("atr_period", 14)),
        breakout_bars=int(raw.get("breakout_bars", 8)),
        risk_pct=float(raw.get("risk_pct", 2.0)),
        sl_atr_mult=float(raw.get("sl_atr_mult", 1.5)),
        tp1_atr_mult=float(raw.get("tp1_atr_mult", 2.0)),
        tp2_atr_mult=float(raw.get("tp2_atr_mult", 4.0)),
        mid_tp_atr_mult=float(raw.get("mid_tp_atr_mult", 3.0)),
        mid_tp_close_ratio=float(raw.get("mid_tp_close_ratio", 0.2)),
        trail_atr_mult=float(raw.get("trail_atr_mult", 1.5)),
        min_lot=float(raw.get("min_lot", 0.01)),
        max_lot=float(raw.get("max_lot", 1.0)),
        max_risk_per_trade=float(raw.get("max_risk_per_trade", 50.0)),
        momentum_win_streak=int(raw.get("momentum_win_streak", 2)),
        momentum_mult=float(raw.get("momentum_mult", 1.3)),
        max_momentum_mult=float(raw.get("max_momentum_mult", 2.0)),
        lot_boost_mult=float(raw.get("lot_boost_mult", 1.8)),
        max_daily_loss=float(raw.get("max_daily_loss", 60.0)),
        max_daily_profit=float(raw.get("max_daily_profit", 150.0)),
        daily_loss_limit_mode=str(raw.get("daily_loss_limit_mode", "fixed_usd")),
        daily_loss_limit_pct=float(raw.get("daily_loss_limit_pct", 10.0)),
        daily_profit_target_mode=str(raw.get("daily_profit_target_mode", "fixed_usd")),
        daily_profit_target_pct=float(raw.get("daily_profit_target_pct", 20.0)),
        max_daily_trades=int(raw.get("max_daily_trades", 6)),
        deviation=int(raw.get("deviation", 50)),
        magic=int(raw.get("magic", 20260329)),
        loop_seconds=float(raw.get("loop_seconds", 30.0)),
        fast_seconds=float(raw.get("fast_seconds", 5.0)),
        htf_cache_seconds=int(raw.get("htf_cache_seconds", 300)),
        min_entry_score=int(raw.get("min_entry_score", 2)),
        dry_run=bool(raw.get("dry_run", True)),
        max_add_times=int(raw.get("max_add_times", 2)),
        add_trigger_atr=float(raw.get("add_trigger_atr", 1.0)),
        add_lot_ratio=float(raw.get("add_lot_ratio", 0.5)),
        max_total_lots=float(raw.get("max_total_lots", 0.15)),
    )
    return login, password, server, path, cfg


def connect_mt5(login, password, server, path):
    if not mt5.initialize(path=path):
        raise RuntimeError(f"MT5 初始化失败: {mt5.last_error()}")
    if not mt5.login(login, password=password, server=server):
        err = mt5.last_error(); mt5.shutdown()
        raise RuntimeError(f"MT5 登录失败: {err}")
    info = mt5.account_info()
    print(f"[MT5] 已连接  账户={info.login}  净值={info.equity:.2f} {info.currency}  杠杆=1:{info.leverage}")

def get_equity():
    info = mt5.account_info()
    return info.equity if info else 0.0

def get_rates(symbol, tf_str, bars):
    tf = TIMEFRAME_MAP.get(tf_str)
    if tf is None: return None
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
    if rates is None or len(rates) < 50: return None
    return rates

def get_tick(symbol): return mt5.symbol_info_tick(symbol)
def get_symbol_info(symbol): return mt5.symbol_info(symbol)


def calc_ema(closes, period):
    ema = np.zeros(len(closes))
    k = 2.0 / (period + 1)
    ema[0] = closes[0]
    for i in range(1, len(closes)):
        ema[i] = closes[i] * k + ema[i-1] * (1 - k)
    return ema

def calc_rsi(closes, period):
    delta = np.diff(closes)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    ag = np.zeros(len(closes)); al = np.zeros(len(closes))
    ag[period] = gain[:period].mean(); al[period] = loss[:period].mean()
    for i in range(period+1, len(closes)):
        ag[i] = (ag[i-1]*(period-1) + gain[i-1]) / period
        al[i] = (al[i-1]*(period-1) + loss[i-1]) / period
    rs = np.where(al == 0, 100.0, ag / al)
    rsi = 100 - (100 / (1 + rs))
    rsi[:period] = 50.0
    return rsi

def calc_atr(rates, period):
    h, l, c = rates["high"], rates["low"], rates["close"]
    tr = np.maximum(h-l, np.maximum(np.abs(h-np.roll(c,1)), np.abs(l-np.roll(c,1))))
    tr[0] = h[0]-l[0]
    atr = np.zeros(len(tr))
    atr[period-1] = tr[:period].mean()
    for i in range(period, len(tr)):
        atr[i] = (atr[i-1]*(period-1) + tr[i]) / period
    return atr


def calc_momentum_score(closes, period=10):
    if len(closes) < period+2: return 0.0
    rets = np.diff(closes[-period-2:-1])
    pos = float((rets > 0).sum()); neg = float((rets < 0).sum())
    total = pos + neg
    return 0.0 if total == 0 else (pos-neg)/total

def calc_regression_slope(closes, period=20):
    y = closes[-period:]; x = np.arange(period, dtype=float)
    xm, ym = x.mean(), y.mean()
    denom = ((x-xm)**2).sum()
    return 0.0 if denom == 0 else float(((x-xm)*(y-ym)).sum()/denom)

def calc_entry_score(closes, atr_arr, direction, cfg):
    score = 0; parts = []
    mom = calc_momentum_score(closes, 10)
    if direction == 1 and mom >= 0.4: score += 2; parts.append(f"动量强+2({mom:.2f})")
    elif direction == 1 and mom >= 0.2: score += 1; parts.append(f"动量中+1({mom:.2f})")
    elif direction == -1 and mom <= -0.4: score += 2; parts.append(f"动量强+2({mom:.2f})")
    elif direction == -1 and mom <= -0.2: score += 1; parts.append(f"动量中+1({mom:.2f})")
    else: parts.append(f"动量弱0({mom:.2f})")
    slope = calc_regression_slope(closes, 20)
    ref = closes[-1] if closes[-1] > 0 else 1
    bps = slope / ref * 10000
    if direction == 1 and bps > 2: score += 2; parts.append(f"斜率强+2")
    elif direction == 1 and bps > 0: score += 1; parts.append(f"斜率同+1")
    elif direction == -1 and bps < -2: score += 2; parts.append(f"斜率强+2")
    elif direction == -1 and bps < 0: score += 1; parts.append(f"斜率同+1")
    else: parts.append("斜率逆0")
    if len(atr_arr) >= 10:
        avg = atr_arr[-11:-1].mean()
        if avg > 0 and atr_arr[-1]/avg > 1.2: score += 1; parts.append("ATR扩张+1")
        else: parts.append("ATR正常0")
    return score, "  ".join(parts)

def get_htf_bias(cfg):
    rates = get_rates(cfg.symbol, cfg.htf_timeframe, cfg.bars)
    if rates is None: return 0
    closes = rates["close"]
    fast = calc_ema(closes, cfg.htf_ema_fast)
    slow = calc_ema(closes, cfg.htf_ema_slow)
    f2, s2, f6, last = fast[-2], slow[-2], fast[-6], closes[-2]
    if f2 > s2 and f2 > f6: return 1
    if f2 < s2 and f2 < f6: return -1
    if last > s2: return 1
    if last < s2: return -1
    return 1 if last >= f2 else -1


def get_h1_signal(cfg):
    rates = get_rates(cfg.symbol, cfg.timeframe, cfg.bars)
    if rates is None: return None
    closes = rates["close"]; highs = rates["high"]; lows = rates["low"]
    atr_arr = calc_atr(rates, cfg.atr_period)
    rsi_arr = calc_rsi(closes, cfg.rsi_period)
    fast = calc_ema(closes, cfg.ema_fast)
    slow = calc_ema(closes, cfg.ema_slow)
    atr = atr_arr[-2]; rsi = rsi_arr[-2]
    if atr <= 0: return None
    n = cfg.breakout_bars
    bk_h = highs[-n:-1]; bk_l = lows[-n:-1]
    ref_h = highs[-(2*n):-n]; ref_l = lows[-(2*n):-n]
    swing_hi = ref_h.max(); swing_lo = ref_l.min()
    # 历史K线突破（已收线）
    bull_bk_hist = bk_h.max() > swing_hi
    bear_bk_hist = bk_l.min() < swing_lo
    tick = get_tick(cfg.symbol)
    if tick is None: return None
    price = (tick.bid + tick.ask) / 2
    # 实时价格突破（未收线），用于提升触发及时性
    bull_bk_now = price > swing_hi
    bear_bk_now = price < swing_lo
    bull_bk = bull_bk_hist or bull_bk_now
    bear_bk = bear_bk_hist or bear_bk_now
    ef = fast[-1]; es = slow[-1]
    ema_bull = fast[-2] > slow[-2]; ema_bear = fast[-2] < slow[-2]
    ts = datetime.now().strftime('%H:%M:%S')
    print(f"  [{ts}] H1诊断 价格={price:.1f} EMA13={ef:.1f} EMA34={es:.1f} RSI={rsi:.1f} ATR={atr:.1f}")
    print(
        f"    突破: 多={bull_bk}(历史{bk_h.max():.1f}>{swing_hi:.1f} 或 实时价{price:.1f}>{swing_hi:.1f}) "
        f"空={bear_bk}(历史{bk_l.min():.1f}<{swing_lo:.1f} 或 实时价{price:.1f}<{swing_lo:.1f})"
    )
    direction = 0; entry = 0.0
    if bull_bk and rsi < cfg.rsi_ob and price > es:
        dist = price - ef
        if dist <= atr * 5.0:
            direction = 1; entry = tick.ask
            print(f"    做多: 通过 dist={dist:.1f} EMA排列={'多' if ema_bull else '混'} ")
        else:
            print(f"    做多: 偏离EMA13过远({dist:.1f}>{atr*5:.1f})")
    elif not bull_bk: print(f"    做多: 无向上突破")
    elif rsi >= cfg.rsi_ob: print(f"    做多: RSI({rsi:.1f})超买")
    else: print(f"    做多: 价格({price:.1f})<EMA34({es:.1f})")
    if direction == 0:
        if bear_bk and rsi > cfg.rsi_os and price < es:
            dist = ef - price
            if dist <= atr * 5.0:
                direction = -1; entry = tick.bid
                print(f"    做空: 通过 dist={dist:.1f} EMA排列={'空' if ema_bear else '混'}")
            else:
                print(f"    做空: 偏离EMA13过远({dist:.1f}>{atr*5:.1f})")
        elif not bear_bk: print(f"    做空: 无向下突破")
        elif rsi <= cfg.rsi_os: print(f"    做空: RSI({rsi:.1f})超卖")
        else: print(f"    做空: 价格({price:.1f})>EMA34({es:.1f})")
    if direction == 0: return None
    sl_dist = atr * cfg.sl_atr_mult
    sl  = round(entry - sl_dist if direction==1 else entry + sl_dist, 1)
    tp1 = round(entry + atr*cfg.tp1_atr_mult if direction==1 else entry - atr*cfg.tp1_atr_mult, 1)
    tp2 = round(entry + atr*cfg.tp2_atr_mult if direction==1 else entry - atr*cfg.tp2_atr_mult, 1)
    score, detail = calc_entry_score(closes, atr_arr, direction, cfg)
    print(f"  [评分] {score}/{cfg.min_entry_score}  {detail}")
    if score < cfg.min_entry_score:
        print(f"  [过滤] 评分不足({score}<{cfg.min_entry_score})")
        return None
    lot = calc_lot(cfg, sl_dist, atr)
    print(f"  [通过] {'BUY' if direction==1 else 'SELL'}  手数={lot}  SL={sl:.1f}  TP1={tp1:.1f}  TP2={tp2:.1f}")
    return direction, entry, sl, tp1, tp2, atr, lot


def calc_lot(cfg, sl_dist, atr):
    """按风险金额+连胜复利+手数放大，智能计算下单手数。"""
    equity = get_equity()
    if equity <= 0:
        return cfg.min_lot

    # 1) 基础风险金额
    base_risk = min(equity * cfg.risk_pct / 100.0, cfg.max_risk_per_trade)

    # 2) 连胜复利倍率 + 手数放大倍率
    risk_usd = base_risk * STAT.current_mult * cfg.lot_boost_mult
    risk_usd = min(risk_usd, cfg.max_risk_per_trade * cfg.max_momentum_mult * cfg.lot_boost_mult)

    sym = get_symbol_info(cfg.symbol)
    if sym is None:
        return cfg.min_lot

    tt = sym.trade_tick_value
    ts = sym.trade_tick_size
    if ts <= 0 or tt <= 0 or sl_dist <= 0:
        return cfg.min_lot

    # 3) 风险换算手数
    lot = risk_usd / (sl_dist / ts * tt)

    # 4) 按交易品种最小步长对齐
    step = sym.volume_step
    if step > 0:
        lot = round(lot / step) * step

    # 5) 限制在配置上下限
    lot = max(cfg.min_lot, min(lot, cfg.max_lot))
    return round(lot, 2)

def get_positions(cfg):
    pos = mt5.positions_get(symbol=cfg.symbol)
    if pos is None: return []
    return [p for p in pos if p.magic == cfg.magic]

def has_position(cfg):
    if cfg.dry_run:
        # dry_run模式：用_POS_STATE内存状态判断是否有持仓
        return len(_POS_STATE) > 0
    return len(get_positions(cfg)) > 0

_DRY_TICKET_SEQ = 0  # dry_run模式用递增ticket避免冲突

def send_order(cfg, direction, lot, entry, sl, tp, comment="BTC1"):
    order_type = mt5.ORDER_TYPE_BUY if direction==1 else mt5.ORDER_TYPE_SELL
    tick = get_tick(cfg.symbol)
    if tick is None: return None
    exec_price = tick.ask if direction==1 else tick.bid
    request = {
        "action": mt5.TRADE_ACTION_DEAL, "symbol": cfg.symbol,
        "volume": float(lot), "type": order_type, "price": exec_price,
        "sl": float(sl), "tp": float(tp), "deviation": cfg.deviation,
        "magic": cfg.magic, "comment": comment,
        "type_time": mt5.ORDER_TIME_GTC, "type_filling": mt5.ORDER_FILLING_IOC,
    }
    if cfg.dry_run:
        global _DRY_TICKET_SEQ
        _DRY_TICKET_SEQ += 1
        ticket = 900000 + _DRY_TICKET_SEQ
        print(f"  [DRY] {'BUY' if direction==1 else 'SELL'} {lot}手  entry={exec_price:.1f}  SL={sl:.1f}  TP={tp:.1f}  ticket={ticket}")
        return ticket
    result = mt5.order_send(request)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"  [下单失败] retcode={result.retcode if result else -1}")
        return None
    print(f"  [下单成功] ticket={result.order}  {lot}手  entry={result.price:.1f}")
    return result.order

def close_position(cfg, pos, comment="close"):
    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    close_type = mt5.ORDER_TYPE_SELL if direction==1 else mt5.ORDER_TYPE_BUY
    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None: return 0.0
    price = tick.bid if direction==1 else tick.ask
    if cfg.dry_run:
        print(f"  [DRY平仓] ticket={pos.ticket}  profit={pos.profit:.2f}")
        return pos.profit
    request = {
        "action": mt5.TRADE_ACTION_DEAL, "symbol": cfg.symbol,
        "volume": pos.volume, "type": close_type, "position": pos.ticket,
        "price": price, "deviation": cfg.deviation, "magic": cfg.magic,
        "comment": comment, "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    result = mt5.order_send(request)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"  [平仓失败] retcode={result.retcode if result else -1}")
        return 0.0
    print(f"  [平仓成功] ticket={pos.ticket}  profit={pos.profit:.2f}")
    return pos.profit


def close_all_positions(cfg, reason: str = "manual-stop"):
    """平掉本策略当前所有持仓（按magic过滤）。"""
    positions = get_positions(cfg)
    if not positions:
        print("  [自动平仓] 当前无持仓")
        return

    print(f"  [自动平仓] 检测到{len(positions)}个持仓，原因={reason}")
    total_profit = 0.0
    for p in positions:
        total_profit += close_position(cfg, p, f"{reason}-all-close")

    print(f"  [自动平仓完成] 已处理{len(positions)}单  累计盈亏={total_profit:.2f}")

def modify_sl(cfg, pos, new_sl):
    if cfg.dry_run:
        print(f"  [DRY] 修改SL={new_sl:.1f}")
        return True
    result = mt5.order_send({"action": mt5.TRADE_ACTION_SLTP, "symbol": cfg.symbol,
                              "position": pos.ticket, "sl": new_sl, "tp": pos.tp})
    return result is not None and result.retcode == mt5.TRADE_RETCODE_DONE

def _partial_close(cfg, pos, volume, comment):
    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    close_type = mt5.ORDER_TYPE_SELL if direction==1 else mt5.ORDER_TYPE_BUY
    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None: return
    price = tick.bid if direction==1 else tick.ask
    if cfg.dry_run:
        print(f"  [DRY部分平仓] vol={volume}  ({comment})")
        return
    request = {
        "action": mt5.TRADE_ACTION_DEAL, "symbol": cfg.symbol,
        "volume": volume, "type": close_type, "position": pos.ticket,
        "price": price, "deviation": cfg.deviation, "magic": cfg.magic,
        "comment": comment, "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    result = mt5.order_send(request)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        print(f"  [部分平仓] vol={volume}  ({comment})")


_POS_STATE = {}

def register_position(cfg, ticket, direction, entry, lot, tp1, tp2, sl, atr, is_add=False):
    _POS_STATE[ticket] = {
        "tp1_hit": False,
        "tp1_price": tp1,
        "mid_tp_price": round(entry + atr * cfg.mid_tp_atr_mult, 1) if direction == 1 else round(entry - atr * cfg.mid_tp_atr_mult, 1),
        "mid_tp_hit": False,
        "tp2_price": tp2,
        "sl": sl,
        "direction": direction,
        "entry": entry,
        "lot": lot,
        "trail_active": False,
        "best_price": entry,
        "is_add": is_add,   # 是否为加仓单
    }

def get_total_lots(cfg):
    """获取当前所有持仓的总手数（dry_run时从_POS_STATE取）。"""
    if cfg.dry_run:
        return round(sum(st["lot"] for st in _POS_STATE.values()), 2)
    positions = get_positions(cfg)
    return round(sum(p.volume for p in positions), 2)

def get_position_direction(cfg):
    """获取当前持仓方向，无持仓返回0。"""
    if cfg.dry_run:
        if not _POS_STATE: return 0
        return list(_POS_STATE.values())[0]["direction"]
    positions = get_positions(cfg)
    if not positions: return 0
    return 1 if positions[0].type == mt5.ORDER_TYPE_BUY else -1

def count_add_positions(cfg):
    """统计已加仓次数（is_add=True 的持仓数）。"""
    return sum(1 for st in _POS_STATE.values() if st.get("is_add", False))

def manage_open_positions(cfg):
    if cfg.dry_run:
        # dry_run模式：直接用_POS_STATE驱动，无需真实持仓
        if not _POS_STATE: return
        positions = None  # 不使用真实持仓列表
    else:
        positions = get_positions(cfg)
        if not positions:
            _POS_STATE.clear(); return
    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None: return
    current_price = (tick.bid + tick.ask) / 2
    rates = get_rates(cfg.symbol, cfg.timeframe, cfg.bars)
    cur_atr = 500.0
    if rates is not None:
        cur_atr = calc_atr(rates, cfg.atr_period)[-1]

    # ── 加仓检查（只基于首仓触发，避免加仓单再触发加仓）────────
    add_done = False  # 本轮只加一次
    first_tickets = [t for t, st in _POS_STATE.items() if not st.get("is_add", False)]
    if first_tickets and not add_done:
        ft = first_tickets[0]
        fst = _POS_STATE.get(ft)
        if fst is not None:
            direction = fst["direction"]
            entry = fst["entry"]
            profit_atr = (current_price - entry) * direction / cur_atr if cur_atr > 0 else 0
            already_added = count_add_positions(cfg)
            total_lots = get_total_lots(cfg)
            can_add = (
                profit_atr >= cfg.add_trigger_atr * (already_added + 1)
                and already_added < cfg.max_add_times
                and total_lots + round(fst["lot"] * cfg.add_lot_ratio, 2) <= cfg.max_total_lots
                and not fst.get("tp1_hit", False)
            )
            if can_add:
                add_lot = max(cfg.min_lot, round(fst["lot"] * cfg.add_lot_ratio, 2))
                add_sl = round(entry, 1)
                add_tp1 = round(current_price + cur_atr * cfg.tp1_atr_mult if direction == 1
                                else current_price - cur_atr * cfg.tp1_atr_mult, 1)
                add_tp2 = round(current_price + cur_atr * cfg.tp2_atr_mult if direction == 1
                                else current_price - cur_atr * cfg.tp2_atr_mult, 1)
                print(f"  [加仓触发] 盈利={profit_atr:.1f}ATR 已加={already_added}次 "
                      f"总手={total_lots} 新增={add_lot}手 SL={add_sl:.1f}")
                add_entry = tick.ask if direction == 1 else tick.bid
                add_ticket = send_order(cfg, direction, add_lot, add_entry, add_sl, add_tp2, f"BTC-ADD{already_added+1}")
                if add_ticket is not None:
                    register_position(cfg, add_ticket, direction, add_entry, add_lot, add_tp1, add_tp2, add_sl, cur_atr, is_add=True)
                    STAT.today_trades += 1
                    print(f"  [加仓成功] ticket={add_ticket}  第{already_added+1}次加仓")
                    add_done = True

    # ── 遍历所有持仓，处理TP1/TP2/追踪止损 ──────────────────────
    # dry_run时直接遍历_POS_STATE；实盘时遍历真实持仓
    tickets_to_process = list(_POS_STATE.keys()) if cfg.dry_run else [p.ticket for p in (positions or [])]
    for ticket in tickets_to_process:
        st = _POS_STATE.get(ticket)
        if st is None: continue
        direction = st["direction"]; entry = st["entry"]
        if direction == 1: st["best_price"] = max(st["best_price"], current_price)
        else: st["best_price"] = min(st["best_price"], current_price)

        # 获取当前手数（dry_run用st中记录的lot，实盘用真实持仓）
        if cfg.dry_run:
            cur_vol = st["lot"]
            # 模拟pos对象（仅供dry_run的_partial_close/close_position使用）
            class _FakePos:
                pass
            pos = _FakePos()
            pos.ticket = ticket
            pos.volume = cur_vol
            pos.type = mt5.ORDER_TYPE_BUY if direction == 1 else mt5.ORDER_TYPE_SELL
            pos.profit = round((current_price - entry) * direction * cur_vol * 10, 2)  # 粗略估算
            pos.tp = st["tp2_price"]
        else:
            real_pos = next((p for p in (positions or []) if p.ticket == ticket), None)
            if real_pos is None: continue
            pos = real_pos

        if not st["tp1_hit"]:
            hit = (direction==1 and current_price >= st["tp1_price"]) or \
                  (direction==-1 and current_price <= st["tp1_price"])
            if hit:
                vol = max(cfg.min_lot, min(round(pos.volume*0.5, 2), pos.volume))
                _partial_close(cfg, pos, vol, "TP1-50%")
                STAT.record(round((st["tp1_price"]-entry)*direction*vol, 2), cfg)
                st["tp1_hit"] = True; st["trail_active"] = True
                st["lot"] = round(pos.volume - vol, 2)  # 更新剩余手数
                if modify_sl(cfg, pos, entry): st["sl"] = entry
                print(f"  [TP1+保本] ticket={ticket}")
        else:
            if not st.get("mid_tp_hit", False):
                mid_hit = (direction==1 and current_price >= st["mid_tp_price"]) or \
                          (direction==-1 and current_price <= st["mid_tp_price"])
                if mid_hit:
                    ratio = max(0.0, min(cfg.mid_tp_close_ratio, 0.5))
                    vol = max(cfg.min_lot, min(round(pos.volume * ratio, 2), pos.volume))
                    _partial_close(cfg, pos, vol, "MID-动态减仓")
                    STAT.record(round((st["mid_tp_price"]-entry)*direction*vol, 2), cfg)
                    st["mid_tp_hit"] = True
                    st["lot"] = round(max(0.0, pos.volume - vol), 2)
                    print(f"  [MID] ticket={ticket}  vol={vol}")

            hit = (direction==1 and current_price >= st["tp2_price"]) or \
                  (direction==-1 and current_price <= st["tp2_price"])
            if hit:
                profit = close_position(cfg, pos, "TP2-全平")
                STAT.record(profit, cfg)
                _POS_STATE.pop(ticket, None); continue
        if st["trail_active"]:
            td = cur_atr * cfg.trail_atr_mult
            if direction == 1:
                new_sl = round(st["best_price"] - td, 1)
                if new_sl > st["sl"] + 10:
                    if modify_sl(cfg, pos, new_sl): st["sl"] = new_sl
                    print(f"  [追踪止损] {new_sl:.1f}")
            else:
                new_sl = round(st["best_price"] + td, 1)
                if new_sl < st["sl"] - 10:
                    if modify_sl(cfg, pos, new_sl): st["sl"] = new_sl
                    print(f"  [追踪止损] {new_sl:.1f}")


def daily_risk_check(cfg):
    STAT.check_new_day()

    loss_mode = str(getattr(cfg, "daily_loss_limit_mode", "fixed_usd")).lower().strip()
    if loss_mode == "equity_pct":
        equity = get_equity()
        loss_limit = equity * cfg.daily_loss_limit_pct / 100.0 if equity > 0 else cfg.max_daily_loss
        if STAT.today_profit <= -loss_limit:
            return False, f"日亏损上限{cfg.daily_loss_limit_pct:.1f}%（{loss_limit:.2f}USD）已触发"
    else:
        if STAT.today_profit <= -cfg.max_daily_loss:
            return False, f"日亏损上限{cfg.max_daily_loss}已触发"

    mode = str(getattr(cfg, "daily_profit_target_mode", "fixed_usd")).lower().strip()
    if mode == "equity_pct":
        equity = get_equity()
        target = equity * cfg.daily_profit_target_pct / 100.0 if equity > 0 else cfg.max_daily_profit
        if STAT.today_profit >= target:
            return False, f"日盈利目标{cfg.daily_profit_target_pct:.1f}%（{target:.2f}USD）已达到"
    else:
        if STAT.today_profit >= cfg.max_daily_profit:
            return False, f"日盈利目标{cfg.max_daily_profit}已达到"

    if STAT.today_trades >= cfg.max_daily_trades:
        return False, f"日交易次数{cfg.max_daily_trades}已达到"
    return True, ""


def run_loop(cfg):
    print("\n" + "#"*55)
    print(f"  BTC 波动捕手策略  {cfg.symbol}  H4+H1  DRY={cfg.dry_run}")
    print(f"  风险={cfg.risk_pct}%  SL={cfg.sl_atr_mult}ATR  TP1={cfg.tp1_atr_mult}ATR  TP2={cfg.tp2_atr_mult}ATR")
    if str(cfg.daily_profit_target_mode).lower().strip() == "equity_pct":
        print(f"  日盈利目标=净值{cfg.daily_profit_target_pct}%")
    else:
        print(f"  日盈利目标={cfg.max_daily_profit}USD")
    print(f"  手数放大倍数={cfg.lot_boost_mult}x  加仓上限={cfg.max_total_lots}手")
    print("#"*55 + "\n")

    _htf_bias: int = 0
    _htf_cache_time: float = 0.0

    # 节流打印：基于真实时间，避免日志刷屏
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

            # ── 管理已有持仓（分批止盈/移动止损）───────────────────
            manage_open_positions(cfg)

            # ── 每日风控 ──────────────────────────────────────────
            can_trade, reason = daily_risk_check(cfg)
            if not can_trade:
                _throttle_print("risk", f"[风控] {reason}", interval=60.0)
                if STAT.cycle_count % 20 == 1:
                    STAT.print_summary()
                time.sleep(cfg.loop_seconds)
                continue

            # ── 已有持仓：慢速轮询，加仓逻辑在 manage_open_positions 内处理 ──
            if has_position(cfg):
                total_lots = get_total_lots(cfg)
                add_count = count_add_positions(cfg)
                if add_count < cfg.max_add_times and total_lots < cfg.max_total_lots:
                    # 还有加仓空间，用快速轮询以便及时触发加仓
                    time.sleep(cfg.fast_seconds)
                else:
                    time.sleep(cfg.loop_seconds)
                continue

            # ── 刷新 H4 方向缓存（每 htf_cache_seconds 秒才重算）──
            now = time.time()
            if now - _htf_cache_time >= cfg.htf_cache_seconds:
                new_htf = get_htf_bias(cfg)
                # 改进：只有获取成功时才更新，保留上次有效值，不用0覆盖
                if new_htf != 0:
                    _htf_bias = new_htf
                    _htf_cache_time = now
                print(f"[{ts}] 刷新H4缓存  H4={_htf_bias}(新={new_htf})")

            # ── H4 大方向过滤 ────────────────────────────────────
            if _htf_bias == 0:
                _throttle_print("htf0", f"[{ts}] H4方向不明，等待...")
                time.sleep(cfg.fast_seconds)
                continue

            # ── 扫描 H1 信号 ──────────────────────────────────────
            if STAT.cycle_count % 5 == 1:
                print(f"[{ts}] H4={_htf_bias}  扫描H1信号...")
            signal = get_h1_signal(cfg)
            if signal is None:
                time.sleep(cfg.fast_seconds)
                continue

            direction, entry, sl, tp1, tp2, atr, lot = signal

            # H4方向仅作参考，不拦截信号——允许顺势追多/追空
            if direction != _htf_bias:
                print(f"  [{ts}] H4方向参考({_htf_bias}) vs H1信号({direction})，顺H1执行")

            # ── 信号触发，立即下单 ────────────────────────────────
            dir_str = "BUY" if direction == 1 else "SELL"
            equity = get_equity()
            print(f"\n[{datetime.now().strftime('%H:%M:%S')}] ★ BTC信号! {dir_str}")
            print(f"  entry={entry:.1f}  SL={sl:.1f}  TP1={tp1:.1f}  TP2={tp2:.1f}  "
                  f"手数={lot}  净值={equity:.2f}  倍数={STAT.current_mult:.1f}x")

            ticket = send_order(cfg, direction, lot, entry, sl, tp2, "BTC")
            if ticket is not None:
                register_position(cfg, ticket, direction, entry, lot, tp1, tp2, sl, atr)
                STAT.today_trades += 1
                print(f"  [开仓记录] 今日已交易={STAT.today_trades}笔")
                # 下单成功后等待MT5确认，continue让has_position在下轮拦截重复开单
                _htf_cache_time = 0.0
                time.sleep(1)
                continue
            else:
                print(f"  [下单异常] 信号有效但下单返回None，跳过本轮")

            # ── 每30轮打印一次统计 ───────────────────────────────
            if STAT.cycle_count % 30 == 0:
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


def main():
    parser = argparse.ArgumentParser(description="BTC 波动捕手策略")
    parser.add_argument("--setting", default="setting.json")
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
