#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gold_donchian.py — 严格执行唐奇安通道的独立黄金策略。

唯一信号来源
------------
1. 只使用已收盘 K 线：MT5 rates 的倒数第二根；倒数第一根是未收盘K线，不参与判定。
2. 上轨 = 信号K线之前 N 根已收盘K线的最高价最大值；下轨同理取最低价最小值。
3. 信号K线收盘价 > 上轨 → 做多；收盘价 < 下轨 → 做空；其余不动。
4. 同向突破不重复开仓；反向突破先平仓，再按同一信号反手。
5. 没有 EMA / RSI / MACD / ATR / 成交量 / 箱体 / 时段 / 冷却等过滤或出场。
   唯一例外是用户在风控页主动启用的账户级风控（单日、单笔止损止盈）；两者默认都关闭。
   单笔止盈止损是可选的叠加保护：关闭时出场只由唐奇安反向信号决定；开启后某一笔
   自身浮盈触线会先平掉该笔，之后仍按下一根收盘K线的唐奇安信号决定是否重新入场。

安全约定
--------
* 默认 dry_run=True，只维护虚拟持仓并打印信号，绝不发送真实订单。
* 切真实下单必须在前端二次确认，且策略处于停止状态；后端会拒绝运行中切换。
* 策略启动或参数变更后，跳过当前已收盘K线，不追溯历史信号，避免启动瞬间补单。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import MetaTrader5 as mt5
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))
import daily_risk  # noqa: E402
import strategy_base  # noqa: E402  基类：全局止盈止损开关（启动时读 setting.json，不热加载）
import donchian_config  # noqa: E402
import lot_size  # noqa: E402
import trade_sl_tp  # noqa: E402
import trailing_stop  # 动态止损（保本 + 移动跟踪，只收紧不放宽）  # noqa: E402
import recovery  # Exness MT5 断线检测与恢复（E2，五策略共用）  # noqa: E402

# ── E2 恢复监控（惰性初始化） ────────────────────────────────────────
STRATEGY_ID = "gold_donchian"
_ROOT = Path(__file__).resolve().parents[2]
_RECOVERY: Optional[recovery.RecoveryMonitor] = None
_CFG_HOLDER: dict = {}

STRATEGY_NAME = "gold_donchian"
_SLTP_PATCH: dict[int, float] = {}
STATE_PATH = Path(__file__).resolve().parents[2] / "runtime" / "donchian_state.json"

TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ══════════════════════════════════════════════════════════════════════
# 纯计算部分：可脱离 MT5 单测，保证严格口径
# ══════════════════════════════════════════════════════════════════════
def donchian_signal(rates: Any, period: int) -> Optional[dict]:
    """从 MT5 rates 计算唐奇安信号。

    rates[-1] = 当前未收盘K线，rates[-2] = 最新已收盘K线。
    通道只取信号K线之前的 period 根，避免把突破当根的高/低计入通道。
    """
    if rates is None or len(rates) < period + 3:
        return None
    highs = np.asarray(rates["high"], dtype=float)
    lows = np.asarray(rates["low"], dtype=float)
    closes = np.asarray(rates["close"], dtype=float)
    if len(closes) < period + 3:
        return None

    window = slice(-(period + 2), -2)
    upper = float(np.max(highs[window]))
    lower = float(np.min(lows[window]))
    close = float(closes[-2])
    if not np.isfinite(upper) or not np.isfinite(lower) or not np.isfinite(close):
        return None

    sig = 1 if close > upper else (-1 if close < lower else 0)
    return {
        "bar_time": int(rates[-2]["time"]),
        "close": close,
        "upper": upper,
        "lower": lower,
        "signal": sig,
    }


# ══════════════════════════════════════════════════════════════════════
# 配置、状态与 MT5
# ══════════════════════════════════════════════════════════════════════
def load_credentials(setting_path: Path) -> tuple[int, str, str, str, int]:
    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    ex = data.get("EXNESS", {})
    section = data.get("EXNESS_DONCHIAN", {})
    cfg = donchian_config.load_config(force=True)
    return (
        int(ex.get("login", 0)),
        str(ex.get("password", "")),
        str(ex.get("server", "")),
        str(ex.get("path", "")),
        int(section.get("magic", cfg["magic"])),
    )


