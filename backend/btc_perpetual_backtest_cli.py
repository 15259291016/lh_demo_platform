"""Compare BTC perpetual signal strategies using a historical USD-M replay."""
import argparse
import importlib.util
import json
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from time import time

from binance.client import Client
from btc_perpetual_backtest import replay
from btc_perpetual_regime import market_regime, range_signal
from btc_perpetual_fast import filter_fast_signal
from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
from strategy_management.binance_btc_range_config import BinanceBtcRangeConfig

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('btc_perpetual_signals', ROOT / 'strategies/binance/btc_perpetual/main.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

PERIODS = {'5m': 300_000, '15m': 900_000, '1h': 3_600_000}


def download(client, interval, start, end):
    step = PERIODS[interval]
    cursor = start
    rows = []
    while cursor < end:
        batch = client.futures_klines(symbol='BTCUSDT', interval=interval, startTime=cursor, endTime=end - 1, limit=1000)
        if not batch:
            raise ValueError('missing historical candles')
        for row in batch:
            if int(row[0]) != cursor or int(row[6]) != cursor + step - 1:
                raise ValueError('non-contiguous historical candles')
            rows.append(row)
            cursor += step
    if cursor != end:
        raise ValueError('unexpected end of candle history')
    return module.logic.parse_klines(rows)


def generate_signals(history, start, end, fast_cfg, range_cfg, *, optimized=False, entry_confirmation='breakout'):
    timestamps = {name: [c['open_time'] for c in rows] for name, rows in history.items()}
    signals = {}
    for candle in history['5m']:
        stamp = candle['open_time']
        if not start <= stamp < end:
            continue
        decision_at = stamp + PERIODS['5m']
        windows = {}
        for name, rows in history.items():
            count = bisect_right(timestamps[name], decision_at - PERIODS[name])
            windows[name] = rows[max(0, count - fast_cfg.bars):count]
        regime = market_regime(windows['15m'])
        if regime['regime'] == 'RANGE':
            strategy = 'btc_range'
            signal = range_signal(windows['5m'], regime)
        elif regime['regime'] == 'TREND':
            strategy = 'btc_perpetual'
            signal = module.logic.evaluate_signal(windows['5m'], windows['15m'], windows['1h'], fast_cfg)
            if optimized:
                signal = filter_fast_signal(signal, windows['5m'], fast_cfg,
                                            entry_confirmation=entry_confirmation)
        else:
            continue
        if signal['signal'] in ('BUY_SIGNAL', 'SELL_SIGNAL'):
            signals[stamp] = {**signal, 'strategy': strategy}
    return signals


def day(value):
    return int(datetime.strptime(value, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)


def load_history(client, start, end, fast_cfg):
    history = {name: download(client, name, start - fast_cfg.bars * step, end)
               for name, step in PERIODS.items()}
    funding = client.futures_funding_rate(symbol='BTCUSDT', startTime=start, endTime=end - 1, limit=1000)
    if len(funding) >= 1000:
        raise ValueError('funding data truncated')
    funding = [{'time': int(row['fundingTime']), 'rate': float(row['fundingRate']),
                'mark_price': float(row['markPrice'])} for row in funding]
    if not funding:
        raise ValueError('funding history unavailable')
    # Exchange funding records can carry a small millisecond offset from
    # the scheduled funding boundary. Reject materially different timestamps.
    for row in funding:
        aligned = round(row['time'] / PERIODS['5m']) * PERIODS['5m']
        if abs(aligned - row['time']) > 5000:
            raise ValueError('funding timestamp is not aligned to replay bars')
        row['time'] = aligned
    return history, funding


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--baseline', action='store_true', help='replay the previous TP1 strategy')
    parser.add_argument('--entry-confirmation', choices=('kdj', 'breakout', 'none'), default='kdj')
    parser.add_argument('--initial-balance', type=float, default=500, help='starting equity in USDT')
    parser.add_argument('--leverage', type=float, default=1, help='simulated exposure multiplier')
    args = parser.parse_args()
    start, end = day(args.start), day(args.end)
    if not start < end <= int(time() * 1000) or end - start > 31 * 86400000:
        raise ValueError('choose a completed UTC date range of at most 31 days')
    cfg = BinanceBtcRangeConfig(mode='mainnet')
    fast_cfg = BinanceBtcPerpetualConfig(mode='mainnet')
    client = Client(api_key=None, api_secret=None, ping=False, requests_params={'timeout': 10})
    history, funding = load_history(client, start, end, fast_cfg)
    signals = generate_signals(history, start, end, fast_cfg, cfg, optimized=not args.baseline,
                               entry_confirmation=args.entry_confirmation)
    candles = [row for row in history['5m'] if start <= row['open_time'] < end]
    report = {'start_utc': args.start, 'end_utc_exclusive': args.end,
              'entry_confirmation': 'baseline' if args.baseline else args.entry_confirmation,
              'fee_rate': cfg.fee_rate, 'slippage_rate': cfg.slippage_rate,
              'funding_events': len(funding), 'strategies': {}}
    for name in ('btc_perpetual', 'btc_range', 'combined'):
        result = replay(candles, signals, funding, cfg, strategy=None if name == 'combined' else name,
                        initial_balance=args.initial_balance, leverage=args.leverage)
        report['strategies'][name] = {k: v for k, v in result.items() if k != 'trades'}
        report['strategies'][name]['signals'] = sum(name == 'combined' or s['strategy'] == name for s in signals.values())
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
