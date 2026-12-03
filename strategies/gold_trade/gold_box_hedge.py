#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gold_box_hedge.py
在震荡箱体中运行的多空对冲策略（XAUUSD）

思路：
1) 先识别“箱体震荡”（ATR与EMA结构过滤）
2) 箱体成立后，同时开 BUY + SELL（同手数对冲）
3) 到达箱体上沿先止盈 BUY，到达下沿先止盈 SELL
4) 另一条腿在回到中轨时平仓（吃回归）
5) 若向上/向下突破箱体，则全部平仓止损并进入冷却
"""

import argparse
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Tuple

import MetaTrader5 as mt5
import numpy as np

# 单日止盈止损共享模块（与后端共用同一份配置）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))
import daily_risk  # noqa: E402
import lot_size  # 手数模式（按策略独立配置）  # noqa: E402


TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
}


def tf_minutes(tf: str) -> int:
    return {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60}.get(str(tf).upper(), 5)


@dataclass
class BoxHedgeConfig:
    symbol: str = "XAUUSDm"
    timeframe: str = "M5"
    bars: int = 220
    atr_period: int = 14
    ema_fast: int = 8
    ema_slow: int = 21

    # 箱体识别
    box_lookback: int = 40
    max_box_width_atr_mult: float = 2.8
    max_ema_spread_atr_mult: float = 0.45

    # 对冲执行
    lot: float = 0.01
    hedge_ratio: float = 1.0
    edge_trigger_ratio: float = 0.18      # 距离上/下沿多少比例触发先平一条腿
    mid_close_ratio: float = 0.10         # 单腿回到中轨附近平仓
    breakout_buffer_atr: float = 0.45     # 箱体突破缓冲

    # 风控（单日止盈/止损统一由 runtime/daily_risk.json 维护，见 daily_guard()）
    max_pairs_per_day: int = 10
    cooldown_bars_after_breakout: int = 2

    deviation: int = 30
    magic: int = 20260409
    loop_seconds: float = 1.0
    dry_run: bool = False
    strategy_mode: str = "box"  # box | trend（手动切换）
    suggest_switch_alert: bool = True
    manual_box_enabled: bool = False
    manual_box_upper: float = 0.0
    manual_box_lower: float = 0.0


class State:
    def __init__(self):
        self.today = datetime.now().date()
        self.today_profit = 0.0
        self.today_pairs = 0
        self.cooldown_until: Optional[datetime] = None
        self.pair = None  # {buy_ticket, sell_ticket, center, upper, lower, width, buy_closed, sell_closed}

    def new_day_check(self):
        d = datetime.now().date()
        if d != self.today:
            self.today = d
            self.today_profit = 0.0
            self.today_pairs = 0
            self.cooldown_until = None
            self.pair = None


STAT = State()


def load_config(setting_path: Path):
    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    ex = data.get("EXNESS", {})
    raw = data.get("EXNESS_HEDGE_BOX", {})
    login = int(ex.get("login", 0))
    password = str(ex.get("password", ""))
    server = str(ex.get("server", ""))
    path = str(ex.get("path", ""))
    cfg = BoxHedgeConfig(
        symbol=str(raw.get("symbol", "XAUUSDm")),
        timeframe=str(raw.get("timeframe", "M5")),
        bars=int(raw.get("bars", 220)),
        atr_period=int(raw.get("atr_period", 14)),
        ema_fast=int(raw.get("ema_fast", 8)),
        ema_slow=int(raw.get("ema_slow", 21)),
        box_lookback=int(raw.get("box_lookback", 40)),
        max_box_width_atr_mult=float(raw.get("max_box_width_atr_mult", 2.8)),
        max_ema_spread_atr_mult=float(raw.get("max_ema_spread_atr_mult", 0.45)),
        lot=float(raw.get("lot", 0.01)),
        hedge_ratio=float(raw.get("hedge_ratio", 1.0)),
        edge_trigger_ratio=float(raw.get("edge_trigger_ratio", 0.18)),
        mid_close_ratio=float(raw.get("mid_close_ratio", 0.10)),
        breakout_buffer_atr=float(raw.get("breakout_buffer_atr", 0.45)),
        max_pairs_per_day=int(raw.get("max_pairs_per_day", 10)),
        cooldown_bars_after_breakout=int(raw.get("cooldown_bars_after_breakout", 2)),
        deviation=int(raw.get("deviation", 30)),
        magic=int(raw.get("magic", 20260409)),
        loop_seconds=float(raw.get("loop_seconds", 1.0)),
        dry_run=bool(raw.get("dry_run", False)),
        strategy_mode=str(raw.get("strategy_mode", "box")),
        suggest_switch_alert=bool(raw.get("suggest_switch_alert", True)),
        manual_box_enabled=bool(raw.get("manual_box_enabled", False)),
        manual_box_upper=float(raw.get("manual_box_upper", 0.0)),
        manual_box_lower=float(raw.get("manual_box_lower", 0.0)),
    )
    return login, password, server, path, cfg


def connect_mt5(login, password, server, path):
    if not mt5.initialize(path=path):
        raise RuntimeError(f"MT5 初始化失败: {mt5.last_error()}")
    if not mt5.login(login, password=password, server=server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 登录失败: {err}")
    info = mt5.account_info()
    print(f"[MT5] 已连接 账户={info.login} 净值={info.equity:.2f}")


def get_rates(symbol: str, tf_str: str, bars: int):
    tf = TIMEFRAME_MAP.get(str(tf_str).upper())
    if tf is None:
        return None
    return mt5.copy_rates_from_pos(symbol, tf, 0, bars)


def calc_ema(arr: np.ndarray, period: int) -> np.ndarray:
    alpha = 2 / (period + 1)
    out = np.copy(arr).astype(float)
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1 - alpha) * out[i - 1]
    return out


def calc_atr(rates, period: int) -> np.ndarray:
    highs = rates["high"]
    lows = rates["low"]
    closes = rates["close"]
    tr = np.zeros_like(closes, dtype=float)
    tr[0] = highs[0] - lows[0]
    for i in range(1, len(closes)):
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
    out = np.copy(tr)
    for i in range(1, len(tr)):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def get_positions(cfg: BoxHedgeConfig):
    pos = mt5.positions_get(symbol=cfg.symbol)
    if pos is None:
        return []
    return [p for p in pos if p.magic == cfg.magic]


def normalize_volume(cfg: BoxHedgeConfig, volume: float) -> Optional[float]:
    """按交易品种最小步进/上下限归一化手数。"""
    info = mt5.symbol_info(cfg.symbol)
    if info is None:
        print(f"  [手数校验失败] 无法读取品种信息 {cfg.symbol}")
        return None

    step = float(getattr(info, "volume_step", 0.01) or 0.01)
    vmin = float(getattr(info, "volume_min", step) or step)
    vmax = float(getattr(info, "volume_max", max(vmin, step)) or max(vmin, step))

    if step <= 0:
        step = 0.01

    clipped = min(max(float(volume), vmin), vmax)
    units = round(clipped / step)
    normalized = round(units * step, 8)

    if normalized < vmin - 1e-9 or normalized > vmax + 1e-9:
        print(f"  [手数校验失败] volume={volume} 归一化后越界({normalized})")
        return None
    return normalized


def send_market(cfg: BoxHedgeConfig, direction: int, volume: float, comment: str) -> Optional[int]:
    norm_volume = normalize_volume(cfg, volume)
    if norm_volume is None or norm_volume <= 0:
        return None

    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None:
        return None
    order_type = mt5.ORDER_TYPE_BUY if direction == 1 else mt5.ORDER_TYPE_SELL
    price = tick.ask if direction == 1 else tick.bid

    if cfg.dry_run:
        t = int(time.time() * 1000) % 1000000000
        print(f"  [DRY模拟] {'买入' if direction==1 else '卖出'} 手数={norm_volume} 价格={price:.2f} ({comment})")
        return t

    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": cfg.symbol,
        "volume": norm_volume,
        "type": order_type,
        "price": price,
        "deviation": cfg.deviation,
        "magic": cfg.magic,
        "comment": comment,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    r = mt5.order_send(req)
    if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"  [下单失败] ret={r.retcode if r else 'None'}")
        return None
    ticket = int(r.order)
    print(f"  [下单成功] {'BUY' if direction==1 else 'SELL'} ticket={ticket} 手数={norm_volume} 价格={price:.2f} ({comment})")
    return ticket


def close_pos(cfg: BoxHedgeConfig, pos, reason: str, update_stats: bool = True) -> float:
    direction = 1 if pos.type == mt5.ORDER_TYPE_BUY else -1
    order_type = mt5.ORDER_TYPE_SELL if direction == 1 else mt5.ORDER_TYPE_BUY
    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None:
        return 0.0
    price = tick.bid if direction == 1 else tick.ask

    if cfg.dry_run:
        print(f"  [DRY平仓] ticket={pos.ticket} ({reason})")
        return 0.0

    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": cfg.symbol,
        "volume": pos.volume,
        "type": order_type,
        "position": pos.ticket,
        "price": price,
        "deviation": cfg.deviation,
        "magic": cfg.magic,
        "comment": reason,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    r = mt5.order_send(req)
    if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"  [平仓失败] ticket={pos.ticket} ret={r.retcode if r else 'None'} ({reason})")
        return 0.0

    # 估算已实现盈亏：按当前成交价相对开仓价计算（比pos.profit快照更稳）
    info = mt5.symbol_info(cfg.symbol)
    tick_value = float(getattr(info, "trade_tick_value", 0.0) or 0.0) if info else 0.0
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0) if info else 0.0
    entry = float(getattr(pos, "price_open", price) or price)
    volume = float(getattr(pos, "volume", 0.0) or 0.0)

    if tick_value > 0 and tick_size > 0 and volume > 0:
        pnl = ((price - entry) * direction / tick_size) * tick_value * volume
    else:
        pnl = float(getattr(pos, "profit", 0.0) or 0.0)

    pnl = round(float(pnl), 2)
    if update_stats:
        STAT.today_profit += pnl
    print(f"  [平仓] ticket={pos.ticket} 盈亏={pnl:+.2f} ({reason})")
    return pnl


def detect_box(cfg: BoxHedgeConfig):
    # 人工箱体优先
    if cfg.manual_box_enabled and cfg.manual_box_upper > cfg.manual_box_lower > 0:
        upper = float(cfg.manual_box_upper)
        lower = float(cfg.manual_box_lower)
        center = (upper + lower) / 2.0
        width = upper - lower
        rates0 = get_rates(cfg.symbol, cfg.timeframe, max(cfg.atr_period + 20, 60))
        atr0 = 5.0
        if rates0 is not None and len(rates0) > cfg.atr_period + 2:
            atr0 = float(calc_atr(rates0, cfg.atr_period)[-2])
        return {"upper": upper, "lower": lower, "center": center, "width": width, "atr": atr0, "manual": True}

    rates = get_rates(cfg.symbol, cfg.timeframe, cfg.bars)
    if rates is None or len(rates) < max(cfg.box_lookback + 5, 60):
        return None

    closes = rates["close"]
    highs = rates["high"]
    lows = rates["low"]
    atr_arr = calc_atr(rates, cfg.atr_period)
    fast = calc_ema(closes, cfg.ema_fast)
    slow = calc_ema(closes, cfg.ema_slow)

    atr = float(atr_arr[-2])
    if atr <= 0:
        return None

    look = cfg.box_lookback
    hh = float(np.max(highs[-(look+1):-1]))
    ll = float(np.min(lows[-(look+1):-1]))
    width = hh - ll
    ema_spread = abs(float(fast[-2] - slow[-2]))

    is_box = (width <= atr * cfg.max_box_width_atr_mult) and (ema_spread <= atr * cfg.max_ema_spread_atr_mult)
    if not is_box:
        return None

    center = (hh + ll) / 2.0
    return {"upper": hh, "lower": ll, "center": center, "width": width, "atr": atr}


def close_both_legs_with_rollback(cfg: BoxHedgeConfig, buy_pos, sell_pos, reason: str) -> Tuple[bool, float]:
    """双腿平仓（用于突破/异常兜底），返回(是否全部成功, 累计盈亏)。"""
    total = 0.0
    ok = True
    if buy_pos is not None:
        pnl = close_pos(cfg, buy_pos, f"{reason}-BUY")
        if pnl == 0.0 and not cfg.dry_run:
            ok = False
        total += pnl
    if sell_pos is not None:
        pnl = close_pos(cfg, sell_pos, f"{reason}-SELL")
        if pnl == 0.0 and not cfg.dry_run:
            ok = False
        total += pnl
    return ok, round(total, 2)


def risk_block(cfg: BoxHedgeConfig):
    STAT.new_day_check()
    if STAT.cooldown_until and datetime.now() < STAT.cooldown_until:
        return False, f"cooldown until {STAT.cooldown_until.strftime('%H:%M:%S')}"
    # 单日止盈止损已改由 daily_risk（前端配置）统一管理，这里不再用固定金额判断
    if STAT.today_pairs >= cfg.max_pairs_per_day:
        return False, f"daily pairs reached {STAT.today_pairs}"
    return True, ""


def _today_realized(cfg: BoxHedgeConfig) -> float:
    """按 MT5 成交历史统计当日已实现盈亏（与看板口径一致）。"""
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    deals = mt5.history_deals_get(start, now + timedelta(minutes=5)) or []
    rows = [
        {
            "entry": int(d.entry),
            "magic": int(d.magic),
            "time": int(d.time),
            "net": float(d.profit + d.commission + d.swap + getattr(d, "fee", 0.0)),
        }
        for d in deals
        if d.type in (mt5.DEAL_TYPE_BUY, mt5.DEAL_TYPE_SELL)
    ]
    total, _ = daily_risk.realized_today(rows, cfg.magic)
    return total


def daily_guard(cfg: BoxHedgeConfig) -> dict:
    """单日止盈止损：触及阈值即平掉双腿并当日锁单。"""
    realized = _today_realized(cfg)
    floating = sum(float(p.profit) for p in get_positions(cfg))
    entry = daily_risk.get_entry("gold_box_hedge") or {}
    principal = 0.0
    res = daily_risk.evaluate("gold_box_hedge", realized=realized, floating=floating, principal=principal)
    if res["status"] not in ("target", "stop"):
        return res

    label = "单日止盈" if res["status"] == "target" else "单日止损"
    print("\n" + "!" * 64)
    print(f"  [{label}] 触发：{res['reason']}")
    print(f"  已实现={res['realized']:+.2f}  浮动={res['floating']:+.2f}  合计={res['total']:+.2f}")
    print("!" * 64)
    for pos in list(get_positions(cfg)):
        close_pos(cfg, pos, f"{label}强平", update_stats=False)
    daily_risk.mark_triggered("gold_box_hedge", res["status"], res["reason"],
                              res["realized"], res["floating"])
    print(f"  [强平完成] 今日停止开仓")
    return res



def run(cfg: BoxHedgeConfig):
    print("\n" + "#" * 64)
    print(f"  黄金箱体对冲策略已启动  品种={cfg.symbol} 周期={cfg.timeframe} DRY={cfg.dry_run}")
    _le = lot_size.get_entry("gold_box_hedge")
    _lot_txt = (
        f"自定义 {_le.get('fixed_lot')} 手/腿"
        if _le.get("mode") == "fixed"
        else f"沿用配置 {cfg.lot} 手/腿"
    )
    print(f"  手数={_lot_txt}（前端「手数设置」可改，热生效）")
    print("#" * 64)

    while True:
        # 单日止盈止损：已触发则当日不再开仓
        lock = daily_risk.get_lock("gold_box_hedge")
        if lock:
            print(f"[风控] 今日已触发单日{'止盈' if lock.get('kind') == 'target' else '止损'}，停止开仓：{lock.get('reason', '')}")
            time.sleep(max(1.0, cfg.loop_seconds))
            continue
        guard = daily_guard(cfg)
        if guard["status"] in ("target", "stop"):
            time.sleep(max(1.0, cfg.loop_seconds))
            continue

        can, why = risk_block(cfg)
        if not can:
            print(f"[风控] {why}")
            time.sleep(max(1.0, cfg.loop_seconds))
            continue

        box = detect_box(cfg)
        tick = mt5.symbol_info_tick(cfg.symbol)
        if tick is None:
            time.sleep(cfg.loop_seconds)
            continue
        price = (tick.bid + tick.ask) / 2.0

        # 手动模式 + 提示：只提示不自动切换
        if cfg.suggest_switch_alert:
            rates = get_rates(cfg.symbol, cfg.timeframe, max(cfg.bars, 80))
            if rates is not None and len(rates) >= 40:
                closes = rates["close"]
                atr_arr = calc_atr(rates, cfg.atr_period)
                fast = calc_ema(closes, cfg.ema_fast)
                slow = calc_ema(closes, cfg.ema_slow)
                atr_now = float(atr_arr[-2]) if len(atr_arr) >= 3 else 0.0
                spread = abs(float(fast[-2] - slow[-2])) if len(fast) >= 3 else 0.0
                trend_score = (spread / atr_now) if atr_now > 1e-8 else 0.0
                if trend_score > 1.1 and str(cfg.strategy_mode).lower() == "box":
                    print(f"[建议] 当前偏单边(trend_score={trend_score:.2f})，可考虑手动切换 strategy_mode=trend")
                elif trend_score < 0.7 and str(cfg.strategy_mode).lower() == "trend":
                    print(f"[建议] 当前偏震荡(trend_score={trend_score:.2f})，可考虑手动切换 strategy_mode=box")

        positions = get_positions(cfg)
        if str(cfg.strategy_mode).lower() != "box":
            print(f"[模式] 当前为 {cfg.strategy_mode}，箱体对冲不执行开仓")
            time.sleep(cfg.loop_seconds)
            continue

        if STAT.pair is None and not positions:
            if box is not None:
                _le = lot_size.get_entry("gold_box_hedge")
                _base_lot = (
                    float(_le.get("fixed_lot") or cfg.lot)
                    if _le.get("mode") == "fixed"
                    else cfg.lot
                )
                buy_lot = _base_lot
                sell_lot = _base_lot * cfg.hedge_ratio

                bt = send_market(cfg, 1, buy_lot, "BOX-HEDGE-BUY")
                if bt is None:
                    print("  [建仓失败] BUY 未成交，放弃本轮")
                    time.sleep(cfg.loop_seconds)
                    continue

                st = send_market(cfg, -1, sell_lot, "BOX-HEDGE-SELL")
                if st is None:
                    print("  [建仓失败] SELL 未成交，回滚BUY")
                    # 回滚已开腿，避免裸腿风险
                    live_positions = {pp.ticket: pp for pp in get_positions(cfg)}
                    buy_pos = live_positions.get(bt)
                    if buy_pos is not None:
                        close_pos(cfg, buy_pos, "BOX-ROLLBACK-BUY", update_stats=False)
                    time.sleep(cfg.loop_seconds)
                    continue

                STAT.pair = {
                    "buy_ticket": bt,
                    "sell_ticket": st,
                    "buy_closed": False,
                    "sell_closed": False,
                    "upper": box["upper"],
                    "lower": box["lower"],
                    "center": box["center"],
                    "width": box["width"],
                    "atr": box["atr"],
                }
                STAT.today_pairs += 1
                print(f"[开仓] 对冲已建立 上沿={box['upper']:.2f} 下沿={box['lower']:.2f} 中轨={box['center']:.2f} 现价={price:.2f}")
            else:
                print(f"[等待] 未识别有效箱体 价格={price:.2f}")
            time.sleep(cfg.loop_seconds)
            continue

        # 管理已有pair
        if STAT.pair is not None:
            p = STAT.pair
            # 重新读取仓位对象
            pos_map = {pp.ticket: pp for pp in positions}
            buy_pos = pos_map.get(p["buy_ticket"])
            sell_pos = pos_map.get(p["sell_ticket"])

            edge_up = p["upper"] - p["width"] * cfg.edge_trigger_ratio
            edge_dn = p["lower"] + p["width"] * cfg.edge_trigger_ratio
            mid_band = p["width"] * cfg.mid_close_ratio

            # 箱体突破：全部撤退
            if price > p["upper"] + p["atr"] * cfg.breakout_buffer_atr or price < p["lower"] - p["atr"] * cfg.breakout_buffer_atr:
                close_both_legs_with_rollback(cfg, buy_pos, sell_pos, "BOX-breakout")
                STAT.pair = None
                cd = tf_minutes(cfg.timeframe) * max(1, cfg.cooldown_bars_after_breakout)
                STAT.cooldown_until = datetime.now() + timedelta(minutes=cd)
                print(f"[突破] 进入冷却，至 {STAT.cooldown_until.strftime('%H:%M:%S')}")
                time.sleep(cfg.loop_seconds)
                continue

            # 单腿异常兜底：只剩一条腿则平掉残腿并重置
            if (buy_pos is None) != (sell_pos is None):
                if buy_pos is not None:
                    close_pos(cfg, buy_pos, "BOX-orphan-buy")
                if sell_pos is not None:
                    close_pos(cfg, sell_pos, "BOX-orphan-sell")
                STAT.pair = None
                print("[异常] 检测到单腿持仓，已强制平仓并重置")
                time.sleep(cfg.loop_seconds)
                continue

            # 到上沿先收BUY
            if buy_pos is not None and not p["buy_closed"] and price >= edge_up:
                close_pos(cfg, buy_pos, "BOX-upper-take")
                p["buy_closed"] = True

            # 到下沿先收SELL
            if sell_pos is not None and not p["sell_closed"] and price <= edge_dn:
                close_pos(cfg, sell_pos, "BOX-lower-take")
                p["sell_closed"] = True

            # 单腿回中轨收尾
            if p["buy_closed"] and sell_pos is not None and abs(price - p["center"]) <= mid_band:
                close_pos(cfg, sell_pos, "BOX-mid-close-sell")
                STAT.pair = None
            elif p["sell_closed"] and buy_pos is not None and abs(price - p["center"]) <= mid_band:
                close_pos(cfg, buy_pos, "BOX-mid-close-buy")
                STAT.pair = None

            # 双腿都没了（手动干预/异常）
            if (buy_pos is None) and (sell_pos is None):
                STAT.pair = None

            print(f"[持仓管理] 价格={price:.2f} 上沿={p['upper']:.2f} 下沿={p['lower']:.2f} 中轨={p['center']:.2f} 今日盈亏={STAT.today_profit:+.2f}")

        time.sleep(cfg.loop_seconds)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--setting", default="setting.json")
    args = parser.parse_args()

    setting_path = Path(args.setting)
    if not setting_path.exists():
        setting_path = Path(__file__).resolve().parents[2] / "setting.json"

    login, password, server, path, cfg = load_config(setting_path)
    try:
        connect_mt5(login, password, server, path)
        run(cfg)
    except KeyboardInterrupt:
        print("\n[stop] user interrupted")
    finally:
        mt5.shutdown()
        print("[MT5] shutdown")


if __name__ == "__main__":
    main()
