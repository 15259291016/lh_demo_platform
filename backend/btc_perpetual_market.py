"""Closed USD-M candle validation shared by the strategies and advisor."""

INTERVAL_MS = {
    '1m': 60_000, '5m': 300_000, '15m': 900_000,
    '1h': 3_600_000, '4h': 14_400_000, '1d': 86_400_000,
}


def closed_candles(client, symbol, interval, bars, now_ms):
    rows = client.futures_klines(symbol=symbol, interval=interval, limit=bars + 1)
    closed = [row for row in rows if int(row[6]) < now_ms][-bars:]
    if len(closed) < bars:
        raise ValueError(f'insufficient closed {interval} candles')
    return [
        {'open_time': int(row[0]), 'open': float(row[1]), 'high': float(row[2]),
         'low': float(row[3]), 'close': float(row[4]), 'volume': float(row[5])}
        for row in closed
    ]


def checked_candles(client, symbol, interval, bars, now_ms):
    period = INTERVAL_MS[interval]
    candles = closed_candles(client, symbol, interval, bars, now_ms)
    if any(b['open_time'] - a['open_time'] != period for a, b in zip(candles, candles[1:])):
        raise ValueError('missing or unordered futures candles')
    if candles[-1]['open_time'] + period != now_ms // period * period:
        raise ValueError('stale futures candles')
    return candles
