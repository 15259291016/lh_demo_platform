#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""usoil_regime_15m.py — USOIL 15 分钟状态预测策略（演示版）。

它做什么
--------
1. 每根已收盘 M1 K 线，取「该K线及之前」的数据算特征（严格因果）。
2. 调用预测器，得到未来 15 分钟属于 拉升 / 洗盘 / 下跌 的概率。
3. 按阈值决策：拉升做多、下跌做空、洗盘不开新仓；反向信号先平后反手。
4. 把每次预测与事后真实标签落盘，供后续评估（预测 vs 实际）。

它不做什么
----------
* 默认 dry_run=True，只维护虚拟持仓并打印决策，不发任何真实订单。
* 预测器默认是**占位规则（stub），不是模型**。非 dry_run 下使用占位预测器
  会直接拒绝启动——占位实现绝不能被当成模型下真单。
* 只用已收盘K线：rates[-1] 是未收盘K线，一律丢弃，不参与特征与判定。

运行
----
    python usoil_regime_15m.py --selftest          # 离线自测，不连 MT5
    python usoil_regime_15m.py --once              # 连 MT5 跑一轮后退出（只读+虚拟持仓）
    python usoil_regime_15m.py                     # 持续运行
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

import numpy as np

_STRATEGY_DIR = Path(__file__).resolve().parent
_STRATEGIES_DIR = _STRATEGY_DIR.parent.parent      # strategies/
_ROOT = _STRATEGIES_DIR.parent                     # 项目根

sys.path.insert(0, str(_STRATEGIES_DIR / "common"))
sys.path.insert(0, str(_STRATEGY_DIR))

import MetaTrader5 as mt5  # noqa: E402

import daily_risk  # noqa: E402
import lot_size  # noqa: E402
import recovery  # noqa: E402
import trade_sl_tp  # noqa: E402
import usoil_regime_config as rc  # noqa: E402

from features import MIN_BARS, build_features  # noqa: E402
from labels import DECLINE, RALLY, WASH, LabelSpec, label_bars  # noqa: E402
from predictor import Prediction, load_predictor  # noqa: E402

STRATEGY_ID = "usoil_regime_15m"
STRATEGY_NAME = "usoil_regime_15m"
STATE_PATH = _ROOT / "runtime" / f"{STRATEGY_ID}_state.json"
PRED_LOG = _ROOT / "runtime" / f"{STRATEGY_ID}_predictions.jsonl"
STATUS_DIR = _ROOT / "runtime" / "exness_strategy_status"

TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}

_RECOVERY: Optional[recovery.RecoveryMonitor] = None
_CFG_HOLDER: dict = {}

_RECOVERABLE_CODES = frozenset({
    "MT5_OFFLINE", "RECOVERING", "ACCOUNT_UNVERIFIED", "RECONCILE_PENDING",
    "DATA_STALE", "HEARTBEAT_EXPIRED",
})


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ══════════════════════════════════════════════════════════════════════
# 凭据与连接
# ══════════════════════════════════════════════════════════════════════
def load_credentials(setting_path: Path) -> tuple[int, str, str, str]:
    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    ex = data.get("EXNESS", {})
    return (
        int(ex.get("login", 0)),
        str(ex.get("password", "")),
        str(ex.get("server", "")),
        str(ex.get("path", "")),
    )


