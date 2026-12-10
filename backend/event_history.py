"""Download closed Binance USD-M perpetual futures candles for offline research."""
import argparse
import csv
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from event_contracts import EventContracts

MINUTE = 60_000


def download(symbol, start_ms, end_ms, client=None):
    if symbol not in ('BTCUSDT', 'ETHUSDT'):
        raise ValueError('only BTCUSDT and ETHUSDT are supported')
    if start_ms % MINUTE or end_ms % MINUTE or start_ms >= end_ms:
        raise ValueError('start and end must be minute-aligned and start before end')
    if end_ms > int(time.time() * 1000) // MINUTE * MINUTE:
        raise ValueError('end must exclude the current unfinished candle')
    client = client or EventContracts._client()
    cursor, rows = start_ms, []
    while cursor < end_ms:
        batch = client.futures_klines(symbol=symbol, interval='1m', startTime=cursor, endTime=end_ms - 1, limit=1000)
        if not batch:
            raise RuntimeError(f'missing candles starting at {cursor}')
        for row in batch:
            stamp = int(row[0])
            if stamp != cursor or stamp >= end_ms:
                raise RuntimeError(f'non-contiguous candles: expected {cursor}, got {stamp}')
            rows.append((stamp, row[4], row[5]))
            cursor += MINUTE
    return rows


def utc_date(value):
    return int(datetime.strptime(value, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--symbol', required=True, choices=('BTCUSDT', 'ETHUSDT'))
    parser.add_argument('--start', required=True, help='inclusive UTC date YYYY-MM-DD')
    parser.add_argument('--end', required=True, help='exclusive UTC date YYYY-MM-DD')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    rows = download(args.symbol, utc_date(args.start), utc_date(args.end))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Never silently replace an existing research dataset.
    with args.output.open('x', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['open_time', 'close', 'volume'])
        writer.writerows(rows)
    print(f'{args.symbol}: {len(rows)} closed candles saved to {os.fspath(args.output)}')


if __name__ == '__main__':
    main()
