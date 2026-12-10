"""Ten-minute USD-M direction research: rolling fit and shadow decisions only."""
import time
from math import log, sqrt

import numpy as np

from event_research import Candle, LOOKBACK, MINUTE_MS, fit_logistic, predict, samples


def features(candles):
    rows = list(candles)
    if len(rows) < LOOKBACK + 1:
        raise ValueError('insufficient closed candles')
    rows = rows[-(LOOKBACK + 1):]
    if any(b.open_time - a.open_time != MINUTE_MS for a, b in zip(rows, rows[1:])):
        raise ValueError('missing or unordered candles')
    if any(not np.isfinite(c.close) or c.close <= 0 or not np.isfinite(c.volume) or c.volume < 0 for c in rows):
        raise ValueError('invalid candle')
    now = rows[-1].close
    returns = [log(rows[j].close / rows[j - 1].close) for j in range(11, 21)]
    avg_volume = sum(c.volume for c in rows[-20:]) / 20
    return [log(now / rows[-1-k].close) for k in (1, 3, 5, 10)] + [
        sqrt(sum(r*r for r in returns) / len(returns)), rows[-1].volume / avg_volume if avg_volume else 0.0]


def decision(candles, threshold=0.60, now_ms=None):
    """Fit on fully observed historical outcomes and emit an uncalibrated shadow signal."""
    if not 0.5 < threshold < 1:
        raise ValueError('invalid threshold')
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    rows = list(candles)
    if not rows or rows[-1].open_time + MINUTE_MS > now_ms or now_ms - (rows[-1].open_time + MINUTE_MS) > 120_000:
        raise ValueError('latest candle is unfinished or stale')
    x, y, _ = samples(rows)
    model = fit_logistic(x, y)
    probability = float(predict(model, np.asarray([features(rows)]))[0])
    direction = 'UP' if probability >= threshold else 'DOWN' if probability <= 1 - threshold else 'HOLD'
    return {'candle_open': rows[-1].open_time, 'up_probability_uncalibrated': probability,
            'direction': direction, 'samples': len(y), 'action': 'SHADOW_ONLY',
            'threshold_up': threshold, 'threshold_down': 1 - threshold}


def fetch_decision(client, symbol, threshold=0.60, now_ms=None):
    if symbol not in ('BTCUSDT', 'ETHUSDT'):
        raise ValueError('unsupported symbol')
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    raw = client.futures_klines(symbol=symbol, interval='1m', limit=1000)
    rows = [Candle(int(row[0]), float(row[4]), float(row[5])) for row in raw if int(row[0]) + MINUTE_MS <= now_ms]
    return decision(rows, threshold, now_ms)


def handle_signal(risk, symbol, result, last):
    """Record a candle only after a definitive outcome; errors can be retried.

    HOLD 不进风控，但仍需写一条最终决策，否则近 60 分钟观望数会缺失。
    """
    candle = result['candle_open']
    if last.get(symbol) == candle:
        return None
    if result['direction'] == 'HOLD':
        risk.record_hold(symbol, candle, result)
        outcome = {'status': 'hold'}
    else:
        # 位置传参：兼容只有 open_signal(*args) 的简化风险桩。
        outcome = risk.open_signal(symbol, result['direction'], candle, result)
    last[symbol] = candle
    return outcome
