"""BN-PERP-01 official historical package download, freeze and validation.

The module only reads public Binance historical packages from data.binance.vision.
It never touches exchange accounts, keys, live orders or running ledgers.
"""
from __future__ import annotations

import csv
import hashlib
from bisect import bisect_right
import json
import math
import os
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import quantiles
from urllib.request import Request, urlopen

BAR_MS = 300_000
BASE_URL = 'https://data.binance.vision/data/futures/um/monthly'
KINDS = {
    'trades': ('klines/BTCUSDT/5m', 'BTCUSDT-5m-{month}.zip'),
    'marks': ('markPriceKlines/BTCUSDT/5m', 'BTCUSDT-5m-{month}.zip'),
    'funding': ('fundingRate/BTCUSDT', 'BTCUSDT-fundingRate-{month}.zip'),
}
RESEARCH_START = '2025-06-01'
RESEARCH_END = '2026-12-01'          # exclusive
WARMUP_START = '2025-05-01'          # 30 complete UTC days for volatility percentile
VERSION = 'bn-perp-01-data-v2'  # F02: funding mark price uses a bar closed at/before settlement


def month_iter(start: str, end_exclusive: str):
    current = datetime.strptime(start, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    stop = datetime.strptime(end_exclusive, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    while current < stop:
        yield current.strftime('%Y-%m')
        current = (current.replace(day=1) + timedelta(days=32)).replace(day=1)


def utc_ms(value: str) -> int:
    return int(datetime.strptime(value, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)


def source_url(kind: str, month: str) -> str:
    folder, template = KINDS[kind]
    return f'{BASE_URL}/{folder}/{template.format(month=month)}'


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, target: Path, *, timeout: int = 30) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True)
    request = Request(url, headers={'User-Agent': 'lh-demo-platform/BN-PERP-01 research'})
    with urlopen(request, timeout=timeout) as response, target.open('wb') as handle:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            handle.write(chunk)
    return {'source_url': url, 'path': str(target), 'sha256': sha256(target), 'bytes': target.stat().st_size}


def download_month(kind: str, month: str, raw_dir: Path, *, timeout: int = 30) -> dict:
    raw_dir.mkdir(parents=True, exist_ok=True)
    url = source_url(kind, month)
    target = raw_dir / kind / Path(url).name
    record = _download(url, target, timeout=timeout)
    return {'kind': kind, 'month': month, **record}


def previous_month(day_or_month: str) -> str:
    current = datetime.strptime(day_or_month[:7], '%Y-%m').replace(tzinfo=timezone.utc)
    prior = (current.replace(day=1) - timedelta(days=1)).replace(day=1)
    return prior.strftime('%Y-%m')


def daily_source_url(kind: str, day: str) -> str:
    folder, template = KINDS[kind]
    return f'{BASE_URL.replace("/monthly", "/daily")}/{folder}/{template.format(month=day)}'


def download_daily(kind: str, day: str, raw_dir: Path, *, timeout: int = 30) -> dict:
    url = daily_source_url(kind, day)
    target = raw_dir / f'{kind}_daily' / Path(url).name
    record = _download(url, target, timeout=timeout)
    return {'kind': f'{kind}_daily', 'day': day, **record}


def _csv_rows(archive: Path):
    with zipfile.ZipFile(archive) as bundle:
        names = [n for n in bundle.namelist() if n.lower().endswith('.csv')]
        if len(names) != 1:
            raise ValueError(f'expected one CSV in {archive}, found {names}')
        with bundle.open(names[0]) as handle:
            text = handle.read().decode('utf-8-sig').splitlines()
        reader = csv.DictReader(text)
        if not reader.fieldnames:
            raise ValueError(f'empty CSV in {archive}')
        return reader.fieldnames, list(reader)


def _num(value: str) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f'non-finite value: {value}')
    return value


