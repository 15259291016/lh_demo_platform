# -*- coding: utf-8 -*-
"""手数计算与连胜翻倍（momentum）状态。

与 MQL5 的 `SizeLot` / `MomentumRecord` / `MomentumScan` 逐行对应，
并按项目规范接入手数面板（runtime/lot_size.json）：

* mode=fixed  → 直接用面板填的固定手数，忽略风险比例与连胜倍率
* mode=auto   → 净值 × 风险% × 连胜倍率 / (止损距离 × 每手每单位价变价值)

与 EA 的两处刻意差异
--------------------
1. 手数换算用券商的 `trade_tick_value / trade_tick_size`，而不是硬编码合约规格 1000。
   两者数学上等价（tick_value = contract_size × tick_size），但前者对任何品种都成立。
2. 手数**向下取整**到 volume_step（EA 用 MathFloor）。gold_trade 用四舍五入；
   向下取整不会超风险，方向上更安全。

连胜翻倍参考黄金快攻（gold_trade）：连赢 2 笔 → 倍数 ×1.5，上限 3.0x；连亏 2 笔 → 打回 1.0x。
状态落盘 runtime/usoil_volrisk_momentum.json，重启不把倍数打回 1.0x。
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

_ROOT = Path(__file__).resolve().parents[3]
MOMENTUM_PATH = _ROOT / "runtime" / "usoil_volrisk_momentum.json"

# MT5 DEAL_ENTRY 枚举
ENTRY_IN, ENTRY_OUT, ENTRY_INOUT, ENTRY_OUT_BY = 0, 1, 2, 3
_CLOSING_ENTRIES = (ENTRY_OUT, ENTRY_INOUT, ENTRY_OUT_BY)

# MT5 DEAL_REASON 枚举：SL 触发（动态止损的保本/跟踪 SL 也走这里）
_DEAL_REASON_SL = 4


@dataclass
class MomentumState:
    """连胜翻倍状态。last_position_id 是「已处理到哪个持仓号」的水位线。"""

    current_mult: float = 1.0
    win_streak: int = 0
    loss_streak: int = 0
    last_position_id: int = 0
    since: int = 0          # 从这个时间戳开始扫成交；0 = 未初始化
    updated_at: str = ""

    # ── 持久化 ────────────────────────────────────────────────
    @classmethod
    def load(cls, path: Path = MOMENTUM_PATH, cap: float = 3.0) -> "MomentumState":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        if not isinstance(raw, dict):
            return cls()
        st = cls(
            current_mult=float(raw.get("current_mult", 1.0) or 1.0),
            win_streak=int(raw.get("win_streak", 0) or 0),
            loss_streak=int(raw.get("loss_streak", 0) or 0),
            last_position_id=int(raw.get("last_position_id", 0) or 0),
            since=int(raw.get("since", 0) or 0),
            updated_at=str(raw.get("updated_at", "") or ""),
        )
        # 倍数必须落在 [1.0, 上限]：文件被改坏或上限被调低时不能悬空
        limit = max(1.0, float(cap))
        if not (1.0 <= st.current_mult <= limit):
            st.current_mult = 1.0
        st.win_streak = max(0, st.win_streak)
        st.loss_streak = max(0, st.loss_streak)
        return st

    def save(self, path: Path = MOMENTUM_PATH) -> None:
        payload = {
            "current_mult": round(float(self.current_mult), 4),
            "win_streak": int(self.win_streak),
            "loss_streak": int(self.loss_streak),
            "last_position_id": int(self.last_position_id),
            "since": int(self.since),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                                       prefix=".tmp_momentum_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as exc:  # 落盘失败不阻断交易，只提示
            print(f"[连胜翻倍] 状态落盘失败: {exc}")

    # ── 一笔平仓结果 → 更新连胜/连亏与倍数 ─────────────────────
    def record(self, net: float, *, win_streak_trigger: int = 2,
               mult_step: float = 1.5, cap: float = 3.0) -> None:
        limit = max(1.0, float(cap))
        if net > 0.01:
            self.win_streak += 1
            self.loss_streak = 0
            if self.win_streak >= win_streak_trigger:
                self.current_mult = min(self.current_mult * mult_step, limit)
        else:
            self.loss_streak += 1
            self.win_streak = 0
            if self.loss_streak >= 2:
                self.current_mult = 1.0

    # ── 对账：按持仓号聚合已平仓回合，水位线之后的新回合逐笔 record ──
    def scan_deals(self, deals: Iterable[Any], *, magic: int, symbol: str,
                   now_ts: int, win_streak_trigger: int = 2, mult_step: float = 1.5,
                   cap: float = 3.0, is_trailing_exit: Optional[Any] = None,
                   skipped: Optional[list] = None) -> list[tuple[int, float]]:
        """返回本次处理的 [(持仓号, 回合净盈亏)]，按持仓号升序。

        回合若由服务器 SL 平掉且盈利（保本/跟踪 SL 离场，无论 SL 是策略自带
        逻辑还是统一兜底模块推上去的），**不算胜、不进连胜、也不改倍数**，只
        推进水位线，并把 (pid, net) 追加到 skipped 供调用方打印；亏损照常按连亏
        处理。is_trailing_exit 参数保留仅为向后兼容，判定不再依赖它。
        """
        if self.since <= 0:
            self.since = now_ts - 30 * 86400

        rounds: dict[int, dict[str, Any]] = {}
        for d in deals or []:
            if int(getattr(d, "magic", -1)) != int(magic):
                continue
            if str(getattr(d, "symbol", "")) != symbol:
                continue
            pid = int(getattr(d, "position_id", 0) or 0)
            if pid <= 0:
                continue
            net = (float(getattr(d, "profit", 0.0) or 0.0)
                   + float(getattr(d, "commission", 0.0) or 0.0)
                   + float(getattr(d, "swap", 0.0) or 0.0))
            row = rounds.setdefault(pid, {"net": 0.0, "closed": False, "last": 0,
                                          "sl_exit": False})
            row["net"] += net
            ts = int(getattr(d, "time", 0) or 0)
            if ts > row["last"]:
                row["last"] = ts
            if int(getattr(d, "entry", -1)) in _CLOSING_ENTRIES:
                row["closed"] = True
                if int(getattr(d, "reason", -1)) == _DEAL_REASON_SL:
                    row["sl_exit"] = True

        processed: list[tuple[int, float]] = []
        newest = 0
        for pid in sorted(rounds):
            row = rounds[pid]
            if not row["closed"] or pid <= self.last_position_id:
                continue
            if row["net"] > 0.01 and row.get("sl_exit"):
                # 保本/跟踪 SL 离场的盈利：不算胜、不进连胜、不改倍数。
                # 只看「是否由服务器 SL 平掉且盈利」——SL 被盈利击穿说明它一定
                # 被保本或跟踪上移过，无论出自策略自带逻辑还是统一兜底模块。
                self.last_position_id = pid
                if skipped is not None:
                    skipped.append((pid, row["net"]))
                if row["last"] > newest:
                    newest = row["last"]
                continue
            self.record(row["net"], win_streak_trigger=win_streak_trigger,
                        mult_step=mult_step, cap=cap)
            self.last_position_id = pid
            processed.append((pid, row["net"]))
            if row["last"] > newest:
                newest = row["last"]


        # 窗口前移，留 1 天余量给可能仍在途的持仓，避免窗口无限增长
        if newest > 0 and newest - 86400 > self.since:
            self.since = newest - 86400
        if processed or skipped:
            self.save()
        return processed


def value_per_price_unit(sym_info: Any, volume: float = 1.0) -> float:
    """该手数下，价格变动 1.00 对应的账户货币价值。

    优先用券商的 trade_tick_value / trade_tick_size；取不到再退回合约规格。
    """
    try:
        tv = float(getattr(sym_info, "trade_tick_value", 0.0) or 0.0)
        ts = float(getattr(sym_info, "trade_tick_size", 0.0) or 0.0)
    except (TypeError, ValueError):
        tv, ts = 0.0, 0.0
    if tv > 0 and ts > 0:
        return tv / ts * float(volume)
    cs = float(getattr(sym_info, "trade_contract_size", 0.0) or 0.0)
    return cs * float(volume)


def size_lot(*, sl_dist: float, equity: float, sym_info: Any,
             risk_equity_pct: float, momentum_mult: float = 1.0,
             max_lot: float = 0.30, max_risk_equity_pct: float = 20.0,
             fixed_lot: Optional[float] = None) -> float:
    """按止损距离与净值算手数。返回 0.0 表示不可下单。

    fixed_lot 非 None 时直接用它（手数面板 mode=fixed），忽略风险与倍率。
    """
    if sym_info is None:
        return 0.0

    vmin = float(getattr(sym_info, "volume_min", 0.01) or 0.01)
    vmax = float(getattr(sym_info, "volume_max", 100.0) or 100.0)
    vstp = float(getattr(sym_info, "volume_step", 0.01) or 0.01)

    if fixed_lot is not None:
        lot = float(fixed_lot)
        if vstp > 0:
            lot = int(lot / vstp + 1e-9) * vstp
        return round(max(vmin, min(lot, vmax, max_lot if max_lot > 0 else vmax)), 2)

    if sl_dist <= 0.0 or equity <= 0.0:
        return 0.0
    vpp = value_per_price_unit(sym_info, 1.0)
    if vpp <= 0.0:
        return 0.0

    risk = equity * float(risk_equity_pct) / 100.0
    if momentum_mult > 1.0:
        risk *= float(momentum_mult)
        if max_risk_equity_pct > 0:
            risk = min(risk, equity * float(max_risk_equity_pct) / 100.0)

    lot = risk / (sl_dist * vpp)
    if vstp > 0:
        lot = int(lot / vstp + 1e-9) * vstp      # 向下取整，不超风险
    lot = max(vmin, min(lot, vmax))
    if max_lot > 0:
        lot = max(vmin, min(lot, float(max_lot)))
    return round(lot, 2)
