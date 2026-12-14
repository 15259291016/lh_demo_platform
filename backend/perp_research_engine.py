"""BN-PERP-01 research replay engine: sizing, costs, signals and metrics.

Read-only offline research. No exchange client, account, key or order path.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import statistics
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from statistics import fmean, quantiles

from btc_perpetual_fast import kdj
from btc_perpetual_regime import adx, ema, market_regime, range_signal
from perp_research_data import BAR_MS

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('btc_fast_attack_logic', ROOT / 'strategies/binance/btc_fast_attack/main.py')
logic = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(logic)


@dataclass(frozen=True)
class CostConfig:
    fee_rate: float = 0.0005
    execution_rate: float = 0.0002

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class RuleConfig:
    quantity_step: float = 0.001
    min_quantity: float = 0.001
    min_notional: float = 5.0
    risk_fraction: float = 0.005
    max_leverage: float = 1.0
    source: str = 'explicit research configuration'
    collected_date: str = '2026-12-10'
    note: str = 'exchangeInfo unreachable; explicit research assumptions subject to sensitivity review.'

    def as_dict(self):
        return asdict(self)


BASE_COST = CostConfig()
STRESS_COST = CostConfig(fee_rate=0.00075, execution_rate=0.0004)
BASE_RULES = RuleConfig()


def iso_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat().replace('+00:00', 'Z')


def floor_step(value: float, step: float) -> float:
    if value <= 0 or step <= 0:
        return 0.0
    units = (Decimal(str(value)) / Decimal(str(step))).to_integral_value(rounding=ROUND_DOWN)
    return float(units * Decimal(str(step)))


def size_position(equity: float, entry: float, stop: float, cost: CostConfig, rules: RuleConfig,
                  direction: int = 1, counter: Counter | None = None):
    """Return (quantity, reason) under planned stop-loss, exposure and rule constraints.

    F01: the entry price already includes adverse execution slippage. The planned
    stop fill also carries adverse slippage, and both legs carry fees. Quantity is
    sized so the *cost-inclusive* stop loss fits the risk budget, then floored to
    the quantity step and checked against exposure / minimum trading rules.
    """
    stop_fill = stop * (1 - direction * cost.execution_rate)
    loss_per_unit = abs(entry - stop_fill) + cost.fee_rate * (entry + stop_fill)
    if not math.isfinite(loss_per_unit) or loss_per_unit <= 0:
        return 0.0, 'invalid_stop_distance'
    risk_budget = equity * rules.risk_fraction
    by_risk = risk_budget / loss_per_unit
    round_trip = 2 * (cost.fee_rate + cost.execution_rate)
    by_exposure = equity / (entry * (rules.max_leverage + round_trip))
    raw = min(by_risk, by_exposure)
    qty = floor_step(raw, rules.quantity_step)
    if counter is not None and qty < raw - 1e-12:
        counter['quantity_step_floored'] += 1
    if qty < rules.min_quantity:
        return 0.0, 'below_min_quantity'
    if qty * entry < rules.min_notional:
        return 0.0, 'below_min_notional'
    return qty, None


def planned_stop_loss(entry: float, stop: float, quantity: float, cost: CostConfig, direction: int = 1) -> float:
    """Cost-inclusive loss if the stop fills at its reference (no gap)."""
    stop_fill = stop * (1 - direction * cost.execution_rate)
    return (abs(entry - stop_fill) + cost.fee_rate * (entry + stop_fill)) * quantity


def risk_reward_fill(signal: dict, raw_open: float, cost: CostConfig, *, mode: str) -> tuple[float | None, str | None]:
    """Fee-adjusted reward/risk gate for fast-attack and Bollinger entries.

    Returns (filled entry, None) when accepted, else (None, rejection code).
    Both the reward and risk are measured on filled prices against the unified
    research cost config, never the strategy's own config.
    """
    side = 1 if signal['signal'] == 'BUY_SIGNAL' else -1
    entry = raw_open * (1 + side * cost.execution_rate)
    target = signal['target_reference'] * (1 - side * cost.execution_rate)
    stop = signal['stop_reference'] * (1 - side * cost.execution_rate)
    reward = side * (target - entry) - cost.fee_rate * (entry + target)
    risk = -side * (stop - entry) + cost.fee_rate * (entry + stop)
    minimum = signal.get('min_reward_risk', 1.2)
    if mode == 'range':
        target_cost = cost.fee_rate * (entry + target) + cost.execution_rate * target
        stop_cost = cost.fee_rate * (entry + stop) + cost.execution_rate * stop
        reward = side * (target - entry)
        risk = -side * (stop - entry)
        accepted = reward > 0 and risk > 0 and reward - target_cost >= minimum * (risk + stop_cost)
    else:
        accepted = reward > 0 and risk > 0 and reward >= minimum * risk
    return (entry, None) if accepted else (None, f'{mode}_risk_reward_gate')


def _atr(candles: list[dict], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    values = []
    for prev, cur in zip(candles[-period - 1:-1], candles[-period:]):
        values.append(max(cur['high'] - cur['low'], abs(cur['high'] - prev['close']),
                          abs(cur['low'] - prev['close'])))
    return fmean(values)


def volatility_series(candles15: list[dict], period: int = 14) -> list[dict]:
    out = []
    for i, candle in enumerate(candles15):
        if i < period:
            continue
        ratio = _atr(candles15[max(0, i - period - 1):i + 1], period) / candle['close'] if candle['close'] else 0.0
        out.append({'time': candle['open_time'], 'ratio': ratio})
    return out


def high_volatility_labels(candles15: list[dict]) -> dict:
    """90th percentile of the prior 30 complete UTC days, independent of strategy filters."""
    series = volatility_series(candles15)
    by_day = defaultdict(list)
    for row in series:
        by_day[row['time'] // 86_400_000].append(row['ratio'])
    thresholds = {}
    days = sorted({row['time'] // 86_400_000 for row in series} | set(by_day))
    for day in days:
        window = []
        for prior in range(day - 30, day):
            window.extend(by_day.get(prior, []))
        if len(window) >= 100:
            thresholds[day] = quantiles(window, n=100, method='inclusive')[89]
    labels = {}
    for row in series:
        day = row['time'] // 86_400_000
        threshold = thresholds.get(day)
        labels[row['time']] = 'UNKNOWN' if threshold is None else ('HIGH' if row['ratio'] >= threshold else 'NORMAL')
    return {'labels': labels, 'thresholds': thresholds}


def regime_label(candles15: list[dict], stamp: int) -> str:
    allowed = [c for c in candles15 if c['open_time'] + 900_000 <= stamp + BAR_MS]
    if len(allowed) < 80:
        return 'UNKNOWN'
    return market_regime(allowed[-80:])['regime']


def precompute_regimes(candles15: list[dict]) -> list[str]:
    """regime_for_count[n] is the state after n fully closed M15 bars."""
    values = ['UNKNOWN'] * (len(candles15) + 1)
    for count in range(80, len(candles15) + 1):
        values[count] = market_regime(candles15[count - 80:count])['regime']
    return values


def signals_lowfreq(candles5: list[dict], candles15: list[dict], candles1h: list[dict],
                    start: int, end: int, *, h1_fast: int = 20, h1_slow: int = 50,
                    breakout: int = 20, atr_mult: float = 1.5, target_mult: float = 3.0,
                    max_hold_hours: float = 24.0, max_bars: int | None = None,
                    regime_for_count: list[str] | None = None,
                    counts: Counter | None = None) -> dict:
    """F03/F06: confirm breakout on a closed M15 bar; fill at the next M5 open.

    Replay looks up signals by the signal-bar open and fills on the following M5
    bar. An M15 bar closing at 09:15 is therefore keyed to its 09:10 M5 bar and
    filled at the 09:15 M5 open.

    F06: the H1 EMA direction is read from H1 bars whose close time is at or
    before the M15 close. At 01:45 the 00:00-01:00 H1 is usable but the
    01:00-02:00 H1 is not; at 02:00 the 01:00-02:00 H1 has just closed and is
    usable. Truncating future H1/M15 bars after the signal close cannot change
    the direction or decision.

    F07: the holding limit is a wall-clock duration from the fill, not a count
    of replayed M5 bars. ``max_hold_hours`` is the Spec value (24h); the derived
    ``max_bars`` is 288 M5 bars and is carried into the position.
    """
    times15 = [c['open_time'] for c in candles15]
    times1h = [c['open_time'] for c in candles1h]
    regimes = regime_for_count or precompute_regimes(candles15)
    h1_fast_series = ema([c['close'] for c in candles1h], h1_fast)
    h1_slow_series = ema([c['close'] for c in candles1h], h1_slow)
    counter = counts if counts is not None else Counter()
    out = {}
    open5 = {int(c['open_time']): c for c in candles5}
    limit_bars = (int(round(max_hold_hours * 3_600_000 / BAR_MS)) if max_bars is None
                  else int(max_bars))
    for j, bar in enumerate(candles15):
        m15_close = int(bar['open_time']) + 900_000
        if not start <= m15_close <= end:
            continue
        n15 = j + 1
        # Only H1 bars that have closed by the M15 confirmation timestamp.
        n1h = bisect_right(times1h, m15_close - 3_600_000)
        if n15 < breakout + 1 or n1h < h1_slow + 4:
            counter['insufficient_history'] += 1
            continue
        fast_now, slow_now, slow_prev = h1_fast_series[n1h - 1], h1_slow_series[n1h - 1], h1_slow_series[n1h - 5]
        bull = fast_now > slow_now and slow_now > slow_prev
        bear = fast_now < slow_now and slow_now < slow_prev
        prior = candles15[n15 - breakout - 1:n15 - 1]
        high, low = max(x['high'] for x in prior), min(x['low'] for x in prior)
        ref = bar['close']
        direction = 1 if bull and ref > high else (-1 if bear and ref < low else 0)
        if not direction:
            counter['no_m15_close_breakout'] += 1
            continue
        atr = _atr(candles15[max(0, n15 - 15):n15], 14)
        if atr <= 0:
            counter['invalid_atr'] += 1
            continue
        stop = ref - direction * atr_mult * atr
        target = ref + direction * target_mult * atr
        signal_time = m15_close - BAR_MS
        fill = open5.get(m15_close)
        if fill is None:
            counter['no_next_m5_fill'] += 1
            continue
        candidate = {'strategy': 'lowfreq_trend', 'signal': 'BUY_SIGNAL' if direction > 0 else 'SELL_SIGNAL',
                     'reference': ref, 'stop_reference': stop, 'target_reference': target,
                     'max_bars': limit_bars, 'reason': 'h1_closed_ema_m15_breakout',
                     'h1_bias': 1 if bull else -1, 'h1_closed_through_ms': times1h[n1h - 1] + 3_600_000,
                     'regime_at_entry': regimes[n15] if n15 < len(regimes) else 'UNKNOWN'}
        if m15_close >= end or not direction * (fill['open'] - stop) > 0 or not direction * (target - fill['open']) > 0:
            counter['invalid_target_stop'] += 1
            continue
        counter['signal'] += 1
        out[signal_time] = candidate
    return out


def signals_bollinger(candles5: list[dict], candles15: list[dict], start: int, end: int,
                      *, use_regime: bool, use_kdj: bool, cfg, regime_for_count: list[str] | None = None,
                      counts: Counter | None = None) -> dict:
    """Bollinger mean reversion. F04: KDJ accepts a cross only on the current bar."""
    out = {}
    times15 = [c['open_time'] for c in candles15]
    regimes = regime_for_count or precompute_regimes(candles15)
    counter = counts if counts is not None else Counter()
    for i, candle in enumerate(candles5):
        stamp = candle['open_time']
        if not start <= stamp < end or i < max(200, cfg.bars):
            continue
        window = candles5[max(0, i + 1 - cfg.bars):i + 1]
        n15 = bisect_right(times15, stamp + BAR_MS - 900_000)
        regime = regimes[n15] if n15 < len(regimes) else 'UNKNOWN'
        if use_regime and regime != 'RANGE':
            counter['regime_filter'] += 1
            continue
        regime_dict = {'regime': regime, 'adx': None, 'ema_slope_atr': None}
        forced = {'regime': 'RANGE', 'adx': None, 'ema_slope_atr': None} if not use_regime else regime_dict
        signal = range_signal(window, forced)
        if signal['signal'] not in ('BUY_SIGNAL', 'SELL_SIGNAL'):
            counter['no_band_reentry'] += 1
            continue
        if use_kdj:
            values = kdj(window)[-2:]
            if len(values) < 2:
                counter['insufficient_kdj_history'] += 1
                continue
            direction = 1 if signal['signal'] == 'BUY_SIGNAL' else -1
            before, now = values[-2], values[-1]
            k, d, j = now
            signal = {**signal, 'kdj_k': k, 'kdj_d': d, 'kdj_j': j}
            # A cross is valid only when the prior bar was not on the signal side
            # and the current bar is: rejects "crossed earlier but not this bar".
            if not (direction * (k - d) > 0 and direction * (before[0] - before[1]) <= 0):
                counter['kdj_reject_direct'] += 1
                continue
        signal = {**signal, 'strategy': 'bollinger_kdj' if use_kdj else 'bollinger_base',
                  'reference': signal['entry_reference'], 'regime_at_entry': regime,
                  'min_reward_risk': 1.2, 'entry_gate': 'range'}
        counter['signal'] += 1
        out[stamp] = signal
    return out


def signals_fast(candles5: list[dict], candles15: list[dict], candles1h: list[dict],
                 start: int, end: int, cfg, regime_for_count: list[str] | None = None,
                 counts: Counter | None = None) -> dict:
    """F03: restore the live strategy's TREND-only regime filter."""
    times15 = [c['open_time'] for c in candles15]
    times1h = [c['open_time'] for c in candles1h]
    regimes = regime_for_count or precompute_regimes(candles15)
    counter = counts if counts is not None else Counter()
    out = {}
    required = max(cfg.bars, 2 * cfg.breakout_bars + cfg.atr_period + 3)
    for i, candle in enumerate(candles5):
        stamp = candle['open_time']
        if not start <= stamp < end or i + 1 < required:
            continue
        m5 = candles5[max(0, i + 1 - cfg.bars):i + 1]
        n15 = bisect_right(times15, stamp + BAR_MS - 900_000)
        n1h = bisect_right(times1h, stamp + BAR_MS - 3_600_000)
        if n15 < cfg.ema_slow + 2 or n1h < cfg.htf_ema + 6:
            continue
        regime = regimes[n15] if n15 < len(regimes) else 'UNKNOWN'
        if regime != 'TREND':
            counter['regime_filter'] += 1
            continue
        m15_window = candles15[max(0, n15 - cfg.bars):n15]
        h1_window = candles1h[max(0, n1h - cfg.bars):n1h]
        signal = logic.evaluate_signal(m5, m15_window, h1_window, cfg)
        if signal['signal'] not in ('BUY_SIGNAL', 'SELL_SIGNAL'):
            counter['no_raw_signal'] += 1
            continue
        filtered = filter_fast(signal, m5, cfg)
        if filtered['signal'] not in ('BUY_SIGNAL', 'SELL_SIGNAL'):
            counter[filtered.get('reason', 'filter_reject')] += 1
            continue
        counter['signal'] += 1
        out[stamp] = {**filtered, 'strategy': 'fast_attack', 'reference': filtered['price'],
                      'regime_at_entry': regime, 'entry_gate': 'cost_adjusted'}
    return out