def parse_month(kind: str, archive: Path, month: str) -> tuple[list[dict], int]:
    fields, rows = _csv_rows(archive)
    out: list[dict] = []
    if kind in ('trades', 'marks'):
        required = {'open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time'}
        if not required.issubset(fields):
            raise ValueError(f'{kind} missing fields: {sorted(required - set(fields))}')
        for row in rows:
            open_time = int(row['open_time'])
            high, low = _num(row['high']), _num(row['low'])
            out.append({'open_time': open_time, 'open': _num(row['open']), 'high': high,
                        'low': low, 'close': _num(row['close']), 'volume': _num(row['volume']),
                        'close_time': int(row['close_time'])})
    elif kind == 'funding':
        required = {'calc_time', 'funding_interval_hours', 'last_funding_rate'}
        if not required.issubset(fields):
            raise ValueError(f'funding missing fields: {sorted(required - set(fields))}')
        for row in rows:
            calc_time = int(row['calc_time'])
            aligned = round(calc_time / BAR_MS) * BAR_MS
            if abs(aligned - calc_time) > 5000:
                raise ValueError(f'funding timestamp not aligned to M5: {calc_time}')
            out.append({'time': aligned, 'calc_time': calc_time,
                        'interval_hours': int(float(row['funding_interval_hours'])),
                        'rate': _num(row['last_funding_rate'])})
    else:
        raise ValueError(f'unknown kind: {kind}')
    return out, len(rows)


def _dedupe(rows: list[dict], key: str) -> tuple[list[dict], int]:
    values: dict[int, dict] = {}
    duplicates = 0
    for row in rows:
        stamp = int(row[key])
        if stamp in values:
            duplicates += 1
            if values[stamp] != row:
                raise ValueError(f'conflicting duplicate row at {stamp}')
            continue
        values[stamp] = row
    return [values[k] for k in sorted(values)], duplicates