def connect_mt5(login: int, password: str, server: str, path: str) -> None:
    if not mt5.initialize(path=path):
        raise RuntimeError(f"MT5 初始化失败: {mt5.last_error()}")
    if not mt5.login(login, password=password, server=server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 登录失败: {err}")
    info = mt5.account_info()
    log(f"[MT5] 已连接 账户={info.login} 服务器={info.server} 净值={info.equity:.2f}")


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


def get_rates(symbol: str, timeframe: str, bars: int) -> Any:
    tf = TIMEFRAME_MAP.get(str(timeframe).upper())
    if tf is None:
        _rec_note_fail("bars", f"不支持的周期 {timeframe}")
        return None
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
    _rec_note_ok("bars")
    return rates


# ══════════════════════════════════════════════════════════════════════
# 恢复监控（与平台其余 exness 策略同一套契约）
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
    return True


def _rec_log_limited(code: str, reason: str, message: str) -> None:
    if _RECOVERY is not None:
        if _RECOVERY.log_throttled(code, reason, message):
            return
    log(message)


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
    if cfg["dry_run"]:
        return {"ok": True, "deals": []}
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        deals = mt5.history_deals_get(start, now + timedelta(minutes=5))
    except Exception as exc:
        mon.note_data_fail("deals", str(exc))
        deals = None
    if deals is None:
        mon.note_data_fail("deals", f"history_deals_get 返回 None: {mt5.last_error()}")
        return {"ok": False, "deals": []}
    return {"ok": True, "deals": list(deals)}


def _rec_market_ok(cfg, mon) -> bool:
    rates = get_rates(cfg["symbol"], cfg["timeframe"], int(cfg["bars"]))
    return rates is not None and len(rates) >= MIN_BARS + 1


def _setup_recovery(login, password, server, path, cfg, magic) -> None:
    global _RECOVERY
    exp_login = os.environ.get("EXNESS_EXPECTED_LOGIN") or login
    exp_server = os.environ.get("EXNESS_EXPECTED_SERVER") or server
    exp_mode = os.environ.get("EXNESS_ACCOUNT_MODE") or None
    mon = recovery.RecoveryMonitor(
        STRATEGY_ID,
        STATUS_DIR / f"{STRATEGY_ID}.json",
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


# ══════════════════════════════════════════════════════════════════════
# 持仓状态（dry_run 走虚拟持仓）
# ══════════════════════════════════════════════════════════════════════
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
        log(f"[持仓] 读取失败: {exc}")
        return []
    if rows is None:
        return []
    return [p for p in rows if int(p.magic) == int(magic)]


def current_side(cfg: dict, magic: int, virtual_state: dict) -> int:
    if cfg["dry_run"]:
        pos = virtual_state.get("position") or {}
        return int(pos.get("side", 0) or 0)
    rows = get_positions(cfg, magic)
    if not rows:
        return 0
    return 1 if int(rows[0].type) == mt5.POSITION_TYPE_BUY else -1


def resolve_volume(cfg: dict) -> Optional[float]:
    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        return None
    lot = lot_size.resolve_lot(STRATEGY_NAME, sym_info, 0.01)
    if lot is None:
        lot = lot_size.normalize_lot(0.01, sym_info)
    return lot


# ══════════════════════════════════════════════════════════════════════
# 下单（默认 dry_run；实单路径要求硬止损止盈 + 恢复闸门放行）
# ══════════════════════════════════════════════════════════════════════
def open_position(cfg: dict, magic: int, side: int, virtual_state: dict, reason: str) -> bool:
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

    if cfg["dry_run"]:
        virtual_state["position"] = {
            "side": side,
            "price": price,
            "volume": volume,
            "opened_at": datetime.now().isoformat(timespec="seconds"),
            "reason": reason,
        }
        save_virtual_state(virtual_state)
        log(f"[DRY开仓] {'BUY' if side == 1 else 'SELL'} {volume}手 @ {price:.3f} ({reason})")
        return True

    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        log("[开仓拦截] 无法读取品种合约信息，不能校验服务器硬 SL/TP")
        return False
    entry = trade_sl_tp.get_entry(STRATEGY_NAME)
    sl, tp = trade_sl_tp.server_levels(entry, side, price, volume, sym_info)
    if sl <= 0 or tp <= 0:
        log("[开仓拦截] 服务器硬 SL/TP 未启用或无效；演示策略不允许无保护裸奔开仓")
        return False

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
        "sl": float(sl),
        "tp": float(tp),
    }
    r = mt5.order_send(req)
    if r is None:
        _rec_note_fail("execution", "order_send 返回 None", pending=None)
        log("[下单失败] ret=None")
        return False
    code = r.retcode
    if code in recovery.HARD_REJECT_RETCODES:
        _rec_note_terminal(code, getattr(r, "order", None))
        log(f"[明确拒单] retcode={code}，不新增待确认委托")
        return False
    if code != mt5.TRADE_RETCODE_DONE:
        _rec_note_fail("execution", f"order_send 未确认 ret={code}",
                       pending=getattr(r, "order", None))
        log(f"[下单失败] ret={code} comment={getattr(r, 'comment', '')}")
        return False
    _rec_note_ok("execution")
    log(f"[下单成功] {'BUY' if side == 1 else 'SELL'} ticket={int(r.order)} "
        f"{volume}手 @ {price:.3f} SL={sl:.3f} TP={tp:.3f} ({reason})")
    return True


def close_position(cfg: dict, magic: int, side: int, virtual_state: dict, reason: str) -> bool:
    if cfg["dry_run"]:
        pos = virtual_state.get("position") or {}
        log(f"[DRY平仓] {'BUY' if side == 1 else 'SELL'} @ 开仓价 "
            f"{float(pos.get('price', 0)):.3f} ({reason})")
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


# ══════════════════════════════════════════════════════════════════════
# 决策与预测记录
# ══════════════════════════════════════════════════════════════════════
def decide(pred: Prediction, cfg: dict) -> tuple[int, str]:
    """预测 -> 期望方向。返回 (1=多, -1=空, 0=不动, 原因)。"""
    p_rally = pred.prob(RALLY)
    p_decline = pred.prob(DECLINE)
    p_wash = pred.prob(WASH)
    thr_r = float(cfg["p_rally_threshold"])
    thr_d = float(cfg["p_decline_threshold"])

    if pred.label == RALLY and p_rally >= thr_r:
        return 1, f"拉升 p={p_rally:.2f}>={thr_r:.2f}"
    if pred.label == DECLINE and p_decline >= thr_d:
        return -1, f"下跌 p={p_decline:.2f}>={thr_d:.2f}"
    if pred.label == WASH:
        return 0, f"洗盘 p={p_wash:.2f}"
    return 0, (f"强度不足 label={pred.label} "
               f"p_rally={p_rally:.2f} p_decline={p_decline:.2f}")


def _append_jsonl(path: Path, record: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        log(f"[预测日志] 写入失败: {exc}")


def log_prediction(bar_time: int, pred: Prediction, feats: dict, cfg: dict) -> None:
    _append_jsonl(PRED_LOG, {
        "kind": "prediction",
        "bar_time": int(bar_time),
        "bar_time_bj": datetime.fromtimestamp(int(bar_time)).strftime("%Y-%m-%d %H:%M:%S"),
        "symbol": cfg["symbol"],
        "horizon_minutes": int(cfg["horizon_minutes"]),
        "label": pred.label,
        "probs": pred.probs,
        "is_stub": pred.is_stub,
        "note": pred.note,
        "features": {k: round(float(v), 5) for k, v in feats.items()},
        "logged_at": datetime.now().isoformat(timespec="seconds"),
    })


def try_resolve(pending: dict, closed, horizon: int, spec: LabelSpec) -> Optional[dict]:
    """预测窗口走完后，用真实行情补一个 realized 标签。"""
    times = np.asarray(closed["time"], dtype=np.int64)
    bar_time = int(pending["bar_time"])
    idx = np.where(times == bar_time)[0]
    if len(idx) == 0:
        return None
    i = int(idx[0])
    if i + horizon >= len(times):
        return None
    sl = slice(i + 1, i + 1 + horizon)
    realized = label_bars(closed["high"][sl], closed["low"][sl], closed["close"][sl], spec)
    out = dict(pending)
    out.update({
        "kind": "resolved",
        "realized_label": realized,
        "hit": bool(realized == pending["label"]),
        "resolved_at": datetime.now().isoformat(timespec="seconds"),
    })
    return out


PENDING_MAX = 32


def resolve_pending(pending: list, closed, horizon: int, spec: LabelSpec):
    """结算队列里已走完的预测。

    返回 (resolved, still_pending)。窗口没走完的必须留在队列里——
    单槽位会被每根新K线覆盖，窗口永远等不到结算（曾因此漏掉全部回填）。
    """
    resolved, still = [], []
    for p in pending:
        r = try_resolve(p, closed, horizon, spec)
        (resolved if r else still).append(r if r else p)
    return resolved, still


# ══════════════════════════════════════════════════════════════════════
# 主循环
# ══════════════════════════════════════════════════════════════════════
def run_once(cfg: dict, magic: int, virtual_state: dict, predictor, pending: list,
             last_bar_key: str, *, allow_trade: bool = True) -> dict:
    """跑一轮：取数→特征→预测→决策→（可选）执行。返回本轮状态。"""
    spec = LabelSpec.from_config(cfg)
    horizon = int(cfg["horizon_minutes"])

    rates = get_rates(cfg["symbol"], cfg["timeframe"], int(cfg["bars"]))
    if rates is None or len(rates) < MIN_BARS + 1:
        return {"ok": False, "reason": "K线不足或读取失败", "last_bar_key": last_bar_key,
                "pending": pending}

    closed = rates[:-1]  # 丢掉未收盘K线，铁律
    bar_time = int(closed[-1]["time"])
    bar_key = f"{cfg['symbol']}|{cfg['timeframe']}|{bar_time}"

    # 陈旧保护：终端重同步历史时可能返回旧快照，必须拒绝用陈旧数据决策
    staleness_limit = float(cfg.get("max_staleness_minutes", 5))
    age_minutes = max(0.0, (time.time() - bar_time) / 60.0)
    if age_minutes > staleness_limit:
        _rec_note_fail("bars", f"最新已收盘K线陈旧 {age_minutes:.1f} 分钟")
        log(f"[数据陈旧] 最新已收盘K线 "
            f"{datetime.fromtimestamp(bar_time).strftime('%H:%M:%S')} "
            f"距今 {age_minutes:.1f} 分钟 > 阈值 {staleness_limit:.0f}，本轮不决策")
        return {"ok": False, "reason": f"数据陈旧 {age_minutes:.1f} 分钟",
                "last_bar_key": last_bar_key, "pending": pending}

    # 预测窗口走完的，先补真实标签；没走完的继续排队
    resolved, pending = resolve_pending(pending, closed, horizon, spec)
    for r in resolved:
        _append_jsonl(PRED_LOG, r)
        log(f"[验证] 预测={r['label']} 实际={r['realized_label']} "
            f"{'命中' if r['hit'] else '未中'}")

    feats = build_features(closed["open"], closed["high"], closed["low"],
                           closed["close"], closed["tick_volume"], band=spec.band)
    pred = predictor.predict(feats)
    desired, reason = decide(pred, cfg)

    log(f"★ K线 {datetime.fromtimestamp(bar_time).strftime('%H:%M:%S')} "
        f"预测={pred.label} "
        f"[拉升 {pred.prob(RALLY):.2f} | 洗盘 {pred.prob(WASH):.2f} | 下跌 {pred.prob(DECLINE):.2f}] "
        f"→ {'多' if desired == 1 else '空' if desired == -1 else '不动'} ({reason})"
        f"{'  [占位规则]' if pred.is_stub else ''}")

    is_new_bar = bar_key != last_bar_key
    if is_new_bar and allow_trade:
        log_prediction(bar_time, pred, feats, cfg)
        pending.append({"bar_time": bar_time, "label": pred.label, "probs": pred.probs})
        if len(pending) > PENDING_MAX:
            pending = pending[-PENDING_MAX:]

        side = current_side(cfg, magic, virtual_state)
        if desired == 0:
            if cfg["flat_on_wash"] and side != 0:
                close_position(cfg, magic, side, virtual_state, "WASH-FLAT")
        elif side == desired:
            log(f"[执行] 已持有{'多' if side == 1 else '空'}仓，同向不重复开仓")
        else:
            if side != 0 and not close_position(cfg, magic, side, virtual_state, "REGIME-REVERSE"):
                log("[执行] 反向平仓失败，本根K线不反手")
            else:
                open_position(cfg, magic, desired, virtual_state, f"REGIME-{pred.label.upper()}")

    return {"ok": True, "bar_key": bar_key, "bar_time": bar_time, "pred": pred,
            "desired": desired, "reason": reason, "last_bar_key": bar_key,
            "pending": pending, "features": feats}


def run(magic: int) -> None:
    cfg = rc.load_config(force=True)
    predictor = load_predictor(cfg, log)

    if not cfg["dry_run"] and getattr(predictor, "is_stub", False):
        raise RuntimeError("拒绝启动：非 dry_run 下不允许使用占位预测器（stub）。"
                           "请先接入真实模型，或保持 dry_run=True。")

    virtual_state = load_virtual_state()
    pending: list = []
    last_bar_key = ""
    last_cfg_sig = None
    last_heartbeat = 0.0

    log("#" * 66)
    log(f"  USOIL 15分钟状态预测策略（演示版）已启动")
    log(f"  品种={cfg['symbol']} 周期={cfg['timeframe']} 预测窗口={cfg['horizon_minutes']}分钟 "
        f"DRY={cfg['dry_run']} 预测器={cfg['predictor']}")
    log(f"  阈值：拉升>={cfg['p_rally_threshold']} 做多 / 下跌>={cfg['p_decline_threshold']} 做空")
    log("  安全：只用已收盘K线；启动首根K线只作基准，不追溯历史信号")
    log("#" * 66)

    while True:
        _rec_loop_tick(cfg, magic)

        cfg = rc.load_config()
        cfg_sig = (cfg["symbol"], cfg["timeframe"], int(cfg["horizon_minutes"]),
                   int(cfg["bars"]), bool(cfg["dry_run"]), cfg["predictor"])
        if cfg_sig != last_cfg_sig:
            if last_cfg_sig is not None:
                log(f"[配置热生效] {cfg['symbol']} {cfg['timeframe']} "
                    f"DRY={cfg['dry_run']} 预测器={cfg['predictor']}；跳过当前K线")
                predictor = load_predictor(cfg, log)
                if not cfg["dry_run"] and getattr(predictor, "is_stub", False):
                    log("[配置热生效] 拒绝：非 dry_run 下不允许占位预测器，保持只观察")
            last_cfg_sig = cfg_sig
            last_bar_key = ""

        out = run_once(cfg, magic, virtual_state, predictor, pending, last_bar_key,
                       allow_trade=bool(last_bar_key))
        if out["ok"]:
            pending = out["pending"]
            if not last_bar_key:
                log(f"[启动] 当前已收盘K线 {datetime.fromtimestamp(out['bar_time']):%H:%M:%S} "
                    f"只作基准，等待下一根收盘再执行")
                last_bar_key = out["bar_key"]
            else:
                last_bar_key = out["last_bar_key"]
                now = time.time()
                if now - last_heartbeat >= 60:
                    log(f"[心跳] 等待新收盘K线 最近预测={out['pred'].label}")
                    last_heartbeat = now

        time.sleep(max(0.2, float(cfg["loop_seconds"])))


# ══════════════════════════════════════════════════════════════════════
# 离线自测（不连 MT5）
# ══════════════════════════════════════════════════════════════════════
def selftest() -> int:
    from features import FEATURE_NAMES
    from predictor import StubPredictor

    ok = True

    def check(name: str, cond: bool) -> None:
        nonlocal ok
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
        ok = ok and bool(cond)

    print("== 1. 标签口径 ==")
    # 注意入参顺序：label_bars(highs, lows, closes)，high 不得低于 low
    spec = LabelSpec()
    check("拉升：净涨 + 效率高",
          label_bars([1.05, 2.05, 3.05], [0.95, 1.95, 2.95], [1.0, 2.0, 3.0], spec) == RALLY)
    check("下跌：净跌 + 效率高",
          label_bars([3.05, 2.05, 1.05], [2.95, 1.95, 0.95], [3.0, 2.0, 1.0], spec) == DECLINE)
    check("洗盘：窄幅区间",
          label_bars([1.10, 1.12, 1.08], [0.98, 1.00, 0.96], [1.01, 1.05, 1.00], spec) == WASH)
    check("模糊：既不干脆也不窄幅",
          label_bars([1.6, 1.6, 1.6], [1.0, 1.0, 1.0], [1.0, 1.5, 1.0], spec) == "ambiguous")

    print("== 2. 特征 ==")
    rng = np.random.default_rng(7)
    n = 200
    closes = 80 + np.cumsum(rng.normal(0, 0.02, n))
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.uniform(0, 0.03, n)
    lows = np.minimum(opens, closes) - rng.uniform(0, 0.03, n)
    vols = rng.integers(50, 300, n).astype(float)
    feats = build_features(opens, highs, lows, closes, vols, band=spec.band)
    check("特征数量与顺序一致", tuple(feats.keys()) == tuple(FEATURE_NAMES))
    check("特征全部有限", all(np.isfinite(v) for v in feats.values()))

    # 无未来函数：传入更多未来K线不影响同一时刻的特征
    f_short = build_features(opens[:120], highs[:120], lows[:120], closes[:120], vols[:120],
                             band=spec.band)
    closes2 = np.concatenate([closes, closes[:80] + 5.0])
    f_same = build_features(opens[:120], highs[:120], lows[:120], closes2[:120], vols[:120],
                            band=spec.band)
    check("截断口径下特征与未来数据无关", f_short == f_same)

    print("== 3. 占位预测器 ==")
    stub = StubPredictor(spec)
    pred = stub.predict(feats)
    check("概率和为1", abs(sum(pred.probs.values()) - 1.0) < 1e-9)
    check("标签为最大概率类", pred.label == max(pred.probs, key=pred.probs.get))
    check("标记为占位", pred.is_stub is True)

    print("== 4. 决策映射 ==")
    cfg = rc.default_config()
    p_rally = Prediction(RALLY, {RALLY: 0.7, WASH: 0.2, DECLINE: 0.1}, False)
    p_wash = Prediction(WASH, {RALLY: 0.1, WASH: 0.7, DECLINE: 0.2}, False)
    p_weak = Prediction(RALLY, {RALLY: 0.4, WASH: 0.35, DECLINE: 0.25}, False)
    check("拉升→做多", decide(p_rally, cfg)[0] == 1)
    check("洗盘→不动", decide(p_wash, cfg)[0] == 0)
    check("强度不足→不动", decide(p_weak, cfg)[0] == 0)

    print("== 5. 配置安全 ==")
    check("默认 dry_run=True", rc.default_config()["dry_run"] is True)
    check("默认开启陈旧保护", rc.default_config()["max_staleness_minutes"] == 5)
    try:
        rc.save_config({"dry_run": False})
        check("切实单需二次确认", False)
    except ValueError:
        check("切实单需二次确认", True)

    print("== 6. 预测验证闭环 ==")
    n2 = 60
    t0 = 1797560000
    times = t0 + np.arange(n2) * 60
    up = np.linspace(1.0, 5.0, n2)  # 持续上涨且斜率足够：15根窗口净涨约0.95，应判为拉升
    closed = np.zeros(n2, dtype=[("time", "i8"), ("high", "f8"),
                                 ("low", "f8"), ("close", "f8")])
    closed["time"] = times
    closed["high"] = up + 0.05
    closed["low"] = up - 0.05
    closed["close"] = up
    pending = {"bar_time": int(times[10]), "label": RALLY, "probs": {}}
    res = try_resolve(pending, closed, 15, spec)
    check("窗口走完可回填真实标签", res is not None and res.get("realized_label") == RALLY)
    check("命中判定正确", res is not None and res.get("hit") is True)
    late = {"bar_time": int(times[55]), "label": RALLY, "probs": {}}
    check("窗口未走完不误判", try_resolve(late, closed, 15, spec) is None)
    missing = {"bar_time": 12345, "label": RALLY, "probs": {}}
    check("找不到K线不误判", try_resolve(missing, closed, 15, spec) is None)

    # 回归防线：队列里未走完的预测必须保留，不能被新预测覆盖
    q = [{"bar_time": int(times[10]), "label": RALLY, "probs": {}},
         {"bar_time": int(times[55]), "label": RALLY, "probs": {}}]
    res_list, still = resolve_pending(q, closed, 15, spec)
    check("已走完的结算出队", len(res_list) == 1 and res_list[0]["bar_time"] == int(times[10]))
    check("未走完的仍留在队列", len(still) == 1 and still[0]["bar_time"] == int(times[55]))

    print("\n自测结果:", "全部通过" if ok else "存在失败项")
    return 0 if ok else 1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--setting", default="setting.json")
    parser.add_argument("--once", action="store_true", help="跑一轮后退出（不持续运行）")
    parser.add_argument("--selftest", action="store_true", help="离线自测，不连 MT5")
    args = parser.parse_args()

    if args.selftest:
        sys.exit(selftest())

    setting_path = Path(args.setting)
    if not setting_path.exists():
        setting_path = _ROOT / "setting.json"

    cfg = rc.load_config(force=True)
    login, password, server, path = load_credentials(setting_path)
    magic = int(cfg["magic"])

    try:
        connect_mt5(login, password, server, path)
        _setup_recovery(login, password, server, path, cfg, magic)
        predictor = load_predictor(cfg, log)

        if args.once:
            virtual_state = load_virtual_state()
            out = run_once(cfg, magic, virtual_state, predictor, [], "",
                           allow_trade=False)
            if not out["ok"]:
                log(f"[--once] 未完成: {out['reason']}")
                sys.exit(2)
            log("[--once] 单轮完成（只读+虚拟持仓，未发任何订单）")
            return

        run(magic)
    except KeyboardInterrupt:
        log("[stop] user interrupted")
    except Exception as exc:
        log(f"[异常] {exc}")
        raise
    finally:
        try:
            mt5.shutdown()
        except Exception:
            pass
        log("[MT5] shutdown")


if __name__ == "__main__":
    main()
