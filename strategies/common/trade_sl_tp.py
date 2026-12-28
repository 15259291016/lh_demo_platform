#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单笔（逐笔）止损止盈风控模块（策略进程与后端共用）
=========================================================

与 ``daily_risk``（单日止盈止损）互不冲突，两层同时生效：

* ``daily_risk``：当日累计「已实现 + 浮动」触线 → 强平全部持仓 + 锁当日
* ``trade_sl_tp``：单笔持仓自身浮盈触线 → 只平这一笔，其余照常

配置只在前端维护，落盘到 ``runtime/trade_sl_tp.json``，策略每轮按 mtime 热加载。

两种口径（mode）：

* ``usd``   阈值就是**账户货币**金额，例如「这一笔最多亏 20」
            → 手数越大，对应的价格距离越窄，自动适配
            → 注意：数值随账户币种变化，换币种账户后需重新标定
* ``price`` 阈值是价格距离，例如「亏 2.50 美元价差就走」
            → 与手数无关，与账户币种无关，同一品种所有仓位统一触发线

除了本地轮询判定，还可以让策略下单时把止损/止盈挂到服务器
（``server_sl_tp``），这样进程崩溃/断线时券商侧仍有保护。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any

# ── 路径 ────────────────────────────────────────────────────────────────
# 本文件位于 <root>/strategies/common/trade_sl_tp.py
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNTIME_DIR = os.path.join(_ROOT, "runtime")
CONFIG_PATH = os.path.join(RUNTIME_DIR, "trade_sl_tp.json")

# ── 默认策略清单 ────────────────────────────────────────────────────────
# stop/target 填 0 表示该项不限制；mode: usd | price
DEFAULT_STRATEGIES: dict[str, dict] = {
    "gold_trade": {
        "label": "黄金快攻",
        "enabled": True,
        "mode": "usd",
        "stop": 20.0,
        "target": 40.0,
        "server_sl_tp": False,
    },
    # 新接入的两个策略默认关闭：不勾选「启用」时，出场只由策略自身买卖逻辑决定。
    # 勾选后立刻按下面阈值生效（20/40 USD，与黄金快攻一致），无需再填数字。
    "gold_box_hedge": {
        "label": "箱体对冲",
        "enabled": False,
        "mode": "usd",
        "stop": 20.0,
        "target": 40.0,
        "server_sl_tp": False,
    },
    "gold_donchian": {
        "label": "唐奇安严格突破",
        "enabled": False,
        "mode": "usd",
        "stop": 20.0,
        "target": 40.0,
        "server_sl_tp": False,
    },
    # 评分门槛实验：默认关闭单笔风控，避免干扰对「评分门槛 alone」效果的验证
    "gold_score_gate": {
        "label": "评分门槛实验",
        "enabled": False,
        "mode": "usd",
        "stop": 20.0,
        "target": 40.0,
        "server_sl_tp": False,
    },
    # 黄金快攻护栏版：与母本当前生效值一致（单笔 -50/+150 USD）
    "gold_trade_guard": {
        "label": "黄金快攻护栏版",
        "enabled": True,
        "mode": "usd",
        "stop": 50.0,
        "target": 150.0,
        "server_sl_tp": False,
    },
    # USOIL 阶段记忆+振幅法：策略自身用振幅法 SL/TP 挂在服务器上，
    # 单笔风控默认关闭——避免引入策略外的出场改变已实测口径（101 天 1,465 笔）。
    # 需要额外保护层时在前端「单笔止损止盈」面板开启即可，下一轮生效。
    "usoil_volrisk": {
        "label": "USOIL 阶段记忆+振幅法",
        "enabled": False,
        "mode": "usd",
        "stop": 20.0,
        "target": 40.0,
        "server_sl_tp": False,
    },
    # BTC 快攻护栏版：默认关闭单笔风控，先验证信号与护栏效果，避免提前出场干扰观察。
    # 口径说明：mode=usd 表示「账户货币金额」（MT5 的 profit 按账户币种返回），
    # 换币种账户后数值需重新标定；改用 price 口径则与币种无关。
    "btc_trade_guard": {
        "label": "BTC快攻护栏版",
        "enabled": False,
        "mode": "usd",
        "stop": 0.0,
        "target": 0.0,
        "server_sl_tp": False,
    },
}

VALID_MODES = ("usd", "price")


