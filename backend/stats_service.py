"""策略盈亏统计服务。

数据来源：MT5 历史成交（history_deals_get）。
归属策略：按 magic 号映射，magic 从 setting.json 各策略配置节读取，
          保证以后改 magic 时统计不会错位。

一个「交易回合」= 同一 position_id 下的所有成交分腿：
  入场分腿 entry in (0, 2)，出场分腿 entry in (1, 3)。
盈亏 = 所有分腿的 profit + commission + swap + fee 之和。
"""
from __future__ import annotations

import json
import os
import threading
import time as _time
from datetime import datetime, timedelta
from typing import Any

# setting.json 配置节 -> 策略名（与策略管理器里的名称保持一致）
SECTION_TO_STRATEGY = {
    "EXNESS_FUN": "gold_trade",
    "EXNESS_HEDGE_BOX": "gold_box_hedge",
    "EXNESS_DONCHIAN": "gold_donchian",
    "EXNESS_CAUSAL": "causal_law",
    "EXNESS_GRID": "grid",
}

MANUAL_LABEL = "manual"
UNKNOWN_LABEL = "unknown"


def _fmt(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _date_of(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class StrategyStatsService:
    """按策略 / 日期聚合 MT5 历史成交。"""

    def __init__(self, exn, root_dir: str) -> None:
        self.exn = exn
        self.root_dir = root_dir
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], tuple[float, dict]] = {}
        self._cache_ttl = 15.0

    # ------------------------------------------------------------------
    # magic -> 策略名
    # ------------------------------------------------------------------
    def magic_map(self) -> dict[int, str]:
        path = os.path.join(self.root_dir, "setting.json")
        out: dict[int, str] = {}
        if not os.path.exists(path):
            return out
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return out

        for section, name in SECTION_TO_STRATEGY.items():
            cfg = data.get(section)
            if isinstance(cfg, dict) and cfg.get("magic") is not None:
                out[int(cfg["magic"])] = name

        # EXNESS 主配置里的 magic 视为手动下单
        base = data.get("EXNESS")
        if isinstance(base, dict) and base.get("magic") is not None:
            out.setdefault(int(base["magic"]), MANUAL_LABEL)
        return out

    # ------------------------------------------------------------------
    # 聚合
    # ------------------------------------------------------------------
    def _build(self, date_from: datetime, date_to: datetime) -> dict:
        deals = self.exn.get_deal_history(date_from, date_to)
        magic_map = self.magic_map()

        grouped: dict[int, list[dict]] = {}
        for d in deals:
            grouped.setdefault(d["position_id"], []).append(d)

        trades: list[dict] = []
        for pid, rows in grouped.items():
            ins = [r for r in rows if r["entry"] in (0, 2)]
            outs = [r for r in rows if r["entry"] in (1, 3)]
            if not ins and not outs:
                continue

            base = ins[0] if ins else outs[0]
            magic = int(base["magic"])
            strategy = magic_map.get(magic)
            if strategy is None:
                strategy = MANUAL_LABEL if magic == 0 else UNKNOWN_LABEL

            in_vol = sum(r["volume"] for r in ins)
            out_vol = sum(r["volume"] for r in outs)
            open_price = (
                sum(r["price"] * r["volume"] for r in ins) / in_vol if in_vol > 0 else 0.0
            )
            close_price = (
                sum(r["price"] * r["volume"] for r in outs) / out_vol if out_vol > 0 else 0.0
            )

            profit = round(sum(r["profit"] for r in rows), 2)
            commission = round(sum(r["commission"] for r in rows), 2)
            swap = round(sum(r["swap"] for r in rows), 2)
            fee = round(sum(r["fee"] for r in rows), 2)
            net = round(profit + commission + swap + fee, 2)

            closed = bool(outs)
            open_ts = min(r["time"] for r in ins) if ins else min(r["time"] for r in rows)
            close_ts = max(r["time"] for r in outs) if outs else None
            # 按日统计以平仓日为准；未平仓的挂在开仓日并标记未平仓
            stat_date = _date_of(close_ts) if close_ts else _date_of(open_ts)

            trades.append(
                {
                    "position_id": pid,
                    "strategy": strategy,
                    "magic": magic,
                    "symbol": base["symbol"],
                    "side": base["type"],  # 入场方向
                    "volume": round(in_vol if in_vol > 0 else out_vol, 2),
                    "open_time": _fmt(open_ts),
                    "open_price": round(open_price, 2),
                    "close_time": _fmt(close_ts) if close_ts else "",
                    "close_price": round(close_price, 2) if close_ts else 0.0,
                    "profit": profit,
                    "commission": commission,
                    "swap": swap,
                    "fee": fee,
                    "net": net,
                    "closed": closed,
                    "date": stat_date,
                    "comment": base.get("comment", ""),
                }
            )

        trades.sort(key=lambda t: (t["close_time"] or t["open_time"]), reverse=True)

        return {"trades": trades, "from": date_from, "to": date_to}

    def _load(self, days: int, force: bool = False) -> dict:
        days = max(1, min(int(days), 365))
        date_to = datetime.now().replace(hour=23, minute=59, second=59, microsecond=0)
        date_from = (date_to - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        key = (date_from.strftime("%Y-%m-%d"), date_to.strftime("%Y-%m-%d"))

        now = _time.time()
        with self._lock:
            hit = self._cache.get(key)
            # force=True 时跳过缓存：刚开/平仓后前端要立刻看到新记录，
            # 不能等 15 秒 TTL 过期
            if hit and not force and now - hit[0] < self._cache_ttl:
                return hit[1]

        built = self._build(date_from, date_to)

        with self._lock:
            # 只保留最近若干个区间的缓存，避免无限增长
            if len(self._cache) > 8:
                self._cache.clear()
            self._cache[key] = (now, built)
        return built

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------
    def summary(self, days: int = 30) -> dict:
        data = self._load(days)
        trades = data["trades"]

        strategies: dict[str, dict] = {}
        daily: dict[str, dict] = {}
        totals = self._empty_bucket()

        for t in trades:
            name = t["strategy"]
            s = strategies.setdefault(name, {**self._empty_bucket(), "name": name, "magic": t["magic"]})
            self._accumulate(s, t)
            self._accumulate(totals, t)

            day = daily.setdefault(
                t["date"],
                {"date": t["date"], "trades": 0, "buy": 0, "sell": 0, "profit": 0.0,
                 "win": 0, "loss": 0, "net": 0.0, "strategies": {}},
            )
            day["trades"] += 1
            day["buy"] += 1 if t["side"] == "BUY" else 0
            day["sell"] += 1 if t["side"] == "SELL" else 0
            day["profit"] = round(day["profit"] + t["profit"], 2)
            day["net"] = round(day["net"] + t["net"], 2)
            if t["closed"]:
                if t["net"] > 0:
                    day["win"] += 1
                elif t["net"] < 0:
                    day["loss"] += 1

            ds = day["strategies"].setdefault(
                name, {"trades": 0, "buy": 0, "sell": 0, "profit": 0.0, "net": 0.0}
            )
            ds["trades"] += 1
            ds["buy"] += 1 if t["side"] == "BUY" else 0
            ds["sell"] += 1 if t["side"] == "SELL" else 0
            ds["profit"] = round(ds["profit"] + t["profit"], 2)
            ds["net"] = round(ds["net"] + t["net"], 2)

        strategy_list = []
        for _, s in strategies.items():
            s["win_rate"] = (
                round(s["win"] / (s["win"] + s["loss"]) * 100, 1)
                if (s["win"] + s["loss"]) > 0
                else 0.0
            )
            strategy_list.append(s)
        strategy_list.sort(key=lambda x: x["net"], reverse=True)
        totals["win_rate"] = (
            round(totals["win"] / (totals["win"] + totals["loss"]) * 100, 1)
            if (totals["win"] + totals["loss"]) > 0
            else 0.0
        )

        daily_list = sorted(daily.values(), key=lambda d: d["date"], reverse=True)

        return {
            "ok": True,
            "days": days,
            "from": data["from"].strftime("%Y-%m-%d"),
            "to": data["to"].strftime("%Y-%m-%d"),
            "totals": totals,
            "strategies": strategy_list,
            "daily": daily_list,
            "magic_map": {str(k): v for k, v in self.magic_map().items()},
        }

    def trade_list(
        self,
        days: int = 30,
        strategy: str | None = None,
        side: str | None = None,
        limit: int = 200,
        force: bool = False,
    ) -> dict:
        data = self._load(days, force=force)
        rows = data["trades"]

        if strategy:
            rows = [r for r in rows if r["strategy"] == strategy]
        if side:
            side_up = side.upper()
            rows = [r for r in rows if r["side"] == side_up]

        limit = max(1, min(int(limit), 1000))
        return {
            "ok": True,
            "days": days,
            "count": len(rows),
            "trades": rows[:limit],
        }

    # ------------------------------------------------------------------
    @staticmethod
    def _empty_bucket() -> dict:
        return {
            "trades": 0,
            "closed": 0,
            "open": 0,
            "buy": 0,
            "sell": 0,
            "win": 0,
            "loss": 0,
            "profit": 0.0,
            "commission": 0.0,
            "swap": 0.0,
            "net": 0.0,
        }

    @staticmethod
    def _accumulate(bucket: dict[str, Any], t: dict) -> None:
        bucket["trades"] += 1
        if t["closed"]:
            bucket["closed"] += 1
            if t["net"] > 0:
                bucket["win"] += 1
            elif t["net"] < 0:
                bucket["loss"] += 1
        else:
            bucket["open"] += 1
        bucket["buy"] += 1 if t["side"] == "BUY" else 0
        bucket["sell"] += 1 if t["side"] == "SELL" else 0
        bucket["profit"] = round(bucket["profit"] + t["profit"], 2)
        bucket["commission"] = round(bucket["commission"] + t["commission"], 2)
        bucket["swap"] = round(bucket["swap"] + t["swap"], 2)
        bucket["net"] = round(bucket["net"] + t["net"], 2)
