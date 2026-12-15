"""策略盈亏统计服务。

数据来源：MT5 历史成交（history_deals_get）。
归属策略：按 magic 号映射，magic 从 setting.json 各策略配置节读取，
          保证以后改 magic 时统计不会错位。

一个「交易回合」= 同一 position_id 下的所有成交分腿：
  入场分腿 entry in (0, 2)，出场分腿 entry in (1, 3)。
盈亏 = 所有分腿的 profit + commission + swap + fee 之和。

成交记录修复（2026-12-11）：
- 区间筛选与持仓归集分离：先用区间成交确定活跃 position_id，再按持仓补齐
  历史入场腿；区间外的历史腿只用于还原开仓信息/期初剩余量，金额不并入区间。
- 开仓字段（方向/时间/价格/策略）一律从真实入场腿取，出场腿 magic=0 不影响归属；
  查不到可靠入场腿时标 entry_missing，字段留空由前端显示"缺失"。
- 用 entry_volume/out_volume/remaining_volume + 手数精度容差区分持仓中/部分平仓/
  已平仓/历史不完整，只有剩余量归零且历史完整才 closed=true。
- 日净盈亏按每笔成交实际发生日归集，区间外金额不并入当日。
"""
from __future__ import annotations

import threading
import time as _time
from datetime import datetime, timedelta
from typing import Any

# magic -> 策略名映射与持仓标识共用同一份口径（strategy_identity 从 setting.json 读）
from strategy_identity import MANUAL_LABEL, UNKNOWN_LABEL, magic_map as _magic_map

