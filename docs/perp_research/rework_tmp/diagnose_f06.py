"""One-off diagnostic for F06/F07/F08/F09 reproduction (second rework)."""
import json
import sys
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'strategies/binance'))
import perp_research_data as d
import perp_research_engine as eng
from btc_perpetual_regime import ema

DATA = ROOT / 'docs/perp_research/data'
candles = d.load_csv(DATA / 'candles_5m.csv')
m15 = d.load_csv(DATA / 'candles_15m.csv')
h1 = d.load_csv(DATA / 'candles_1h.csv')
cfg = json.loads((ROOT / 'docs/perp_research/research_config.json').read_text(encoding='utf-8'))
low = cfg['strategies']['lowfreq_trend']
start, end = d.utc_ms('2026-06-01'), d.utc_ms('2026-12-01')


def direction_at(m15_close, closed_only):
    times1h = [int(c['open_time']) for c in h1]
    n = bisect_right(times1h, m15_close - 3_600_000 if closed_only else m15_close - 1)
    fast = ema([c['close'] for c in h1], low['h1_fast'])
    slow = ema([c['close'] for c in h1], low['h1_slow'])
    return (1 if fast[n - 1] > slow[n - 1] and slow[n - 1] > slow[n - 5] else
            -1 if fast[n - 1] < slow[n - 1] and slow[n - 1] < slow[n - 5] else 0), n


target = int(datetime(2026, 6, 1, 1, 45, tzinfo=timezone.utc).timestamp() * 1000)
print('target close', eng.iso_ms(target))
for closed_only in (False, True):
    bias, n = direction_at(target, closed_only)
    print(' closed_only=', closed_only, 'bias=', bias, 'n1h=', n,
          'last_open=', eng.iso_ms(int(h1[n - 1]['open_time'])),
          'last_close=', eng.iso_ms(int(h1[n - 1]['open_time']) + 3_600_000))

# Whole-window signal counts and the target signal under the fixed engine.
signals = eng.signals_lowfreq(candles, m15, h1, start, end, **low)
print('fixed signals', len(signals))
for k in sorted(signals):
    if k < target + 2 * 3_600_000:
        s = signals[k]
        print(' signal', eng.iso_ms(k), s['signal'], 'h1_closed_through', eng.iso_ms(s['h1_closed_through_ms']),
              'max_bars', s['max_bars'])