# ══════════════════════════════════════════════════════════════════════
# E2 恢复监控接入（唐奇安信号口径 / magic / 手数 / 止盈止损全部不变）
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
        log(message)


def _relink_mt5(login, password, server, path) -> bool:
    try:
        mt5.shutdown()
    except Exception:
        pass
    try:
        connect_mt5(login, password, server, path)
        return mt5.account_info() is not None
    except Exception as exc:
        log(f"[恢复] 重连 MT5 失败: {exc}")
        return False


def _setup_recovery(login, password, server, path, cfg, magic) -> None:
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
    mon.set_position_filter(symbol=cfg["symbol"], magic=magic)
    mon.set_reconnect_hook(lambda: _relink_mt5(login, password, server, path))
    mon.set_account_hook(lambda: mt5.account_info())
    _CFG_HOLDER.clear()
    _CFG_HOLDER.update({"cfg": cfg, "magic": magic})
    mon.set_positions_hook(lambda: _rec_positions(_CFG_HOLDER["cfg"], _CFG_HOLDER["magic"], mon))
    mon.set_deals_hook(lambda: _rec_sync_deals(_CFG_HOLDER["cfg"], _CFG_HOLDER["magic"], mon))
    mon.set_bars_hook(lambda: _rec_market_ok(_CFG_HOLDER["cfg"], mon))
    mon.set_daily_lock_hook(lambda: daily_risk.get_lock(STRATEGY_ID))
    mon.set_unprotected_hook(lambda: _rec_unprotected(_CFG_HOLDER["cfg"], _CFG_HOLDER["magic"], mon))
    mon.set_log_hook(log)
    _RECOVERY = mon
    try:
        mon.verify_account(mt5.account_info())
    except Exception as exc:
        mon.note_data_fail("account_info", str(exc))
    mon.publish(force=True)


def _rec_positions(cfg, magic, mon):
    try:
        rows = mt5.positions_get(symbol=cfg["symbol"])
    except Exception as exc:
        mon.note_data_fail("positions", str(exc))
        return None
    if rows is None:
        mon.note_data_fail("positions", str(mt5.last_error()))
        return None
    mon.note_data_ok("positions")
    return [p for p in rows if int(p.magic) == int(magic)]


def _rec_unprotected(cfg, magic, mon) -> int:
    rows = _rec_positions(cfg, magic, mon)
    if rows is None:
        return 0
    return sum(1 for p in rows
               if not float(getattr(p, "sl", 0) or 0)
               and not float(getattr(p, "tp", 0) or 0))


def _rec_sync_deals(cfg, magic, mon):
    """恢复期补读当日成交，把成交行交给恢复模块核实原委托。"""
    if cfg["dry_run"]:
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
    period = int(cfg["donchian_period"])
    rates = get_rates(cfg["symbol"], cfg["timeframe"], max(period + 50, 80))
    return rates is not None and len(rates) >= period + 3


_RECOVERABLE_CODES = frozenset({
    "MT5_OFFLINE", "RECOVERING", "ACCOUNT_UNVERIFIED", "RECONCILE_PENDING",
    "DATA_STALE", "HEARTBEAT_EXPIRED",
})


def _rec_loop_tick(cfg, magic) -> None:
    mon = _RECOVERY
    if mon is None:
        return
    _CFG_HOLDER.update({"cfg": cfg, "magic": magic})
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


