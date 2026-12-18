"""BN-PERP-04 independent short-side trend-confirmation filter.

Pure functions only. This module never touches the running strategy or any
exchange client. It reads fully closed H1/M15 bars as of a decision timestamp
and decides whether a fast-attack SHORT candidate survives G1.

G1 rule (frozen research hypothesis, Spec v1.0):
    bear_spread_atr = (EMA50_H1 - EMA20_H1) / ATR14_M15
    pass iff bear_spread_atr >= 0.25 and ADX14_M15 >= 25

A candidate is UNKNOWN (and does NOT pass) when indicator history is
insufficient, ATR is zero/non-finite, or the input bars have time gaps.
"""
from __future__ import annotations

from bisect import bisect_right
from math import isfinite
from statistics import fmean

from btc_perpetual_regime import adx, ema

H1_MS = 3_600_000
M15_MS = 900_000
M5_MS = 300_000

DEFAULT_THRESHOLDS = {'bear_spread_atr': 0.25, 'adx14': 25.0}
DEFAULT_PERIODS = {'ema_fast': 20, 'ema_slow': 50, 'atr': 14, 'adx': 14, 'h1_lookback': 80}


def atr(candles: list[dict], period: int = 14) -> float:
    """Same true-range mean as perp_research_engine._atr, kept here independent."""
    if len(candles) < period + 1:
        return 0.0
    values = []
    for prev, cur in zip(candles[-period - 1:-1], candles[-period:]):
        values.append(max(cur['high'] - cur['low'], abs(cur['high'] - prev['close']),
                          abs(cur['low'] - prev['close'])))
    return fmean(values)


def _contiguous(candles: list[dict], step_ms: int) -> bool:
    return all(b['open_time'] - a['open_time'] == step_ms for a, b in zip(candles, candles[1:]))


def _valid(candles: list[dict]) -> bool:
    for candle in candles:
        if not all(isfinite(float(candle[key])) for key in ('high', 'low', 'close')):
            return False
        if candle['high'] < candle['low']:
            return False
    return True


