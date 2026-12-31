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
import os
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
import strategy_base  # noqa: E402  基类：全局止盈止损开关（启动时读 setting.json，不热加载）
import lot_size  # 手数模式（按策略独立配置）  # noqa: E402
import trade_sl_tp  # 单笔止损止盈（按策略独立配置）  # noqa: E402
import trailing_stop  # 动态止损（保本 + 移动跟踪，只收紧不放宽）  # noqa: E402
import hot_config  # setting.json 交易参数热读取  # noqa: E402
import recovery  # Exness MT5 断线检测与恢复（E2，五策略共用）  # noqa: E402

# ── E2 恢复监控（惰性初始化） ────────────────────────────────────────
STRATEGY_ID = "gold_box_hedge"
_ROOT = Path(__file__).resolve().parents[2]
_RECOVERY: Optional[recovery.RecoveryMonitor] = None
_CFG_HOLDER: dict = {}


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
    box_lookback: int = 40          # 兼容旧配置（新算法用扫描区间）
    box_scan_min: int = 20          # 自适应窗口：最小根数
    box_scan_max: int = 80          # 自适应窗口：最大根数
    box_scan_step: int = 5
    max_box_width_atr_mult: float = 6.0    # 区间高度 / ATR 上限（40 根极差天然是 4~8 倍 ATR）
    max_ema_spread_atr_mult: float = 1.0   # 快慢均线粘合上限（同时计入评分）
    min_box_touches: int = 2        # 上下沿各至少被触碰几次
    box_touch_ratio: float = 0.15   # 距边沿多少比例算"触碰"
    max_box_slope_atr: float = 1.2  # 保留兼容
    max_box_drift_atr: float = 1.2  # 整段区间内累计漂移上限（单位 ATR）
    box_width_pct_max: float = 0.30  # 宽度在近期历史中的分位上限（0~1，越低越严）
    box_hist_bars: int = 400        # 计算分位用的历史长度
    min_box_score: float = 55.0     # 综合评分门槛（0-100）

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
_SLTP_PATCH: dict[int, float] = {}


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
        max_box_width_atr_mult=float(raw.get("max_box_width_atr_mult", 6.0)),
        max_ema_spread_atr_mult=float(raw.get("max_ema_spread_atr_mult", 1.0)),
        box_scan_min=int(raw.get("box_scan_min", 20)),
        box_scan_max=int(raw.get("box_scan_max", 80)),
        box_scan_step=int(raw.get("box_scan_step", 5)),
        min_box_touches=int(raw.get("min_box_touches", 2)),
        box_touch_ratio=float(raw.get("box_touch_ratio", 0.15)),
        max_box_slope_atr=float(raw.get("max_box_slope_atr", 1.2)),
        max_box_drift_atr=float(raw.get("max_box_drift_atr", 1.2)),
        box_width_pct_max=float(raw.get("box_width_pct_max", 0.30)),
        box_hist_bars=int(raw.get("box_hist_bars", 400)),
        min_box_score=float(raw.get("min_box_score", 55.0)),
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


# ══════════════════════════════════════════════════════════════════════
# E2 恢复监控接入（箱体逻辑 / magic / 手数 / 止盈止损全部保持不变）
# ══════════════════════════════════════════════════════════════════════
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
    """恢复期补读当日成交，把成交行交给恢复模块核实原委托。

    读取成功只代表历史可读；执行拦截是否解除由恢复模块按所属委托编号判定。
    dry_run 没有真实成交，返回空列表即可（不冒充已核实）。
    """
    if cfg.dry_run:
        return {"ok": True, "deals": []}
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        deals = mt5.history_deals_get(start, now + timedelta(minutes=5))
    except Exception as exc:
        deals = None
        mon.note_data_fail("deals", str(exc))
    if deals is None:
        mon.note_data_fail("deals", f"history_deals_get 返回 None: {mt5.last_error()}")
        return {"ok": False, "deals": []}
    return {"ok": True, "deals": list(deals)}