def connect_mt5(login: int, password: str, server: str, path: str) -> None:
    if not mt5.initialize(path=path):
        raise RuntimeError(f"MT5 初始化失败: {mt5.last_error()}")
    if not mt5.login(login, password=password, server=server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 登录失败: {err}")
    info = mt5.account_info()
    log(f"[MT5] 已连接 账户={info.login} 净值={info.equity:.2f}")


def get_rates(symbol: str, timeframe: str, bars: int) -> Any:
    tf = TIMEFRAME_MAP.get(str(timeframe).upper())
    if tf is None:
        _rec_note_fail("bars", f"不支持的周期 {timeframe}")
        return None
    # 与后端 exness_service.get_klines 一致：终端重启后品种可能不可见，
    # 不先 symbol_select 会出现 copy_rates_from_pos 返回 0 根的典型症状。
    try:
        sym = mt5.symbol_info(symbol)
        if sym is None:
            _rec_note_fail("bars", f"品种不存在或未授权: {symbol}")
            return None
        if not getattr(sym, "visible", False):
            mt5.symbol_select(symbol, True)
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
    except Exception as exc:
        _rec_note_fail("bars", str(exc))
        return None
    if rates is None or len(rates) == 0:
        _rec_note_fail("bars", f"copy_rates_from_pos 返回空: {mt5.last_error()}")
        return None
    # K 线非空但最后一根时间未推进 = 等待新收盘K线（休市同理），不计失败
    _rec_note_ok("bars")
    return rates


def load_virtual_state() -> dict:
    try:
        if STATE_PATH.exists():
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"position": None}


