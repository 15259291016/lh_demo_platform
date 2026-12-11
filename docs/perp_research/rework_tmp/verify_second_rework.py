"""Build F06-F09 regression evidence from the frozen data and both output sets."""
from __future__ import annotations

import csv
import json
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'strategies/binance'))
import perp_research_data as d
import perp_research_engine as eng
from btc_perpetual_regime import ema

DATA = ROOT / 'docs/perp_research/data'
NEW = ROOT / 'docs/perp_research/output'
OLD = ROOT / 'docs/perp_research/prev_round2'
CFG = json.loads((ROOT / 'docs/perp_research/research_config.json').read_text(encoding='utf-8'))
LOW = CFG['strategies']['lowfreq_trend']
BAR = d.BAR_MS


def read(path):
    with path.open(encoding='utf-8', newline='') as h:
        return list(csv.DictReader(h))


candles = d.load_csv(DATA / 'candles_5m.csv')
m15 = d.load_csv(DATA / 'candles_15m.csv')
h1 = d.load_csv(DATA / 'candles_1h.csv')
start, end = d.utc_ms('2026-06-01'), d.utc_ms('2026-12-01')
new_trades = read(NEW / 'trades.csv')
old_trades = read(OLD / 'trades.csv')
summary = json.loads((NEW / 'summary.json').read_text(encoding='utf-8'))

# ---------- F06: count breakout signals removed by closed-H1 direction ----------
times1h = [int(c['open_time']) for c in h1]
fast_series = ema([c['close'] for c in h1], LOW['h1_fast'])
slow_series = ema([c['close'] for c in h1], LOW['h1_slow'])


def h1_bias(m15_close, closed_only):
    n = bisect_right(times1h, m15_close - 3_600_000 if closed_only else m15_close - 1)
    if n < LOW['h1_slow'] + 4:
        return 0, n
    f, s, sp = fast_series[n - 1], slow_series[n - 1], slow_series[n - 5]
    return (1 if f > s and s > sp else -1 if f < s and s < sp else 0), n


old_direction_signals, new_direction_signals, removed = 0, 0, []
for j, bar in enumerate(m15):
    close = int(bar['open_time']) + 900_000
    if not start <= close <= end or j + 1 < LOW['breakout'] + 1:
        continue
    prior = m15[j + 1 - LOW['breakout'] - 1:j]
    high, low = max(x['high'] for x in prior), min(x['low'] for x in prior)
    break_dir = 1 if bar['close'] > high else -1 if bar['close'] < low else 0
    if not break_dir:
        continue
    old_bias, _ = h1_bias(close, False)
    new_bias, n = h1_bias(close, True)
    if old_bias == break_dir:
        old_direction_signals += 1
    if new_bias == break_dir:
        new_direction_signals += 1
    elif old_bias == break_dir:
        removed.append({'m15_close_utc': eng.iso_ms(close), 'direction': 'SELL' if break_dir < 0 else 'BUY',
                        'old_bias': old_bias, 'new_bias': new_bias,
                        'last_closed_h1': eng.iso_ms(times1h[n - 1] + 3_600_000)})

case_close_ms = int(datetime(2026, 6, 1, 1, 45, tzinfo=timezone.utc).timestamp() * 1000)
f06 = {
    'case_2026_06_01_01_45': {
        'm15_close_utc': '2026-06-01T01:45:00Z',
        'old_unclosed_h1_direction': h1_bias(case_close_ms, False)[0],
        'closed_h1_direction': h1_bias(case_close_ms, True)[0],
        'last_closed_h1_utc': eng.iso_ms(times1h[bisect_right(times1h, case_close_ms - 3_600_000) - 1] + 3_600_000),
        'signal_removed': None,  # filled from the engine signal map below
    },
    'holdout_breakout_direction_counts': {
        'old_unclosed_h1_direction_matches': old_direction_signals,
        'new_closed_h1_direction_matches': new_direction_signals,
        'removed_by_closed_h1': len(removed),
        'first_removed': removed[:3],
    },
}
# Anchor the case directly against the engine signal map.
sig_case = eng.signals_lowfreq(candles, m15, h1, start, d.utc_ms('2026-06-02'), **LOW)
case_key = d.utc_ms('2026-06-01') + 1_800_000 - BAR
f06['case_2026_06_01_01_45']['signal_removed'] = case_key not in sig_case

# ---------- F07: timeout duration ----------
def iso_to_ms(text):
    return int(datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp() * 1000)


def timeout_stats(rows, label):
    hits = [r for r in rows if r['strategy'] == 'lowfreq_trend' and r['scenario'] == 'base'
            and r['reason'] == 'timeout']
    hours = []
    for r in hits:
        end_ms = int(r['close_bar_end_ms']) if r.get('close_bar_end_ms') else iso_to_ms(r['close_time_utc']) + BAR
        fill_ms = int(r['fill_ms']) if r.get('fill_ms') else iso_to_ms(r['fill_time_utc'])
        hours.append((end_ms - fill_ms) / 3_600_000)
    return {'label': label, 'count': len(hits), 'min_hours': min(hours) if hours else None,
            'max_hours': max(hours) if hours else None,
            'all_24h': all(abs(h - 24.0) < 1e-9 for h in hours),
            'under_24h': sum(1 for h in hours if h < 24.0 - 1e-9)}

