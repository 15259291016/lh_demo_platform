"""Entry confirmation for BTCUSDT perpetual fast-attack signals."""
from math import isfinite


def kdj(candles):
    """Return (K, D, J) for each closed bar with nine bars of history."""
    if any(not all(isfinite(c[key]) for key in ('high', 'low', 'close'))
           or not 0 < c['low'] <= c['close'] <= c['high'] for c in candles):
        raise ValueError('invalid KDJ candle')
    k = d = 50.0
    values = []
    for end in range(9, len(candles) + 1):
        window = candles[end - 9:end]
        high = max(c['high'] for c in window)
        low = min(c['low'] for c in window)
        rsv = 100 * (window[-1]['close'] - low) / (high - low) if high > low else 50
        k = (2 * k + rsv) / 3
        d = (2 * d + k) / 3
        values.append((k, d, 3 * k - 2 * d))
    return values


def filter_fast_signal(signal, candles, cfg, *, entry_confirmation='breakout'):
    """Require higher-timeframe agreement before evaluating the M5 entry."""
    if signal['signal'] not in ('BUY_SIGNAL', 'SELL_SIGNAL'):
        return signal
    direction = 1 if signal['signal'] == 'BUY_SIGNAL' else -1
    if signal['m15_bias'] != direction or signal['h1_bias'] != direction:
        return {**signal, 'signal': 'HOLD', 'reason': 'higher_timeframe_disagreement'}

    if entry_confirmation == 'breakout':
        prior = candles[-cfg.breakout_bars - 1:-1]
        boundary = max(c['high'] for c in prior) if direction > 0 else min(c['low'] for c in prior)
        if direction * (candles[-1]['close'] - boundary) <= 0:
            return {**signal, 'signal': 'HOLD', 'reason': 'no_fresh_breakout'}
    elif entry_confirmation == 'kdj':
        recent = kdj(candles)[-4:]
        if len(recent) < 4:
            return {**signal, 'signal': 'HOLD', 'reason': 'insufficient_kdj_history'}
        k, d, j = recent[-1]
        signal = {**signal, 'kdj_k': k, 'kdj_d': d, 'kdj_j': j}
        spread = [direction * (k - d) for k, d, _ in recent]
        # A fresh directional cross, still on the same side, with J confirming.
        if not (spread[-1] > 0 and min(spread[:-1]) <= 0
                and direction * (j - recent[-2][2]) > 0):
            return {**signal, 'signal': 'HOLD', 'reason': 'no_kdj_confirmation'}
        signal['reason'] = 'kdj_entry_confirmation'
    elif entry_confirmation != 'none':
        raise ValueError(f'unknown entry confirmation: {entry_confirmation}')

    # Target the existing third ATR reference and permit more time to reach it.
    return {**signal, 'target_reference': signal['tp3_reference'],
            'max_bars': cfg.max_hold_bars, 'min_reward_risk': cfg.minimum_reward_risk}