def _gaps(rows: list[dict], start: int, end: int, period: int = BAR_MS) -> list[dict]:
    by_time = {int(row.get('open_time', row.get('time'))) for row in rows}
    gaps = []
    stamp = start
    while stamp < end:
        if stamp not in by_time:
            first = stamp
            while stamp < end and stamp not in by_time:
                stamp += period
            gaps.append({'from_ms': first, 'to_ms': stamp, 'bars': (stamp - first) // period})
        else:
            stamp += period
    return gaps


def _missing_days(rows: list[dict], start: int, end: int) -> list[str]:
    seen = {int(row['open_time']) for row in rows}
    days = []
    day = datetime.fromtimestamp(start / 1000, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    while int(day.timestamp() * 1000) < end:
        day_start = int(day.timestamp() * 1000)
        day_end = min(day_start + 86_400_000, end)
        if not any(day_start <= stamp < day_end for stamp in seen):
            days.append(day.strftime('%Y-%m-%d'))
        day += timedelta(days=1)
    return days


def aggregate(rows: list[dict], minutes: int) -> list[dict]:
    step = minutes * 60_000
    buckets: dict[int, list[dict]] = {}
    for row in rows:
        stamp = int(row['open_time']) // step * step
        buckets.setdefault(stamp, []).append(row)
    out = []
    for stamp in sorted(buckets):
        group = buckets[stamp]
        expected = step // BAR_MS
        if len(group) != expected:
            raise ValueError(f'incomplete {minutes}m bucket at {stamp}: {len(group)}/{expected}')
        out.append({'open_time': stamp, 'open': group[0]['open'],
                    'high': max(x['high'] for x in group), 'low': min(x['low'] for x in group),
                    'close': group[-1]['close'], 'volume': sum(x['volume'] for x in group),
                    'close_time': stamp + step - 1})
    return out


def _write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def freeze(start: str = RESEARCH_START, end: str = RESEARCH_END,
           warmup: str = WARMUP_START, *, raw_dir: Path, out_dir: Path,
           redownload: bool = False) -> dict:
    """Download, normalize and freeze the official packages into local CSV files."""
    if not (warmup < start < end):
        raise ValueError('require warmup < start < end')
    out_dir.mkdir(parents=True, exist_ok=True)
    months = list(month_iter(warmup, end))
    downloads, parsed = [], {kind: [] for kind in KINDS}
    raw_counts = Counter()
    for month in months:
        for kind in KINDS:
            target = raw_dir / kind / Path(source_url(kind, month)).name
            if redownload or not target.exists():
                downloads.append(download_month(kind, month, raw_dir))
            else:
                downloads.append({'kind': kind, 'month': month, 'source_url': source_url(kind, month),
                                  'path': str(target), 'sha256': sha256(target),
                                  'bytes': target.stat().st_size})
            rows, raw_count = parse_month(kind, target, month)
            parsed[kind].extend(rows)
            raw_counts[kind] += raw_count

    range_start, range_end = utc_ms(warmup), utc_ms(end)
    monthly_gaps = {
        'trades': _gaps(parsed['trades'], range_start, range_end),
        'marks': _gaps(parsed['marks'], range_start, range_end),
        'funding': _gaps(parsed['funding'], range_start, range_end, 8 * 3_600_000),
    }
    patches = []
    for kind in ('trades', 'marks'):
        for day in _missing_days(parsed[kind], range_start, range_end):
            record = download_daily(kind, day, raw_dir)
            target = Path(record['path'])
            rows, raw_count = parse_month(kind, target, day)
            day_start = utc_ms(day)
            parsed[kind].extend([row for row in rows if day_start <= row['open_time'] < day_start + 86_400_000])
            raw_counts[kind] += raw_count
            patches.append({**record, 'gap_day': day})

    trades, trade_dupes = _dedupe(parsed['trades'], 'open_time')
    marks, mark_dupes = _dedupe(parsed['marks'], 'open_time')
    funding, funding_dupes = _dedupe(parsed['funding'], 'time')
    expected_bars = (range_end - range_start) // BAR_MS
    trade_gaps = _gaps(trades, range_start, range_end)
    mark_gaps = _gaps(marks, range_start, range_end)
    if len(trades) != expected_bars or len(marks) != expected_bars:
        raise ValueError(f'incomplete frozen candles: trades={len(trades)} marks={len(marks)} expected={expected_bars}')
    if trade_gaps or mark_gaps:
        raise ValueError(f'frozen candle gaps: trades={trade_gaps[:3]} marks={mark_gaps[:3]}')

    # F02: the proxy mark must be *closed and therefore observable* at the funding
    # settlement instant. Select the latest M5 bar whose actual close_time <= stamp.
    # The first funding stamp needs one bar before the warmup window, so download the
    # preceding month from the same official source as an anchor-only warmup.
    anchor_month = previous_month(warmup)
    anchor_target = raw_dir / 'marks' / Path(source_url('marks', anchor_month)).name
    if redownload or not anchor_target.exists():
        anchor_download = download_month('marks', anchor_month, raw_dir)
    else:
        anchor_download = {'kind': 'marks', 'month': anchor_month,
                           'source_url': source_url('marks', anchor_month), 'path': str(anchor_target),
                           'sha256': sha256(anchor_target), 'bytes': anchor_target.stat().st_size}
    anchor_rows, _ = parse_month('marks', anchor_target, anchor_month)
    anchor_series = _dedupe(anchor_rows + marks, 'open_time')[0]
    anchor_times = [int(row['open_time']) for row in anchor_series]
    anchor_close_times = [int(row['close_time']) for row in anchor_series]
    anchors = []
    for row in funding:
        stamp = int(row['time'])
        index = bisect_right(anchor_close_times, stamp) - 1
        if index < 0:
            raise ValueError(f'no closed mark price at funding time {stamp}')
        anchor = anchor_times[index]
        mark = _num(anchor_series[index]['close'])
        anchor_close = anchor_close_times[index]
        if anchor_close > stamp:
            raise ValueError(f'anchor close {anchor_close} later than funding {stamp}')
        anchors.append({'time': stamp, 'calc_time': row['calc_time'], 'interval_hours': row['interval_hours'],
                        'rate': row['rate'], 'mark_price': mark, 'mark_anchor_ms': anchor,
                        'mark_anchor_close_ms': anchor_close, 'anchor_lag_ms': stamp - anchor_close})

    _write_csv(out_dir / 'candles_5m.csv',
               ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time'], trades)
    _write_csv(out_dir / 'mark_5m.csv',
               ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time'], marks)
    _write_csv(out_dir / 'funding.csv',
               ['time', 'calc_time', 'interval_hours', 'rate', 'mark_price', 'mark_anchor_ms',
                'mark_anchor_close_ms', 'anchor_lag_ms'], anchors)
    _write_csv(out_dir / 'candles_15m.csv',
               ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time'], aggregate(trades, 15))
    _write_csv(out_dir / 'candles_1h.csv',
               ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time'], aggregate(trades, 60))

    manifest = {
        'schema_version': VERSION,
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'instrument': 'BTCUSDT USD-M perpetual',
        'source': 'Binance official historical data packages at data.binance.vision',
        'coverage': {'warmup_start': warmup, 'research_start': start, 'research_end_exclusive': end,
                     'warmup_bars': (utc_ms(start) - range_start) // BAR_MS,
                     'research_bars': (range_end - utc_ms(start)) // BAR_MS},
        'packages': downloads,
        'daily_gap_patches': patches,
        'monthly_gaps_before_patch': monthly_gaps,
        'rows': {'raw': dict(raw_counts), 'frozen': {'trades_5m': len(trades), 'marks_5m': len(marks),
                                                    'funding': len(anchors), 'candles_15m': len(aggregate(trades, 15)),
                                                    'candles_1h': len(aggregate(trades, 60))}},
        'duplicates_removed': {'trades': trade_dupes, 'marks': mark_dupes, 'funding': funding_dupes},
        'gaps': {'trades': trade_gaps, 'marks': mark_gaps},
        'funding_mark_price': {
            'available_in_archive': False,
            'method': 'F02: use the latest M5 mark-price bar whose actual close_time <= the aligned funding settlement timestamp (bar closed and observable at settlement). Original funding time and M5 alignment are preserved.',
            'error': 'The settlement mark itself is not in the funding archive, so the observable preceding bar close is a proxy. Cash impact = rate * (proxy - true mark) * quantity; it affects funding attribution and near-breakeven trade PnL, not price signals.',
            'anchor_month': anchor_month,
            'anchor_warmup_package': anchor_download,
            'max_anchor_lag_ms': max((int(row['anchor_lag_ms']) for row in anchors), default=0),
            'all_anchors_closed_at_settlement': all(int(row['anchor_lag_ms']) >= 0 for row in anchors),
        },
        'files': {name: {'sha256': sha256(out_dir / name), 'bytes': (out_dir / name).stat().st_size}
                  for name in ['candles_5m.csv', 'mark_5m.csv', 'funding.csv',
                               'candles_15m.csv', 'candles_1h.csv']},
        'rules': {'source': 'explicit research configuration', 'collected_date': end,
                  'note': 'exchangeInfo unreachable; see research config for quantity step, min quantity and min notional.'},
    }
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return manifest


def load_csv(path: Path) -> list[dict]:
    with path.open('r', encoding='utf-8', newline='') as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        for key, value in row.items():
            if key in ('open_time', 'close_time', 'time', 'calc_time', 'interval_hours', 'mark_anchor_ms',
                       'mark_anchor_close_ms', 'anchor_lag_ms'):
                row[key] = int(value)
            elif key != '':
                row[key] = float(value)
    return rows
