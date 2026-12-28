"""策略身份映射：magic 号 -> 策略名。

单一数据源：统计（stats_service）与持仓标识（exness_service）共用本模块，
magic 从 setting.json 各策略配置节读取，改 magic 时两处同步生效，不会错位。
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any

# setting.json 配置节 -> 策略名（与策略管理器/前端 strategyLabels.js 保持一致）
SECTION_TO_STRATEGY: dict[str, str] = {
    "EXNESS_FUN": "gold_trade",
    "EXNESS_HEDGE_BOX": "gold_box_hedge",
    "EXNESS_DONCHIAN": "gold_donchian",
    "EXNESS_CAUSAL": "causal_law",
    "EXNESS_GRID": "grid",
    "EXNESS_BTC": "btc_trade",
    "EXNESS_BTC_SCALP": "btc_scalp",
}

MANUAL_LABEL = "manual"
UNKNOWN_LABEL = "unknown"

_lock = threading.Lock()
_cache: dict[int, str] = {}
_cache_mtime: float = -1.0


def _read_map(root_dir: str) -> dict[int, str]:
    path = os.path.join(root_dir, "setting.json")
    out: dict[int, str] = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as f:
            data: dict[str, Any] = json.load(f)
    except Exception:
        return out

    for section, name in SECTION_TO_STRATEGY.items():
        cfg = data.get(section)
        if isinstance(cfg, dict) and cfg.get("magic") is not None:
            try:
                out[int(cfg["magic"])] = name
            except (TypeError, ValueError):
                continue

    # 评分门槛实验策略：magic 在独立 runtime 配置里（母本 setting.json 冻结不改）
    score_cfg_path = os.path.join(root_dir, "runtime", "gold_score_gate.json")
    if os.path.exists(score_cfg_path):
        try:
            with open(score_cfg_path, "r", encoding="utf-8") as f:
                scfg = json.load(f)
            if scfg.get("magic") is not None:
                out[int(scfg["magic"])] = "gold_score_gate"
        except Exception:
            pass

    # 黄金快攻护栏版：magic 在独立参数配置里（与母本 20260328 区分）
    guard_cfg_path = os.path.join(root_dir, "runtime", "gold_trade_guard_params.json")
    if os.path.exists(guard_cfg_path):
        try:
            with open(guard_cfg_path, "r", encoding="utf-8") as f:
                gcfg = json.load(f)
            if gcfg.get("magic") is not None:
                out[int(gcfg["magic"])] = "gold_trade_guard"
        except Exception:
            pass

    # BTC 快攻护栏版：magic 同样在独立参数配置里（默认 20260413）
    btc_guard_cfg_path = os.path.join(root_dir, "runtime", "btc_trade_guard_params.json")
    if os.path.exists(btc_guard_cfg_path):
        try:
            with open(btc_guard_cfg_path, "r", encoding="utf-8") as f:
                bcfg = json.load(f)
            if bcfg.get("magic") is not None:
                out[int(bcfg["magic"])] = "btc_trade_guard"
        except Exception:
            pass

    # 平台注册的策略：magic 来自 runtime/strategy_registry.json
    for rel, name in (("runtime/gold_trade_candle_confirm.json", "gold_trade_candle_confirm"),
                      ("runtime/gold_score_gate_candle_confirm.json", "gold_score_gate_candle_confirm"),
                      ("runtime/gold_trade_guard_candle_confirm_params.json", "gold_trade_guard_candle_confirm"),
                      ("runtime/usoil_volrisk.json", "usoil_volrisk")):
        try:
            with open(os.path.join(root_dir, rel), "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("magic") is not None:
                out[int(cfg["magic"])] = name
        except Exception:
            pass

    try:
        from strategy_registry_store import published_magic_map
        for magic, sid in published_magic_map(root_dir).items():
            out.setdefault(magic, sid)
    except Exception:
        pass

    # EXNESS 主配置里的 magic 视为手动下单
    base = data.get("EXNESS")
    if isinstance(base, dict) and base.get("magic") is not None:
        try:
            out.setdefault(int(base["magic"]), MANUAL_LABEL)
        except (TypeError, ValueError):
            pass
    return out


def duplicate_magics(root_dir: str) -> dict[int, list[str]]:
    """检测多策略共用同一 magic 的冲突（注册/启动阶段调用）。

    与 ``magic_map`` 不同：这里保留所有来源，不覆盖，以便发现重复。
    返回 {magic: [策略名, ...]}，只含出现 2 次以上的 magic。
    """
    pairs: list[tuple[int, str]] = []
    try:
        with open(os.path.join(root_dir, "setting.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
        for section, name in SECTION_TO_STRATEGY.items():
            cfg = data.get(section)
            if isinstance(cfg, dict) and cfg.get("magic") is not None:
                pairs.append((int(cfg["magic"]), name))
    except Exception:
        pass
    for rel, name in (("runtime/gold_score_gate.json", "gold_score_gate"),
                      ("runtime/gold_trade_guard_params.json", "gold_trade_guard"),
                      ("runtime/donchian.json", "gold_donchian")):
        try:
            with open(os.path.join(root_dir, rel), "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("magic") is not None:
                pairs.append((int(cfg["magic"]), name))
        except Exception:
            pass
    for rel, name in (("runtime/gold_trade_candle_confirm.json", "gold_trade_candle_confirm"),
                      ("runtime/gold_score_gate_candle_confirm.json", "gold_score_gate_candle_confirm"),
                      ("runtime/gold_trade_guard_candle_confirm_params.json", "gold_trade_guard_candle_confirm"),
                      ("runtime/usoil_volrisk.json", "usoil_volrisk")):
        try:
            with open(os.path.join(root_dir, rel), "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("magic") is not None:
                pairs.append((int(cfg["magic"]), name))
        except Exception:
            pass
    grouped: dict[int, list[str]] = {}
    for magic, name in pairs:
        grouped.setdefault(magic, [])
        if name not in grouped[magic]:
            grouped[magic].append(name)
    return {m: names for m, names in grouped.items() if len(names) > 1}


def magic_map(root_dir: str) -> dict[int, str]:
    """返回 magic -> 策略名映射，按 setting.json 的 mtime 缓存。"""
    global _cache, _cache_mtime
    path = os.path.join(root_dir, "setting.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = -1.0
    # 评分策略、护栏版的 magic 在独立配置里，改动也要让缓存失效
    for extra in ("gold_score_gate.json", "gold_trade_guard_params.json",
                  "gold_trade_candle_confirm.json", "gold_score_gate_candle_confirm.json",
                  "gold_trade_guard_candle_confirm_params.json", "usoil_volrisk.json",
                  "btc_trade_guard_params.json", "strategy_registry.json"):
        extra_path = os.path.join(root_dir, "runtime", extra)
        try:
            mtime += os.path.getmtime(extra_path)
        except OSError:
            pass
    with _lock:
        if mtime != _cache_mtime or not _cache:
            _cache = _read_map(root_dir)
            _cache_mtime = mtime
        return dict(_cache)


def strategy_of(magic: int, root_dir: str) -> str:
    """单个 magic 归属的策略名；未识别返回 unknown。"""
    return magic_map(root_dir).get(int(magic or 0), UNKNOWN_LABEL)
