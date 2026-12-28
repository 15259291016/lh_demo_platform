#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""动态止损（保本 + 移动跟踪）共享模块 —— 10 个 Exness 策略共用
==================================================================

与现有两层风控**互不冲突、三层同时生效**：

* ``daily_risk``   当日累计触线 → 强平全部 + 锁当日
* ``trade_sl_tp``  单笔浮亏/浮盈触线 → 只平这一笔
* ``trailing_stop`` 本模块：浮盈达到激活线后，**只把服务器 SL 往有利方向推**
  （先保本，再跟随价格移动），**永不放宽**、**永不开仓/平仓**。

设计要点
--------
1. **无状态**：不落任何仓位状态文件。SL 本身挂在券商服务器上，
   每轮按「当前价 + 现有 SL」重新计算候选值，进程重启/崩溃后自动接续。
2. **只收紧不放松**：BUY 只允许 SL 上移，SELL 只允许 SL 下移；
   改善幅度不足 ``step`` 时不改单，避免每轮刷改单请求。
3. **口径三选一**（``mode``）：
   * ``atr``   距离 = ATR × 倍数（默认，跨品种/跨币种自适应）
   * ``usd``   距离 = 账户货币金额 ÷ 该手数每 1.00 价差的价值
   * ``price`` 距离 = 原始价差
4. **遵守券商限制**：候选 SL 距现价小于 ``trade_stops_level`` 时跳过该候选。
5. **热加载**：``runtime/trailing_stop.json`` 按 mtime 缓存，改完下一轮生效。
6. **绝不抛异常进策略主循环**：任何错误只节流打印，策略照常运行。

配置示例（runtime/trailing_stop.json）
--------------------------------------
{
  "version": 1,
  "default":    {"enabled": true, "mode": "atr", "activate": 1.0,
                 "breakeven_buffer": 0.15, "trail": 1.5, "step": 0.25,
                 "atr_period": 14, "atr_timeframe": "M15"},
  "strategies": {"gold_trade": {"trail": 1.2}}
}
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any, Callable, Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(_ROOT, "runtime")
CONFIG_PATH = os.path.join(RUNTIME_DIR, "trailing_stop.json")

VALID_MODES = ("atr", "usd", "price")

# ── 默认参数（mode=atr 时单位为「ATR 倍数」）────────────────────────
DEFAULT_ENTRY: dict[str, Any] = {
    "enabled": True,
    "mode": "atr",
    "activate": 1.0,          # 浮盈达到该距离才启动保本/跟踪
    "breakeven_buffer": 0.15,  # 保本 SL = 开仓价 ± 该缓冲
    "trail": 1.5,             # 跟踪 SL = 现价 ∓ 该距离
    "step": 0.25,             # SL 至少改善这么多才发改单请求
    "atr_period": 14,
    "atr_timeframe": "M15",
}

# 所有接入策略（与 tools/restart_all.py 的清单保持一致）
KNOWN_STRATEGIES = (
    "gold_trade_guard",
    "gold_trade",
    "gold_box_hedge",
    "gold_donchian",
    "gold_score_gate",
    "btc_trade_guard",
    "gold_trade_candle_confirm",
    "gold_score_gate_candle_confirm",
    "gold_trade_guard_candle_confirm",
    "usoil_volrisk",
)

_MIN_INTERVAL_SEC = 5.0     # 同一 ticket 两次改单尝试的最小间隔
_LOG_THROTTLE_SEC = 60.0    # 同类错误/提示的打印间隔


# ══════════════════════════════════════════════════════════════════════
# 配置读写（热加载）
# ══════════════════════════════════════════════════════════════════════
def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": "",
        "default": dict(DEFAULT_ENTRY),
        "strategies": {name: {} for name in KNOWN_STRATEGIES},
    }


def _atomic_write(payload: dict) -> None:
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=RUNTIME_DIR, prefix=".tmp_trail_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


_CACHE: dict[str, Any] = {"mtime": None, "data": None}


def load_config(force: bool = False) -> dict[str, Any]:
    """读配置；文件不存在时写一份默认配置。按 mtime 缓存，天然热加载。"""
    if not force:
        try:
            mtime = os.path.getmtime(CONFIG_PATH)
        except OSError:
            mtime = None
        if _CACHE["data"] is not None and _CACHE["mtime"] == mtime:
            return _CACHE["data"]

    data: dict[str, Any]
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("bad structure")
        except Exception:
            data = _default_config()
    else:
        data = _default_config()
        data["updated_at"] = _now_str()
        _atomic_write(data)

    if not isinstance(data.get("default"), dict):
        data["default"] = dict(DEFAULT_ENTRY)
    if not isinstance(data.get("strategies"), dict):
        data["strategies"] = {}
    # 补齐缺省键，老配置文件缺字段也不会 KeyError
    for key, value in DEFAULT_ENTRY.items():
        data["default"].setdefault(key, value)
    for name in KNOWN_STRATEGIES:
        data["strategies"].setdefault(name, {})

    try:
        _CACHE["mtime"] = os.path.getmtime(CONFIG_PATH)
    except OSError:
        _CACHE["mtime"] = None
    _CACHE["data"] = data
    return data


