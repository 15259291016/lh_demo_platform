"""Breakeven and trailing stop for the Exness candle-confirmation variants."""

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path


def read_variant_config(path: Path, magic: int) -> dict:
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("magic") != magic:
        raise ValueError(f"{path.name} requires its assigned magic {magic}")
    if type(config.get("dry_run", True)) is not bool:
        raise ValueError(f"{path.name}: dry_run must be true or false")
    return config


@dataclass(frozen=True)
class ProfitProtection:
    enabled: bool = True
    server_sl: bool = True
    trigger_atr: float = 1.0
    offset_atr: float = 0.2
    trail_atr: float = 1.0
    min_gap_atr: float = 0.3

    @classmethod
    def from_config(cls, config):
        return cls(
            enabled=config.get("profit_protection_enabled", True),
            server_sl=config.get("profit_protection_server_sl", True),
            trigger_atr=float(config.get("breakeven_atr_mult", 1.0)),
            offset_atr=float(config.get("breakeven_offset_atr", 0.2)),
            trail_atr=float(config.get("trail_atr_mult", 1.0)),
            min_gap_atr=float(config.get("trail_min_gap_atr", 0.3)),
        )

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.server_sl) is not bool:
            raise ValueError("Profit protection switches must be true or false")
        values = (self.trigger_atr, self.offset_atr, self.trail_atr, self.min_gap_atr)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Profit protection ATR multiples must be finite")
        if not 0 <= self.offset_atr < self.trigger_atr or min(self.trail_atr, self.min_gap_atr) <= 0:
            raise ValueError("Invalid profit protection ATR multiples")


class ProfitStopTracker:
    def __init__(self, get_rates, calc_ema, calc_atr):
        self.get_rates = get_rates
        self.calc_ema = calc_ema
        self.calc_atr = calc_atr
        self.cache = None

    def _closed_indicators(self, cfg):
        key = (cfg.symbol, cfg.timeframe, cfg.ema_fast, cfg.atr_period, max(cfg.bars, 80))
        now = time.monotonic()
        if self.cache and self.cache[0] == key and now - self.cache[1] < 5:
            return self.cache[2]
        rows = self.get_rates(cfg.symbol, cfg.timeframe, key[-1])
        values = (0.0, 0.0)
        if rows is not None and len(rows) >= max(cfg.ema_fast, cfg.atr_period) + 2:
            closed = rows[:-1]
            values = (
                float(self.calc_ema(closed["close"], cfg.ema_fast)[-1]),
                float(self.calc_atr(closed, cfg.atr_period)[-1]),
            )
        self.cache = (key, now, values)
        return values

    def advance(self, cfg, state, close_price, tick_size, digits, *, entry=None, server_stop=0.0):
        """Update the local protective stop. A server rejection cannot undo it."""
        if not state or not math.isfinite(close_price) or close_price <= 0:
            return
        direction = int(state["direction"])
        entry = float(state["entry"]) if entry is None else entry
        current = float(state["sl"])
        if server_stop > 0 and (server_stop - current) * direction > 0:
            current = server_stop
        state["sl"] = state["trail_sl"] = current
        armed = state.get("breakeven_done", False) or (current - entry) * direction >= 0
        state["breakeven_done"] = armed
        settings = cfg.profit_protection
        if not settings.enabled or (close_price - current) * direction <= 0:
            return

        ema, atr = self._closed_indicators(cfg)
        if not math.isfinite(atr) or atr <= 0:
            atr = float(state.get("atr") or 0.0)
        if not math.isfinite(atr) or atr <= 0:
            return
        candidate = current
        if not armed and (close_price - entry) * direction >= settings.trigger_atr * atr:
            breakeven = _tick_price(entry + direction * settings.offset_atr * atr, tick_size, digits)
            if (close_price - breakeven) * direction > 0 and (breakeven - entry) * direction >= 0:
                candidate = breakeven
                armed = True

        if armed and math.isfinite(ema) and ema > 0:
            trail = _tick_price(ema - direction * settings.trail_atr * atr, tick_size, digits)
            if (close_price - trail) * direction >= max(tick_size, settings.min_gap_atr * atr):
                if (trail - candidate) * direction > 0:
                    candidate = trail

        if (candidate - current) * direction > 0:
            state["sl"] = state["trail_sl"] = candidate
            state["breakeven_done"] = armed


def _tick_price(price, tick_size, digits):
    return round(round(price / tick_size) * tick_size, digits)


def advance_live_stop(tracker, cfg, state, pos, close_price, symbol, modify_sl):
    """Mirror the local stop to MT5 when the quote and broker allow it."""
    if not state or not math.isfinite(close_price) or close_price <= 0:
        return False
    point = float(getattr(symbol, "point", 0) or 0.01)
    tick_size = float(getattr(symbol, "trade_tick_size", 0) or point)
    server_stop = float(pos.sl or 0.0)
    previous = state["sl"]
    tracker.advance(cfg, state, close_price, tick_size, int(getattr(symbol, "digits", 2)),
                    entry=float(pos.price_open), server_stop=server_stop)
    stop = state["sl"]
    direction = state["direction"]
    if stop != previous:
        print(f"  [浮盈保护] ticket={pos.ticket} 本地止损 {previous:.2f} → {stop:.2f}")
    settings = cfg.profit_protection
    if not (symbol is not None and settings.enabled and settings.server_sl and state["breakeven_done"]):
        return False
    if server_stop > 0 and (stop - server_stop) * direction < tick_size * 0.5:
        return False
    min_gap = max(tick_size, point * max(symbol.trade_stops_level, symbol.trade_freeze_level))
    if (close_price - stop) * direction < min_gap:
        return False
    now = time.monotonic()
    last_attempt = state.get("profit_stop_attempt")
    if last_attempt is not None and now - last_attempt < 5:
        return False
    state["profit_stop_attempt"] = now
    if modify_sl(cfg, pos, stop):
        print(f"  [浮盈保护] ticket={pos.ticket} 服务器止损更新至 {stop:.2f}")
        return True
    print(f"  [浮盈保护] ticket={pos.ticket} 服务器改单失败，本地止损仍为 {stop:.2f}")
    return False
