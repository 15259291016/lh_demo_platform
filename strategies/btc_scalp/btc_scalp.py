#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
btc_scalp.py -- BTC 短线剥头皮策略
H1大方向 + M15突破信号，快速止盈 + 紧止损
配置节: setting.json -> EXNESS_BTC_SCALP
用法: python btc_scalp.py --setting setting.json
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
    timeframe: str = "M15"
    htf_timeframe: str = "H1"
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
    risk_pct: float = 1.0
    sl_atr_mult: float = 0.8
    tp1_atr_mult: float = 0.5
    tp2_atr_mult: float = 1.5
    trail_atr_mult: float = 0.8
    min_lot: float = 0.01
    max_lot: float = 1.0
    max_risk_per_trade: float = 30.0
    momentum_win_streak: int = 2
    momentum_mult: float = 1.2
    max_momentum_mult: float = 1.5
    max_daily_loss: float = 40.0
    max_daily_profit: float = 100.0
    max_daily_trades: int = 20
    deviation: int = 50
    magic: int = 20260330
    loop_seconds: float = 10.0
    fast_seconds: float = 1.0
    htf_cache_seconds: int = 60
    min_entry_score: int = 1
    dry_run: bool = True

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
    raw = data.get("EXNESS_BTC_SCALP", {})
    login = int(exness.get("login", 0))
    password = str(exness.get("password", ""))
    server = str(exness.get("server", ""))
    path = str(exness.get("path", ""))
    cfg = BtcConfig(
        symbol=str(raw.get("symbol", "BTCUSDm")),
        timeframe=str(raw.get("timeframe", "M15")),
        htf_timeframe=str(raw.get("htf_timeframe", "H1")),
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
        risk_pct=float(raw.get("risk_pct", 1.0)),
        sl_atr_mult=float(raw.get("sl_atr_mult", 0.8)),
        tp1_atr_mult=float(raw.get("tp1_atr_mult", 0.5)),
        tp2_atr_mult=float(raw.get("tp2_atr_mult", 1.5)),
        trail_atr_mult=float(raw.get("trail_atr_mult", 0.8)),
        min_lot=float(raw.get("min_lot", 0.01)),
        max_lot=float(raw.get("max_lot", 1.0)),
        max_risk_per_trade=float(raw.get("max_risk_per_trade", 30.0)),
        momentum_win_streak=int(raw.get("momentum_win_streak", 2)),
        momentum_mult=float(raw.get("momentum_mult", 1.2)),
        max_momentum_mult=float(raw.get("max_momentum_mult", 1.5)),
        max_daily_loss=float(raw.get("max_daily_loss", 40.0)),
        max_daily_profit=float(raw.get("max_daily_profit", 100.0)),
        max_daily_trades=int(raw.get("max_daily_trades", 20)),
        deviation=int(raw.get("deviation", 50)),
        magic=int(raw.get("magic", 20260330)),
        loop_seconds=float(raw.get("loop_seconds", 10.0)),
        fast_seconds=float(raw.get("fast_seconds", 1.0)),
        htf_cache_seconds=int(raw.get("htf_cache_seconds", 60)),
        min_entry_score=int(raw.get("min_entry_score", 1)),
        dry_run=bool(raw.get("dry_run", True)),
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
    bull_bk = bk_h.max() > swing_hi
    bear_bk = bk_l.min() < swing_lo
    tick = get_tick(cfg.symbol)
    if tick is None: return None
    price = (tick.bid + tick.ask) / 2
    ef = fast[-1]; es = slow[-1]
    ema_bull = fast[-2] > slow[-2]; ema_bear = fast[-2] < slow[-2]
    ts = datetime.now().strftime('%H:%M:%S')
    print(f"  [{ts}] H1诊断 价格={price:.1f} EMA13={ef:.1f} EMA34={es:.1f} RSI={rsi:.1f} ATR={atr:.1f}")
    print(f"    突破: 多={bull_bk}(近高{bk_h.max():.1f}>{swing_hi:.1f}) 空={bear_bk}(近低{bk_l.min():.1f}<{swing_lo:.1f})")
    direction = 0; entry = 0.0
    if bear_bk and rsi > cfg.rsi_os:
        dist = ef - price
        if dist <= atr * 5.0:
            direction = -1; entry = tick.bid
            print(f"    做空: 通过 dist={dist:.1f} EMA排列={'空' if ema_bear else '混'}")
        else:
            print(f"    做空: 偏离EMA13过远({dist:.1f}>{atr*5:.1f})")
    elif not bear_bk: print(f"    做空: 无向下突破")
    elif rsi <= cfg.rsi_os: print(f"    做空: RSI({rsi:.1f})超卖")

    if direction == 0:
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
    equity = get_equity()
    if equity <= 0: return cfg.min_lot
    risk_usd = min(equity * cfg.risk_pct / 100.0, cfg.max_risk_per_trade)
    risk_usd = min(risk_usd * STAT.current_mult, cfg.max_risk_per_trade * cfg.max_momentum_mult)
    sym = get_symbol_info(cfg.symbol)
    if sym is None: return cfg.min_lot
    tt = sym.trade_tick_value; ts = sym.trade_tick_size
    if ts <= 0 or tt <= 0: return cfg.min_lot
    lot = risk_usd / (sl_dist / ts * tt)
    step = sym.volume_step
    if step > 0: lot = round(lot / step) * step
    return round(max(cfg.min_lot, min(lot, cfg.max_lot)), 2)

def get_positions(cfg):
    pos = mt5.positions_get(symbol=cfg.symbol)
    if pos is None: return []
    return [p for p in pos if p.magic == cfg.magic]

def has_position(cfg):
    return len(get_positions(cfg)) > 0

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
        print(f"  [DRY] {'BUY' if direction==1 else 'SELL'} {lot}手  entry={exec_price:.1f}  SL={sl:.1f}  TP={tp:.1f}")
        return 999999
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

def register_position(ticket, direction, entry, lot, tp1, tp2, sl):
    _POS_STATE[ticket] = {
        "tp1_hit": False, "tp1_price": tp1, "tp2_price": tp2,
        "sl": sl, "direction": direction, "entry": entry, "lot": lot,
        "trail_active": False, "best_price": entry,
    }

def manage_open_positions(cfg):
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
    for pos in positions:
        st = _POS_STATE.get(pos.ticket)
        if st is None: continue
        direction = st["direction"]; entry = st["entry"]
        if direction == 1: st["best_price"] = max(st["best_price"], current_price)
        else: st["best_price"] = min(st["best_price"], current_price)
        if not st["tp1_hit"]:
            hit = (direction==1 and current_price >= st["tp1_price"]) or \
                  (direction==-1 and current_price <= st["tp1_price"])
            if hit:
                vol = max(cfg.min_lot, min(round(pos.volume*0.5, 2), pos.volume))
                _partial_close(cfg, pos, vol, "TP1-50%")
                STAT.record(round((st["tp1_price"]-entry)*direction*vol, 2), cfg)
                st["tp1_hit"] = True; st["trail_active"] = True
                if modify_sl(cfg, pos, entry): st["sl"] = entry
                print(f"  [TP1+保本] ticket={pos.ticket}")
        else:
            hit = (direction==1 and current_price >= st["tp2_price"]) or \
                  (direction==-1 and current_price <= st["tp2_price"])
            if hit:
                profit = close_position(cfg, pos, "TP2-全平")
                STAT.record(profit, cfg)
                _POS_STATE.pop(pos.ticket, None); continue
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
    if STAT.today_profit <= -cfg.max_daily_loss:
        return False, f"日亏损上限{cfg.max_daily_loss}已触发"
    if STAT.today_profit >= cfg.max_daily_profit:
        return False, f"日盈利目标{cfg.max_daily_profit}已达到"
    if STAT.today_trades >= cfg.max_daily_trades:
        return False, f"日交易次数{cfg.max_daily_trades}已达到"
    return True, ""


def run_loop(cfg):
    print("\n" + "#"*55)
    print(f"  BTC 短线剥头皮策略  {cfg.symbol}  H1+M15  DRY={cfg.dry_run}")
    print(f"  风险={cfg.risk_pct}%  SL={cfg.sl_atr_mult}ATR  TP1={cfg.tp1_atr_mult}ATR  TP2={cfg.tp2_atr_mult}ATR")
    print("#"*55 + "\n")
    _htf_bias = 0; _htf_cache_time = 0.0
    while True:
        try:
            STAT.cycle_count += 1
            ts = datetime.now().strftime('%H:%M:%S')
            manage_open_positions(cfg)
            can_trade, reason = daily_risk_check(cfg)
            if not can_trade:
                if STAT.cycle_count % 20 == 1:
                    print(f"[风控] {reason}"); STAT.print_summary()
                time.sleep(cfg.loop_seconds); continue
            if has_position(cfg):
                time.sleep(cfg.loop_seconds); continue
            now = time.time()
            if now - _htf_cache_time >= cfg.htf_cache_seconds:
                _htf_bias = get_htf_bias(cfg); _htf_cache_time = now
                print(f"[{ts}] 刷新H4缓存  H4={_htf_bias}")
            if _htf_bias == 0:
                if STAT.cycle_count % 20 == 1: print(f"[{ts}] H4方向不明")
                time.sleep(cfg.fast_seconds); continue
            if STAT.cycle_count % 5 == 1:
                print(f"[{ts}] H4={_htf_bias}  扫描H1信号...")
            signal = get_h1_signal(cfg)
            if signal is None:
                time.sleep(cfg.fast_seconds); continue
            direction, entry, sl, tp1, tp2, atr, lot = signal
            if direction == 1:
                print(f"[{ts}] 仅做空模式，跳过做多信号")
                time.sleep(cfg.fast_seconds); continue
            if direction != _htf_bias:
                print(f"[{ts}] 方向冲突H1={direction} H4={_htf_bias}")
                time.sleep(cfg.fast_seconds); continue
            equity = get_equity()
            print(f"\n[{datetime.now().strftime('%H:%M:%S')}] ★ BTC信号! {'BUY' if direction==1 else 'SELL'}")
            print(f"  entry={entry:.1f}  SL={sl:.1f}  TP1={tp1:.1f}  TP2={tp2:.1f}  手数={lot}  净值={equity:.2f}")
            ticket = send_order(cfg, direction, lot, entry, sl, tp2, "BTC")
            if ticket is not None:
                register_position(ticket, direction, entry, lot, tp1, tp2, sl)
                STAT.today_trades += 1; _htf_cache_time = 0.0
            if STAT.cycle_count % 30 == 0: STAT.print_summary()
            time.sleep(1)
        except KeyboardInterrupt:
            print("\n[停止] 用户中断"); STAT.print_summary(); break
        except Exception as exc:
            print(f"[错误] {exc}"); traceback.print_exc()
            time.sleep(cfg.fast_seconds)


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
    parser = argparse.ArgumentParser(description="BTC 短线剥头皮策略")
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
