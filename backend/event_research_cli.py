"""Research an explicitly supplied BTCUSDT or ETHUSDT 1-minute candle CSV."""
import argparse
import csv
import json
from pathlib import Path

from event_research import Candle, backtest, evaluate, fit_logistic, predict, samples, temporal_split


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--symbol', required=True, choices=['BTCUSDT', 'ETHUSDT'])
    parser.add_argument('--csv', required=True, type=Path, help='CSV columns: open_time (UTC ms), close, volume')
    parser.add_argument('--threshold', type=float, default=0.60, help='research threshold, not an approved trading setting')
    args = parser.parse_args()
    with args.csv.open(encoding='utf-8-sig', newline='') as f:
        candles = [Candle(int(row['open_time']), float(row['close']), float(row['volume'])) for row in csv.DictReader(f)]
    x, y, timestamps = samples(candles)
    train, valid, test = temporal_split(timestamps)
    model = fit_logistic(x[train], y[train])
    result = {'symbol': args.symbol, 'price_source': 'user-provided candle close (verify USD-M futures provenance)',
              'warning': 'Futures candle proxy research only; no calibration, fees or execution slippage.',
              'samples': {'train': len(train), 'validation': len(valid), 'test': len(test)},
              'threshold': args.threshold,
              'validation': evaluate(predict(model, x[valid]), y[valid], args.threshold),
              'test': evaluate(predict(model, x[test]), y[test], args.threshold),
              'test_nonoverlap': backtest(predict(model, x[test]), y[test], timestamps[test], args.threshold)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
