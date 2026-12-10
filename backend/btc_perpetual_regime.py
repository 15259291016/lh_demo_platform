"""Shared BTC perpetual regime and Bollinger mean-reversion signal calculations."""
from math import isfinite
from statistics import fmean, pstdev


def ema(values, period):
    result = [values[0]]
    alpha = 2 / (period + 1)
    for value in values[1:]:
        result.append(alpha * value + (1 - alpha) * result[-1])
    return result


def _ranges(candles):
    return [max(b['high'] - b['low'], abs(b['high'] - a['close']),
                abs(b['low'] - a['close'])) for a, b in zip(candles, candles[1:])]


def adx(candles, period=14):
    if len(candles) < 2 * period + 1:
        raise ValueError('insufficient ADX history')
    tr = _ranges(candles)
    movement = [(b['high'] - a['high'], a['low'] - b['low']) for a, b in zip(candles, candles[1:])]
    plus = [up if up > down and up > 0 else 0.0 for up, down in movement]
    minus = [down if down > up and down > 0 else 0.0 for up, down in movement]
    def smooth(values):
        result = [fmean(values[:period])]
        for value in values[period:]:
            result.append((result[-1] * (period - 1) + value) / period)
        return result
    dx = [100 * abs(p - m) / (p + m) if t > 0 and p + m > 0 else 0.0
          for t, p, m in zip(smooth(tr), smooth(plus), smooth(minus))]
    return smooth(dx)[-1]


def market_regime(candles):
    """Use exactly the latest 80 closed M15 candles in both strategy processes."""
    candles = candles[-80:]
    if len(candles) < 80:
        raise ValueError('insufficient M15 regime history')
    if any(not all(isfinite(c[key]) and c[key] > 0 for key in ('high', 'low', 'close')) for c in candles):
        raise ValueError('invalid M15 price')
    strength = adx(candles)
    volatility = fmean(_ranges(candles)[-14:])
    averages = ema([c['close'] for c in candles], 50)
    slope = abs(averages[-1] - averages[-5]) / volatility if volatility else 0.0
    state = 'UNKNOWN'
    if volatility > 0 and strength < 20 and slope < 0.5:
        state = 'RANGE'
    elif volatility > 0 and strength >= 25 and slope >= 0.5:
        state = 'TREND'
    return {'regime': state, 'adx': strength, 'ema_slope_atr': slope}


def rsi(values, period=14):
    changes = [b - a for a, b in zip(values[-period-1:-1], values[-period:])]
    gains = sum(max(d, 0) for d in changes)
    losses = sum(max(-d, 0) for d in changes)
    return 100 - 100 / (1 + gains / losses) if losses else (100 if gains else 50)


def bollinger(values):
    values = values[-20:]
    mid = fmean(values)
    width = 2 * pstdev(values)
    return mid - width, mid, mid + width


def range_signal(candles, regime):
    if regime['regime'] != 'RANGE':
        return {'signal': 'HOLD', 'action': 'NO_ORDER', 'reason': 'regime_filter', **regime}
    if len(candles) < 21:
        raise ValueError('insufficient M5 range history')
    if any(not all(isfinite(c[key]) and c[key] > 0 for key in ('high', 'low', 'close')) for c in candles):
        raise ValueError('invalid M5 price')
    closes = [c['close'] for c in candles]
    lower_prev, _, upper_prev = bollinger(closes[:-1])
    lower, middle, upper = bollinger(closes)
    prev_rsi, current_rsi = rsi(closes[:-1]), rsi(closes)
    volatility = fmean(_ranges(candles)[-14:])
    direction = 0
    if closes[-2] < lower_prev and lower <= closes[-1] < middle and prev_rsi < 35 <= current_rsi:
        direction = 1
    elif closes[-2] > upper_prev and middle < closes[-1] <= upper and prev_rsi > 65 >= current_rsi:
        direction = -1
    result = {'signal': 'HOLD', 'action': 'NO_ORDER', 'reason': 'no_band_reentry',
              'rsi': current_rsi, 'previous_rsi': prev_rsi, 'middle': middle, **regime}
    if not direction or volatility <= 0:
        return result
    stop = min(c['low'] for c in candles[-2:]) - 0.3 * volatility if direction > 0 else max(c['high'] for c in candles[-2:]) + 0.3 * volatility
    return {**result, 'signal': 'BUY_SIGNAL' if direction > 0 else 'SELL_SIGNAL',
            'reason': 'bollinger_rsi_reentry', 'entry_reference': closes[-1],
            'stop_reference': stop, 'target_reference': middle, 'max_bars': 6}


def range_entry(signal, next_open, cfg):
    """Evaluate a simulated fill, including assumed fees and adverse slippage."""
    direction = 1 if signal['signal'] == 'BUY_SIGNAL' else -1
    entry = next_open * (1 + direction * cfg.slippage_rate)
    target, stop = signal['target_reference'], signal['stop_reference']
    reward = direction * (target - entry)
    risk = direction * (entry - stop)
    target_cost = cfg.fee_rate * (entry + target) + cfg.slippage_rate * target
    stop_cost = cfg.fee_rate * (entry + stop) + cfg.slippage_rate * stop
    if reward <= 0 or risk <= 0 or reward - target_cost < 1.2 * (risk + stop_cost):
        return None
    return entry