def filter_fast(signal: dict, candles: list[dict], cfg) -> dict:
    direction = 1 if signal['signal'] == 'BUY_SIGNAL' else -1
    if signal.get('m15_bias') != direction or signal.get('h1_bias') != direction:
        return {**signal, 'signal': 'HOLD', 'reason': 'higher_timeframe_disagreement'}
    confirmation = cfg.entry_confirmation
    if confirmation == 'breakout':
        prior = candles[-cfg.breakout_bars - 1:-1]
        boundary = max(c['high'] for c in prior) if direction > 0 else min(c['low'] for c in prior)
        if direction * (candles[-1]['close'] - boundary) <= 0:
            return {**signal, 'signal': 'HOLD', 'reason': 'no_fresh_breakout'}
    elif confirmation == 'kdj':
        values = kdj(candles)[-4:]
        if len(values) < 4:
            return {**signal, 'signal': 'HOLD', 'reason': 'insufficient_kdj_history'}
        spread = [direction * (k - d) for k, d, _ in values]
        k, d, j = values[-1]
        if not (spread[-1] > 0 and min(spread[:-1]) <= 0 and direction * (j - values[-2][2]) > 0):
            return {**signal, 'signal': 'HOLD', 'reason': 'no_kdj_confirmation'}
        signal = {**signal, 'kdj_k': k, 'kdj_d': d, 'kdj_j': j}
    target = signal.get('tp3_reference', signal.get('target_reference'))
    return {**signal, 'target_reference': target, 'max_bars': cfg.max_hold_bars,
            'min_reward_risk': cfg.minimum_reward_risk}