def get_entry(name: str) -> dict[str, Any]:
    """取某策略的最终参数（default 覆盖 + 策略级覆盖）。"""
    cfg = load_config()
    entry = dict(cfg.get("default") or {})
    entry.update((cfg.get("strategies") or {}).get(name) or {})
    return entry


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """合并保存。patch 可含 "default" 与各策略名键；只改传入字段。"""
    cfg = load_config(force=True)
    allowed = tuple(DEFAULT_ENTRY.keys())
    for key, item in (patch or {}).items():
        if not isinstance(item, dict):
            continue
        target = cfg["default"] if key == "default" else cfg["strategies"].setdefault(key, {})
        for field, value in item.items():
            if field in allowed:
                target[field] = value
    cfg["updated_at"] = _now_str()
    _atomic_write(cfg)
    _CACHE["data"] = None
    return load_config(force=True)


def describe(entry: dict[str, Any], currency: str = "") -> str:
    """一行摘要，用于启动横幅。"""
    if not bool(entry.get("enabled")):
        return "动态止损=未启用"
    mode = str(entry.get("mode", "atr")).lower()
    if mode == "atr":
        unit = "×ATR"
    elif mode == "usd":
        unit = f" {currency}" if currency else " 货币"
    else:
        unit = " 价差"
    act = float(entry.get("activate") or 0)
    buf = float(entry.get("breakeven_buffer") or 0)
    trail = float(entry.get("trail") or 0)
    step = float(entry.get("step") or 0)
    return (f"动态止损=保本+跟踪（{mode}） 激活={act:g}{unit} "
            f"保本缓冲={buf:g}{unit} 跟踪距离={trail:g}{unit} 步长={step:g}{unit}")


# ══════════════════════════════════════════════════════════════════════
# 被动态止损推动过 SL 的 ticket 登记表
# ══════════════════════════════════════════════════════════════════════
# 动态止损只改服务器 SL、从不发平仓单，所以离场发生在券商侧。为了让策略对账时
# 能把「靠保本/跟踪 SL 离场的盈利」和「策略自己止盈的盈利」区分开，这里按策略
# 落一份 ticket 登记表：每个策略进程只写自己的文件，互不争抢，不影响交易。
_TICKET_TTL_SEC = 45 * 86400
_TICKET_CACHE: dict[str, dict[str, Any]] = {}


def _tickets_path(strategy_id: str) -> str:
    safe = "".join(ch for ch in str(strategy_id) if ch.isalnum() or ch in ("_", "-")) or "unknown"
    return os.path.join(RUNTIME_DIR, f"trailing_stop_tickets_{safe}.json")


def _atomic_write_json(path: str, payload: dict) -> None:
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=RUNTIME_DIR, prefix=".tmp_trail_tk_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _load_tickets(strategy_id: str) -> dict[str, Any]:
    path = _tickets_path(strategy_id)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    cached = _TICKET_CACHE.get(strategy_id)
    if (cached is not None and cached.get("mtime") == mtime
            and isinstance(cached.get("data"), dict)):
        return cached["data"]

    data: dict[str, Any] = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            tickets = raw.get("tickets") if isinstance(raw, dict) else None
            if isinstance(tickets, dict):
                data = {str(k): v for k, v in tickets.items() if isinstance(v, dict)}
        except Exception:
            data = {}
    _TICKET_CACHE[strategy_id] = {"mtime": mtime, "data": data}
    return data


def mark_managed(strategy_id: str, ticket: Any, *, symbol: str = "",
                 magic: int = 0, sl: float = 0.0) -> None:
    """登记：该 ticket 的服务器 SL 已被动态止损推动过。任何失败都静默忽略。"""
    try:
        now = time.time()
        data = dict(_load_tickets(strategy_id))
        data[str(int(ticket))] = {
            "symbol": str(symbol),
            "magic": int(magic),
            "sl": round(float(sl), 6),
            "ts": int(now),
        }
        for key in [k for k, v in data.items()
                    if now - float((v or {}).get("ts", 0) or 0) > _TICKET_TTL_SEC]:
            data.pop(key, None)
        _atomic_write_json(_tickets_path(strategy_id), {"version": 1, "tickets": data})
        _TICKET_CACHE[strategy_id] = {"mtime": None, "data": data}
    except Exception:
        pass


