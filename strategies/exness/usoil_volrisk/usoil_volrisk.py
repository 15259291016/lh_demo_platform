#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""usoil_volrisk.py — USOIL 阶段记忆入场 + 振幅法止盈止损。

它做什么
--------
1. 每根已收盘 M1 K 线，用与训练完全相同的 25 维特征算 p_high_vol（高波动概率）
   与未来 15 根的区间幅度预测。
2. 多周期阶段记忆投票（M1/M5/M15/M30/H1/H2/D1/D3）：当前处于震荡且年龄达到
   该类型「最近一次记忆时长」的倍数，且上一非震荡阶段方向相反 → 出信号。
3. 止盈止损由「最近 20 根已收盘 M5 的平均振幅 R」推导：止损 = sl_mult_r × R，
   止盈 = tp_mult_r × R。
4. 入场极值过滤：信号出现后先武装，之后逐轮检查价格是否落进参考 1M 极值的容差带，
   碰到才市价开仓。
5. 手数由策略计算（净值 × 风险% × 连胜倍率 / 止损距离），或由手数面板给固定手数。

它不做什么（刻意的）
-------------------
* 不预测方向。研究结论：8 个周期方向 AUC 0.5045~0.5281，与随机无异。
* 默认 dry_run=True，只维护虚拟持仓并打印决策，不发任何真实订单。
* 默认不做「基准模式」（signal_mode=1）；该模式已知每笔 -0.17382 美元，
  只用于在测试器里复现链路，不是可盈利策略。

已实测结论（必须清楚再决定是否切实盘）
--------------------------------------
* 阶段记忆信号：7 周期共 74,893 个信号，每笔期望 -0.02840，胜率 48.2%，方向优势为零。
* 振幅法 + 极值过滤 + 票数 2 + 模型门控 0.3，在 101 天全部可用数据上：
  1,465 笔，胜率 53.86%，每笔 +0.0149，PF 1.014，**t = +0.25**。
* 64 格几何扫描，**0 格 |t| >= 2**；最好 PF 1.049 / t=+0.66。
* 结构性瓶颈是点差：R 中位 0.14080 美元，点差 0.014 = 9.94% 的 R。
* 要把 t 推到 2 需约 35,000 笔，按 14.5 笔/天算要 6.6 年，而可用数据只有 101 天。
  **这个策略在可用数据内既无法证实也无法证伪。**

运行
----
    python usoil_volrisk.py --selftest          # 离线自测，不连 MT5
    python usoil_volrisk.py --once              # 连 MT5 跑一轮后退出（只读+虚拟持仓）
    python usoil_volrisk.py                     # 持续运行
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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
import strategy_base  # noqa: E402  基类：全局止盈止损开关（启动时读 setting.json，不热加载）
import lot_size  # noqa: E402
import recovery  # noqa: E402
import trade_sl_tp  # noqa: E402
import trailing_stop  # 动态止损（保本 + 移动跟踪，只收紧不放宽）  # noqa: E402
import usoil_volrisk_config as rc  # noqa: E402

import features as F  # noqa: E402
import phase_memory as PM  # noqa: E402
from sizing import MomentumState, size_lot, value_per_price_unit  # noqa: E402
from vol_model import VolModel  # noqa: E402

STRATEGY_ID = "usoil_volrisk"
STRATEGY_NAME = "usoil_volrisk"
STATE_PATH = _ROOT / "runtime" / f"{STRATEGY_ID}_state.json"
CSV_LOG = _ROOT / "runtime" / f"{STRATEGY_ID}_log.csv"
STATUS_DIR = _ROOT / "runtime" / "exness_strategy_status"

TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H2": mt5.TIMEFRAME_H2,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
    "W1": mt5.TIMEFRAME_W1,
}

# 与 EA 日志完全相同的表头，便于逐行对照
CSV_HEADER = [
    "time", "close", "atr", "p_high_vol", "range_raw", "range_cal", "sl_dist",
    "lot", "spread", "spread_ratio", "tradeable", "action", "retcode",
    "mql_trade_allowed", "mom_mult", "r_amp", "ref_price", "tol", "arm_dir",
]

_RECOVERY: Optional[recovery.RecoveryMonitor] = None
_CFG_HOLDER: dict = {}
_MODEL: Optional[VolModel] = None

# 最近一次**完整**取数（get_closed_rates）是否成功。
# 只用于「非新 K 线」那一轮该不该刷新行情新鲜度，见 _rec_touch_bars()。
_BARS_FULL_OK: bool = True

_RECOVERABLE_CODES = frozenset({
    "MT5_OFFLINE", "RECOVERING", "ACCOUNT_UNVERIFIED", "RECONCILE_PENDING",
    "DATA_STALE", "HEARTBEAT_EXPIRED",
})


# Windows 下 stdout/stderr 默认按 ANSI 代码页（本机是 GBK）编码，日志里的 ² / ★
# 等字符会直接抛 UnicodeEncodeError 把进程打死（实测：启动横幅就崩过一次）。
# 平台用 PYTHONIOENCODING=utf-8 拉起策略（见 tools/restart_all.py build_env），
# 这里再兜一层，保证手工双击、bat 或被别的入口拉起时也不会因为一个字符而崩。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:      # 非 TextIOWrapper（被替换成管道/自定义流）时忽略
        pass


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # 上面的 reconfigure 只对 TextIOWrapper 有效。实测平台重启策略时把 stdout
        # 换成了自定义流（没有 reconfigure），底层仍按 GBK 编码，于是启动横幅里的
        # 「R²」直接抛 UnicodeEncodeError 把实盘进程打死（2026-12-21 14:08:52）。
        # 一条日志绝不该有能力杀掉进程：打不出的字符替换掉即可。
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        try:
            print(line.encode(enc, "replace").decode(enc), flush=True)
        except Exception:
            print(line.encode("ascii", "replace").decode("ascii"), flush=True)


def _utc(ts: int) -> datetime:
    """K 线时间是 Unix 秒（UTC）。datetime.utcfromtimestamp 在 3.12+ 已弃用。"""
    return datetime.fromtimestamp(int(ts), tz=timezone.utc)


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


# ══════════════════════════════════════════════════════════════════════
# 取数（铁律：只用已收盘 K 线）
# ══════════════════════════════════════════════════════════════════════
def _rec_touch_bars() -> None:
    """非新 K 线那一轮的行情新鲜度刷新。

    RecoveryMonitor 的 DATA_STALE 判定看的是 `_data_at["bars"]`：
    `now - bars_at > max(stale_seconds * 4, 60)` 就会判数据过期并触发整条重连。
    而 `_data_at["bars"]` 只有 note_data_ok("bars") 才会刷新 —— 完整取数才会调它。

    于是「非新 K 线直接 return」这条省流路径会让新鲜度停在上一根 K 线，
    每到整分钟边界（新 K 线尚未被 run_once 处理的瞬间）就刚好越过 60 秒，
    误判 DATA_STALE → 无谓的 MT5 重连。实测 11:45:01 / 11:56:00 两次都是这个规律。

    契约本身写明「无新 K 线不等于读取失败，调用方仍应调 note_data_ok」。
    这里按契约补上，但**只在最近一次完整取数成功时**刷新，
    否则会把「完整取数连续失败」的真实故障一并清零，DATA_STALE 就永远等不到了。
    """
    if _RECOVERY is None or not _BARS_FULL_OK:
        return
    _RECOVERY.note_data_ok("bars")


def get_closed_rates(symbol: str, timeframe: str, bars: int) -> Optional[dict]:
    """取 bars 根**已收盘** K 线（丢弃正在形成的那根），返回按时间正序的列字典。"""
    global _BARS_FULL_OK
    tf = TIMEFRAME_MAP.get(str(timeframe).upper())
    if tf is None:
        _BARS_FULL_OK = False
        _rec_note_fail("bars", f"不支持的周期 {timeframe}")
        return None
    try:
        sym = mt5.symbol_info(symbol)
        if sym is None:
            _BARS_FULL_OK = False
            _rec_note_fail("bars", f"品种不存在或未授权: {symbol}")
            return None
        if not getattr(sym, "visible", False):
            mt5.symbol_select(symbol, True)
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars + 1)
    except Exception as exc:
        _BARS_FULL_OK = False
        _rec_note_fail("bars", str(exc))
        return None
    if rates is None or len(rates) < 2:
        _BARS_FULL_OK = False
        _rec_note_fail("bars", f"copy_rates_from_pos 返回空: {mt5.last_error()}")
        return None
    closed = rates[:-1]          # 丢掉未收盘 K 线
    _BARS_FULL_OK = True
    _rec_note_ok("bars")
    return {
        "time": np.asarray(closed["time"], dtype=np.int64),
        "open": np.asarray(closed["open"], dtype=float),
        "high": np.asarray(closed["high"], dtype=float),
        "low": np.asarray(closed["low"], dtype=float),
        "close": np.asarray(closed["close"], dtype=float),
        "tick_volume": np.asarray(closed["tick_volume"], dtype=float),
    }


def pick_strictest(values: list[float]) -> float:
    """多周期振幅取**最严**的那个：只保留 >0 的有效值，返回最小值。

    无有效值返回 0.0，调用方必须当作「不可交易」。
    """
    ok = [float(v) for v in values if v and v > 0.0 and v == v]
    return min(ok) if ok else 0.0