# 手数比较容差（MT5 手数多为 0.01 步长），避免浮点尾差把剩余量算成非零
VOL_EPS = 1e-6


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
        self._cache: dict[tuple, tuple[float, dict]] = {}
        self._cache_ttl = 15.0
        self._inflight: dict[tuple, threading.Event] = {}

    # ------------------------------------------------------------------
    # magic -> 策略名
    # ------------------------------------------------------------------
    def magic_map(self) -> dict[int, str]:
        return _magic_map(self.root_dir)

    # ------------------------------------------------------------------
    # 聚合
    # ------------------------------------------------------------------
    def _build(self, date_from: datetime, date_to: datetime) -> dict:
        """成交聚合：区间筛选与持仓归集分离。

        步骤：
        1) 只读区间成交，得到"当前区间有成交"的持仓编号集合；
        2) 按这些编号向前回溯补齐历史成交（只用于开仓信息与期初剩余量）；
        3) 每个持仓一行，开仓字段从真实入场腿取，状态用剩余量判定；
        4) 返回逐笔分腿明细供统计按实际成交日归集。
        """
        magic_map = self.magic_map()

        # 1) 区间内成交 → 活跃持仓编号
        period_deals = self.exn.get_deal_history(date_from, date_to)
        active_pids = {int(d["position_id"]) for d in period_deals}
        if not active_pids:
            return {"trades": [], "daily_legs": [], "from": date_from, "to": date_to}

        # 2) 按活跃持仓补齐历史腿（含区间外）。区间外只用于还原开仓/期初剩余量。
        lookback_from = date_from - timedelta(days=30)
        try:
            history = self.exn.get_deal_history(lookback_from, date_to)
        except Exception:
            # 补查失败时退回区间内成交，不阻断主链路；entry_missing 会如实标缺失
            history = period_deals
        history_by_pid: dict[int, list[dict]] = {}
        for d in history:
            pid = int(d["position_id"])
            if pid in active_pids:
                history_by_pid.setdefault(pid, []).append(d)

        # 近 30 天批量查询即可覆盖常见持仓。更早的持仓仅按 position_id 补查，
        # 避免每次刷新都扫描整年全账户成交，同时保留长期持仓的完整入场腿。
        missing_entries = {
            pid for pid in active_pids
            if not any(row["entry"] in (0, 2) for row in history_by_pid.get(pid, []))
        }
        for pid in missing_entries:
            try:
                position_deals = self.exn.get_position_deal_history(pid)
            except Exception:
                continue
            if position_deals:
                history_by_pid[pid] = position_deals

        trades: list[dict] = []
        # 逐笔分腿（仅区间内），供日净盈亏按"实际成交发生日"归集
        daily_legs: list[dict] = []

        for pid, rows in history_by_pid.items():
            ins = sorted(
                (r for r in rows if r["entry"] in (0, 2)), key=lambda r: r["time"]
            )
            outs = sorted(
                (r for r in rows if r["entry"] in (1, 3)), key=lambda r: r["time"]
            )
            if not ins and not outs:
                continue

            # 区间内该持仓的分腿（金额只从这里取，避免区间外金额并入）
            period_rows = [r for r in rows if date_from <= datetime.fromtimestamp(r["time"]) <= date_to]
            if not period_rows:
                continue

            entry_missing = not ins
            entry_ref = ins[0] if ins else None
            ref = entry_ref or outs[0]

            if entry_ref is not None:
                magic = int(entry_ref["magic"])
                strategy = magic_map.get(magic)
                if strategy is None:
                    strategy = MANUAL_LABEL if magic == 0 else UNKNOWN_LABEL
                symbol = entry_ref["symbol"]
                side = entry_ref["type"]
                open_ts = entry_ref["time"]
                in_vol = sum(r["volume"] for r in ins)
                open_price = (
                    sum(r["price"] * r["volume"] for r in ins) / in_vol if in_vol > VOL_EPS else 0.0
                )
            else:
                # 查不到可靠入场腿：方向/时间/价格/归属留空，只保留可确认的出场与盈亏
                magic = 0
                strategy = ""
                symbol = ref["symbol"]
                side = ""
                open_ts = None
                in_vol = 0.0
                open_price = 0.0

            out_vol = sum(r["volume"] for r in outs)
            remaining = round(in_vol - out_vol, 6) if in_vol > VOL_EPS else None
            close_price = (
                sum(r["price"] * r["volume"] for r in outs) / out_vol if out_vol > VOL_EPS else 0.0
            )

            # 状态：历史不完整 / 持仓中 / 部分平仓 / 已平仓
            if entry_missing:
                status = "incomplete"
            elif remaining is not None and abs(remaining) <= VOL_EPS:
                status = "closed"
            elif out_vol > VOL_EPS:
                status = "partial"
            else:
                status = "open"
            closed = status == "closed"

            # 列表行盈亏 = 该持仓完整历史的已实现盈亏（跨筛选稳定，含真实开仓费用）；
            # 日净盈亏另用区间内分腿按实际发生日归集，两者口径不同、互不混用。
            profit = round(sum(r["profit"] for r in rows), 2)
            commission = round(sum(r["commission"] for r in rows), 2)
            swap = round(sum(r["swap"] for r in rows), 2)
            fee = round(sum(r["fee"] for r in rows), 2)
            net = round(profit + commission + swap + fee, 2)

            close_ts = max(r["time"] for r in outs) if outs else None
            # 排序键：所选区间内最后一笔成交时间（含部分平仓的实际出场）
            last_event_ts = max(r["time"] for r in period_rows)
            # 日净盈亏归属日 = 最后一笔成交发生日（区间内）
            stat_date = _date_of(last_event_ts)

            trades.append(
                {
                    "position_id": pid,
                    "strategy": strategy,
                    "magic": magic,
                    "symbol": symbol,
                    "side": side,
                    "volume": round(in_vol if in_vol > VOL_EPS else out_vol, 2),
                    "entry_volume": round(in_vol, 2) if in_vol > VOL_EPS else None,
                    "closed_volume": round(out_vol, 2) if out_vol > VOL_EPS else 0.0,
                    "remaining_volume": remaining if in_vol > VOL_EPS else None,
                    "entry_missing": entry_missing,
                    "status": status,
                    "open_time": _fmt(open_ts) if open_ts is not None else "",
                    "open_price": round(open_price, 2) if entry_ref is not None else None,
                    "close_time": _fmt(close_ts) if close_ts is not None else "",
                    "close_price": round(close_price, 2) if outs else None,
                    "profit": profit,
                    "commission": commission,
                    "swap": swap,
                    "fee": fee,
                    "net": net,
                    "closed": closed,
                    "date": stat_date,
                    "last_event_time": _fmt(last_event_ts),
                    "comment": ref.get("comment", ""),
                }
            )

            for r in period_rows:
                daily_legs.append(
                    {
                        "date": _date_of(r["time"]),
                        "position_id": pid,
                        "magic": magic,
                        "strategy": strategy,
                        "side": side,
                        "closed": closed,
                        "net": round(
                            r["profit"] + r["commission"] + r["swap"] + r["fee"], 2
                        ),
                        "profit": r["profit"],
                    }
                )

        # 按最近成交事件倒序；同时间用持仓编号稳定排序
        trades.sort(key=lambda t: (t["last_event_time"], t["position_id"]), reverse=True)

        return {"trades": trades, "daily_legs": daily_legs, "from": date_from, "to": date_to}

    def _load(self, days: int, force: bool = False) -> dict:
        days = max(1, min(int(days), 365))
        date_to = datetime.now().replace(hour=23, minute=59, second=59, microsecond=0)
        date_from = (date_to - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        account = self.exn._active_cfg()
        key = (date_from.date(), date_to.date(), account.get("login"), account.get("server"))

        now = _time.time()
        while True:
            with self._lock:
                hit = self._cache.get(key)
                if hit and not force and now - hit[0] < self._cache_ttl:
                    return hit[1]
                inflight = self._inflight.get(key)
                if inflight is None:
                    inflight = threading.Event()
                    self._inflight[key] = inflight
                    break
            inflight.wait()
            force = False
            now = _time.time()

        try:
            built = self._build(date_from, date_to)
            if self.exn._active_cfg() is not account:
                raise RuntimeError("统计期间 MT5 账户已切换，请重试")
            with self._lock:
                if len(self._cache) > 8:
                    self._cache.clear()
                self._cache[key] = (_time.time(), built)
            return built
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                inflight.set()

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------
    def summary(self, days: int = 30) -> dict:
        data = self._load(days)
        trades = data["trades"]
        daily_legs = data.get("daily_legs", [])

        strategies: dict[str, dict] = {}
        daily: dict[str, dict] = {}
        totals = self._empty_bucket()

        for t in trades:
            name = t["strategy"] or UNKNOWN_LABEL
            s = strategies.setdefault(name, {**self._empty_bucket(), "name": name, "magic": t["magic"]})
            self._accumulate(s, t)
            self._accumulate(totals, t)

            day = daily.setdefault(
                t["date"],
                self._empty_day(t["date"]),
            )
            day["trades"] += 1
            day["closed"] += 1 if t["closed"] else 0
            day["buy"] += 1 if t["side"] == "BUY" else 0
            day["sell"] += 1 if t["side"] == "SELL" else 0
            # 已平仓胜负按"持仓"计一次（完全平仓才算），落在它区间内最后一笔成交日
            if t["closed"]:
                if t["net"] > 0:
                    day["win"] += 1
                elif t["net"] < 0:
                    day["loss"] += 1

            ds = day["strategies"].setdefault(name, self._empty_day_strategy())
            ds["trades"] += 1
            ds["buy"] += 1 if t["side"] == "BUY" else 0
            ds["sell"] += 1 if t["side"] == "SELL" else 0

        # 日净盈亏按每笔成交实际发生日归集：区间外金额不会并入当前区间，
        # 同一天在"今天"与多日筛选下应得到一致金额。胜负计数已在上面按持仓完成。
        for leg in daily_legs:
            day = daily.setdefault(leg["date"], self._empty_day(leg["date"]))
            day["net"] = round(day["net"] + leg["net"], 2)
            day["profit"] = round(day["profit"] + leg["profit"], 2)
            magic_key = str(leg["magic"])
            day.setdefault("magic_net", {})
            day["magic_net"][magic_key] = round(day["magic_net"].get(magic_key, 0.0) + leg["net"], 2)
            ds = day["strategies"].setdefault(leg["strategy"] or UNKNOWN_LABEL, self._empty_day_strategy())
            ds["net"] = round(ds["net"] + leg["net"], 2)
            ds["profit"] = round(ds["profit"] + leg["profit"], 2)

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
            "partial": 0,
            "open": 0,
            "incomplete": 0,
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
    def _empty_day(date: str) -> dict:
        return {
            "date": date,
            "trades": 0,
            "closed": 0,
            "buy": 0,
            "sell": 0,
            "profit": 0.0,
            "win": 0,
            "loss": 0,
            "net": 0.0,
            "strategies": {},
        }

    @staticmethod
    def _empty_day_strategy() -> dict:
        return {"trades": 0, "buy": 0, "sell": 0, "profit": 0.0, "net": 0.0}

    @staticmethod
    def _accumulate(bucket: dict[str, Any], t: dict) -> None:
        bucket["trades"] += 1
        status = t.get("status") or ("closed" if t["closed"] else "open")
        if status == "closed":
            bucket["closed"] += 1
            if t["net"] > 0:
                bucket["win"] += 1
            elif t["net"] < 0:
                bucket["loss"] += 1
        elif status == "partial":
            bucket["partial"] += 1
        elif status == "incomplete":
            bucket["incomplete"] += 1
        else:
            bucket["open"] += 1
        bucket["buy"] += 1 if t["side"] == "BUY" else 0
        bucket["sell"] += 1 if t["side"] == "SELL" else 0
        bucket["profit"] = round(bucket["profit"] + t["profit"], 2)
        bucket["commission"] = round(bucket["commission"] + t["commission"], 2)
        bucket["swap"] = round(bucket["swap"] + t["swap"], 2)
        bucket["net"] = round(bucket["net"] + t["net"], 2)