def is_managed(strategy_id: str, ticket: Any) -> bool:
    """该 ticket 的 SL 是否被动态止损推动过（读不到登记时一律按「否」处理）。"""
    try:
        return str(int(ticket)) in _load_tickets(strategy_id)
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════════════
# 内部工具
# ══════════════════════════════════════════════════════════════════════
_LAST_LOG: dict[str, float] = {}
_LAST_MODIFY: dict[int, float] = {}
_ATR_CACHE: dict[str, Any] = {}


def _throttled(key: str, msg: str, log: Callable[[str], None], interval: float = _LOG_THROTTLE_SEC) -> None:
    now = time.time()
    if now - _LAST_LOG.get(key, 0.0) >= interval:
        log(msg)
        _LAST_LOG[key] = now


def _value_per_price_unit(sym_info, volume: float) -> float:
    """该手数下价格变动 1.00 对应的账户货币价值（优先券商 tick 数据）。"""
    try:
        tv = float(getattr(sym_info, "trade_tick_value", 0.0) or 0.0)
        ts = float(getattr(sym_info, "trade_tick_size", 0.0) or 0.0)
    except (TypeError, ValueError):
        tv, ts = 0.0, 0.0
    if tv > 0 and ts > 0:
        return tv / ts * float(volume)
    return 0.0


def _atr(mt5, symbol: str, timeframe: str, period: int, log: Callable[[str], None]) -> Optional[float]:
    """取最近 period 根已收盘 K 线的平均真实波幅（ATR）。失败返回 None。"""
    key = f"{symbol}|{timeframe}|{period}"
    now = time.time()
    cached = _ATR_CACHE.get(key)
    if cached and now - cached[0] < 30.0:
        return cached[1]

    tf = getattr(mt5, f"TIMEFRAME_{str(timeframe).upper()}", None)
    if tf is None:
        _throttled(f"atr_tf_{key}", f"[动态止损] 未知周期 {timeframe}，无法计算 ATR", log)
        return None
    try:
        rates = mt5.copy_rates_from_pos(symbol, tf, 1, int(period) + 1)
    except Exception as exc:
        _throttled(f"atr_err_{key}", f"[动态止损] ATR 读取失败 {symbol}: {exc}", log)
        return None
    if rates is None or len(rates) < int(period) + 1:
        _throttled(f"atr_short_{key}", f"[动态止损] K线不足，无法计算 ATR {symbol}", log)
        return None

    trs = []
    for i in range(1, len(rates)):
        high = float(rates[i]["high"])
        low = float(rates[i]["low"])
        prev_close = float(rates[i - 1]["close"])
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    if not trs:
        return None
    atr = sum(trs) / len(trs)
    if atr <= 0:
        return None
    _ATR_CACHE[key] = (now, atr)
    return atr


def _distance(entry: dict[str, Any], field: str, volume: float, sym_info, atr: Optional[float]) -> Optional[float]:
    """把配置字段换算成价格距离；换算不了返回 None。"""
    try:
        value = float(entry.get(field) or 0.0)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    mode = str(entry.get("mode", "atr")).lower().strip()
    if mode == "price":
        return value
    if mode == "usd":
        vpp = _value_per_price_unit(sym_info, volume)
        if vpp <= 0:
            return None
        return value / vpp
    # atr
    if atr is None or atr <= 0:
        return None
    return value * atr