def sym_meta(meta: dict) -> Any:
    """把后端给的品种信息 dict 包成带属性的对象，供本模块函数使用。"""
    class _Sym:
        pass
    obj = _Sym()
    for key in ("trade_tick_value", "trade_tick_size", "point", "digits", "trade_stops_level"):
        setattr(obj, key, meta.get(key))
    return obj


# ══════════════════════════════════════════════════════════════════════
# 配置读写
# ══════════════════════════════════════════════════════════════════════
def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ensure_runtime() -> None:
    os.makedirs(RUNTIME_DIR, exist_ok=True)


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": "",
        "strategies": {k: dict(v) for k, v in DEFAULT_STRATEGIES.items()},
    }


def _atomic_write(payload: dict) -> None:
    """先写临时文件再替换，避免策略进程读到半截 JSON。"""
    _ensure_runtime()
    fd, tmp = tempfile.mkstemp(dir=RUNTIME_DIR, prefix=".tmp_sltp_", suffix=".json")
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


_CONFIG_CACHE: dict[str, Any] = {"mtime": None, "data": None}


def load_config(force: bool = False) -> dict[str, Any]:
    """读取配置；文件不存在时返回默认值并落盘。按 mtime 缓存，热加载。"""
    if not force:
        try:
            mtime = os.path.getmtime(CONFIG_PATH)
        except OSError:
            mtime = None
        if _CONFIG_CACHE["data"] is not None and _CONFIG_CACHE["mtime"] == mtime:
            return _CONFIG_CACHE["data"]

    data: dict[str, Any]
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("strategies"), dict):
                raise ValueError("bad structure")
        except Exception:
            data = _default_config()
    else:
        data = _default_config()
        data["updated_at"] = _now_str()
        _atomic_write(data)

    # 补齐缺省策略 / 字段，避免老配置文件缺键导致 KeyError
    strategies = data.setdefault("strategies", {})
    for name, default in DEFAULT_STRATEGIES.items():
        entry = strategies.setdefault(name, {})
        for key, value in default.items():
            entry.setdefault(key, value)

    try:
        _CONFIG_CACHE["mtime"] = os.path.getmtime(CONFIG_PATH)
    except OSError:
        _CONFIG_CACHE["mtime"] = None
    _CONFIG_CACHE["data"] = data
    return data


def save_config(patch: dict[str, dict]) -> dict[str, Any]:
    """合并保存（只改传入的策略与字段），返回最新全量配置。"""
    cfg = load_config(force=True)
    for name, item in (patch or {}).items():
        entry = cfg["strategies"].setdefault(name, dict(DEFAULT_STRATEGIES.get(name, {})))
        for key in ("enabled", "mode", "stop", "target", "server_sl_tp"):
            if key in item:
                entry[key] = item[key]
    cfg["updated_at"] = _now_str()
    _atomic_write(cfg)
    _CONFIG_CACHE["data"] = None      # 强制下次重新读盘
    return load_config(force=True)


def get_entry(name: str) -> dict[str, Any]:
    return dict(load_config()["strategies"].get(name) or {})


# ══════════════════════════════════════════════════════════════════════
# 口径换算
# ══════════════════════════════════════════════════════════════════════
def value_per_price_unit(sym_info, volume: float) -> float:
    """该手数下，价格变动 1.00 对应的账户货币价值。

    XAUUSDm：1 手 = 100 盎司 → 价变 1.00 = 100 USD，0.01 手 = 1 USD。
    优先用券商给的 tick_value/tick_size，取不到再按黄金惯例兜底。
    """
    try:
        tv = float(getattr(sym_info, "trade_tick_value", 0.0) or 0.0)
        ts = float(getattr(sym_info, "trade_tick_size", 0.0) or 0.0)
    except (TypeError, ValueError):
        tv, ts = 0.0, 0.0
    if tv > 0 and ts > 0:
        return tv / ts * float(volume)
    return float(volume) * 100.0


def _limits_usd(entry: dict, volume: float, sym_info) -> tuple[float, float]:
    """把配置换算成 USD 阈值（0 = 不限制）。"""
    mode = str(entry.get("mode", "usd")).lower().strip()
    stop = float(entry.get("stop") or 0.0)
    target = float(entry.get("target") or 0.0)
    if mode == "price":
        vpp = value_per_price_unit(sym_info, volume)
        return stop * vpp, target * vpp
    return stop, target


