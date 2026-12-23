# -*- coding: utf-8 -*-
"""USOILVolRisk 策略的独立运行配置。

配置落盘 runtime/usoil_volrisk.json，策略每轮按 mtime 热加载。
默认且强制安全值为 dry_run=True：想切真实下单必须同时提交 allow_live=True
与 live_confirmation="LIVE"，避免误触即发真单。

与 EA input 的对应关系
----------------------
EA 的 `InpEnableTrading`（总开关）在这里由 `dry_run` 表达——项目里只有一套
「模拟 / 真实」语义，不保留两个含义重叠的开关。
手数模式不在这里：按项目规范由手数面板（runtime/lot_size.json）控制
mode=fixed / auto，本配置只提供 auto 模式下的风险百分比与倍率上限。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "runtime" / "usoil_volrisk.json"

VALID_TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H2", "H4", "D1", "W1")
# D3 不在列表里：MT5 没有原生 3D 周期，由 D1 按固定日历锚点聚合
VALID_PHASE_TFS = ("M1", "M5", "M15", "M30", "H1", "H2", "H4", "D1", "D3")

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "updated_at": "",
    "strategy": "usoil_volrisk",
    "label": "USOIL 阶段记忆 + 振幅法",
    "symbol": "USOILm",
    "timeframe": "M1",
    # 每次取多少根 M1（模型需要 >= 240 + ATR 20 + 2）
    "bars": 400,
    "magic": 20261218,
    "deviation": 30,
    "loop_seconds": 1.0,
    # 数据陈旧保护：最新已收盘 K 线距今超过该分钟数就拒绝决策
    "max_staleness_minutes": 5,
    "dry_run": True,

    # ── 信号 ──
    # 0=仅风控输出(不产生信号) 1=基准复现(无条件做多持有 15 根, 已知为负)
    # 2=阶段记忆入场(用户原始设想, 已实测方向优势为零)
    "signal_mode": 2,
    "phase_tfs": "M1,M5,M15,M30,H1,H2,D1,D3",
    "phase_mult": 1.0,
    "phase_votes": 2,
    "phase_vol_mult": 1.5,
    "phase_exit_bars": 60,

    # ── 止盈止损(振幅法) ──
    # sltp_mode: 0=模型校准区间(旧) 1=平均振幅 R(新)
    "sltp_mode": 1,
    "amp_tf": "M5",
    "amp_bars": 20,
    "sl_mult_r": 1.0,
    "tp_mult_r": 1.0,

    # ── 入场极值过滤 ──
    "entry_filter_on": True,
    "entry_tol_pct": 0.10,
    "entry_arm_bars": 1,

    # ── 离场 ──
    # exit_mode: 0=固定 phase_exit_bars 根 1=阶段记忆离场
    "exit_mode": 0,
    "exit_mult": 1.0,
    "exit_votes": 1,

    # ── 手数(auto 模式下的风险参数；fixed 模式由手数面板决定) ──
    "risk_equity_pct": 0.6,
    "max_lot": 0.30,
    "max_risk_equity_pct": 20.0,

    # ── 连胜翻倍 ──
    "momentum_on": True,
    "momentum_win_streak": 2,
    "momentum_mult": 1.5,
    "max_momentum_mult": 3.0,

    # ── 模型门控与点差 ──
    "min_high_vol": 0.3,
    "high_vol_gate": 0.0,
    "max_spread_ratio": 0.30,

    "log_to_file": True,
}

_CACHE: dict[str, Any] = {"mtime": None, "data": None}


def _num(value: Any, default: float, lo: float, hi: float, integer: bool = False) -> float | int:
    try:
        out = float(value)
    except (TypeError, ValueError):
        out = default
    out = max(lo, min(out, hi))
    if integer:
        return int(round(out))
    return round(out, 4)


def _tfs(raw: Any, default: str) -> str:
    """周期列表：只保留受支持的周期名，去空去重，保持顺序。"""
    src = raw if isinstance(raw, str) else default
    out: list[str] = []
    for part in str(src).split(","):
        nm = part.strip().upper()
        if nm in VALID_PHASE_TFS and nm not in out:
            out.append(nm)
    return ",".join(out) if out else default


def normalize(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    cfg = dict(DEFAULT_CONFIG)

    tf = str(src.get("timeframe", cfg["timeframe"])).upper().strip()
    cfg["timeframe"] = tf if tf in VALID_TIMEFRAMES else cfg["timeframe"]
    cfg["symbol"] = str(src.get("symbol", cfg["symbol"])).strip() or cfg["symbol"]
    cfg["bars"] = _num(src.get("bars", 400), 400, 262, 5000, integer=True)
    cfg["magic"] = _num(src.get("magic", 20261218), 20261218, 1, 2_147_483_647, integer=True)
    cfg["deviation"] = _num(src.get("deviation", 30), 30, 0, 500, integer=True)
    cfg["loop_seconds"] = _num(src.get("loop_seconds", 1.0), 1.0, 0.2, 300.0)
    cfg["max_staleness_minutes"] = _num(src.get("max_staleness_minutes", 5), 5, 1, 1440)
    cfg["dry_run"] = bool(src.get("dry_run", True))
    cfg["updated_at"] = str(src.get("updated_at", "") or "")

    cfg["signal_mode"] = _num(src.get("signal_mode", 2), 2, 0, 2, integer=True)
    cfg["phase_tfs"] = _tfs(src.get("phase_tfs"), DEFAULT_CONFIG["phase_tfs"])
    cfg["phase_mult"] = _num(src.get("phase_mult", 1.0), 1.0, 0.1, 10.0)
    cfg["phase_votes"] = _num(src.get("phase_votes", 2), 2, 1, 9, integer=True)
    cfg["phase_vol_mult"] = _num(src.get("phase_vol_mult", 1.5), 1.5, 0.0, 10.0)
    cfg["phase_exit_bars"] = _num(src.get("phase_exit_bars", 60), 60, 1, 1440, integer=True)

    cfg["sltp_mode"] = _num(src.get("sltp_mode", 1), 1, 0, 1, integer=True)
    amp_tf = str(src.get("amp_tf", cfg["amp_tf"])).upper().strip()
    cfg["amp_tf"] = amp_tf if amp_tf in VALID_TIMEFRAMES else cfg["amp_tf"]
    cfg["amp_bars"] = _num(src.get("amp_bars", 20), 20, 2, 500, integer=True)
    cfg["sl_mult_r"] = _num(src.get("sl_mult_r", 1.0), 1.0, 0.1, 20.0)
    cfg["tp_mult_r"] = _num(src.get("tp_mult_r", 1.0), 1.0, 0.1, 20.0)

    cfg["entry_filter_on"] = bool(src.get("entry_filter_on", True))
    cfg["entry_tol_pct"] = _num(src.get("entry_tol_pct", 0.10), 0.10, 0.0, 5.0)
    cfg["entry_arm_bars"] = _num(src.get("entry_arm_bars", 1), 1, 1, 60, integer=True)

    cfg["exit_mode"] = _num(src.get("exit_mode", 0), 0, 0, 1, integer=True)
    cfg["exit_mult"] = _num(src.get("exit_mult", 1.0), 1.0, 0.1, 10.0)
    cfg["exit_votes"] = _num(src.get("exit_votes", 1), 1, 1, 9, integer=True)

    cfg["risk_equity_pct"] = _num(src.get("risk_equity_pct", 0.6), 0.6, 0.01, 20.0)
    cfg["max_lot"] = _num(src.get("max_lot", 0.30), 0.30, 0.01, 100.0)
    cfg["max_risk_equity_pct"] = _num(src.get("max_risk_equity_pct", 20.0), 20.0, 0.0, 100.0)

    cfg["momentum_on"] = bool(src.get("momentum_on", True))
    cfg["momentum_win_streak"] = _num(src.get("momentum_win_streak", 2), 2, 1, 20, integer=True)
    cfg["momentum_mult"] = _num(src.get("momentum_mult", 1.5), 1.5, 1.0, 10.0)
    cfg["max_momentum_mult"] = _num(src.get("max_momentum_mult", 3.0), 3.0, 1.0, 10.0)

    cfg["min_high_vol"] = _num(src.get("min_high_vol", 0.3), 0.3, 0.0, 1.0)
    cfg["high_vol_gate"] = _num(src.get("high_vol_gate", 0.0), 0.0, 0.0, 1.0)
    cfg["max_spread_ratio"] = _num(src.get("max_spread_ratio", 0.30), 0.30, 0.0, 10.0)

    cfg["log_to_file"] = bool(src.get("log_to_file", True))
    return cfg


def default_config() -> dict[str, Any]:
    return normalize({})


def load_config(force: bool = False) -> dict[str, Any]:
    """读取配置；文件不存在或损坏时返回安全默认值，不自动覆盖坏文件。"""
    try:
        mtime = _PATH.stat().st_mtime_ns
    except OSError:
        mtime = None
        if not force and _CACHE["data"] is not None:
            return _CACHE["data"]
        cfg = default_config()
        _CACHE.update({"mtime": mtime, "data": cfg})
        return cfg

    if not force and _CACHE["data"] is not None and _CACHE["mtime"] == mtime:
        return _CACHE["data"]

    try:
        raw = json.loads(_PATH.read_text(encoding="utf-8"))
        cfg = normalize(raw)
    except (OSError, json.JSONDecodeError, TypeError):
        cfg = default_config()
    _CACHE.update({"mtime": mtime, "data": cfg})
    return cfg


def _atomic_write(cfg: dict[str, Any]) -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(_PATH.parent), prefix=".tmp_usoil_volrisk_",
                               suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _PATH)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


_EDITABLE = (
    "symbol", "timeframe", "bars", "magic", "deviation", "loop_seconds",
    "max_staleness_minutes", "signal_mode", "phase_tfs", "phase_mult",
    "phase_votes", "phase_vol_mult", "phase_exit_bars", "sltp_mode", "amp_tf",
    "amp_bars", "sl_mult_r", "tp_mult_r", "entry_filter_on", "entry_tol_pct",
    "entry_arm_bars", "exit_mode", "exit_mult", "exit_votes", "risk_equity_pct",
    "max_lot", "max_risk_equity_pct", "momentum_on", "momentum_win_streak",
    "momentum_mult", "max_momentum_mult", "min_high_vol", "high_vol_gate",
    "max_spread_ratio", "log_to_file",
)


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """合并保存。切真实下单必须显式 allow_live + 口令，否则强行保持模拟。"""
    if not isinstance(patch, dict):
        raise ValueError("配置格式错误")
    current = load_config(force=True)
    merged = dict(current)
    for key in _EDITABLE:
        if key in patch:
            merged[key] = patch[key]

    requested_live = "dry_run" in patch and not bool(patch["dry_run"])
    allow_live = bool(patch.get("allow_live"))
    confirmation = str(patch.get("live_confirmation") or "").strip().upper()
    if requested_live and bool(current["dry_run"]) and not (allow_live and confirmation == "LIVE"):
        raise ValueError("启用真实下单需要二次确认，请重新确认后再保存")
    merged["dry_run"] = not requested_live
    merged["version"] = 1
    merged["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    out = normalize(merged)
    out["updated_at"] = merged["updated_at"]
    _atomic_write(out)
    _CACHE.update({"mtime": _PATH.stat().st_mtime_ns, "data": out})
    return out