def _rec_market_ok(cfg, mon) -> bool:
    rates = get_rates(cfg.symbol, cfg.timeframe, 60)
    return rates is not None and len(rates) > 0


_RECOVERABLE_CODES = frozenset({
    "MT5_OFFLINE", "RECOVERING", "ACCOUNT_UNVERIFIED", "RECONCILE_PENDING",
    "DATA_STALE", "HEARTBEAT_EXPIRED",
})


def _rec_loop_tick(cfg) -> None:
    mon = _RECOVERY
    if mon is None:
        return
    _CFG_HOLDER["cfg"] = cfg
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
        _rec_note_fail("bars", f"不支持的周期 {tf_str}")
        return None
    try:
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
    except Exception as exc:
        _rec_note_fail("bars", str(exc))
        return None
    if rates is None or len(rates) == 0:
        _rec_note_fail("bars", f"copy_rates_from_pos 返回空: {mt5.last_error()}")
        return None
    # K 线非空但最后一根时间未推进 = 等待新K线/休市，不计读取失败
    _rec_note_ok("bars")
    return rates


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


_BOX_PAIR_FILE = Path(__file__).resolve().parents[2] / "runtime" / "box_pair.json"


def save_pair_file(pair: dict) -> None:
    """把当前对冲对写到 runtime/box_pair.json，供重启后接管。"""
    try:
        _BOX_PAIR_FILE.parent.mkdir(parents=True, exist_ok=True)
        _BOX_PAIR_FILE.write_text(json.dumps(pair, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        print(f"  [状态] 保存对冲状态失败: {exc}")


def clear_pair_file() -> None:
    try:
        if _BOX_PAIR_FILE.exists():
            _BOX_PAIR_FILE.unlink()
    except Exception:
        pass


def load_pair_file() -> Optional[dict]:
    try:
        if _BOX_PAIR_FILE.exists():
            return json.loads(_BOX_PAIR_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


def recover_pair(cfg: BoxHedgeConfig) -> None:
    """重启后接管已有对冲腿，避免双腿变成无人管理的孤儿仓。"""
    positions = get_positions(cfg)
    if not positions:
        clear_pair_file()
        return

    ids = {p.ticket for p in positions}
    saved = load_pair_file()
    if saved and (saved.get("buy_ticket") in ids or saved.get("sell_ticket") in ids):
        saved["buy_closed"] = saved.get("buy_ticket") not in ids
        saved["sell_closed"] = saved.get("sell_ticket") not in ids
        STAT.pair = saved
        save_pair_file(saved)
        print(
            f"[恢复] 已接管对冲 BUY={saved.get('buy_ticket')}({'持' if not saved['buy_closed'] else '已平'}) "
            f"SELL={saved.get('sell_ticket')}({'持' if not saved['sell_closed'] else '已平'}) "
            f"区间 {saved['lower']:.2f}-{saved['upper']:.2f}"
        )
        return

    buys = [p for p in positions if p.type == mt5.POSITION_TYPE_BUY]
    sells = [p for p in positions if p.type == mt5.POSITION_TYPE_SELL]
    if len(positions) == 2 and len(buys) == 1 and len(sells) == 1:
        b, s = buys[0], sells[0]
        rates = get_rates(cfg.symbol, cfg.timeframe, max(60, cfg.box_scan_max + 20))
        atr = float(calc_atr(rates, cfg.atr_period)[-2]) if rates is not None and len(rates) >= 3 else 0.0
        pad = atr * 2.0 if atr > 0 else 5.0
        hi = max(b.price_open, s.price_open) + pad
        lo = min(b.price_open, s.price_open) - pad
        STAT.pair = {
            "buy_ticket": b.ticket,
            "sell_ticket": s.ticket,
            "buy_closed": False,
            "sell_closed": False,
            "upper": hi,
            "lower": lo,
            "center": (hi + lo) / 2.0,
            "width": hi - lo,
            "atr": atr if atr > 0 else pad / 2.0,
        }
        save_pair_file(STAT.pair)
        print(f"[恢复] 无状态文件，按持仓重建区间 {lo:.2f}-{hi:.2f}（ATR {atr:.2f}）")
        return

    for p_ in positions:
        print(f"[恢复] 持仓无法配对 ticket={p_.ticket} {p_.type} {p_.volume}，立即平仓")
        close_pos(cfg, p_, "BOX-recover-orphan")
    clear_pair_file()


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


# ══════════════════════════════════════════════════════════════════════
# 可选单笔止损止盈：默认关闭，不改变箱体自身的进出场逻辑
# ══════════════════════════════════════════════════════════════════════
def align_single_levels(cfg: BoxHedgeConfig, pos_ticket: int) -> bool:
    """成交后按实际开仓价重算并重挂 SL/TP，消除滑点造成的金额偏差。"""
    if cfg.dry_run or not pos_ticket:
        return False
    entry = trade_sl_tp.get_entry("gold_box_hedge")
    if not bool(entry.get("enabled")) or not bool(entry.get("server_sl_tp")):
        return False
    found = mt5.positions_get(ticket=int(pos_ticket))
    if not found:
        return False
    pos = found[0]
    if pos.symbol != cfg.symbol or int(pos.magic) != cfg.magic:
        return False
    sym_info = mt5.symbol_info(cfg.symbol)
    if sym_info is None:
        return False
    direction = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
    sl, tp = trade_sl_tp.server_levels(
        entry, direction, float(pos.price_open), float(pos.volume), sym_info
    )
    if not sl and not tp:
        return False
    cur_sl = float(pos.sl or 0.0)
    cur_tp = float(pos.tp or 0.0)
    # 动态止损（trailing_stop）已把 SL 推到更有利位置时，绝不能顶回固定距离
    if cur_sl > 0 and sl > 0 and (cur_sl - sl) * direction > 0:
        sl = cur_sl
    point = float(getattr(sym_info, "point", 0.01) or 0.01)
    tol = max(point * 2, 0.02)
    if abs(cur_sl - sl) <= tol and abs(cur_tp - tp) <= tol:
        return False
    now = time.time()
    if now - _SLTP_PATCH.get(int(pos.ticket), 0.0) < 30.0:
        return False
    _SLTP_PATCH[int(pos.ticket)] = now
    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": cfg.symbol,
        "position": int(pos_ticket),
        "sl": float(sl),
        "tp": float(tp),
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"  [服务器硬 SL/TP] 更新失败 ticket={pos_ticket} ret={getattr(res, 'retcode', -1)}，稍后重试")
        return False
    print(f"  [服务器硬 SL/TP] ticket={pos_ticket} 开仓={float(pos.price_open):.2f} "
          f"止损 {cur_sl:.2f}→{sl:.2f}  止盈 {cur_tp:.2f}→{tp:.2f}")
    return True


def ensure_single_levels(cfg: BoxHedgeConfig, positions) -> None:
    """为本策略持仓按当前配置补挂或更新服务器硬 SL/TP。"""
    if cfg.dry_run:
        return
    for pos in positions:
        align_single_levels(cfg, int(pos.ticket))


def single_trade_guard(cfg: BoxHedgeConfig, positions) -> set:
    """单笔止损止盈本地巡检：只平触线的那一腿，返回被本模块平掉的 ticket 集合。

    未启用时返回空集合（箱体出场逻辑完全不变）。返回集合用于让持仓管理区
    更新 pair 的 buy_closed / sell_closed 标志，避免被 orphan 兜底误判为残腿。
    """
    entry = trade_sl_tp.get_entry("gold_box_hedge")
    if not bool(entry.get("enabled")) or cfg.dry_run or not positions:
        return set()
    sym_info = mt5.symbol_info(cfg.symbol)
    if sym_info is None:
        return set()
    ensure_single_levels(cfg, positions)
    closed: set = set()
    for pos in positions:
        res = trade_sl_tp.evaluate(entry, float(pos.profit), float(pos.volume), sym_info)
        if res["status"] not in ("stop", "target"):
            continue
        ticket = int(pos.ticket)
        pnl = close_pos(cfg, pos, f"单笔{'止盈' if res['status'] == 'target' else '止损'}")
        if pnl == 0.0 and float(getattr(pos, "profit", 0.0)) != 0.0:
            # close_pos 返回 0 也可能是刚好盈亏平衡；用持仓是否还在判断更可靠
            still = mt5.positions_get(ticket=ticket)
            if still:
                continue
        closed.add(ticket)
        print(f"  [单笔风控] ticket={ticket} {res['reason']}；已平该腿，另一腿按箱体逻辑收尾")
    return closed


def send_market(cfg: BoxHedgeConfig, direction: int, volume: float, comment: str) -> Optional[int]:
    norm_volume = normalize_volume(cfg, volume)
    if norm_volume is None or norm_volume <= 0:
        return None

    tick = mt5.symbol_info_tick(cfg.symbol)
    if tick is None:
        return None
    order_type = mt5.ORDER_TYPE_BUY if direction == 1 else mt5.ORDER_TYPE_SELL
    price = tick.ask if direction == 1 else tick.bid

    # E2 开仓闸门：仅拦截新开仓，不影响 close_pos 的平仓/风控能力
    if _RECOVERY is not None:
        allow, code, why = _RECOVERY.can_open()
        if not allow:
            _rec_log_limited("OPEN_BLOCK", f"{code}:{why}",
                             f"  [恢复闸门] 阻止开仓 code={code} reason={why}")
            return None

    if cfg.dry_run:
        t = int(time.time() * 1000) % 1000000000
        print(f"  [DRY模拟] {'买入' if direction==1 else '卖出'} 手数={norm_volume} 价格={price:.2f} ({comment})")
        return t

    # 服务器硬保护在成交后按实际持仓设置，开仓请求本身不携带 SL/TP。
    sym_info = mt5.symbol_info(cfg.symbol)
    if sym_info is None:
        print("  [开仓拦截] 无法读取品种合约信息，不能校验服务器硬 SL/TP")
        return None
    _sltp = trade_sl_tp.get_entry("gold_box_hedge")
    if not _sltp.get("enabled") or not _sltp.get("server_sl_tp"):
        print("  [开仓拦截] 箱体对冲服务器硬 SL/TP 未启用")
        return None
    _srv_sl, _srv_tp = trade_sl_tp.server_levels(_sltp, direction, price, norm_volume, sym_info)
    if _srv_sl <= 0 or _srv_tp <= 0:
        print("  [开仓拦截] 当前平台参数无法生成有效的服务器硬 SL/TP")
        return None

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
    if r is None:
        # 空回执：无法证明委托结果，沿用对账拦截
        _rec_note_fail("execution", "order_send 返回 None", pending=None)
        _rec_log_limited("ORDER_SEND_FAIL", "order_send 返回 None",
                         "  [下单失败] ret=None")
        return None
    code = r.retcode
    if code in recovery.HARD_REJECT_RETCODES:
        # 明确拒单：终结本次请求，不新增待确认委托，也不自动重发
        _rec_note_terminal(code, getattr(r, "order", None))
        _rec_log_limited("ORDER_REJECTED_TERMINAL", f"retcode={code}",
                         f"  [明确拒单] retcode={code}，不新增待确认委托")
        return None
    if code != mt5.TRADE_RETCODE_DONE:
        # 超时 / 部分成交 / 其他未确认返回值：继续按原规则对账
        _rec_note_fail("execution", f"order_send 未确认 ret={code}",
                       pending=getattr(r, "order", None))
        _rec_log_limited("ORDER_SEND_FAIL", f"retcode={code}",
                         f"  [下单失败] ret={code}")
        return None
    _rec_note_ok("execution")
    ticket = int(r.order)
    print(f"  [下单成功] {'BUY' if direction==1 else 'SELL'} ticket={ticket} 手数={norm_volume} 价格={price:.2f} ({comment})")
    # 成交后按实际开仓价重挂，消除滑点造成的金额偏差
    try:
        align_single_levels(cfg, ticket)
    except Exception as exc:
        print(f"  [单笔风控] 成交后对齐失败 ticket={ticket}: {exc}")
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


_LAST_BOX_REASON = ""
_LAST_BOX_LOG: dict = {}


def gb_reason() -> str:
    return _LAST_BOX_REASON or "未知"


def _width_percentile(highs, lows, look: int, width: float, hist_bars: int):
    """当前区间宽度在「同样 look 根」的历史区间宽度分布中的分位（0~1，越小越窄）。"""
    hi = np.asarray(highs, dtype=float)
    lo = np.asarray(lows, dtype=float)
    n = len(hi)
    if n < look + 20:
        return None

    start = max(look, n - max(hist_bars, 120))
    widths = []
    # 用滑动窗口统计历史同长度区间的宽度
    from numpy.lib.stride_tricks import sliding_window_view

    seg_hi = hi[start - look:]
    seg_lo = lo[start - look:]
    if len(seg_hi) < look:
        return None
    win_hi = sliding_window_view(seg_hi, look)
    win_lo = sliding_window_view(seg_lo, look)
    widths = (win_hi.max(axis=1) - win_lo.min(axis=1))
    if widths.size == 0:
        return None
    return float((widths <= width).mean())


def analyze_box(highs, lows, closes, atr: float, cfg: BoxHedgeConfig):
    """纯函数：在 [box_scan_min, box_scan_max] 里找最像箱体的一段，返回 (box, 说明)。

    评分（0-100）：
      宽度 35 —— 区间高度 / ATR，越窄越高
      触碰 30 —— 上下沿各被触碰的次数（各 3 次满分）
      贴合 20 —— 收盘落在区间内部（去掉上下 10% 缓冲）的比例
      平缓 15 —— 收盘线性回归斜率 / ATR，越平越高
    硬条件：宽度 ≤ 上限、上下沿触碰各 ≥ min_box_touches、斜率 ≤ 上限、EMA 粘合 ≤ 上限。
    """
    n = len(closes)
    if n < cfg.box_scan_min + 3 or atr <= 0:
        return None, "K 线不足"

    hi = np.asarray(highs, dtype=float)
    lo = np.asarray(lows, dtype=float)
    cl = np.asarray(closes, dtype=float)

    fast = calc_ema(cl, cfg.ema_fast)
    slow = calc_ema(cl, cfg.ema_slow)
    spread = abs(float(fast[-2] - slow[-2]))
    if spread > atr * cfg.max_ema_spread_atr_mult:
        return None, f"EMA 未粘合({spread / atr:.2f}ATR>上限{cfg.max_ema_spread_atr_mult})"

    upper_scan = min(cfg.box_scan_max, n - 2)
    if upper_scan < cfg.box_scan_min:
        return None, "K 线不足"

    best = None
    best_score = -1.0
    best_detail = ""
    rejects: list[str] = []

    for look in range(cfg.box_scan_min, upper_scan + 1, max(cfg.box_scan_step, 1)):
        hs = hi[-look:]
        ls = lo[-look:]
        cs = cl[-look:]
        hh = float(hs.max())
        ll = float(ls.min())
        width = hh - ll
        if width <= 0:
            continue

        wr = width / atr
        # 绝对阈值 + 相对分位：波动整体放大时，只要这段是近期「最窄的那一档」也算箱体
        if wr > cfg.max_box_width_atr_mult:
            pct = _width_percentile(hi, lo, look, width, cfg.box_hist_bars)
            if pct is None or pct > cfg.box_width_pct_max:
                _pct_txt = "—" if pct is None else f"{pct * 100:.0f}%"
                rejects.append(f"{look}根宽{wr:.1f}(分位{_pct_txt})")
                continue

        tol = width * cfg.box_touch_ratio
        up = int((hs >= hh - tol).sum())
        dn = int((ls <= ll + tol).sum())
        if up < cfg.min_box_touches or dn < cfg.min_box_touches:
            rejects.append(f"{look}根触碰{up}/{dn}")
            continue

        buf = width * 0.10
        inside = float(((cs >= ll + buf) & (cs <= hh - buf)).mean())
        slope_per_bar = abs(float(np.polyfit(np.arange(look), cs, 1)[0]))
        drift = slope_per_bar * look / atr          # 整段累计漂移（ATR 倍数）
        if drift > cfg.max_box_drift_atr:
            rejects.append(f"{look}根漂移{drift:.1f}")
            continue

        score = (
            # 宽度评分用绝对刻度（3ATR 满分 → 10ATR 归零），不再随上限变化，
            # 否则调上限会让同一段行情的评分跳变、阈值失去可比性
            max(0.0, min(1.0, (10.0 - wr) / 7.0)) * 30.0
            + min(up, 3) / 3.0 * 12.5
            + min(dn, 3) / 3.0 * 12.5
            + inside * 20.0
            + max(0.0, 1.0 - drift / max(cfg.max_box_drift_atr, 1e-9)) * 15.0
            + max(0.0, 1.0 - spread / max(atr * cfg.max_ema_spread_atr_mult, 1e-9)) * 10.0
        )
        if score > best_score:
            best_score = score
            best = {
                "upper": hh,
                "lower": ll,
                "center": (hh + ll) / 2.0,
                "width": width,
                "atr": atr,
                "look": look,
                "score": round(score, 1),
                "touches": (up, dn),
                "slope": round(slope_per_bar, 3),
                "drift": round(drift, 2),
            }
            best_detail = (
                f"{look}根 宽{wr:.1f}ATR 触碰{up}/{dn} 漂移{drift:.1f} 评分{score:.0f}"
            )

    if best is None:
        tail = "，".join(rejects[-2:]) if rejects else "无合格候选"
        return None, tail
    if best_score < cfg.min_box_score:
        return None, f"最佳 {best_detail}（门槛 {cfg.min_box_score:.0f}）"
    return best, best_detail


def detect_box(cfg: BoxHedgeConfig):
    """识别箱体：人工箱体优先，否则自适应窗口 + 打分。"""
    global _LAST_BOX_REASON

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
        _LAST_BOX_REASON = "人工箱体"
        return {"upper": upper, "lower": lower, "center": center, "width": width,
                "atr": atr0, "manual": True, "score": 100.0, "look": 0}

    rates = get_rates(cfg.symbol, cfg.timeframe, max(cfg.bars, cfg.box_scan_max + 20))
    if rates is None or len(rates) < cfg.box_scan_min + 5:
        _LAST_BOX_REASON = "K 线不足"
        return None

    atr_arr = calc_atr(rates, cfg.atr_period)
    atr = float(atr_arr[-2]) if len(atr_arr) >= 3 else 0.0
    box, reason = analyze_box(rates["high"], rates["low"], rates["close"], atr, cfg)
    _LAST_BOX_REASON = reason
    return box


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
    try:
        deals = mt5.history_deals_get(start, now + timedelta(minutes=5))
    except Exception as exc:
        deals = None
        _rec_note_fail("deals", str(exc))
    if deals is None:
        _rec_note_fail("deals", f"history_deals_get 返回 None: {mt5.last_error()}")
        deals = []
    else:
        _rec_note_ok("deals")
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
    principal = daily_risk.strategy_day_balance(mt5) if entry.get("mode") == "principal_pct" else 0.0
    res = daily_risk.evaluate("gold_box_hedge", realized=realized, floating=floating, principal=principal)
    if res["status"] == "balance_unavailable":
        return res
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



def run(cfg: BoxHedgeConfig, cfg_reloader: "hot_config.StrategyConfigReloader | None" = None):
    print("\n" + "#" * 64)
    print(f"  黄金箱体对冲策略已启动  品种={cfg.symbol} 周期={cfg.timeframe} DRY={cfg.dry_run}")
    _le = lot_size.get_entry("gold_box_hedge")
    _lot_txt = (
        f"自定义 {_le.get('fixed_lot')} 手/腿"
        if _le.get("mode") == "fixed"
        else f"沿用配置 {cfg.lot} 手/腿"
    )
    print(f"  手数={_lot_txt}（前端「手数设置」可改，热生效）")
    _sltp_entry = trade_sl_tp.get_entry("gold_box_hedge")
    print(f"  可选风控：{trade_sl_tp.describe(_sltp_entry)}（未启用则出场只由箱体逻辑决定）")
    print(f"  {trailing_stop.describe(trailing_stop.get_entry('gold_box_hedge'))}")
    print("#" * 64)
    recover_pair(cfg)
    try:
        STAT.today_profit = _today_realized(cfg)
        if STAT.today_profit:
            print(f"[恢复] 今日已实现 {STAT.today_profit:+.2f} USD")
    except Exception as exc:
        print(f"[恢复] 读取今日已实现失败: {exc}")

    while True:
        # ── E2：心跳 / 状态上报 / 开仓闸门与断线重连 ──────────────
        _rec_loop_tick(cfg)

        # 配置热读取：改 setting.json 后下一轮生效，无需重启
        if cfg_reloader is not None:
            cfg = cfg_reloader.refresh(cfg)

        # 单日止盈止损：已触发则当日不再开仓
        # ── 动态止损：浮盈达标后保本，再跟随价格移动（只收紧不放宽）──
        trailing_stop.manage("gold_box_hedge", cfg.symbol, cfg.magic)
        lock = daily_risk.get_lock("gold_box_hedge")
        if lock:
            print(f"[风控] 今日已触发单日{'止盈' if lock.get('kind') == 'target' else '止损'}，停止开仓：{lock.get('reason', '')}")
            time.sleep(max(1.0, cfg.loop_seconds))
            continue
        guard = daily_guard(cfg)
        if guard["status"] in ("target", "stop", "balance_unavailable"):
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

        # 单笔止损止盈巡检（每轮，未启用时零开销）
        single_closed = single_trade_guard(cfg, positions)
        if single_closed and STAT.pair is not None:
            p = STAT.pair
            if int(p.get("buy_ticket", 0)) in single_closed:
                p["buy_closed"] = True
            if int(p.get("sell_ticket", 0)) in single_closed:
                p["sell_closed"] = True
            save_pair_file(p)
            # 重新取持仓，后续箱体收尾逻辑按最新状态判断
            positions = get_positions(cfg)

        if str(cfg.strategy_mode).lower() != "box":
            print(f"[模式] 当前为 {cfg.strategy_mode}，箱体对冲不执行开仓")
            time.sleep(cfg.loop_seconds)
            continue

        if STAT.pair is None and not positions:
            if box is not None:
                # 价格贴边说明随时可能突破，先不开（留 12% 缓冲）
                _pos_in_box = (price - box["lower"]) / max(box["width"], 1e-9)
                if _pos_in_box < 0.12 or _pos_in_box > 0.88:
                    _edge = "下沿" if _pos_in_box < 0.12 else "上沿"
                    print(
                        f"[等待] 箱体已识别但价格贴近{_edge} "
                        f"(位置 {_pos_in_box * 100:.0f}%) 上={box['upper']:.2f} 下={box['lower']:.2f} 价格={price:.2f}"
                    )
                    time.sleep(cfg.loop_seconds)
                    continue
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
                save_pair_file(STAT.pair)
                STAT.today_pairs += 1
                _q = box.get("score")
                _look = box.get("look")
                _q_txt = f" 评分={_q:.0f}/{_look}根" if _q is not None else ""
                print(
                    f"[开仓] 对冲已建立 上沿={box['upper']:.2f} 下沿={box['lower']:.2f} "
                    f"中轨={box['center']:.2f} 现价={price:.2f}{_q_txt}"
                )
            else:
                _now = time.time()
                if _now - _LAST_BOX_LOG.get("ts", 0.0) >= 60.0:
                    _LAST_BOX_LOG["ts"] = _now
                    print(f"[等待] 未识别有效箱体 价格={price:.2f} 原因={gb_reason()}")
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
                ok_all, pnl_all = close_both_legs_with_rollback(cfg, buy_pos, sell_pos, "BOX-breakout")
                if not ok_all:
                    # 有腿没平掉：保留状态，下一轮继续尝试，避免变成无人管理的裸腿
                    print(f"[突破] 平仓未全部成功（本轮合计 {pnl_all:+.2f}），保留状态下轮重试")
                    time.sleep(cfg.loop_seconds)
                    continue
                STAT.pair = None
                clear_pair_file()
                cd = tf_minutes(cfg.timeframe) * max(1, cfg.cooldown_bars_after_breakout)
                STAT.cooldown_until = datetime.now() + timedelta(minutes=cd)
                print(f"[突破] 进入冷却，至 {STAT.cooldown_until.strftime('%H:%M:%S')}")
                time.sleep(cfg.loop_seconds)
                continue

            # 单腿异常兜底：只剩一条腿则平掉残腿并重置
            _single_leg_by_design = p.get("buy_closed") or p.get("sell_closed")
            if (buy_pos is None) != (sell_pos is None) and not _single_leg_by_design:
                if buy_pos is not None:
                    close_pos(cfg, buy_pos, "BOX-orphan-buy")
                if sell_pos is not None:
                    close_pos(cfg, sell_pos, "BOX-orphan-sell")
                STAT.pair = None
                clear_pair_file()
                print("[异常] 检测到单腿持仓，已强制平仓并重置")
                time.sleep(cfg.loop_seconds)
                continue

            # 到上沿先收BUY
            if buy_pos is not None and not p["buy_closed"] and price >= edge_up:
                close_pos(cfg, buy_pos, "BOX-upper-take")
                p["buy_closed"] = True
                save_pair_file(p)

            # 到下沿先收SELL
            if sell_pos is not None and not p["sell_closed"] and price <= edge_dn:
                close_pos(cfg, sell_pos, "BOX-lower-take")
                p["sell_closed"] = True
                save_pair_file(p)

            # 单腿回中轨收尾
            if p["buy_closed"] and sell_pos is not None and abs(price - p["center"]) <= mid_band:
                close_pos(cfg, sell_pos, "BOX-mid-close-sell")
                STAT.pair = None
                clear_pair_file()
            elif p["sell_closed"] and buy_pos is not None and abs(price - p["center"]) <= mid_band:
                close_pos(cfg, buy_pos, "BOX-mid-close-buy")
                STAT.pair = None
                clear_pair_file()

            # 双腿都没了（手动干预/异常）
            if (buy_pos is None) and (sell_pos is None):
                STAT.pair = None
                clear_pair_file()

            print(f"[持仓管理] 价格={price:.2f} 上沿={p['upper']:.2f} 下沿={p['lower']:.2f} 中轨={p['center']:.2f} 今日盈亏={STAT.today_profit:+.2f}")

        time.sleep(cfg.loop_seconds)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--setting", default="setting.json")
    args = parser.parse_args()

    setting_path = Path(args.setting)
    if not setting_path.exists():
        setting_path = Path(__file__).resolve().parents[2] / "setting.json"

    # 基类：全局止盈止损开关只在进程启动时读一次 setting.json（不热加载）
    strategy_base.StrategyBase.load(setting_path)
    print(f"[全局止盈止损] {strategy_base.StrategyBase.describe()}")

    login, password, server, path, cfg = load_config(setting_path)
    cfg_reloader = hot_config.StrategyConfigReloader("黄金箱体对冲", setting_path, load_config)
    try:
        connect_mt5(login, password, server, path)
        _setup_recovery(login, password, server, path, cfg)
        run(cfg, cfg_reloader)
    except KeyboardInterrupt:
        print("\n[stop] user interrupted")
    finally:
        mt5.shutdown()
        print("[MT5] shutdown")


if __name__ == "__main__":
    main()