def calc_amp_r_multi(symbol: str, tfs: str, bars: int) -> tuple[float, str]:
    """按 amp_tfs 逐周期算平均振幅，取最严（最小）的那个作为 R。

    返回 (R, 明细)。任一周期取数失败都只影响它自己：只要还有一个周期有效就继续，
    但如果**全部**失败，R=0 → 调用方按不可交易处理。
    """
    parts: list[str] = []
    vals: list[float] = []
    for nm in str(tfs).split(","):
        nm = nm.strip().upper()
        if not nm:
            continue
        r = calc_amp_r(symbol, nm, bars)
        vals.append(r)
        parts.append(f"{nm}={r:.5f}")
    return pick_strictest(vals), " ".join(parts)


def calc_amp_r(symbol: str, timeframe: str, bars: int) -> float:
    """平均振幅 R：指定周期最近 bars 根**已收盘** K 的 (high-low) 算术平均。

    start_pos=1 跳过正在形成的那根，否则未收盘 K 会污染基准。
    取数不足返回 0.0，调用方必须把它当作「不可交易」。
    """
    tf = TIMEFRAME_MAP.get(str(timeframe).upper())
    if tf is None or bars <= 0:
        return 0.0
    try:
        rates = mt5.copy_rates_from_pos(symbol, tf, 1, bars)
    except Exception:
        return 0.0
    if rates is None or len(rates) < bars:
        return 0.0
    acc = 0.0
    for i in range(len(rates)):
        acc += float(rates[i]["high"]) - float(rates[i]["low"])
    r = acc / len(rates)
    return r if (r > 0.0 and r == r) else 0.0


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
    r = get_closed_rates(cfg["symbol"], cfg["timeframe"], int(cfg["bars"]))
    return r is not None and len(r["close"]) >= F.MIN_BARS + 1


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
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                              encoding="utf-8")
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


# ══════════════════════════════════════════════════════════════════════
# 日志行（与 EA 同表头，%.17g 无损写盘）
# ══════════════════════════════════════════════════════════════════════
def _g17(x: Any) -> str:
    try:
        return f"{float(x):.17g}"
    except (TypeError, ValueError):
        return str(x)


