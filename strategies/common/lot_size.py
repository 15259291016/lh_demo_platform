"""手数模式共享模块（策略与后端共用），**按策略独立配置**。

每个策略一段配置：
  gold_trade      : mode=auto 按「净值 × 风险% × 复利 × 占用倍率」计算；mode=fixed 用固定手数
  gold_box_hedge  : 只有固定手数（mode=fixed），auto 视为沿用 setting.json 里的 lot

配置落盘 runtime/lot_size.json，策略每轮读取，前端改完下一轮即生效，无需重启。
旧版是单条全局配置（根节点直接放 mode/fixed_lot），读取时会自动迁移到 gold_trade。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "runtime" / "lot_size.json"

VALID_MODES = ("auto", "fixed")
VERSION = 2

# 每个策略的默认值与能力
STRATEGY_SPEC: dict[str, dict] = {
    "gold_trade": {
        "label": "黄金快攻",
        "mode": "auto",
        "fixed_lot": 0.03,
        "supports_auto": True,
        # 连胜倍率上限（自动手数模式下生效）：1.0~10.0，1.0 表示不叠加
        "max_momentum_mult": 3.0,
        # 单笔最大手数硬顶（自动/固定模式都生效）：0.01~10.0
        "max_lot": 0.3,
    },
    "gold_box_hedge": {
        "label": "箱体对冲",
        "mode": "fixed",
        "fixed_lot": 0.01,
        "supports_auto": False,
    },
    "gold_donchian": {
        "label": "唐奇安严格突破",
        "mode": "fixed",
        "fixed_lot": 0.01,
        "supports_auto": False,
    },
    # 评分门槛实验（方案A）：与母本 gold_trade 独立配置，默认固定小手数便于验证
    "gold_score_gate": {
        "label": "评分门槛实验",
        "mode": "fixed",
        "fixed_lot": 0.01,
        "supports_auto": True,
    },
    # 黄金快攻护栏版：参数与母本 gold_trade 一致，仅多一层开仓前护栏
    "gold_trade_guard": {
        "label": "黄金快攻护栏版",
        "mode": "auto",
        "fixed_lot": 0.03,
        "supports_auto": True,
        "max_momentum_mult": 3.0,
        "max_lot": 0.3,
    },
    # USOIL 阶段记忆+振幅法：手数由策略按「净值 × 风险% × 连胜倍率 / 止损距离」计算
    # （用户原话「初始手数也要策略计算」）。fixed 模式仍可用，填了即忽略风险与倍率。
    "usoil_volrisk": {
        "label": "USOIL 阶段记忆+振幅法",
        "mode": "auto",
        "fixed_lot": 0.03,
        "supports_auto": True,
        "max_momentum_mult": 3.0,
        "max_lot": 0.3,
    },
    # BTC 快攻护栏版：参考黄金护栏版，品种 BTCUSDm。
    # 点值与黄金差 100 倍（1手=1 BTC，价变1.00=1 USD），同风险额下手数约为黄金的 4.5 倍。
    # 单笔上限按 **CNY 账户**实测标定（净值 2063.75 CNY、点值 6.615 CNY、ATR≈127）：
    #   理论手数（risk 2% × 1.5x boost）≈ 0.092，放宽到 0.15 时风险达净值 3.0%，超出 2% 目标；
    #   收紧到 0.06 时风险约 40 CNY ≈ 净值 1.96%，落在目标内。
    # 当前为 USD 账户 278143292（点值 0.01），0.06 手的风险占比远低于 2%，偏保守。
    # 换账户或净值变化较大时需重新标定（手数面板可热调，无需重启）。
    "btc_trade_guard": {
        "label": "BTC快攻护栏版",
        "mode": "auto",
        "fixed_lot": 0.05,
        "supports_auto": True,
        "max_momentum_mult": 3.0,
        "max_lot": 0.06,
    },
}

_CACHE: dict[str, Any] = {"mtime": 0.0, "ts": 0.0, "data": None}
_TTL = 1.0  # 秒；文件 mtime 未变时直接复用


def _entry_default(name: str) -> dict:
    spec = STRATEGY_SPEC.get(name, {})
    out = {
        "mode": spec.get("mode", "fixed"),
        "fixed_lot": float(spec.get("fixed_lot", 0.01)),
    }
    if "max_momentum_mult" in spec:
        out["max_momentum_mult"] = float(spec["max_momentum_mult"])
    if "max_lot" in spec:
        out["max_lot"] = float(spec["max_lot"])
    return out


def default_config() -> dict:
    return {
        "version": VERSION,
        "updated_at": "",
        "strategies": {name: _entry_default(name) for name in STRATEGY_SPEC},
    }


def _normalize_entry(name: str, raw: Any) -> dict:
    out = _entry_default(name)
    supports_auto = bool(STRATEGY_SPEC.get(name, {}).get("supports_auto", False))
    if isinstance(raw, dict):
        mode = str(raw.get("mode", out["mode"])).lower().strip()
        if mode not in VALID_MODES:
            mode = out["mode"]
        if mode == "auto" and not supports_auto:
            mode = "fixed"
        out["mode"] = mode
        try:
            lot = round(float(raw.get("fixed_lot", out["fixed_lot"])), 2)
        except (TypeError, ValueError):
            lot = out["fixed_lot"]
        out["fixed_lot"] = lot if lot > 0 else out["fixed_lot"]
        if "max_momentum_mult" in out:
            try:
                cap = round(float(raw.get("max_momentum_mult", out["max_momentum_mult"])), 2)
            except (TypeError, ValueError):
                cap = out["max_momentum_mult"]
            out["max_momentum_mult"] = min(10.0, max(1.0, cap))
        if "max_lot" in out:
            try:
                ml = round(float(raw.get("max_lot", out["max_lot"])), 2)
            except (TypeError, ValueError):
                ml = out["max_lot"]
            out["max_lot"] = min(10.0, max(0.01, ml))
    return out


def _normalize(raw: Any) -> dict:
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg

    # 旧格式迁移：根节点直接有 mode，视为 gold_trade 的配置
    if "mode" in raw and "strategies" not in raw:
        cfg["strategies"]["gold_trade"] = _normalize_entry("gold_trade", raw)

    entries = raw.get("strategies")
    if isinstance(entries, dict):
        # 遍历文件里的全部策略（而不是只遍历内置 STRATEGY_SPEC）：
        # 平台注册的策略不在 STRATEGY_SPEC 里，之前这些条目会被静默丢弃，
        # 导致注册表单填的手数写进去后读不回来。未知策略按 _entry_default
        # 落到 fixed/0.01，且 supports_auto=False（不会误开自动手数）。
        for name, item in entries.items():
            cfg["strategies"][str(name)] = _normalize_entry(str(name), item)

    cfg["updated_at"] = str(raw.get("updated_at", "") or "")
    try:
        cfg["version"] = int(raw.get("version", VERSION) or VERSION)
    except (TypeError, ValueError):
        cfg["version"] = VERSION
    return cfg


def load_config(force: bool = False) -> dict:
    """读取全部策略的手数配置（带 mtime 缓存，改动 1 秒内生效）。"""
    now = time.time()
    try:
        mtime = _PATH.stat().st_mtime
    except OSError:
        return default_config()

    if (
        not force
        and _CACHE["data"] is not None
        and _CACHE["mtime"] == mtime
        and now - _CACHE["ts"] < _TTL
    ):
        return _CACHE["data"]

    try:
        raw = json.loads(_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_config()

    cfg = _normalize(raw)
    _CACHE.update({"mtime": mtime, "ts": now, "data": cfg})
    return cfg


def get_entry(name: str) -> dict:
    """取某个策略的手数配置：{"mode": "auto|fixed", "fixed_lot": float}"""
    return load_config()["strategies"].get(name, _entry_default(name))


def save_config(entries: dict[str, dict]) -> dict:
    """按策略合并保存，返回归一化后的完整配置。"""
    cfg = load_config(force=True)
    for name, patch in (entries or {}).items():
        # 平台注册策略不在 STRATEGY_SPEC 里，也要能写入（其能力声明由
        # 注册表 params.lot 提供：注册策略固定手数、supports_auto=False）
        merged = dict(cfg["strategies"].get(name, _entry_default(name)))
        if isinstance(patch, dict):
            merged.update({k: v for k, v in patch.items()
                           if k in ("mode", "fixed_lot", "max_momentum_mult", "max_lot")})
        cfg["strategies"][name] = _normalize_entry(name, merged)

    cfg["version"] = VERSION
    cfg["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    _PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _CACHE.update({"mtime": _PATH.stat().st_mtime, "ts": time.time(), "data": cfg})
    return cfg


def normalize_lot(lot: float, sym_info: Any) -> float:
    """按品种 volume_step / min / max 归一化手数。"""
    step = float(getattr(sym_info, "volume_step", 0) or 0.01)
    if step > 0:
        lot = round(lot / step) * step
    vmin = float(getattr(sym_info, "volume_min", 0) or 0.01)
    vmax = float(getattr(sym_info, "volume_max", 0) or 100.0)
    lot = max(vmin, min(lot, vmax))
    return round(lot, 2)


def resolve_lot(name: str, sym_info: Any, fallback: float) -> Optional[float]:
    """自定义手数模式下返回归一化手数；自动模式返回 None（交回策略自己算）。"""
    entry = get_entry(name)
    if entry.get("mode") != "fixed":
        return None
    lot = float(entry.get("fixed_lot") or fallback)
    return normalize_lot(lot, sym_info)