# ══════════════════════════════════════════════════════════════════════
# 主入口：每轮调用一次
# ══════════════════════════════════════════════════════════════════════
def manage(strategy_id: str, symbol: str, magic: int,
           mt5=None, log: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    """对本策略（按 magic 过滤）的持仓执行保本 + 移动跟踪。

    返回 {"checked": n, "moved": n, "skipped": n, "enabled": bool}。
    任何内部错误都只节流打印，不会抛给策略主循环。
    """
    log = log or print
    result = {"checked": 0, "moved": 0, "skipped": 0, "enabled": False}
    try:
        entry = get_entry(strategy_id)
        result["enabled"] = bool(entry.get("enabled"))
        if not result["enabled"]:
            return result

        if mt5 is None:
            import MetaTrader5 as mt5  # noqa: N813  延迟导入，便于离线测试

        try:
            positions = mt5.positions_get(symbol=symbol) or []
        except Exception as exc:
            _throttled(f"pos_{strategy_id}", f"[动态止损] 持仓读取失败: {exc}", log)
            return result
        mine = [p for p in positions if int(getattr(p, "magic", -1)) == int(magic)]
        if not mine:
            return result

        sym_info = mt5.symbol_info(symbol)
        tick = mt5.symbol_info_tick(symbol)
        if sym_info is None or tick is None:
            _throttled(f"sym_{strategy_id}", f"[动态止损] 行情不可用 {symbol}", log)
            return result

        point = float(getattr(sym_info, "point", 0.01) or 0.01)
        digits = int(getattr(sym_info, "digits", 2) or 2)
        min_dist = float(getattr(sym_info, "trade_stops_level", 0) or 0) * point

        atr = None
        if str(entry.get("mode", "atr")).lower().strip() == "atr":
            atr = _atr(mt5, symbol, str(entry.get("atr_timeframe") or "M15"),
                       int(entry.get("atr_period") or 14), log)

        for p in mine:
            result["checked"] += 1
            try:
                # 距离与手数相关（usd 口径），必须按每笔持仓的实际手数换算
                vol = float(getattr(p, "volume", 0.0) or 0.0)
                d_act = _distance(entry, "activate", vol, sym_info, atr)
                d_buf = _distance(entry, "breakeven_buffer", vol, sym_info, atr)
                d_trail = _distance(entry, "trail", vol, sym_info, atr)
                d_step = _distance(entry, "step", vol, sym_info, atr)
                if d_act is None or d_buf is None or d_trail is None:
                    _throttled(f"cfg_{strategy_id}",
                               f"[动态止损] 参数无法换算（mode={entry.get('mode')} ATR={atr} "
                               f"手数={vol}），本轮跳过", log)
                    result["skipped"] += 1
                    continue
                if d_step is None:
                    d_step = point
                if _process_one(mt5, p, entry, sym_info, tick, digits, min_dist,
                                d_act, d_buf, d_trail, d_step, strategy_id, log):
                    result["moved"] += 1
                else:
                    result["skipped"] += 1
            except Exception as exc:  # 单笔失败不影响其他持仓
                result["skipped"] += 1
                _throttled(f"one_{strategy_id}_{getattr(p, 'ticket', 0)}",
                           f"[动态止损] 处理持仓异常: {exc}", log)
        return result
    except Exception as exc:
        _throttled(f"fatal_{strategy_id}", f"[动态止损] 模块异常: {exc}", log)
        return result


def _process_one(mt5, p, entry, sym_info, tick, digits: int, min_dist: float,
                 d_act: float, d_buf: float, d_trail: float, d_step: float,
                 strategy_id: str, log) -> bool:
    """处理单笔持仓；返回 True 表示成功改单。"""
    ticket = int(p.ticket)
    direction = 1 if int(p.type) == int(mt5.POSITION_TYPE_BUY) else -1
    cur = float(tick.bid) if direction == 1 else float(tick.ask)
    open_price = float(p.price_open)
    favor = (cur - open_price) * direction      # 价格口径的浮盈（>0 有利）

    if favor < d_act:
        return False                             # 还没到激活线，不动

    now = time.time()
    if now - _LAST_MODIFY.get(ticket, 0.0) < _MIN_INTERVAL_SEC:
        return False

    cur_sl = float(getattr(p, "sl", 0.0) or 0.0)
    candidates = []
    be_sl = open_price + direction * d_buf       # 保本（含缓冲）
    candidates.append(be_sl)
    trail_sl = cur - direction * d_trail         # 跟随现价
    candidates.append(trail_sl)

    best = None
    for cand in candidates:
        cand = round(cand, digits)
        gap = (cur - cand) * direction           # 候选 SL 与现价的距离（>0 才合法）
        if gap < min_dist:
            continue                             # 太近，券商会拒
        if cur_sl > 0:
            improve = (cand - cur_sl) * direction
            if improve < d_step:
                continue                         # 改善不够或会放宽 SL，直接排除
        if best is None or (cand - best) * direction > 0:
            best = cand

    if best is None:
        return False

    _LAST_MODIFY[ticket] = now
    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol": p.symbol,
        "sl": best,
        "tp": float(getattr(p, "tp", 0.0) or 0.0),
        "magic": int(p.magic),
    }
    res = mt5.order_send(req)
    retcode = int(getattr(res, "retcode", -1)) if res is not None else -1
    if retcode == int(mt5.TRADE_RETCODE_DONE):
        kind = "保本" if abs(best - open_price) <= abs(best - (cur - direction * d_trail)) + 1e-9 else "跟踪"
        log(f"[动态止损] {p.symbol} #{ticket} {kind} SL {cur_sl or '无'} → {best} "
            f"（现价 {cur:.3f} 浮盈 {favor:+.3f}）")
        # 登记：之后若因这颗 SL 离场，策略对账时不应把它算作「策略的胜」
        mark_managed(strategy_id, ticket, symbol=str(p.symbol),
                     magic=int(p.magic), sl=best)
        return True

    comment = getattr(res, "comment", "") if res is not None else str(mt5.last_error())
    _throttled(f"mod_{ticket}", f"[动态止损] 改单被拒 #{ticket} retcode={retcode} {comment}", log)
    return False


if __name__ == "__main__":  # 手动查看当前配置
    cfg = load_config(force=True)
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
    for name in KNOWN_STRATEGIES:
        print(f"{name:38s} {describe(get_entry(name))}")