def write_log_row(*, bar_time: int, close: float, atr: float, p_high: float,
                  range_raw: float, range_cal: float, sl_dist: float, lot: float,
                  spread: float, sp_ratio: float, tradeable: bool, action: str,
                  retcode: int, mom_mult: float, r_amp: float, ref_price: float,
                  tol: float, arm_dir: int) -> None:
    try:
        new_file = not CSV_LOG.exists()
        CSV_LOG.parent.mkdir(parents=True, exist_ok=True)
        with CSV_LOG.open("a", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(CSV_HEADER)
            w.writerow([
                _utc(int(bar_time)).strftime("%Y.%m.%d %H:%M"),
                _g17(close), _g17(atr), _g17(p_high), _g17(range_raw),
                _g17(range_cal), _g17(sl_dist), f"{float(lot):.2f}", _g17(spread),
                _g17(sp_ratio), int(bool(tradeable)), action, int(retcode),
                int(bool(getattr(mt5.terminal_info(), "trade_allowed", True))),
                f"{float(mom_mult):.4f}", _g17(r_amp), _g17(ref_price),
                _g17(tol), int(arm_dir),
            ])
    except Exception as exc:
        log(f"[日志] 写入失败: {exc}")


# ══════════════════════════════════════════════════════════════════════
# 信号：多周期阶段记忆投票
# ══════════════════════════════════════════════════════════════════════
def fetch_phase_series(symbol: str, tf_name: str) -> Optional[dict]:
    """取某个周期用于重建记忆的**已收盘**序列。D3 由 D1 按固定日历锚点聚合。"""
    if tf_name == "D3":
        d1 = get_closed_rates(symbol, "D1", PM.D1_BARS_FOR_D3)
        if d1 is None:
            return None
        rows = [{
            "time": int(d1["time"][i]), "open": float(d1["open"][i]),
            "high": float(d1["high"][i]), "low": float(d1["low"][i]),
            "close": float(d1["close"][i]),
            "tick_volume": float(d1["tick_volume"][i]),
        } for i in range(len(d1["time"]))]
        agg = PM.aggregate_d3(rows)
        if agg is None:
            return None
        return {
            "time": np.array([r["time"] for r in agg], dtype=np.int64),
            "open": np.array([r["open"] for r in agg], dtype=float),
            "high": np.array([r["high"] for r in agg], dtype=float),
            "low": np.array([r["low"] for r in agg], dtype=float),
            "close": np.array([r["close"] for r in agg], dtype=float),
            "tick_volume": np.array([r["tick_volume"] for r in agg], dtype=float),
        }
    return get_closed_rates(symbol, tf_name, PM.bars_for(tf_name))


def evaluate_phase(cfg: dict) -> tuple[int, str]:
    """逐周期重建记忆表并投票。返回 (方向 +1/-1/0, 明细)。"""
    symbol = cfg["symbol"]
    mult = float(cfg["phase_mult"])
    vol_mult = float(cfg["phase_vol_mult"])
    votes_long = votes_short = votes_total = 0
    parts: list[str] = []

    for nm in str(cfg["phase_tfs"]).split(","):
        nm = nm.strip().upper()
        if not nm:
            continue
        series = fetch_phase_series(symbol, nm)
        if series is None:
            parts.append(f"{nm}=取数失败")
            continue
        pm = PM.build_memory(series["close"], series["high"], series["low"])
        if not pm.valid:
            parts.append(f"{nm}=无状态")
            continue
        sig = PM.signal(pm, mult)

        # 成交量确认：均量必须只用【已收盘】的 60 根，含当前这根。
        # 与 EA 的 rr[m-61..m-2] / rr[m-2] 口径一致。
        if sig != 0 and vol_mult > 0.0 and len(series["close"]) > 60:
            v = series["tick_volume"]
            v60 = float(np.mean(v[-60:]))
            if v60 > 0.0 and float(v[-1]) < vol_mult * v60:
                sig = 0

        votes_total += 1
        if sig > 0:
            votes_long += 1
        elif sig < 0:
            votes_short += 1
        name = {PM.PH_UP: "上升", PM.PH_DOWN: "下跌", PM.PH_OSC: "震荡"}.get(pm.cur_type, "?")
        prev = {PM.PH_UP: "上升", PM.PH_DOWN: "下跌"}.get(pm.prev_non, "无")
        parts.append(f"{nm}[{name} 年龄{pm.cur_age} 记忆osc{pm.mem_osc} 上段{prev}]={sig:+d}")

    detail = " ".join(parts) + f" | 多票{votes_long} 空票{votes_short} /{votes_total}"
    need = int(cfg["phase_votes"])
    if votes_long >= need and votes_long > votes_short:
        return 1, detail
    if votes_short >= need and votes_short > votes_long:
        return -1, detail
    return 0, detail


def evaluate_phase_exit(cfg: dict, direction: int) -> tuple[int, str]:
    """阶段记忆离场判据。返回 (达标周期数, 明细)。"""
    hits = total = 0
    parts: list[str] = []
    for nm in str(cfg["phase_tfs"]).split(","):
        nm = nm.strip().upper()
        if not nm:
            continue
        series = fetch_phase_series(cfg["symbol"], nm)
        if series is None:
            continue
        pm = PM.build_memory(series["close"], series["high"], series["low"])
        if not pm.valid:
            continue
        total += 1
        hit = PM.exit_hits(pm, direction, float(cfg["exit_mult"]))
        if hit:
            hits += 1
        name = {PM.PH_UP: "上升", PM.PH_DOWN: "下跌", PM.PH_OSC: "震荡"}.get(pm.cur_type, "?")
        mem = pm.mem_up if direction > 0 else pm.mem_down
        parts.append(f"{nm}[{name} 年龄{pm.cur_age} 记忆{mem}]{'达标' if hit else ''}")
    return hits, " ".join(parts) + f" | 达标 {hits}/{total}"


# ══════════════════════════════════════════════════════════════════════
# 入场极值容差带（可多周期取交集）
# ══════════════════════════════════════════════════════════════════════
def extreme_band(direction: int, high: float, low: float,
                 tol_pct: float) -> Optional[tuple[float, float]]:
    """单周期容差带 [lo, hi]：以该根 K 的极值为中心，容差 = tol_pct × 该根振幅。

    做多贴 low（买在低点），做空贴 high（卖在高点）。
    振幅为 0（停牌/异常数据）时构造不出带，返回 None，调用方必须放弃。
    """
    amp = float(high) - float(low)
    if not (amp > 0.0):
        return None
    ref = float(low) if direction > 0 else float(high)
    tol = float(tol_pct) * amp
    return ref - tol, ref + tol


def intersect_bands(bands: list[tuple[float, float]]) -> Optional[tuple[float, float]]:
    """多个容差带取交集。空列表或交集为空（lo > hi）→ None。"""
    if not bands:
        return None
    lo = max(b[0] for b in bands)
    hi = min(b[1] for b in bands)
    if not (lo <= hi):
        return None
    return lo, hi


def last_closed_extreme(symbol: str, tf_name: str) -> Optional[tuple[float, float]]:
    """取该周期**最后一根已收盘** K 的 (high, low)。start_pos=1 跳过形成中的那根。

    刻意不走 get_closed_rates()：那条路径会改写 _BARS_FULL_OK 并向 RecoveryMonitor
    报新鲜度，而这里是「入场过滤的附加取数」，不该影响主流程的行情健康判定。
    """
    tf = TIMEFRAME_MAP.get(str(tf_name).upper())
    if tf is None:
        return None
    try:
        rates = mt5.copy_rates_from_pos(symbol, tf, 1, 1)
    except Exception:
        return None
    if rates is None or len(rates) < 1:
        return None
    return float(rates[0]["high"]), float(rates[0]["low"])


def build_entry_band(cfg: dict, direction: int, m1_high: float,
                     m1_low: float) -> tuple[Optional[tuple[float, float]], str]:
    """按 entry_filter_tfs 构造入场容差带交集。

    M1 用**刚收盘那根**的极值（已由主流程取好，直接传入）；
    其余周期各取最后一根已收盘 K 的极值，各自带取交集，价格必须落在交集内才开仓。
    返回 (带, 明细)。带为 None 时明细写明原因，调用方必须放弃本次武装。
    """
    tol_pct = float(cfg["entry_tol_pct"])
    bands: list[tuple[float, float]] = []
    parts: list[str] = []
    for nm in str(cfg["entry_filter_tfs"]).split(","):
        nm = nm.strip().upper()
        if not nm:
            continue
        if nm == "M1":
            hi_, lo_ = float(m1_high), float(m1_low)
        else:
            ext = last_closed_extreme(cfg["symbol"], nm)
            if ext is None:
                return None, f"{nm} 取数失败"
            hi_, lo_ = ext
        band = extreme_band(direction, hi_, lo_, tol_pct)
        if band is None:
            return None, f"{nm} 振幅为0"
        bands.append(band)
        parts.append(f"{nm}[{band[0]:.3f},{band[1]:.3f}]")
    inter = intersect_bands(bands)
    if inter is None:
        return None, "带不相交 " + " ".join(parts)
    return inter, " ".join(parts) + f" ∩[{inter[0]:.3f},{inter[1]:.3f}]"


# ══════════════════════════════════════════════════════════════════════
# 武装状态（信号与成交解耦）
# ══════════════════════════════════════════════════════════════════════
@dataclass
class Armed:
    """信号出现后先武装，之后逐轮检查价格是否落进参考极值的容差带。"""

    direction: int = 0
    ref_price: float = 0.0
    tol: float = 0.0
    # 多周期容差带的**交集**（武装那一刻算好并冻结，成交判据只看这个）
    lo: float = 0.0
    hi: float = 0.0
    r_amp: float = 0.0
    until_ts: int = 0
    # 武装那一刻的上下文，成交时照原样落盘（不能事后重算，模型输出已随 K 线变化）
    bar_time: int = 0
    close: float = 0.0
    atr: float = 0.0
    p_high: float = 0.0
    range_raw: float = 0.0
    range_cal: float = 0.0
    spread: float = 0.0
    sp_ratio: float = 0.0
    tradeable: bool = False

    def clear(self) -> None:
        self.direction = 0
        self.ref_price = 0.0
        self.tol = 0.0
        self.lo = 0.0
        self.hi = 0.0
        self.r_amp = 0.0
        self.until_ts = 0


# ══════════════════════════════════════════════════════════════════════
# 下单与平仓
# ══════════════════════════════════════════════════════════════════════
def resolve_lot(cfg: dict, sl_dist: float, equity: float, mom_mult: float,
                sym_info: Any) -> float:
    """手数：手数面板 mode=fixed 用固定手数；auto 用净值 × 风险% × 连胜倍率。"""
    entry = lot_size.get_entry(STRATEGY_NAME) or {}
    if str(entry.get("mode", "fixed")).lower() == "fixed":
        fixed = lot_size.resolve_lot(STRATEGY_NAME, sym_info, 0.01)
        if fixed is None:
            fixed = 0.01
        return float(fixed)
    return size_lot(
        sl_dist=sl_dist, equity=equity, sym_info=sym_info,
        risk_equity_pct=float(cfg["risk_equity_pct"]),
        momentum_mult=mom_mult if cfg["momentum_on"] else 1.0,
        max_lot=float(cfg["max_lot"]),
        max_risk_equity_pct=float(cfg["max_risk_equity_pct"]),
    )


def _server_levels(direction: int, price: float, sl_dist: float, tp_dist: float,
                   sym_info: Any) -> tuple[float, float]:
    """策略自身的 SL/TP（振幅法），遵守券商最小止损距离与小数位。"""
    digits = int(getattr(sym_info, "digits", 3) or 3)
    point = float(getattr(sym_info, "point", 0.001) or 0.001)
    min_dist = float(getattr(sym_info, "trade_stops_level", 0) or 0) * point
    sl = tp = 0.0
    if sl_dist >= min_dist > 0 or min_dist <= 0:
        sl = round(price - sl_dist, digits) if direction > 0 else round(price + sl_dist, digits)
    if tp_dist >= min_dist > 0 or min_dist <= 0:
        tp = round(price + tp_dist, digits) if direction > 0 else round(price - tp_dist, digits)
    return sl, tp


def open_position(cfg: dict, magic: int, side: int, *, lot: float, sl: float, tp: float,
                  reason: str, virtual_state: dict) -> tuple[bool, int, str, float]:
    """返回 (是否成功, retcode, action, 成交价)。dry_run 走虚拟持仓。"""
    if _RECOVERY is not None:
        allow, code, why = _RECOVERY.can_open()
        if not allow:
            _rec_log_limited("OPEN_BLOCK", f"{code}:{why}",
                             f"[恢复闸门] 阻止开仓 code={code} reason={why}")
            return False, 0, "OPEN_BLOCK", 0.0

    tick = mt5.symbol_info_tick(cfg["symbol"])
    if tick is None:
        log("[下单失败] 无法读取最新报价")
        return False, 0, "TICK_FAIL", 0.0
    price = float(tick.ask if side == 1 else tick.bid)
    action = "PHASE_BUY" if side > 0 else "PHASE_SELL"

    if cfg["dry_run"]:
        virtual_state["position"] = {
            "side": side, "price": price, "volume": lot,
            "sl": sl, "tp": tp,
            "opened_at": datetime.now().isoformat(timespec="seconds"),
            "reason": reason,
        }
        save_virtual_state(virtual_state)
        log(f"[DRY开仓] {action} {lot}手 @ {price:.3f} SL={sl:.3f} TP={tp:.3f} ({reason})")
        return True, 0, action, price

    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": cfg["symbol"],
        "volume": float(lot),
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
        return False, 0, action + "_FAIL", price
    code = int(r.retcode)
    if code in recovery.HARD_REJECT_RETCODES:
        _rec_note_terminal(code, getattr(r, "order", None))
        log(f"[明确拒单] retcode={code}，不新增待确认委托")
        return False, code, action + "_FAIL", price
    if code != mt5.TRADE_RETCODE_DONE:
        _rec_note_fail("execution", f"order_send 未确认 ret={code}",
                       pending=getattr(r, "order", None))
        log(f"[下单失败] ret={code} comment={getattr(r, 'comment', '')}")
        return False, code, action + "_FAIL", price
    _rec_note_ok("execution")
    log(f"[下单成功] {action} ticket={int(r.order)} {lot}手 @ {price:.3f} "
        f"SL={sl:.3f} TP={tp:.3f} ({reason})")
    return True, code, action, price


def close_position(cfg: dict, magic: int, side: int, virtual_state: dict,
                   reason: str) -> bool:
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
        if r is None or int(r.retcode) != mt5.TRADE_RETCODE_DONE:
            log(f"[平仓失败] ticket={pos.ticket} ret={r.retcode if r else 'None'}")
            ok = False
        else:
            log(f"[平仓成功] ticket={pos.ticket} ({reason})")
    return ok


def close_all_positions(cfg: dict, magic: int, virtual_state: dict, reason: str) -> bool:
    if cfg["dry_run"]:
        if virtual_state.get("position"):
            return close_position(cfg, magic, int(virtual_state["position"]["side"]),
                                  virtual_state, reason)
        return True
    ok = True
    for pos in get_positions(cfg, magic):
        side = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
        if not close_position(cfg, magic, side, virtual_state, reason):
            ok = False
    return ok


# ══════════════════════════════════════════════════════════════════════
# 共享风控：单笔（trade_sl_tp）与单日（daily_risk）
# ══════════════════════════════════════════════════════════════════════
def check_trade_sl_tp(cfg: dict, magic: int, virtual_state: dict) -> None:
    """单笔风控：本地轮询判定，触线只平这一笔。平台面板可随时开关。"""
    if cfg["dry_run"]:
        return
    entry = trade_sl_tp.get_entry(STRATEGY_NAME)
    if not entry or not bool(entry.get("enabled")):
        return
    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        return
    for pos in get_positions(cfg, magic):
        res = trade_sl_tp.evaluate(entry, float(pos.profit), float(pos.volume), sym_info)
        if res["status"] in ("stop", "target"):
            side = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
            log(f"[单笔风控] {res['reason']} ticket={pos.ticket}")
            close_position(cfg, magic, side, virtual_state,
                           "SLTP-" + res["status"].upper())


def _today_realized(magic: int) -> tuple[float, int]:
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        deals = mt5.history_deals_get(start, now + timedelta(minutes=5)) or []
    except Exception:
        return 0.0, 0
    rows = [{
        "entry": int(getattr(d, "entry", 0) or 0),
        "magic": int(getattr(d, "magic", -1) or -1),
        "time": int(getattr(d, "time", 0) or 0),
        "net": (float(getattr(d, "profit", 0.0) or 0.0)
                + float(getattr(d, "commission", 0.0) or 0.0)
                + float(getattr(d, "swap", 0.0) or 0.0)),
    } for d in deals]
    return daily_risk.realized_today(rows, magic)


def check_daily_risk(cfg: dict, magic: int, virtual_state: dict) -> tuple[bool, str]:
    """单日止盈止损：触线即强平 + 当日锁单。返回 (能否继续开仓, 原因)。"""
    lock = daily_risk.get_lock(STRATEGY_ID)
    if lock:
        kind = "止盈" if lock.get("kind") == "target" else "止损"
        return False, f"今日已触发单日{kind}（{lock.get('at', '')}）：{lock.get('reason', '')}"

    entry = daily_risk.get_entry(STRATEGY_ID) or {}
    realized, _cnt = (0.0, 0) if cfg["dry_run"] else _today_realized(magic)
    floating = 0.0
    if not cfg["dry_run"]:
        floating = sum(float(p.profit) for p in get_positions(cfg, magic))

    principal = 0.0
    if str(entry.get("mode", "")).lower() == "principal_pct":
        try:
            principal = float(daily_risk.strategy_day_balance(mt5))
        except Exception:
            principal = 0.0

    res = daily_risk.evaluate(STRATEGY_ID, realized=realized, floating=floating,
                              principal=principal)
    if res["status"] not in ("target", "stop"):
        if res["status"] == "balance_unavailable":
            return False, res["reason"]
        return True, ""

    kind = res["status"]
    label = "单日止盈" if kind == "target" else "单日止损"
    log("!" * 64)
    log(f"  [{label}] 触发：{res['reason']}")
    log(f"  已实现={res['realized']:+.2f}  浮动={res['floating']:+.2f}  合计={res['total']:+.2f}")
    log("!" * 64)
    close_all_positions(cfg, magic, virtual_state, f"{label}强平")
    daily_risk.mark_triggered(STRATEGY_ID, kind, res["reason"], res["realized"],
                              res["floating"])
    return False, res["reason"]


# ══════════════════════════════════════════════════════════════════════
# 离场
# ══════════════════════════════════════════════════════════════════════
def manage_time_exit(cfg: dict, magic: int, virtual_state: dict) -> None:
    """固定根数离场：持仓时间 >= phase_exit_bars × 60 秒就平。"""
    limit = int(cfg["phase_exit_bars"]) * 60
    if cfg["dry_run"]:
        pos = virtual_state.get("position") or {}
        if not pos:
            return
        try:
            opened = datetime.fromisoformat(str(pos.get("opened_at")))
        except Exception:
            return
        if (datetime.now() - opened).total_seconds() >= limit:
            close_position(cfg, magic, int(pos.get("side", 0) or 0), virtual_state,
                           "TIME-EXIT")
        return
    now_ts = int(time.time())
    for pos in get_positions(cfg, magic):
        if now_ts - int(pos.time) >= limit:
            side = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
            log(f"[阶段平仓] 持仓满 {cfg['phase_exit_bars']} 分钟")
            close_position(cfg, magic, side, virtual_state, "TIME-EXIT")


def manage_memory_exit(cfg: dict, magic: int, virtual_state: dict) -> None:
    """阶段记忆离场：只在已收盘 K 线推进时判一次（8 个周期各取上千根，逐轮跑太贵）。"""
    need = int(cfg["exit_votes"])
    if cfg["dry_run"]:
        pos = virtual_state.get("position") or {}
        if not pos:
            return
        direction = int(pos.get("side", 0) or 0)
        if direction == 0:
            return
        hits, detail = evaluate_phase_exit(cfg, direction)
        if hits >= need:
            log(f"[记忆离场] {'多' if direction > 0 else '空'}  {detail}")
            close_position(cfg, magic, direction, virtual_state, "MEMORY-EXIT")
        return
    for pos in get_positions(cfg, magic):
        direction = 1 if int(pos.type) == mt5.POSITION_TYPE_BUY else -1
        hits, detail = evaluate_phase_exit(cfg, direction)
        if hits >= need:
            log(f"[记忆离场] {'多' if direction > 0 else '空'}  {detail}")
            close_position(cfg, magic, direction, virtual_state, "MEMORY-EXIT")


# ══════════════════════════════════════════════════════════════════════
# 武装入场（逐轮检查）
# ══════════════════════════════════════════════════════════════════════
def try_armed_entry(cfg: dict, magic: int, armed: Armed, virtual_state: dict,
                    momentum: MomentumState) -> None:
    if armed.direction == 0:
        return
    if int(time.time()) > armed.until_ts:
        armed.clear()
        return
    if current_side(cfg, magic, virtual_state) != 0:
        armed.clear()
        return

    tick = mt5.symbol_info_tick(cfg["symbol"])
    if tick is None:
        return
    px = float(tick.ask if armed.direction > 0 else tick.bid)
    if not (armed.hi > 0.0):
        # 带没构造出来（异常路径 / 旧状态）。宁可放弃这一单，也不退回单周期口径成交。
        armed.clear()
        return
    if not (armed.lo <= px <= armed.hi):
        return                       # 还没同时落进各周期极值带，继续等

    r = armed.r_amp
    if r <= 0.0:
        armed.clear()
        return
    sl_dist = float(cfg["sl_mult_r"]) * r
    tp_dist = float(cfg["tp_mult_r"]) * r

    sym_info = mt5.symbol_info(cfg["symbol"])
    if sym_info is None:
        armed.clear()
        return
    equity = float(mt5.account_info().equity) if mt5.account_info() else 0.0
    mom_mult = momentum.current_mult if cfg["momentum_on"] else 1.0
    lot = resolve_lot(cfg, sl_dist, equity, mom_mult, sym_info)
    if lot <= 0.0:
        armed.clear()
        return

    sl, tp = _server_levels(armed.direction, px, sl_dist, tp_dist, sym_info)
    if sl <= 0.0 or tp <= 0.0:
        log(f"[开仓拦截] 止损/止盈距离小于券商最小限制 "
            f"(SL={sl_dist:.5f} TP={tp_dist:.5f})")
        armed.clear()
        return

    ok, retcode, action, _price = open_position(
        cfg, magic, armed.direction, lot=lot, sl=sl, tp=tp,
        reason=f"phase-amp R={r:.5f}", virtual_state=virtual_state)

    write_log_row(
        bar_time=armed.bar_time, close=armed.close, atr=armed.atr,
        p_high=armed.p_high, range_raw=armed.range_raw, range_cal=armed.range_cal,
        sl_dist=sl_dist, lot=lot, spread=armed.spread, sp_ratio=armed.sp_ratio,
        tradeable=armed.tradeable, action=action, retcode=retcode,
        mom_mult=mom_mult, r_amp=r, ref_price=armed.ref_price, tol=armed.tol,
        arm_dir=armed.direction,
    )
    log(f"[振幅入场] {action} {cfg['symbol']} {lot:.2f} @ {px:.3f} "
        f"R={r:.5f} SL={sl_dist:.5f} TP={tp_dist:.5f} retcode={retcode}")
    armed.clear()


# ══════════════════════════════════════════════════════════════════════
# 主流程：一轮
# ══════════════════════════════════════════════════════════════════════
def run_once(cfg: dict, magic: int, virtual_state: dict, armed: Armed,
             momentum: MomentumState, last_bar_key: str, *,
             allow_trade: bool = True) -> dict:
    symbol = cfg["symbol"]
    tf = TIMEFRAME_MAP.get(str(cfg["timeframe"]).upper())
    if tf is None:
        return {"ok": False, "reason": f"不支持的周期 {cfg['timeframe']}",
                "last_bar_key": last_bar_key}
    # 先用 2 根 K 线判断是否换了已收盘 K 线：head[0]=最后一根已收盘，head[1]=形成中。
    # 非新 K 线直接返回，不重复取 400 根、不重复推理、不重复写盘
    # （EA 只在新 K 线写一行；每秒写一行会让 CSV 一天膨胀到 8 万行）。
    try:
        head = mt5.copy_rates_from_pos(symbol, tf, 0, 2)
    except Exception as exc:
        _rec_note_fail("bars", str(exc))
        return {"ok": False, "reason": f"取数失败: {exc}", "last_bar_key": last_bar_key}
    if head is None or len(head) < 2:
        _rec_note_fail("bars", f"copy_rates_from_pos 返回空: {mt5.last_error()}")
        return {"ok": False, "reason": "取数失败", "last_bar_key": last_bar_key}

    bar_key = f"{symbol}|{cfg['timeframe']}|{int(head[0]['time'])}"
    if bar_key == last_bar_key:
        # 探测读成功但没有新 K 线：按契约刷新行情新鲜度，
        # 否则整分钟边界会被误判 DATA_STALE 而触发无谓重连（见 _rec_touch_bars）。
        _rec_touch_bars()
        return {"ok": True, "bar_key": bar_key, "last_bar_key": last_bar_key,
                "skipped": True, "bar_time": int(head[0]["time"]), "direction": 0}

    r = get_closed_rates(symbol, cfg["timeframe"], int(cfg["bars"]))
    if r is None or len(r["close"]) < F.MIN_BARS + 1:
        return {"ok": False, "reason": "K线不足或读取失败", "last_bar_key": last_bar_key}

    s = len(r["close"]) - 1               # 最后一根已收盘
    bar_time = int(r["time"][s])

    # 陈旧保护：终端重同步历史时可能返回旧快照，必须拒绝用陈旧数据决策
    staleness_limit = float(cfg["max_staleness_minutes"])
    age_minutes = max(0.0, (time.time() - bar_time) / 60.0)
    if age_minutes > staleness_limit:
        _rec_note_fail("bars", f"最新已收盘K线陈旧 {age_minutes:.1f} 分钟")
        log(f"[数据陈旧] 最新已收盘K线 "
            f"{_utc(bar_time).strftime('%H:%M:%S')} "
            f"距今 {age_minutes:.1f} 分钟 > 阈值 {staleness_limit:.0f}，本轮不决策")
        return {"ok": False, "reason": f"数据陈旧 {age_minutes:.1f} 分钟",
                "last_bar_key": last_bar_key}

    # 每根 K 线对账一次：本策略新平仓的回合要计入连胜/连亏
    if not cfg["dry_run"]:
        try:
            now_ts = int(time.time())
            deals = mt5.history_deals_get(
                datetime.fromtimestamp(momentum.since or now_ts - 30 * 86400),
                datetime.fromtimestamp(now_ts + 60)) or []
            trail_skipped: list = []
            done = momentum.scan_deals(
                deals, magic=magic, symbol=symbol, now_ts=now_ts,
                win_streak_trigger=int(cfg["momentum_win_streak"]),
                mult_step=float(cfg["momentum_mult"]),
                cap=float(cfg["max_momentum_mult"]),
                skipped=trail_skipped)
            for pid, net in done:
                log(f"[连胜翻倍] 回合 {pid} {net:+.2f}  连胜={momentum.win_streak} "
                    f"连亏={momentum.loss_streak} 倍数={momentum.current_mult:.2f}x")
            for pid, net in trail_skipped:
                log(f"[连胜翻倍] 回合 {pid} {net:+.2f}  保本/跟踪SL离场，不计胜 "
                    f"（连胜={momentum.win_streak} 倍数={momentum.current_mult:.2f}x 不变）")
        except Exception as exc:
            log(f"[连胜翻倍] 对账失败: {exc}")

    atr = F.calc_atr(r["high"], r["low"], s)
    if atr is None:
        return {"ok": False, "reason": "ATR 无效", "last_bar_key": last_bar_key}
    feat = F.build_features(r["close"], r["high"], r["low"], r["tick_volume"], s, atr)
    if feat is None:
        return {"ok": False, "reason": "特征构建失败", "last_bar_key": last_bar_key}

    model = _MODEL
    if model is None:
        return {"ok": False, "reason": "模型未加载", "last_bar_key": last_bar_key}
    p_high, range_raw = model.predict(feat)
    range_cal = model.range_calibrated(range_raw)

    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return {"ok": False, "reason": "取报价失败", "last_bar_key": last_bar_key}
    spread = float(tick.ask) - float(tick.bid)

    # 振幅 R：止盈止损与点差过滤的基准。
    # amp_tfs 里各周期分别算平均振幅，取**最严**（最小）的那个。
    r_amp = 0.0
    amp_detail = ""
    if int(cfg["sltp_mode"]) == 1:
        r_amp, amp_detail = calc_amp_r_multi(symbol, str(cfg["amp_tfs"]), int(cfg["amp_bars"]))
        if r_amp <= 0.0:
            log(f"[错误] 振幅取数失败({cfg['amp_tfs']} {cfg['amp_bars']}根), 本根拒绝交易")
            return {"ok": False, "reason": "振幅取数失败", "last_bar_key": last_bar_key}
        sl_dist = float(cfg["sl_mult_r"]) * r_amp
        tp_dist = float(cfg["tp_mult_r"]) * r_amp
    else:
        sl_dist = tp_dist = 2.0 * range_cal      # 旧路径：模型校准区间 × 2

    sym_info = mt5.symbol_info(symbol)
    equity = float(mt5.account_info().equity) if mt5.account_info() else 0.0
    mom_mult = momentum.current_mult if cfg["momentum_on"] else 1.0
    lot = resolve_lot(cfg, sl_dist, equity, mom_mult, sym_info) if sym_info else 0.0

    denom = tp_dist if int(cfg["sltp_mode"]) == 1 else range_cal
    sp_ratio = (spread / denom) if denom > 0 else float("inf")
    tradeable = sp_ratio <= float(cfg["max_spread_ratio"])
    block = ""
    if not tradeable:
        block = f"点差占比 {sp_ratio * 100:.1f}% > {float(cfg['max_spread_ratio']) * 100:.0f}%"
    if float(cfg["high_vol_gate"]) > 0.0 and p_high > float(cfg["high_vol_gate"]):
        tradeable = False
        block = f"高波动概率 {p_high:.3f} > {float(cfg['high_vol_gate']):.3f}"
    if float(cfg["min_high_vol"]) > 0.0 and p_high < float(cfg["min_high_vol"]):
        tradeable = False
        block = f"高波动概率 {p_high:.3f} < {float(cfg['min_high_vol']):.3f}(模型门控)"

    is_new_bar = True          # 走到这里必然是新 K 线（非新 K 线已在上面 return）
    action = "none"
    retcode = 0
    direction = 0
    detail = ""

    if is_new_bar:
        # 记忆离场只在已收盘 K 线推进时判一次
        if int(cfg["exit_mode"]) == 1 and allow_trade:
            manage_memory_exit(cfg, magic, virtual_state)

        if int(cfg["signal_mode"]) == 2:
            direction, detail = evaluate_phase(cfg)
            log(f"★ 信号 K线 {_utc(bar_time).strftime('%H:%M')} "
                f"方向={direction:+d} p_high={p_high:.3f} R={r_amp:.5f}  {detail}")

            if direction != 0 and tradeable and allow_trade \
                    and current_side(cfg, magic, virtual_state) == 0:
                if cfg["entry_filter_on"]:
                    # 参考极值取【刚收盘这根 1M】的极值，容差按该根振幅算。
                    # 不用正在形成的那根：它刚开盘时振幅接近 0，容差带会窄到永不成交，
                    # 而且它的极值每 tick 都在变，回测无法复现。
                    amp1m = float(r["high"][s]) - float(r["low"][s])
                    if amp1m <= 0.0:
                        action = "ARM_SKIP(参考1M振幅为0)"
                    else:
                        band, why = build_entry_band(
                            cfg, direction, float(r["high"][s]), float(r["low"][s]))
                        if band is None:
                            # 两带不相交 / 附加周期取数失败：这一单在结构上就不可能
                            # 「同时满足」，直接放弃，不留到武装窗口里空等。
                            action = f"ARM_SKIP({why})"
                            log(f"[武装放弃] {why}")
                        else:
                            armed.direction = direction
                            armed.ref_price = (float(r["low"][s]) if direction > 0
                                               else float(r["high"][s]))
                            armed.tol = float(cfg["entry_tol_pct"]) * amp1m
                            armed.lo, armed.hi = band
                            armed.r_amp = r_amp
                            armed.until_ts = int(time.time()) + int(cfg["entry_arm_bars"]) * 60
                            armed.bar_time = bar_time
                            armed.close = float(r["close"][s])
                            armed.atr = atr
                            armed.p_high = p_high
                            armed.range_raw = range_raw
                            armed.range_cal = range_cal
                            armed.spread = spread
                            armed.sp_ratio = sp_ratio
                            armed.tradeable = tradeable
                            action = f"ARM{direction:+d}"
                            log(f"[武装] {'多' if direction > 0 else '空'}  {why}")
                else:
                    # 关掉极值过滤 = 信号出现即市价开仓
                    px = float(tick.ask if direction > 0 else tick.bid)
                    sl, tp = _server_levels(direction, px, sl_dist, tp_dist, sym_info)
                    ok, retcode, action, _ = open_position(
                        cfg, magic, direction, lot=lot, sl=sl, tp=tp,
                        reason="phase-memory", virtual_state=virtual_state)
            elif direction != 0 and not tradeable:
                action = f"PHASE_SIGNAL{direction:+d}({block})"

        elif int(cfg["signal_mode"]) == 1 and tradeable and allow_trade \
                and current_side(cfg, magic, virtual_state) == 0:
            # 基准模式刻意固定在旧路径（模型区间，1:1），否则复现不出
            # 已知的那条「每笔 -0.17382 美元」基准线，失去验证意义。
            b_dist = 2.0 * range_cal
            px = float(tick.ask)
            digits = int(getattr(sym_info, "digits", 3) or 3)
            sl = round(px - b_dist, digits)
            tp = round(px + b_dist, digits)
            ok, retcode, action, _ = open_position(
                cfg, magic, 1, lot=lot, sl=sl, tp=tp,
                reason="volrisk-baseline", virtual_state=virtual_state)

    if cfg["log_to_file"]:
        write_log_row(
            bar_time=bar_time, close=float(r["close"][s]), atr=atr, p_high=p_high,
            range_raw=range_raw, range_cal=range_cal, sl_dist=sl_dist, lot=lot,
            spread=spread, sp_ratio=sp_ratio, tradeable=tradeable, action=action,
            retcode=retcode, mom_mult=mom_mult, r_amp=r_amp,
            ref_price=armed.ref_price, tol=armed.tol, arm_dir=armed.direction,
        )

    log(f"[{_utc(bar_time).strftime('%Y.%m.%d %H:%M')}] "
        f"p={p_high:.3f} 区间={range_raw:.4f}(校准 {range_cal:.4f}) R={r_amp:.5f} "
        f"SL={sl_dist:.4f} TP={tp_dist:.4f} 手数={lot:.2f} 点差占比={sp_ratio * 100:.1f}% "
        f"{'可交易' if tradeable else ('不可:' + block)} {action}"
        + (f"  [{amp_detail}]" if amp_detail else ""))

    return {"ok": True, "bar_key": bar_key, "bar_time": bar_time,
            "last_bar_key": bar_key, "direction": direction, "detail": detail}


# ══════════════════════════════════════════════════════════════════════
# 主循环
# ══════════════════════════════════════════════════════════════════════
def run(magic: int) -> None:
    global _MODEL
    cfg = rc.load_config(force=True)
    _MODEL = VolModel.load()
    if _MODEL.symbol != cfg["symbol"] or _MODEL.timeframe != cfg["timeframe"]:
        raise RuntimeError(f"品种/周期与模型不符: 配置={cfg['symbol']}/{cfg['timeframe']} "
                           f"模型={_MODEL.symbol}/{_MODEL.timeframe}。"
                           f"模型只在该品种上训练过，换品种等于换模型。")

    virtual_state = load_virtual_state()
    momentum = MomentumState.load(cap=float(cfg["max_momentum_mult"]))
    armed = Armed()
    last_bar_key = ""
    last_direction = 0
    last_cfg_sig = None
    last_heartbeat = 0.0

    log("#" * 66)
    log("  USOIL 阶段记忆 + 振幅法 策略已启动")
    log(f"  品种={cfg['symbol']} 周期={cfg['timeframe']} DRY={cfg['dry_run']} "
        f"信号模式={cfg['signal_mode']}")
    log(f"  模型: 测试 AUC {_MODEL.test_auc:.4f}  R² {_MODEL.test_r2:.4f}  "
        f"训练 {_MODEL.train_from[:10]} ~ {_MODEL.train_to[:10]}")
    log(f"  止盈止损=振幅法 周期={cfg['amp_tfs']}（取最严） {cfg['amp_bars']}根  "
        f"止损={cfg['sl_mult_r']}R 止盈={cfg['tp_mult_r']}R")
    log(f"  入场极值过滤={cfg['entry_filter_on']} 周期={cfg['entry_filter_tfs']}（同时满足，各带取交集） "
        f"容差={cfg['entry_tol_pct'] * 100:.0f}%×该周期当根振幅 "
        f"武装窗口={cfg['entry_arm_bars']}根M1")
    log(f"  阶段投票={cfg['phase_votes']} 系数={cfg['phase_mult']} "
        f"成交量={cfg['phase_vol_mult']}x 模型门控>={cfg['min_high_vol']}")
    log(f"  离场={'阶段记忆' if int(cfg['exit_mode']) == 1 else '固定'} "
        f"{cfg['phase_exit_bars']}根M1")
    log(f"  手数面板={lot_size.get_entry(STRATEGY_NAME).get('mode')} "
        f"风险={cfg['risk_equity_pct']}% 连胜翻倍={cfg['momentum_on']} "
        f"当前倍数={momentum.current_mult:.2f}x")
    log(f"  单笔风控: {trade_sl_tp.describe(trade_sl_tp.get_entry(STRATEGY_NAME))}")
    log(f"  {trailing_stop.describe(trailing_stop.get_entry('usoil_volrisk'))}")
    log("  安全：只用已收盘K线；启动首根K线只作基准，不追溯历史信号")
    if int(cfg["signal_mode"]) == 2:
        log("  [警告] 阶段记忆模式是用户原始设想的原样实现。")
        log("  [警告] 已实测 7 周期共 74,893 个信号: 每笔 -0.02840, 胜率 48.2%, 方向优势为零。")
        log("  [警告] 101 天全部可用数据上最好 PF 1.049 / t=+0.66，0 格显著。")
    log("#" * 66)

    while True:
        _rec_loop_tick(cfg, magic)

        cfg = rc.load_config()
        cfg_sig = (cfg["symbol"], cfg["timeframe"], int(cfg["bars"]),
                   bool(cfg["dry_run"]), int(cfg["signal_mode"]),
                   str(cfg["phase_tfs"]), int(cfg["sltp_mode"]))
        if cfg_sig != last_cfg_sig:
            if last_cfg_sig is not None:
                log(f"[配置热生效] {cfg['symbol']} {cfg['timeframe']} "
                    f"DRY={cfg['dry_run']} 信号模式={cfg['signal_mode']}；跳过当前K线")
                armed.clear()
            last_cfg_sig = cfg_sig
            last_bar_key = ""

        # 共享风控：单笔 + 单日
        check_trade_sl_tp(cfg, magic, virtual_state)
        # ── 动态止损：浮盈达标后保本，再跟随价格移动（只收紧不放宽）──
        trailing_stop.manage("usoil_volrisk", cfg["symbol"], magic)
        can_open, why = check_daily_risk(cfg, magic, virtual_state)

        # 武装中的入场要逐轮检查：价格可能在本根 K 线内才碰到参考极值
        if armed.direction != 0:
            if not can_open:
                log(f"[武装取消] {why}")
                armed.clear()
            else:
                try_armed_entry(cfg, magic, armed, virtual_state, momentum)

        # 固定根数离场
        if int(cfg["signal_mode"]) in (1, 2) and not cfg["dry_run"]:
            manage_time_exit(cfg, magic, virtual_state)
        elif int(cfg["signal_mode"]) in (1, 2) and cfg["dry_run"]:
            manage_time_exit(cfg, magic, virtual_state)

        out = run_once(cfg, magic, virtual_state, armed, momentum, last_bar_key,
                       allow_trade=bool(last_bar_key) and can_open)
        if out["ok"]:
            if out.get("skipped"):
                now = time.time()
                if now - last_heartbeat >= 60:
                    log(f"[心跳] 等待新收盘K线 最近方向={last_direction:+d}")
                    last_heartbeat = now
            elif not last_bar_key:
                log(f"[启动] 当前已收盘K线 "
                    f"{_utc(out['bar_time']):%H:%M:%S} "
                    f"只作基准，等待下一根收盘再执行")
                last_bar_key = out["bar_key"]
            else:
                last_bar_key = out["last_bar_key"]
                last_direction = int(out.get("direction", 0) or 0)

        time.sleep(max(0.2, float(cfg["loop_seconds"])))


# ══════════════════════════════════════════════════════════════════════
# 离线自测（不连 MT5）
# ══════════════════════════════════════════════════════════════════════
def selftest() -> int:
    ok = True

    def check(name: str, cond: bool) -> None:
        nonlocal ok
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
        ok = ok and bool(cond)

    print("== 1. 特征 ==")
    rng = np.random.default_rng(11)
    n = 400
    closes = 80 + np.cumsum(rng.normal(0, 0.02, n))
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.uniform(0, 0.03, n)
    lows = np.minimum(opens, closes) - rng.uniform(0, 0.03, n)
    vols = rng.integers(50, 300, n).astype(float)

    feat = F.build_features(closes, highs, lows, vols, n - 1)
    check("特征数量 25", feat is not None and len(feat) == F.N_FEATURES)
    check("特征名顺序为按窗口交织", F.FEATURE_ORDER[:3] == ("net5", "eff5", "rng5"))
    check("特征全部有限", feat is not None and all(np.isfinite(v) for v in feat))

    # 无未来函数：传入更多未来 K 线不影响同一时刻的特征
    f_short = F.build_features(closes[:300], highs[:300], lows[:300], vols[:300], 299)
    closes2 = np.concatenate([closes, closes[:100] + 5.0])
    f_same = F.build_features(closes2[:300], highs[:300], lows[:300], vols[:300], 299)
    check("截断口径下特征与未来数据无关", f_short == f_same)

    # 窗口不足必须拒绝
    check("窗口不足返回 None", F.build_features(closes, highs, lows, vols, 100) is None)

    atr = F.calc_atr(highs, lows, n - 1)
    manual = sum(float(highs[i]) - float(lows[i]) for i in range(n - 20, n)) / 20.0
    check("ATR 为最近 20 根 high-low 算术平均", atr is not None and abs(atr - manual) < 1e-15)

    print("== 2. 模型 ==")
    model = VolModel.load()
    check("模型品种/周期为 USOILm/M1", model.symbol == "USOILm" and model.timeframe == "M1")
    check("模型特征数与 features 一致", model.n_features == F.N_FEATURES)
    p, rr = model.predict(feat)
    z = [(feat[i] - model.mean[i]) / model.scale[i] for i in range(F.N_FEATURES)]
    logit = model.logit_intercept + sum(model.logit_coef[i] * z[i] for i in range(F.N_FEATURES))
    p_manual = 1.0 / (1.0 + np.exp(-logit))
    check("p_high_vol 与手算一致", abs(p - p_manual) < 1e-15)
    check("p_high_vol 落在 (0,1)", 0.0 < p < 1.0)
    check("校准区间 = range_raw / 偏差比",
          abs(model.range_calibrated(rr) - rr / model.bias_ratio) < 1e-15)

    print("== 3. 阶段记忆 ==")
    # 判定是「窄幅突破法」：最近 cnt 根的累计区间 <= 3.15 x ATR 才算震荡。
    # 所以「持续上涨」要判成上升，必须单根振幅小而趋势陡；振幅大而斜率缓会被判成震荡。
    up = 80.0 + np.arange(200) * 0.1
    pm_up = PM.build_memory(up, up + 0.005, up - 0.005)
    check("陡峭上涨判为上升", pm_up.valid and pm_up.cur_type == PM.PH_UP)
    # 振幅大、斜率缓：5 根就突破阈值，但 cnt>=3 → 判为震荡（这是口径本身的结果）
    slow = np.linspace(80.0, 90.0, 200)
    pm_slow = PM.build_memory(slow, slow + 0.05, slow - 0.05)
    check("缓涨+大振幅判为震荡（窄幅突破法口径）",
          pm_slow.valid and pm_slow.cur_type == PM.PH_OSC)
    # 窄幅横盘 → 震荡
    flat = 80.0 + rng.normal(0, 0.001, 200)
    pm_osc = PM.build_memory(flat, flat + 0.01, flat - 0.01)
    check("窄幅横盘判为震荡", pm_osc.valid and pm_osc.cur_type == PM.PH_OSC)
    # 震荡且年龄未达记忆 → 无信号
    check("年龄未达记忆不出信号",
          PM.signal(PhaseMemShim(PM.PH_OSC, 2, mem_osc=10, prev_non=PM.PH_DOWN), 1.0) == 0)
    # 震荡且年龄达标 + 上一段下跌 → 做多
    check("震荡达标且上一段下跌 → 做多",
          PM.signal(PhaseMemShim(PM.PH_OSC, 12, mem_osc=10, prev_non=PM.PH_DOWN), 1.0) == 1)
    check("震荡达标且上一段上升 → 做空",
          PM.signal(PhaseMemShim(PM.PH_OSC, 12, mem_osc=10, prev_non=PM.PH_UP), 1.0) == -1)
    check("非震荡阶段不出信号",
          PM.signal(PhaseMemShim(PM.PH_UP, 30, mem_osc=10, prev_non=PM.PH_DOWN), 1.0) == 0)
    check("记忆离场：目标阶段年龄达标",
          PM.exit_hits(PhaseMemShim(PM.PH_UP, 12, mem_up=10), 1, 1.0) is True)
    check("记忆离场：目标阶段年龄未达标",
          PM.exit_hits(PhaseMemShim(PM.PH_UP, 5, mem_up=10), 1, 1.0) is False)
    check("记忆离场：阶段类型不符",
          PM.exit_hits(PhaseMemShim(PM.PH_OSC, 30, mem_up=10), 1, 1.0) is False)

    print("== 4. D3 固定日历锚点 ==")
    base_ts = 1790000000 - (1790000000 % (3 * 86400))
    d1 = [{
        "time": base_ts + i * 86400,
        "open": 80.0 + i, "high": 81.0 + i, "low": 79.0 + i, "close": 80.5 + i,
        "tick_volume": 100.0,
    } for i in range(120)]
    agg_a = PM.aggregate_d3(d1)
    agg_b = PM.aggregate_d3(d1[1:])       # 窗口起点滑动一格
    check("D3 聚合成功", agg_a is not None and len(agg_a) == 40)
    check("块时间序列不随窗口起点变化",
          agg_a is not None and agg_b is not None
          and [r["time"] for r in agg_a] == [r["time"] for r in agg_b])
    # 除首块（agg_b 少一根）外，每块内容必须完全一致
    same_body = agg_a is not None and agg_b is not None and all(
        agg_a[i]["high"] == agg_b[i]["high"] and agg_a[i]["low"] == agg_b[i]["low"]
        and agg_a[i]["close"] == agg_b[i]["close"] and agg_a[i]["tick_volume"] == agg_b[i]["tick_volume"]
        for i in range(1, len(agg_a)))
    check("块内容不随窗口起点变化", same_body)
    check("块时间锚在 3 天整数倍",
          agg_a is not None and all(r["time"] % (3 * 86400) == 0 for r in agg_a))

    # 回归防线：旧的「从下标 0 三根一组」实现，窗口滑动一格后整条序列错位
    def _old_aggregate(rows):
        out = []
        for i in range(0, len(rows) - 2, 3):
            grp = rows[i:i + 3]
            out.append({"time": grp[0]["time"],
                        "high": max(r["high"] for r in grp),
                        "low": min(r["low"] for r in grp)})
        return out

    old_a, old_b = _old_aggregate(d1), _old_aggregate(d1[1:])
    check("旧实现（滑动分组）确实会错位 —— 证明修复是必要的",
          [r["time"] for r in old_a] != [r["time"] for r in old_b]
          or [r["high"] for r in old_a][1:] != [r["high"] for r in old_b][:len(old_b) - 1])

    print("== 5. 手数 ==")

    class _Sym:
        volume_min = 0.01
        volume_max = 100.0
        volume_step = 0.01
        trade_tick_value = 1.0
        trade_tick_size = 0.001
        trade_contract_size = 1000.0
        digits = 3
        point = 0.001
        trade_stops_level = 0

    sym = _Sym()
    lot = size_lot(sl_dist=0.15, equity=1000.0, sym_info=sym, risk_equity_pct=0.6)
    # 风险 6 USD / (0.15 × 1000) = 0.04 手
    check("净值百分比手数正确", abs(lot - 0.04) < 1e-9)
    lot2 = size_lot(sl_dist=0.15, equity=1000.0, sym_info=sym, risk_equity_pct=0.6,
                    momentum_mult=1.5)
    check("连胜倍率放大风险", abs(lot2 - 0.06) < 1e-9)
    lot3 = size_lot(sl_dist=0.15, equity=1000.0, sym_info=sym, risk_equity_pct=0.6,
                    max_lot=0.02)
    check("手数硬顶生效", abs(lot3 - 0.02) < 1e-9)
    lot4 = size_lot(sl_dist=0.15, equity=1000.0, sym_info=sym, risk_equity_pct=0.6,
                    fixed_lot=0.07)
    check("固定手数模式忽略风险", abs(lot4 - 0.07) < 1e-9)
    check("止损距离为 0 不下单",
          size_lot(sl_dist=0.0, equity=1000.0, sym_info=sym, risk_equity_pct=0.6) == 0.0)
    check("每单位价变价值 = tick_value / tick_size",
          abs(value_per_price_unit(sym, 1.0) - 1000.0) < 1e-9)

    print("== 6. 连胜翻倍 ==")
    st = MomentumState()
    st.record(1.0, win_streak_trigger=2, mult_step=1.5, cap=3.0)
    check("赢 1 笔不加倍率", st.current_mult == 1.0 and st.win_streak == 1)
    st.record(1.0, win_streak_trigger=2, mult_step=1.5, cap=3.0)
    check("连赢 2 笔 → 1.5x", abs(st.current_mult - 1.5) < 1e-9)
    st.record(1.0, win_streak_trigger=2, mult_step=1.5, cap=3.0)
    st.record(1.0, win_streak_trigger=2, mult_step=1.5, cap=3.0)
    check("倍率受上限约束", abs(st.current_mult - 3.0) < 1e-9)
    st.record(-1.0, win_streak_trigger=2, mult_step=1.5, cap=3.0)
    check("亏 1 笔不清零", st.current_mult > 1.0 and st.loss_streak == 1)
    st.record(-1.0, win_streak_trigger=2, mult_step=1.5, cap=3.0)
    check("连亏 2 笔打回 1.0x", st.current_mult == 1.0)
    check("0.00 视为亏损（阈值 0.01）",
          (lambda s: (s.record(0.0), s.loss_streak)[1])(MomentumState()) == 1)

    print("== 7. 配置安全 ==")
    cfg0 = rc.default_config()
    check("默认 dry_run=True", cfg0["dry_run"] is True)
    check("默认开启陈旧保护", cfg0["max_staleness_minutes"] == 5)
    check("默认票数 2 / 门控 0.3",
          cfg0["phase_votes"] == 2 and abs(cfg0["min_high_vol"] - 0.3) < 1e-9)
    check("默认振幅法 止损1.0R / 止盈0.6R",
          cfg0["sltp_mode"] == 1 and abs(cfg0["sl_mult_r"] - 1.0) < 1e-9
          and abs(cfg0["tp_mult_r"] - 0.6) < 1e-9)

    # 切实单闸门必须在**临时文件**上验证：
    # 旧实现在真实的 runtime/usoil_volrisk.json 上调 save_config，等于让「离线自测」
    # 去写正在实盘的配置（原子落盘 + 策略按 mtime 热加载），而且断言依赖磁盘现状 ——
    # 实盘态下 `save_config({"dry_run": False})` 不再需要二次确认，自测就变红了。
    def _rejected(patch: dict) -> bool:
        try:
            rc.save_config(patch)
            return False
        except ValueError:
            return True

    _orig_path, _orig_cache = rc._PATH, dict(rc._CACHE)
    try:
        with tempfile.TemporaryDirectory() as _td:
            rc._PATH = Path(_td) / "usoil_volrisk.json"
            rc._CACHE.update({"mtime": None, "data": None})
            rc.save_config({"dry_run": True})                     # 基线：模拟态
            check("切实单需二次确认", _rejected({"dry_run": False}))
            check("口令错误仍被拒",
                  _rejected({"dry_run": False, "allow_live": True,
                             "live_confirmation": "yes"}))
            out = rc.save_config({"dry_run": False, "allow_live": True,
                                  "live_confirmation": "LIVE"})
            check("二次确认后可切实单", out["dry_run"] is False)
            check("已切实单后不再要求口令",
                  not _rejected({"dry_run": False}))
            # 回归防线：只改无关参数**不得**把实盘打回模拟
            # （旧实现无条件写 not requested_live，实测把 dry_run 从 false 写成了 true）
            out2 = rc.save_config({"entry_filter_tfs": "M1,M5"})
            check("保存无关参数不改动 dry_run", out2["dry_run"] is False)
            out3 = rc.save_config({"entry_tol_pct": 0.2})
            check("再次保存无关参数仍不改动 dry_run", out3["dry_run"] is False)
            out4 = rc.save_config({"dry_run": True})
            check("显式要求模拟时才会退出实盘", out4["dry_run"] is True)
    finally:
        rc._PATH = _orig_path
        rc._CACHE.clear()
        rc._CACHE.update(_orig_cache)

    check("非法周期名被过滤",
          rc.normalize({"phase_tfs": "M1,XX,M5"})["phase_tfs"] == "M1,M5")

    print("== 8. 入场极值容差带 ==")
    # 做多贴 low、做空贴 high，容差 = tol_pct × 该根振幅
    b_long = extreme_band(+1, high=80.5, low=80.0, tol_pct=0.10)
    b_short = extreme_band(-1, high=80.5, low=80.0, tol_pct=0.10)
    check("做多带以 low 为中心", b_long is not None and abs(b_long[0] - 79.95) < 1e-12
          and abs(b_long[1] - 80.05) < 1e-12)
    check("做空带以 high 为中心", b_short is not None and abs(b_short[0] - 80.45) < 1e-12
          and abs(b_short[1] - 80.55) < 1e-12)
    check("振幅为 0 不构造带", extreme_band(+1, 80.0, 80.0, 0.10) is None)

    # 交集：取 max(下沿) / min(上沿)
    inter = intersect_bands([(80.00, 80.20), (80.10, 80.30)])
    check("两带交集正确", inter is not None and abs(inter[0] - 80.10) < 1e-12
          and abs(inter[1] - 80.20) < 1e-12)
    check("带不相交返回 None", intersect_bands([(80.00, 80.05), (80.10, 80.15)]) is None)
    check("恰好相接算有交集", intersect_bands([(80.00, 80.10), (80.10, 80.20)]) is not None)
    check("空带列表返回 None", intersect_bands([]) is None)

    # 单周期配置必须退化成原来的单带行为（回归防线）
    cfg_m1 = rc.normalize({"entry_filter_tfs": "M1"})
    check("配置 M1 退化单周期", cfg_m1["entry_filter_tfs"] == "M1")
    cfg_dual = rc.normalize({"entry_filter_tfs": "M5,M1,XX"})
    check("配置去重且 M1 排第一", cfg_dual["entry_filter_tfs"] == "M1,M5")
    check("默认配置为 M1+M5", rc.default_config()["entry_filter_tfs"] == "M1,M5")

    # 成交判据必须走交集带，而不是旧的 |px - ref| <= tol 单带口径
    a_empty = Armed()
    a_empty.direction, a_empty.ref_price, a_empty.tol = 1, 80.00, 0.05
    check("带未构造（hi=0）必须放弃而不是回退单带", not (a_empty.hi > 0.0))

    a = Armed()
    a.direction, a.ref_price, a.tol = 1, 80.00, 0.05      # 单带会接受 80.05
    a.lo, a.hi = 80.02, 80.04                             # 交集更窄
    check("交集外的价格不进单", not (a.lo <= 80.05 <= a.hi))
    check("交集内的价格进单", a.lo <= 80.03 <= a.hi)
    a.clear()
    check("clear 同时清掉交集带", a.lo == 0.0 and a.hi == 0.0 and a.direction == 0)

    print("== 9. 振幅基准取最严 ==")
    check("多周期取最小值", abs(pick_strictest([0.18, 0.078, 0.30]) - 0.078) < 1e-12)
    check("无效值被剔除", abs(pick_strictest([0.0, 0.18, -1.0]) - 0.18) < 1e-12)
    check("全无效返回 0", pick_strictest([0.0, -1.0, float("nan")]) == 0.0)
    check("空列表返回 0", pick_strictest([]) == 0.0)
    check("单值原样返回", abs(pick_strictest([0.18]) - 0.18) < 1e-12)

    check("默认振幅周期为 M1+M5", rc.default_config()["amp_tfs"] == "M1,M5")
    check("非法周期名被过滤", rc.normalize({"amp_tfs": "M1,XX,M5"})["amp_tfs"] == "M1,M5")
    check("全非法时退回 M5", rc.normalize({"amp_tfs": "XX"})["amp_tfs"] == "M5")
    check("单周期保持单周期", rc.normalize({"amp_tfs": "M5"})["amp_tfs"] == "M5")
    check("默认止盈 0.6R / 止损 1.0R",
          abs(rc.default_config()["tp_mult_r"] - 0.6) < 1e-9
          and abs(rc.default_config()["sl_mult_r"] - 1.0) < 1e-9)
    check("磁盘缺 tp_mult_r 时用新默认 0.6",
          abs(rc.normalize({})["tp_mult_r"] - 0.6) < 1e-9)

    print("== 10. 日志编码兜底 ==")

    class _GbkStream:
        """模拟平台把 stdout 换成自定义流、底层仍按 GBK 编码的情形。"""
        encoding = "gbk"

        def __init__(self) -> None:
            self.buf: list[str] = []

        def write(self, s: str) -> int:
            s.encode("gbk")          # 非 ASCII 直接抛 UnicodeEncodeError
            self.buf.append(s)
            return len(s)

        def flush(self) -> None:
            pass

    _orig_stdout = sys.stdout
    _fake = _GbkStream()
    sys.stdout = _fake
    try:
        log("模型 R² 0.42 ★ 信号")          # 旧实现会在这里打死进程
    finally:
        sys.stdout = _orig_stdout
    _joined = "".join(_fake.buf)
    check("GBK 自定义流下含 ²/★ 的日志不抛异常", len(_fake.buf) > 0)
    check("打不出的字符被替换而非丢失整行", "R" in _joined and "0.42" in _joined)

    print("\n自测结果:", "全部通过" if ok else "存在失败项")
    return 0 if ok else 1


class PhaseMemShim(PM.PhaseMem):
    """自测用：直接指定字段构造记忆表。"""

    def __init__(self, cur_type: int, cur_age: int, *, mem_osc: Optional[int] = None,
                 mem_up: Optional[int] = None, mem_down: Optional[int] = None,
                 prev_non: Optional[int] = None) -> None:
        super().__init__(mem_up=mem_up, mem_down=mem_down, mem_osc=mem_osc,
                         cur_type=cur_type, cur_age=cur_age, prev_non=prev_non,
                         valid=True)


# ══════════════════════════════════════════════════════════════════════
# 入口
# ══════════════════════════════════════════════════════════════════════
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

    # 基类：全局止盈止损开关只在进程启动时读一次 setting.json（不热加载）
    strategy_base.StrategyBase.load(setting_path)
    log(f"[全局止盈止损] {strategy_base.StrategyBase.describe()}")

    global _MODEL
    cfg = rc.load_config(force=True)
    login, password, server, path = load_credentials(setting_path)
    magic = int(cfg["magic"])

    try:
        connect_mt5(login, password, server, path)
        _setup_recovery(login, password, server, path, cfg, magic)
        _MODEL = VolModel.load()

        if args.once:
            virtual_state = load_virtual_state()
            momentum = MomentumState.load(cap=float(cfg["max_momentum_mult"]))
            out = run_once(cfg, magic, virtual_state, Armed(), momentum, "",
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
