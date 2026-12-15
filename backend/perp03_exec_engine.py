"""BN-PERP-03-EXEC D02/D03: same-signal shadow replay of taker vs maker entry.

Stage 1 engineering sample. The order book is SYNTHETIC, derived from the
official futures/um aggTrades print price; spread/depth are documented
assumptions because official history has no depth snapshots. Matching is a
pure function so A02 synthetic cases can exercise every boundary directly.

Both paths share: the same closed-K-line fast-attack signals, position sizing,
1x exposure, exit model and funding-first ordering. Only the entry execution
differs (active taker against visible book vs passive maker in a queue).
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

from perp_research_engine import floor_step, iso_ms, size_position


@dataclass
class ExecConfig:
    submit_latency_ms: int = 250
    passive_wait_ms: int = 5000
    queue_front_multiplier: float = 1.0
    half_spread_ticks: int = 1
    depth_per_level_btc: float = 0.5
    visible_levels: int = 5
    price_step: float = 0.1
    maker_fee_rate: float = 0.0002
    taker_fee_rate: float = 0.0005


@dataclass
class FillResult:
    status: str = 'no_fill'          # filled / partial / no_fill / cross_reject / depth_insufficient
    filled_qty: float = 0.0
    requested_qty: float = 0.0
    avg_price: float = 0.0
    first_fill_ms: int | None = None
    last_fill_ms: int | None = None
    queue_ahead: float = 0.0
    queue_consumed: float = 0.0
    excess_depth: float = 0.0
    post_price: float = 0.0
    legs: list = field(default_factory=list)
    reject_reason: str = ''


def synthetic_book(mid: float, cfg: ExecConfig) -> dict:
    """Build a marked synthetic book around an official print mid price."""
    half = cfg.half_spread_ticks * cfg.price_step
    bids, asks = [], []
    for lvl in range(cfg.visible_levels):
        bids.append({'price': round(mid - half - lvl * cfg.price_step, 4),
                     'qty': cfg.depth_per_level_btc, 'level': lvl})
        asks.append({'price': round(mid + half + lvl * cfg.price_step, 4),
                     'qty': cfg.depth_per_level_btc, 'level': lvl})
    return {'mid': mid, 'bids': bids, 'asks': asks,
            'source': 'synthetic_orderbook_derived_from_official_aggTrades'}


def active_taker_fill(book: dict, direction: int, qty: float, cfg: ExecConfig,
                      submit_ms: int) -> FillResult:
    """Buy takes asks (ascending), sell takes bids (descending), after latency."""
    res = FillResult(requested_qty=qty, post_price=book['mid'])
    if qty <= 0:
        res.status = 'no_fill'
        res.reject_reason = 'non_positive_qty'
        return res
    side = book['asks'] if direction > 0 else sorted(book['bids'], key=lambda x: -x['price'])
    remaining = qty
    cost = 0.0
    for lvl in side:
        if remaining <= 1e-12:
            break
        take = min(remaining, lvl['qty'])
        if take <= 0:
            continue
        cost += take * lvl['price']
        remaining -= take
        res.legs.append({'price': lvl['price'], 'qty': take, 'level': lvl['level']})
        if res.first_fill_ms is None:
            res.first_fill_ms = submit_ms
    res.last_fill_ms = submit_ms if res.legs else None
    res.filled_qty = qty - remaining
    res.excess_depth = remaining
    if res.filled_qty > 0:
        res.avg_price = cost / res.filled_qty
        res.status = 'filled' if remaining <= 1e-12 else 'depth_insufficient'
    else:
        res.status = 'no_fill'
        res.reject_reason = 'no_visible_depth'
    return res


def passive_maker_fill(book: dict, direction: int, qty: float, cfg: ExecConfig,
                       submit_ms: int, trades: list[dict]) -> FillResult:
    """Post at same-side best price and fill only from valid queue-consuming trades.

    A trade is eligible only when (1) it touches the post price at or better,
    (2) the aggressive side is correct (buy limit <- aggressor SELL =
    is_buyer_maker true; sell limit <- aggressor BUY = is_buyer_maker false),
    and (3) it arrives after submit. Queue-ahead from visible same-price size is
    consumed first; the same trade volume is allocated at most once.
    """
    res = FillResult(requested_qty=qty)
    if qty <= 0:
        res.status = 'no_fill'
        res.reject_reason = 'non_positive_qty'
        return res
    best = book['bids'][0]['price'] if direction > 0 else book['asks'][0]['price']
    opposite = book['asks'][0]['price'] if direction > 0 else book['bids'][0]['price']
    # posting at same-side best never crosses; a cross is only when the intended
    # limit would be beyond the opposite best (documented for completeness).
    if (direction > 0 and best >= opposite) or (direction < 0 and best <= opposite):
        res.status = 'cross_reject'
        res.post_price = best
        res.reject_reason = 'cross_price_at_submit'
        return res
    res.post_price = best
    same_side = book['bids'] if direction > 0 else book['asks']
    front = next((l['qty'] for l in same_side if abs(l['price'] - best) < 1e-9), 0.0)
    res.queue_ahead = front * cfg.queue_front_multiplier
    queue = res.queue_ahead
    remaining = qty
    cost = 0.0
    deadline = submit_ms + cfg.passive_wait_ms
    for t in trades:
        ts = t['transact_time']
        if ts < submit_ms:
            continue                       # only events after order becomes effective
        if ts > deadline:
            break
        px = t['price']
        touches = (px <= best) if direction > 0 else (px >= best)
        if not touches:
            continue
        correct_aggressor = t['is_buyer_maker'] if direction > 0 else not t['is_buyer_maker']
        if not correct_aggressor:
            continue
        vol = t['quantity']
        if queue > 0:
            eaten = min(queue, vol)
            queue -= eaten
            res.queue_consumed += eaten
            vol -= eaten
        if vol <= 0:
            # touch with zero residual only keeps the order waiting; no fill
            continue
        take = min(remaining, vol)
        if take > 0:
            cost += take * best           # maker fills at posted price, not print price
            remaining -= take
            if res.first_fill_ms is None:
                res.first_fill_ms = ts
            res.last_fill_ms = ts
            res.legs.append({'price': best, 'qty': take, 'time_ms': ts,
                             'print_price': px, 'level': 0})
        if remaining <= 1e-12:
            break
    res.filled_qty = qty - remaining
    if res.filled_qty > 0:
        res.avg_price = cost / res.filled_qty
        res.status = 'filled' if remaining <= 1e-12 else 'partial'
    else:
        res.status = 'no_fill'             # expired with remainder cancelled
        res.reject_reason = 'expired_unfilled'
    return res


def exit_trade(candles: list[dict], fill_bar_index: int, entry: float, direction: int,
               qty: float, stop: float, target: float, max_bars: int,
               taker_fee_rate: float, end_ms: int) -> dict:
    """Shared active-taker exit model for both entry paths (stage 1, no funding
    inside a single sample day unless the day boundary forces it)."""
    reason = 'end_of_window'
    raw = candles[-1]['close']
    exit_ms = end_ms
    for k in range(fill_bar_index, len(candles)):
        bar = candles[k]
        if bar['open_time'] < candles[fill_bar_index]['open_time']:
            continue
        if bar['low'] <= stop if direction > 0 else bar['high'] >= stop:
            reason, raw = 'stop', (min(bar['open'], stop) if direction > 0 else max(bar['open'], stop))
            exit_ms = bar['open_time']
            break
        if bar['high'] >= target if direction > 0 else bar['low'] <= target:
            reason, raw = 'target', target
            exit_ms = bar['open_time']
            break
        if (bar['open_time'] + 300_000) >= candles[fill_bar_index]['open_time'] + max_bars * 300_000:
            reason, raw, exit_ms = 'timeout', bar['close'], bar['open_time'] + 300_000
            break
    exit_price = raw * (1 - direction * 0.0002)   # active exit slippage assumption
    gross = direction * (exit_price - entry) * qty
    fee = (taker_fee_rate * entry + taker_fee_rate * exit_price) * qty
    return {'reason': reason, 'exit_reference': raw, 'exit_price': exit_price,
            'exit_ms': exit_ms, 'exit_time_utc': iso_ms(exit_ms),
            'gross_pnl': gross, 'exit_fee': fee, 'net_before_entry_fee': gross - fee}