def short_confirmation(h1_candles: list[dict], m15_candles: list[dict], decision_ms: int,
                       *, thresholds: dict | None = None, periods: dict | None = None) -> dict:
    """Compute the frozen G1 confirmation using only fully closed bars.

    ``decision_ms`` is the signal M5 bar close (signal open + M5_MS). A H1 bar
    is usable only when open_time + H1_MS <= decision_ms; a M15 bar only when
    open_time + M15_MS <= decision_ms. A bar that is still forming can never
    enter the calculation, even if a later close would change the verdict.

    Returns a snapshot dict with label PASS / REJECT / UNKNOWN, all indicator
    values, the exact bar timestamps used, and the decision reason.
    """
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    pe = {**DEFAULT_PERIODS, **(periods or {})}
    decision_ms = int(decision_ms)
    empty = {
        'label': 'UNKNOWN', 'reason': '', 'decision_ms': decision_ms,
        'h1_bar_open_ms': None, 'h1_bar_close_ms': None,
        'm15_bar_open_ms': None, 'm15_bar_close_ms': None,
        'ema20_h1': None, 'ema50_h1': None, 'atr14_m15': None, 'adx14_m15': None,
        'bear_spread_atr': None, 'h1_bars_used': 0, 'm15_bars_used': 0,
    }

    def unknown(reason: str, **extra) -> dict:
        out = {**empty, 'reason': reason}
        out.update(extra)
        return out

    h1_times = [int(c['open_time']) for c in h1_candles]
    m15_times = [int(c['open_time']) for c in m15_candles]
    n1 = bisect_right(h1_times, decision_ms - H1_MS)
    n15 = bisect_right(m15_times, decision_ms - M15_MS)
    if n1 < max(pe['ema_slow'], pe['h1_lookback']) or n15 < max(pe['atr'] + 1, 2 * pe['adx'] + 1):
        return unknown('insufficient_closed_history', h1_bars_used=n1, m15_bars_used=n15)

    h1_used = h1_candles[max(0, n1 - pe['h1_lookback']):n1]
    m15_used = m15_candles[max(0, n15 - 80):n15]
    if not _contiguous(h1_used, H1_MS) or not _contiguous(m15_used, M15_MS):
        return unknown('bar_time_gap', h1_bars_used=len(h1_used), m15_bars_used=len(m15_used))
    if not _valid(h1_used) or not _valid(m15_used):
        return unknown('invalid_bar_price', h1_bars_used=len(h1_used), m15_bars_used=len(m15_used))

    closes = [c['close'] for c in h1_used]
    ema_fast = ema(closes, pe['ema_fast'])[-1]
    ema_slow = ema(closes, pe['ema_slow'])[-1]
    a = atr(m15_used, pe['atr'])
    d = adx(m15_used[-2 * pe['adx'] - 1:], pe['adx'])
    if a <= 0 or not isfinite(a) or not isfinite(d) or not isfinite(ema_fast) or not isfinite(ema_slow):
        return unknown('indicator_non_finite_or_zero_atr')

    spread = (ema_slow - ema_fast) / a
    passed = spread >= th['bear_spread_atr'] and d >= th['adx14']
    return {
        'label': 'PASS' if passed else 'REJECT',
        'reason': 'trend_confirmed' if passed else 'weak_or_no_bear_trend',
        'decision_ms': decision_ms,
        'h1_bar_open_ms': int(h1_used[-1]['open_time']),
        'h1_bar_close_ms': int(h1_used[-1]['open_time']) + H1_MS,
        'm15_bar_open_ms': int(m15_used[-1]['open_time']),
        'm15_bar_close_ms': int(m15_used[-1]['open_time']) + M15_MS,
        'ema20_h1': ema_fast, 'ema50_h1': ema_slow,
        'atr14_m15': a, 'adx14_m15': d,
        'bear_spread_atr': spread,
        'h1_bars_used': len(h1_used), 'm15_bars_used': len(m15_used),
    }


def is_short(signal: dict) -> bool:
    return signal.get('signal') == 'SELL_SIGNAL'


def apply_g1(signals: dict, h1_candles: list[dict], m15_candles: list[dict],
             *, thresholds: dict | None = None, periods: dict | None = None) -> tuple[dict, list[dict], dict]:
    """Apply G1 to SHORT candidates only. LONG signals are returned untouched.

    ``signals`` is keyed by the signal M5 bar open time (same convention as
    perp_research_engine.signals_fast). Decision time is that bar's close.
    Returns (accepted_signals, per_signal_log, counts-by-reason).
    """
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    accepted: dict = {}
    log: list[dict] = []
    counts: dict[str, int] = {}
    meta_fields = ('label', 'reason', 'decision_ms', 'h1_bar_open_ms', 'h1_bar_close_ms',
                   'm15_bar_open_ms', 'm15_bar_close_ms', 'ema20_h1', 'ema50_h1', 'atr14_m15',
                   'adx14_m15', 'bear_spread_atr', 'h1_bars_used', 'm15_bars_used')
    for stamp in sorted(signals):
        stamp = int(stamp)
        signal = dict(signals[stamp])
        if not is_short(signal):
            signal['g1_label'] = 'N/A'
            signal['g1_reason'] = 'long_unaffected'
            accepted[stamp] = signal
            counts['long_unchanged'] = counts.get('long_unchanged', 0) + 1
            continue
        snap = short_confirmation(h1_candles, m15_candles, stamp + M5_MS,
                                  thresholds=th, periods=periods)
        signal.update({f'g1_{key}': snap[key] for key in meta_fields})
        row = {'signal_id': stamp, 'direction': 'SHORT', **snap}
        if snap['label'] == 'PASS':
            accepted[stamp] = signal
            counts['short_pass'] = counts.get('short_pass', 0) + 1
        else:
            counts[snap['reason'] or snap['label']] = counts.get(snap['reason'] or snap['label'], 0) + 1
        log.append(row)
    return accepted, log, counts