def price_distance(entry: dict, volume: float, sym_info, kind: str) -> float:
    """配置项换算成价格距离（用于挂服务器端 SL/TP）。kind: stop|target"""
    mode = str(entry.get("mode", "usd")).lower().strip()
    value = float(entry.get(kind) or 0.0)
    if value <= 0:
        return 0.0
    if mode == "price":
        return value
    vpp = value_per_price_unit(sym_info, volume)
    return (value / vpp) if vpp > 0 else 0.0


# ══════════════════════════════════════════════════════════════════════
# 判定
# ══════════════════════════════════════════════════════════════════════
def evaluate(entry: dict, profit_usd: float, volume: float, sym_info,
             currency: str = "") -> dict[str, Any]:
    """判定单笔持仓是否触发止损/止盈。

    profit_usd 是 MT5 给的持仓浮盈，单位为**账户货币**（不是固定 USD）。
    currency 仅用于日志展示，留空时用 account 实际币种或省略。

    返回 dict：
      status   ok / stop / target / off
      reason   给日志用的中文说明
      stop_usd / target_usd  换算后的金额阈值（0 表示该项不限制）
    """
    enabled = bool(entry.get("enabled"))
    stop_usd, target_usd = _limits_usd(entry, volume, sym_info) if enabled else (0.0, 0.0)
    cur = f" {currency}" if currency else ""
    out = {
        "status": "ok",
        "reason": "",
        "stop_usd": round(stop_usd, 2),
        "target_usd": round(target_usd, 2),
        "profit": round(float(profit_usd), 2),
    }
    if not enabled:
        out["status"] = "off"
        return out

    if stop_usd > 0 and profit_usd <= -stop_usd:
        out["status"] = "stop"
        out["reason"] = f"单笔浮亏 {profit_usd:+.2f} 触及止损 -{stop_usd:.2f}{cur}"
    elif target_usd > 0 and profit_usd >= target_usd:
        out["status"] = "target"
        out["reason"] = f"单笔浮盈 {profit_usd:+.2f} 触及止盈 +{target_usd:.2f}{cur}"
    return out


def server_levels(entry: dict, direction: int, price_open: float, volume: float,
                  sym_info) -> tuple[float, float]:
    """按配置算出可直接写进订单的 (sl, tp) 价格；0 表示不挂。

    * direction: 1=BUY, -1=SELL
    * 会遵守券商最小止损距离（trade_stops_level）与品种小数位
    """
    if not bool(entry.get("enabled")) or not bool(entry.get("server_sl_tp")):
        return 0.0, 0.0

    point = float(getattr(sym_info, "point", 0.01) or 0.01)
    digits = int(getattr(sym_info, "digits", 2) or 2)
    stops_level = float(getattr(sym_info, "trade_stops_level", 0) or 0)
    min_dist = stops_level * point

    dist_stop = price_distance(entry, volume, sym_info, "stop")
    dist_target = price_distance(entry, volume, sym_info, "target")

    sl = tp = 0.0
    if dist_stop > 0:
        if dist_stop >= min_dist:
            sl = price_open - dist_stop if direction == 1 else price_open + dist_stop
            sl = round(sl, digits)
        else:
            print(f"  [单笔风控] 止损距离 {dist_stop:.3f} 小于券商最小 {min_dist:.3f}，跳过服务器止损")
    if dist_target > 0:
        if dist_target >= min_dist:
            tp = price_open + dist_target if direction == 1 else price_open - dist_target
            tp = round(tp, digits)
        else:
            print(f"  [单笔风控] 止盈距离 {dist_target:.3f} 小于券商最小 {min_dist:.3f}，跳过服务器止盈")
    return sl, tp


def describe(entry: dict, currency: str = "") -> str:
    """一行摘要，用于启动横幅/日志。currency 为账户货币，留空则不显示单位。"""
    if not bool(entry.get("enabled")):
        return "单笔止损/止盈=未启用"
    mode = str(entry.get("mode", "usd")).lower().strip()
    stop = float(entry.get("stop") or 0.0)
    target = float(entry.get("target") or 0.0)
    unit = "价差" if mode == "price" else (currency or "账户货币")
    stop_txt = f"-{stop:g}{unit}" if stop > 0 else "不限"
    target_txt = f"+{target:g}{unit}" if target > 0 else "不限"
    srv = "挂服务器单" if bool(entry.get("server_sl_tp")) else "仅本地判定"
    return f"单笔止损={stop_txt}  单笔止盈={target_txt}（{srv}）"