def save_virtual_state(state: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        log(f"[状态] 写入虚拟持仓失败: {exc}")


def get_positions(cfg: dict, magic: int) -> list:
    try:
        rows = mt5.positions_get(symbol=cfg["symbol"])
    except Exception as exc:
        _rec_note_fail("positions", str(exc))
        return []
    if rows is None:
        _rec_note_fail("positions", str(mt5.last_error()))
        return []
    _rec_note_ok("positions")
    return [p for p in rows if int(p.magic) == int(magic)]


def current_side(cfg: dict, magic: int, virtual_state: dict) -> int:
    if cfg["dry_run"]:
        pos = virtual_state.get("position")
        return int(pos.get("side", 0)) if isinstance(pos, dict) else 0
    positions = get_positions(cfg, magic)
    if not positions:
        return 0
    # 多仓位是异常状态，按最早一笔的方向接管，其余由 enforce_one_position 清掉
    p = sorted(positions, key=lambda x: int(x.time))[0]
    return 1 if int(p.type) == mt5.POSITION_TYPE_BUY else -1


def normalize_volume(symbol: str, volume: float) -> Optional[float]:
    info = mt5.symbol_info(symbol)
    if info is None:
        return None
    step = float(getattr(info, "volume_step", 0) or 0.01)
    vmin = float(getattr(info, "volume_min", 0) or 0.01)
    vmax = float(getattr(info, "volume_max", 0) or 100.0)
    if step <= 0:
        step = 0.01
    out = round(max(vmin, min(float(volume), vmax)) / step) * step
    return round(out, 8)


def resolve_volume(cfg: dict) -> Optional[float]:
    entry = lot_size.get_entry(STRATEGY_NAME)
    fallback = float(entry.get("fixed_lot") or 0.01)
    if entry.get("mode") == "fixed":
        return normalize_volume(cfg["symbol"], fallback)
    # 新策略只支持固定手数；异常配置也不回落为 auto
    return normalize_volume(cfg["symbol"], fallback)


def open_position(cfg: dict, magic: int, side: int, virtual_state: dict, reason: str) -> bool:
    # E2 开仓闸门：仅阻止新开仓，反向平仓/单笔风控平仓不受影响
    if _RECOVERY is not None:
        allow, code, why = _RECOVERY.can_open()
        if not allow:
            _rec_log_limited("OPEN_BLOCK", f"{code}:{why}",
                             f"[恢复闸门] 阻止开仓 code={code} reason={why}")
            return False
    volume = resolve_volume(cfg)
    if not volume:
        log(f"[下单失败] 手数无效 symbol={cfg['symbol']}")
        return False
    tick = mt5.symbol_info_tick(cfg["symbol"])
    if tick is None:
        log("[下单失败] 无法读取最新报价")
        return False
    price = float(tick.ask if side == 1 else tick.bid)

    # 服务器硬保护在成交后按实际持仓设置，开仓请求本身不携带 SL/TP。
    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        log("[开仓拦截] 无法读取品种合约信息，不能校验服务器硬 SL/TP")
        return False
    _sltp = trade_sl_tp.get_entry(STRATEGY_NAME)
    if not _sltp.get("enabled") or not _sltp.get("server_sl_tp"):
        log("[开仓拦截] 唐奇安服务器硬 SL/TP 未启用")
        return False
    _srv_sl, _srv_tp = trade_sl_tp.server_levels(_sltp, side, price, volume, sym_info)
    if _srv_sl <= 0 or _srv_tp <= 0:
        log("[开仓拦截] 当前平台参数无法生成有效的服务器硬 SL/TP")
        return False

    if cfg["dry_run"]:
        virtual_state["position"] = {
            "side": side,
            "price": price,
            "volume": volume,
            "opened_at": datetime.now().isoformat(timespec="seconds"),
            "reason": reason,
        }
        save_virtual_state(virtual_state)
        log(f"[DRY开仓] {'BUY' if side == 1 else 'SELL'} {volume}手 @ {price:.2f} ({reason})")
        return True

    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": cfg["symbol"],
        "volume": volume,
        "type": mt5.ORDER_TYPE_BUY if side == 1 else mt5.ORDER_TYPE_SELL,
        "price": price,
        "deviation": int(cfg["deviation"]),
        "magic": int(magic),
        "comment": reason[:27],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    r = mt5.order_send(req)
    if r is None:
        # 空回执：无法证明委托结果，沿用对账拦截
        _rec_note_fail("execution", "order_send 返回 None", pending=None)
        _rec_log_limited("ORDER_SEND_FAIL", "order_send 返回 None", "[下单失败] ret=None")
        return False
    code = r.retcode
    if code in recovery.HARD_REJECT_RETCODES:
        # 明确拒单：终结本次请求，不新增待确认委托，也不自动重发
        _rec_note_terminal(code, getattr(r, "order", None))
        _rec_log_limited("ORDER_REJECTED_TERMINAL", f"retcode={code}",
                         f"[明确拒单] retcode={code}，不新增待确认委托")
        return False
    if code != mt5.TRADE_RETCODE_DONE:
        # 超时 / 部分成交 / 其他未确认返回值：继续按原规则对账
        _rec_note_fail("execution", f"order_send 未确认 ret={code}",
                       pending=getattr(r, "order", None))
        _rec_log_limited("ORDER_SEND_FAIL", f"retcode={code}",
                         f"[下单失败] ret={code} comment={getattr(r, 'comment', '')}")
        return False
    _rec_note_ok("execution")
    log(f"[下单成功] {'BUY' if side == 1 else 'SELL'} ticket={int(r.order)} {volume}手 @ {price:.2f} ({reason})")
    # 成交后按实际开仓价重挂一次，消除滑点造成的金额偏差
    try:
        align_server_levels(cfg, int(r.order), magic)
    except Exception as exc:
        log(f"[单笔风控] 成交后对齐失败 ticket={int(r.order)}: {exc}")
    return True


def close_position(cfg: dict, magic: int, side: int, virtual_state: dict, reason: str) -> bool:
    if cfg["dry_run"]:
        pos = virtual_state.get("position") or {}
        log(f"[DRY平仓] {'BUY' if side == 1 else 'SELL'} @ 开仓价 {float(pos.get('price', 0)):.2f} ({reason})")
        virtual_state["position"] = None
        save_virtual_state(virtual_state)
        return True

    positions = [p for p in get_positions(cfg, magic)
                 if (1 if int(p.type) == mt5.POSITION_TYPE_BUY else -1) == side]
    if not positions:
        return True
    ok = True
    for pos in positions:
        tick = mt5.symbol_info_tick(cfg["symbol"])
        if tick is None:
            ok = False
            continue
        price = float(tick.bid if side == 1 else tick.ask)
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": cfg["symbol"],
            "volume": float(pos.volume),
            "type": mt5.ORDER_TYPE_SELL if side == 1 else mt5.ORDER_TYPE_BUY,
            "position": int(pos.ticket),
            "price": price,
            "deviation": int(cfg["deviation"]),
            "magic": int(magic),
            "comment": reason[:27],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        r = mt5.order_send(req)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            log(f"[平仓失败] ticket={pos.ticket} ret={r.retcode if r else 'None'}")
            ok = False
        else:
            log(f"[平仓成功] ticket={pos.ticket} ({reason})")
    return ok


def enforce_one_position(cfg: dict, magic: int, side: int) -> bool:
    """只保留一笔仓位；这不是信号过滤，是异常仓位清理。"""
    if cfg["dry_run"]:
        return True
    positions = get_positions(cfg, magic)
    if len(positions) <= 1:
        return True
    keep = sorted(positions, key=lambda x: int(x.time))[0]
    ok = True
    for pos in positions:
        if int(pos.ticket) == int(keep.ticket):
            continue
        pos_side = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
        tick = mt5.symbol_info_tick(cfg["symbol"])
        if tick is None:
            ok = False
            continue
        price = float(tick.bid if pos_side == 1 else tick.ask)
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": cfg["symbol"],
            "volume": float(pos.volume),
            "type": mt5.ORDER_TYPE_SELL if pos_side == 1 else mt5.ORDER_TYPE_BUY,
            "position": int(pos.ticket),
            "price": price,
            "deviation": int(cfg["deviation"]),
            "magic": int(magic),
            "comment": "DONCHIAN-DUP-CLOSE",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        r = mt5.order_send(req)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            ok = False
    log(f"[异常清理] 发现 {len(positions)} 笔同策略持仓，保留 ticket={keep.ticket}")
    return ok


# ══════════════════════════════════════════════════════════════════════
# 可选账户级风控：默认关闭，不改变唐奇安信号口径
# ══════════════════════════════════════════════════════════════════════
def align_server_levels(cfg: dict, pos_ticket: int, magic: int) -> bool:
    """成交后按实际开仓价重算并重挂 SL/TP，消除滑点造成的金额偏差。"""
    if cfg["dry_run"] or not pos_ticket:
        return False
    entry = trade_sl_tp.get_entry(STRATEGY_NAME)
    if not bool(entry.get("enabled")) or not bool(entry.get("server_sl_tp")):
        return False
    found = mt5.positions_get(ticket=int(pos_ticket))
    if not found:
        return False
    pos = found[0]
    if pos.symbol != cfg["symbol"] or int(pos.magic) != int(magic):
        return False
    sym_info = mt5.symbol_info(cfg["symbol"])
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
        "symbol": cfg["symbol"],
        "position": int(pos_ticket),
        "sl": float(sl),
        "tp": float(tp),
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        log(f"[服务器硬 SL/TP] 更新失败 ticket={pos_ticket} ret={getattr(res, 'retcode', -1)}，稍后重试")
        return False
    log(f"[服务器硬 SL/TP] ticket={pos_ticket} 开仓={float(pos.price_open):.2f} "
        f"止损 {cur_sl:.2f}→{sl:.2f}  止盈 {cur_tp:.2f}→{tp:.2f}")
    return True


def ensure_server_levels(cfg: dict, magic: int) -> None:
    """按当前平台硬保护配置，为本策略持仓补挂或更新服务器 SL/TP。"""
    if cfg["dry_run"]:
        return
    entry = trade_sl_tp.get_entry(STRATEGY_NAME)
    if not bool(entry.get("enabled")) or not bool(entry.get("server_sl_tp")):
        return
    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        return
    for pos in get_positions(cfg, magic):
        align_server_levels(cfg, int(pos.ticket), magic)


def single_trade_guard(cfg: dict, magic: int, virtual_state: dict) -> bool:
    """单笔止盈止损本地巡检：只平触线的那一笔，返回是否发生了平仓。

    未启用时直接返回 False（保留严格唐奇安口径）；启用后与信号判定并行，
    下一根收盘K线仍会按唐奇安信号决定是否重新入场。
    """
    entry = trade_sl_tp.get_entry(STRATEGY_NAME)
    if not bool(entry.get("enabled")):
        return False
    if cfg["dry_run"]:
        # 模拟仓没有真实的逐笔浮盈，跳过本地判定（服务器挂单同样不适用）
        return False
    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        return False
    ensure_server_levels(cfg, magic)
    positions = get_positions(cfg, magic)
    for pos in positions:
        res = trade_sl_tp.evaluate(entry, float(pos.profit), float(pos.volume), sym_info)
        if res["status"] not in ("stop", "target"):
            continue
        # 只平这一笔：按 ticket 定点平仓，不动其他仓位
        side = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
        tick = mt5.symbol_info_tick(cfg["symbol"])
        if tick is None:
            log(f"[单笔风控] 无法读取报价，跳过平仓 ticket={pos.ticket}")
            continue
        price = float(tick.bid if side == 1 else tick.ask)
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": cfg["symbol"],
            "volume": float(pos.volume),
            "type": mt5.ORDER_TYPE_SELL if side == 1 else mt5.ORDER_TYPE_BUY,
            "position": int(pos.ticket),
            "price": price,
            "deviation": int(cfg["deviation"]),
            "magic": int(magic),
            "comment": "DONCHIAN-SINGLE-TPSL"[:27],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        r = mt5.order_send(req)
        kind = "止盈" if res["status"] == "target" else "止损"
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            log(f"[单笔{kind}] 平仓失败 ticket={pos.ticket} ret={getattr(r, 'retcode', -1)}")
            continue
        log(f"★ 单笔{kind} ticket={pos.ticket} {res['reason']}；已平该笔，其余不变")
        return True
    return False


def _today_realized(magic: int) -> float:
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
    total, _ = daily_risk.realized_today(rows, int(magic))
    return total


def daily_guard(cfg: dict, magic: int, virtual_state: dict) -> bool:
    """返回 True 表示当日锁定，应停止开仓。"""
    lock = daily_risk.get_lock(STRATEGY_NAME)
    if lock:
        return True
    realized = _today_realized(magic)
    floating = sum(float(p.profit) for p in get_positions(cfg, magic)) if not cfg["dry_run"] else 0.0
    entry = daily_risk.get_entry(STRATEGY_NAME) or {}
    principal = daily_risk.strategy_day_balance(mt5) if entry.get("mode") == "principal_pct" else 0.0
    res = daily_risk.evaluate(STRATEGY_NAME, realized=realized, floating=floating, principal=principal)
    if res["status"] == "balance_unavailable":
        return True
    if res["status"] not in ("target", "stop"):
        return False
    label = "单日止盈" if res["status"] == "target" else "单日止损"
    log(f"★ 信号 [{label}] {res['reason']}；强平并停止当日开仓")
    side = current_side(cfg, magic, virtual_state)
    if side:
        close_position(cfg, magic, side, virtual_state, label)
    daily_risk.mark_triggered(STRATEGY_NAME, res["status"], res["reason"], res["realized"], res["floating"])
    return True


# ══════════════════════════════════════════════════════════════════════
# 主循环
# ══════════════════════════════════════════════════════════════════════
def run(magic: int) -> None:
    cfg = donchian_config.load_config(force=True)
    virtual_state = load_virtual_state()
    last_bar_key = ""
    last_cfg_sig = None
    last_heartbeat = 0.0
    last_error_log = 0.0

    log("#" * 64)
    log(f"  唐奇安严格突破策略已启动  品种={cfg['symbol']} 周期={cfg['timeframe']} N={cfg['donchian_period']} DRY={cfg['dry_run']}")
    log("  规则：已收盘K线突破前N根通道 → 同向持有 / 反向平仓并反手；无任何其他指标过滤")
    log("  安全：默认模拟，不追溯启动前的历史信号；真实下单需停止策略后二次确认")
    _sltp_entry = trade_sl_tp.get_entry(STRATEGY_NAME)
    log(f"  可选风控：{trade_sl_tp.describe(_sltp_entry)}（未启用则出场只由唐奇安信号决定）")
    log(f"  {trailing_stop.describe(trailing_stop.get_entry('gold_donchian'))}")
    log("#" * 64)

    while True:
        # ── E2：心跳 / 状态上报 / 开仓闸门与断线重连 ──────────────
        _rec_loop_tick(cfg, magic)

        cfg = donchian_config.load_config()
        cfg_sig = (cfg["symbol"], cfg["timeframe"], int(cfg["donchian_period"]), bool(cfg["dry_run"]))
        if cfg_sig != last_cfg_sig:
            if last_cfg_sig is not None:
                log(f"[配置热生效] {cfg['symbol']} {cfg['timeframe']} N={cfg['donchian_period']} DRY={cfg['dry_run']}；跳过当前K线")
            last_cfg_sig = cfg_sig
            last_bar_key = ""  # 启动/改参数后的第一根只观察，不补历史单

        # 单笔止损止盈巡检（每轮，不受新K线限制；未启用时零开销）
        # ── 动态止损：浮盈达标后保本，再跟随价格移动（只收紧不放宽）──
        trailing_stop.manage("gold_donchian", cfg["symbol"], magic)
        if single_trade_guard(cfg, magic, virtual_state):
            # 刚被单笔风控平掉：本轮不开新仓，等下一根收盘K线的唐奇安信号决定
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue

        period = int(cfg["donchian_period"])
        bars = max(period + 50, 80)
        rates = get_rates(cfg["symbol"], cfg["timeframe"], bars)
        if rates is None or len(rates) < period + 3:
            now = time.time()
            if now - last_error_log >= 60:
                log(f"[等待] K线不足或读取失败 bars={0 if rates is None else len(rates)} 需要≥{period + 3}")
                last_error_log = now
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue

        info = donchian_signal(rates, period)
        if info is None:
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue

        bar_key = f"{cfg['symbol']}|{cfg['timeframe']}|{info['bar_time']}"
        if not last_bar_key:
            last_bar_key = bar_key
            log(f"[启动] 当前已收盘K线 {info['bar_time']} 只作基准，等待下一根收盘再执行")
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue
        if bar_key == last_bar_key:
            now = time.time()
            if now - last_heartbeat >= 60:
                side_now = current_side(cfg, magic, virtual_state)
                log(f"[心跳] 等待新收盘K线 上轨={info['upper']:.2f} 下轨={info['lower']:.2f} 持仓={'多' if side_now == 1 else '空' if side_now == -1 else '无'}")
                last_heartbeat = now
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue

        last_bar_key = bar_key
        direction = int(info["signal"])
        side_text = "多" if direction == 1 else "空" if direction == -1 else "无"
        log(
            f"★ 信号 新收盘K线 {info['bar_time']} 收盘={info['close']:.2f} "
            f"上轨={info['upper']:.2f} 下轨={info['lower']:.2f} 方向={side_text}"
        )

        if daily_guard(cfg, magic, virtual_state):
            log("[风控] 当日已锁定，按账户级风控停止开仓（唐奇安信号仍正常记录）")
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue

        side = current_side(cfg, magic, virtual_state)
        if not enforce_one_position(cfg, magic, side):
            log("[异常清理] 多余仓位未全部平掉，本根K线不执行新信号")
            time.sleep(max(0.2, float(cfg["loop_seconds"])))
            continue

        if direction == 0:
            log("[执行] 收盘未突破，保持原仓位；不设置固定止盈止损或中轨离场")
        elif side == direction:
            log(f"[执行] 已持有{'多' if side == 1 else '空'}仓，同向信号不重复开仓")
        elif side != 0 and side != direction:
            if close_position(cfg, magic, side, virtual_state, "DONCHIAN-REVERSE"):
                open_position(cfg, magic, direction, virtual_state, "DONCHIAN-BREAKOUT")
            else:
                log("[执行] 反向平仓失败，本根K线不反手")
        else:
            open_position(cfg, magic, direction, virtual_state, "DONCHIAN-BREAKOUT")

        time.sleep(max(0.2, float(cfg["loop_seconds"])))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--setting", default="setting.json")
    args = parser.parse_args()
    setting_path = Path(args.setting)
    if not setting_path.exists():
        setting_path = Path(__file__).resolve().parents[2] / "setting.json"
    # 基类：全局止盈止损开关只在进程启动时读一次 setting.json（不热加载）
    strategy_base.StrategyBase.load(setting_path)
    log(f"[全局止盈止损] {strategy_base.StrategyBase.describe()}")
    login, password, server, path, magic = load_credentials(setting_path)
    try:
        connect_mt5(login, password, server, path)
        _setup_recovery(login, password, server, path, donchian_config.load_config(force=True), magic)
        run(magic)
    except KeyboardInterrupt:
        log("[stop] user interrupted")
    finally:
        mt5.shutdown()
        log("[MT5] shutdown")


if __name__ == "__main__":
    main()