f07 = {'old_candidate': timeout_stats(old_trades, 'old 48 M5 bars = 4h'),
       'new_candidate': timeout_stats(new_trades, 'new max_hold_hours=24'),
       'config_max_hold_hours': LOW['max_hold_hours'],
       'derived_max_bars': LOW['max_hold_hours'] * 3_600_000 // BAR}

# ---------- F08: label timing ----------
labels = eng.high_volatility_labels(m15)['labels']
label_changes = Counter()
unclosed_source = Counter()
bad_label_time = 0
for trade in new_trades:
    label_ms = int(trade['volatility_label_ms'])
    fill_ms = int(trade['fill_ms'])
    if label_ms + 900_000 > fill_ms:
        bad_label_time += 1
    old_key = int(trade['signal_ms']) // 900_000 * 900_000
    if old_key + 900_000 > fill_ms:
        unclosed_source[(trade['strategy'], trade['scenario'])] += 1
    old_label = labels.get(old_key, 'UNKNOWN')
    if old_label != trade['volatility_label']:
        label_changes[(trade['strategy'], trade['scenario'], old_label, trade['volatility_label'])] += 1
f08 = {
    'rule': 'label from most recently closed M15 at simulated entry fill',
    'invalid_label_times': bad_label_time,
    'old_source_bar_unclosed_at_entry': {f'{k[0]}/{k[1]}': v for k, v in sorted(unclosed_source.items())},
    'old_source_bar_unclosed_total': sum(unclosed_source.values()),
    'label_value_changed_vs_previous': {f'{k[0]}/{k[1]}:{k[2]}->{k[3]}': v for k, v in sorted(label_changes.items())},
    'label_value_changed_total': sum(label_changes.values()),
}

# ---------- F09: single-counted cost and equity reconciliation ----------
errors = {'net_pnl': 0.0, 'fee_split': 0.0, 'execution': 0.0, 'entry_fill': 0.0,
          'exit_fill': 0.0, 'funding_events': 0.0}
checked = 0
for trade in new_trades:
    cost = CFG['costs'][trade['scenario']]
    qty = float(trade['quantity'])
    side = 1 if trade['direction'] == 'LONG' else -1
    gross, fee, funding, net = (float(trade[k]) for k in ('gross_pnl', 'fee', 'funding', 'net_pnl'))
    entry_fee, exit_fee = float(trade['entry_fee']), float(trade['exit_fee'])
    entry_fill, exit_fill = float(trade['entry_fill_reference']), float(trade['exit_fill_reference'])
    entry, exit_price = float(trade['entry_price']), float(trade['exit_price'])
    errors['net_pnl'] = max(errors['net_pnl'], abs(net - (gross - fee + funding)))
    errors['fee_split'] = max(errors['fee_split'], abs(fee - (entry_fee + exit_fee)))
    expected_exec = cost['execution_rate'] * (entry_fill + exit_fill) * qty
    errors['execution'] = max(errors['execution'], abs(float(trade['execution_cost']) - expected_exec))
    errors['entry_fill'] = max(errors['entry_fill'], abs(entry - entry_fill * (1 + side * cost['execution_rate'])))
    errors['exit_fill'] = max(errors['exit_fill'], abs(exit_price - exit_fill * (1 - side * cost['execution_rate'])))
    events = json.loads(trade['funding_events'])
    errors['funding_events'] = max(errors['funding_events'], abs(sum(e['cash'] for e in events) - funding))
    checked += 1

equity_rows = read(NEW / 'equity.csv')
by_key = defaultdict(list)
for row in equity_rows:
    by_key[(row['strategy'], row['scenario'])].append(row)
equity_checks = {}
for (name, scenario), rows in by_key.items():
    peak = float(rows[0]['mark_equity'])
    dd = 0.0
    for row in rows:
        peak = max(peak, float(row['mark_equity']))
        dd = max(dd, float(row['drawdown']))
    trade_sum = sum(float(t['net_pnl']) for t in new_trades
                    if t['strategy'] == name and t['scenario'] == scenario)
    equity_checks[f'{name}/{scenario}'] = {
        'final_realized': float(rows[-1]['realized_equity']),
        'initial_plus_trades': 500.0 + trade_sum,
        'final_mark': float(rows[-1]['mark_equity']),
        'series_max_drawdown': dd,
        'summary_max_drawdown': summary['summary'][name]['base']['max_drawdown_usdt'],
    }
f09 = {'trades_checked': checked, 'max_abs_errors': errors, 'equity_checks': equity_checks}

payload = {
    'generated_at_utc': datetime.now(timezone.utc).isoformat(),
    'data': 'docs/perp_research/data (frozen official Binance Vision packages)',
    'F06': f06, 'F07': f07, 'F08': f08, 'F09': f09,
    'previous_candidate': 'docs/perp_research/prev_round2/',
    'new_candidate': 'docs/perp_research/output/',
}
out = ROOT / 'docs/perp_research/F06_F09_REGRESSION.json'
out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps(payload, ensure_ascii=False, indent=2))