@dataclass
class Position:
    strategy: str
    direction: int
    entry: float
    reference: float
    stop: float
    target: float
    opened_at: int
    max_bars: int
    quantity: float
    signal: dict
    funding: float = 0.0
    funding_events: list = field(default_factory=list)
    # F09: the raw next-M5-open fill reference and the fee already paid at
    # entry. Both are needed for single-counted mark-to-market and slippage
    # attribution; the reference price in the signal is NOT the fill reference.
    entry_fill_reference: float = 0.0
    entry_fee: float = 0.0


def replay(candles: list[dict], marks: list[dict], funding: list[dict], signals: dict,
           cost: CostConfig = BASE_COST, rules: RuleConfig = BASE_RULES,
           *, initial_balance: float = 500.0, start: int, end: int,
           volatility: dict | None = None) -> dict:
    """One-position-at-a-time replay with funding-first ordering and mark-to-market equity."""
    if any(b['open_time'] - a['open_time'] != BAR_MS for a, b in zip(candles, candles[1:])):
        raise ValueError('replay candles must be contiguous M5 bars')
    mark_by_time = {int(row['open_time']): float(row['close']) for row in marks}
    fund_by_time = defaultdict(list)
    for row in funding:
        fund_by_time[int(row['time'])].append(row)
    labels = (volatility or {}).get('labels', {})
    cash = peak = float(initial_balance)
    max_dd = 0.0
    max_dd_pct = 0.0
    position = None
    trades, equity_rows = [], []
    rejections = Counter()
    cursor = 0
    fund_times = sorted(fund_by_time)

    def apply_funding(through_ms: int) -> None:
        """Settle every funding event up to through_ms before any same-time trade.

        F10: funding is charged to a position opened strictly before the event.
        A position that opens at the settlement timestamp is not charged for it.
        Timeout / end-of-window exits settle funding at their close boundary;
        intraday stop/target exits keep the M5 bar-open convention.
        """
        nonlocal cursor
        while cursor < len(fund_times) and fund_times[cursor] <= through_ms:
            when = fund_times[cursor]
            if position and position.opened_at < when:
                for row in fund_by_time[when]:
                    cash_flow = -position.direction * row['rate'] * row['mark_price'] * position.quantity
                    position.funding += cash_flow
                    position.funding_events.append({'time': when, 'rate': row['rate'],
                                                    'mark_price': row['mark_price'], 'cash': cash_flow})
            cursor += 1

    for i, candle in enumerate(candles):
        stamp = int(candle['open_time'])
        if stamp < start or stamp >= end:
            continue
        # Funding at the bar open is applied before any entry at that timestamp.
        apply_funding(stamp)
        candidate = signals.get(candles[i - 1]['open_time']) if i else None
        # A candidate blocked by an open position is counted once, in signal order.
        if candidate and position is not None:
            rejections['position_occupied'] += 1
            candidate = None
        if candidate and position is None:
            direction = 1 if candidate['signal'] == 'BUY_SIGNAL' else -1
            reference = candidate.get('reference', candle['open'])
            stop = candidate['stop_reference']
            target = candidate['target_reference']
            entry = candle['open'] * (1 + direction * cost.execution_rate)
            # F03: fee-adjusted reward/risk gate using the unified cost config.
            gate_mode = candidate.get('entry_gate')
            if gate_mode or candidate.get('min_reward_risk'):
                checked, gate_reason = risk_reward_fill(candidate, candle['open'], cost,
                                                        mode=gate_mode or 'cost_adjusted')
                if gate_reason:
                    rejections[gate_reason] += 1
                    checked = None
                entry = checked if checked is not None else entry
                accepted = gate_reason is None
            else:
                accepted = True
            if not accepted:
                pass
            else:
                quantity, reason = size_position(cash, entry, stop, cost, rules, direction,
                                                  counter=rejections)
                if reason:
                    rejections[reason] += 1
                elif not (direction * (entry - stop) > 0 and direction * (target - entry) > 0):
                    rejections['invalid_target_stop'] += 1
                else:
                    signal_meta = dict(candidate)
                    signal_meta['signal_ms'] = candles[i - 1]['open_time']
                    raw_fill = candle['open']  # next M5 open: the simulated fill reference
                    position = Position(candidate['strategy'], direction, entry, reference, stop, target,
                                        stamp, candidate.get('max_bars', 6), quantity, signal_meta,
                                        entry_fill_reference=raw_fill,
                                        entry_fee=cost.fee_rate * entry * quantity)
        if position:
            side = position.direction
            stop_hit = candle['low'] <= position.stop if side > 0 else candle['high'] >= position.stop
            target_hit = candle['high'] >= position.target if side > 0 else candle['low'] <= position.target
            reason = None
            exit_event_ms = stamp
            exit_basis = 'bar_open_trigger'
            close_boundary = stamp + BAR_MS
            if stop_hit:
                reason, price = 'stop', (min(candle['open'], position.stop) if side > 0
                                         else max(candle['open'], position.stop))
                if (side > 0 and candle['open'] <= position.stop) or (side < 0 and candle['open'] >= position.stop):
                    exit_basis = 'bar_open_gap'
            elif target_hit:
                reason, price = 'target', position.target
            elif close_boundary >= position.opened_at + position.max_bars * BAR_MS:
                reason, price = 'timeout', candle['close']
                exit_event_ms = min(close_boundary, end)
                exit_basis = 'close_boundary'
                # F10: the 24h timeout lands exactly on a settlement boundary in
                # three archived trades; funding must precede the exit print.
                apply_funding(exit_event_ms)
            elif close_boundary >= end or i == len(candles) - 1:
                reason, price = 'end_of_window', candle['close']
                exit_event_ms = min(close_boundary, end)
                exit_basis = 'close_boundary'
                # F10: settle funding at the close boundary before flattening.
                apply_funding(exit_event_ms)
            if reason:
                exit_price = price * (1 - side * cost.execution_rate)
                exit_fee = cost.fee_rate * exit_price * position.quantity
                fee = position.entry_fee + exit_fee
                # F09/F10: execution uses the real simulated fill references.
                # Attribution identity for BN-PERP-02 is stated on RAW prices:
                # gross = side * (raw exit - raw entry) * qty, and
                # net = gross - fee - execution + funding.
                execution = cost.execution_rate * (position.entry_fill_reference + price) * position.quantity
                gross = side * (price - position.entry_fill_reference) * position.quantity
                gap_excess = 0.0
                if reason == 'stop':
                    gap_excess = max(0.0, side * (position.stop - price)) * position.quantity
                pnl = gross - fee - execution + position.funding
                cash += pnl
                # F08: the volatility label is the most recently closed M15 bar
                # at entry time. A bar that closes after the fill can never be
                # used, even if its later close would change the label.
                label_ms = ((position.opened_at - 900_000) // 900_000) * 900_000
                trades.append({
                    'strategy': position.strategy, 'direction': 'LONG' if side > 0 else 'SHORT',
                    'regime': position.signal.get('regime_at_entry') or regime_label(candles[:i + 1][-200:], stamp),
                    'volatility_label': labels.get(label_ms, 'UNKNOWN'),
                    'volatility_label_ms': label_ms, 'volatility_label_utc': iso_ms(label_ms),
                    'signal_time_utc': iso_ms(position.signal['signal_ms']), 'signal_ms': position.signal['signal_ms'],
                    'fill_time_utc': iso_ms(position.opened_at), 'fill_ms': position.opened_at,
                    'close_time_utc': iso_ms(stamp), 'close_ms': stamp,
                    'close_bar_end_utc': iso_ms(stamp + BAR_MS), 'close_bar_end_ms': stamp + BAR_MS,
                    'exit_event_utc': iso_ms(exit_event_ms), 'exit_event_ms': exit_event_ms,
                    'exit_time_basis': exit_basis, 'reason': reason,
                    'quantity': position.quantity, 'reference_price': position.reference,
                    'entry_fill_reference': position.entry_fill_reference,
                    'exit_fill_reference': price,
                    'entry_price': position.entry, 'exit_reference': price, 'exit_price': exit_price,
                    'stop_price': position.stop, 'target_price': position.target,
                    'gross_pnl': gross, 'entry_fee': position.entry_fee, 'exit_fee': exit_fee,
                    'fee': fee, 'execution_cost': execution,
                    'gap_excess': gap_excess,
                    'funding': position.funding, 'net_pnl': pnl, 'equity_after': cash,
                    'signal': position.signal.get('reason'), 'max_bars': position.max_bars,
                    'funding_events': position.funding_events,
                })
                position = None
        mark = mark_by_time.get(stamp, candle['close'])
        unrealized = 0.0
        if position:
            side = position.direction
            # F09: mark-to-market from the filled entry price (slippage already
            # paid once), subtract the entry fee already paid, the estimated
            # exit fee at the marked exit fill, and add funding already posted.
            # No extra execution deduction: it is embedded in both fill prices.
            marked_exit = mark * (1 - side * cost.execution_rate)
            exit_fee_est = cost.fee_rate * marked_exit * position.quantity
            unrealized = (side * (marked_exit - position.entry) * position.quantity
                          - position.entry_fee - exit_fee_est + position.funding)
        mark_equity = cash + unrealized
        # F05: drawdown percentage uses the peak *at that point*, not the final
        # full-period peak, so a later new high cannot dilute an earlier drawdown.
        peak = max(peak, mark_equity)
        point_dd = peak - mark_equity
        max_dd = max(max_dd, point_dd)
        if peak > 0:
            max_dd_pct = max(max_dd_pct, 100 * point_dd / peak)
        equity_rows.append({'time_utc': iso_ms(stamp), 'time_ms': stamp,
                            'realized_equity': round(cash, 8), 'mark_price': mark,
                            'unrealized': round(unrealized, 8), 'mark_equity': round(mark_equity, 8),
                            'drawdown': round(point_dd, 8)})
    if position:
        last = candles[-1]
        raise ValueError(f'open position at window end: {position.strategy} {position.opened_at} {last["open_time"]}')
    net = cash - initial_balance
    return {
        'trades': trades, 'equity': equity_rows, 'initial_balance': initial_balance,
        'final_equity': cash, 'net_pnl': net, 'return_pct': 100 * net / initial_balance,
        'max_drawdown_usdt': max_dd, 'max_drawdown_pct': max_dd_pct,
        'rejections': dict(rejections), 'cost': cost.as_dict(), 'rules': rules.as_dict(),
    }


def metrics(trades: list[dict], equity: list[dict], *, drop_best: int = 0) -> dict:
    values = [t['net_pnl'] for t in trades]
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v < 0]
    if drop_best:
        kept = sorted(values, reverse=True)[drop_best:]
    else:
        kept = values
    peak = equity[0]['mark_equity'] if equity else 0.0
    max_dd = 0.0
    max_dd_pct = 0.0
    for row in equity:
        peak = max(peak, row['mark_equity'])
        point_dd = peak - row['mark_equity']
        max_dd = max(max_dd, point_dd)
        if peak > 0:
            max_dd_pct = max(max_dd_pct, 100 * point_dd / peak)
    return {
        'trades': len(values), 'wins': len(wins), 'losses': len(losses),
        'win_rate': (100 * len(wins) / len(values)) if values else None,
        'net_pnl': sum(values), 'net_pnl_drop_best': sum(kept),
        'average_win': fmean(wins) if wins else None,
        'average_loss': fmean(losses) if losses else None,
        'expectancy': fmean(values) if values else None,
        'profit_factor': (sum(wins) / abs(sum(losses))) if losses and sum(losses) else ('no_losses' if wins else None),
        'best_trade': max(values) if values else None,
        'gross_pnl': sum(t.get('gross_pnl', 0.0) for t in trades),
        'fees': sum(t['fee'] for t in trades), 'execution_cost': sum(t['execution_cost'] for t in trades),
        'funding': sum(t['funding'] for t in trades),
        'max_drawdown_usdt': max_dd, 'max_drawdown_pct': max_dd_pct,
        'evidence': 'sufficient' if len(values) >= 30 else ('insufficient' if values else 'no_trades'),
    }


def by_group(trades: list[dict], equity: list[dict], key: str) -> dict:
    groups = defaultdict(list)
    for trade in trades:
        groups[trade.get(key, 'UNKNOWN')].append(trade)
    out = {}
    for name, group in groups.items():
        subset = [row for row in equity if group[0]['signal_ms'] <= row['time_ms'] <= group[-1]['close_ms']]
        out[str(name)] = metrics(group, subset)
    return out


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            flat = dict(row)
            for key in ('signal', 'funding_events'):
                if key in flat and isinstance(flat[key], (dict, list)):
                    flat[key] = json.dumps(flat[key], ensure_ascii=False)
            writer.writerow(flat)
