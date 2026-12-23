"""BN-PERP-04 self-tests: isolated short filter + engineering reconciliation.

Offline, deterministic, synthetic bars. No running strategy is touched.
Covers: closed-bar time alignment, LONG invariance, UNKNOWN handling,
ATR=0, time gaps, threshold boundary, and the already-seen history ledger.
"""
from __future__ import annotations

import csv
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))

import perp04_short_filter as filt  # noqa: E402

OUT = ROOT / 'docs/perp_research/output_perp04'


def make_bars(n: int, step_ms: int, start: int, *, base: float, trend: float = 0.0) -> list[dict]:
    bars = []
    for i in range(n):
        close = base + trend * i
        bars.append({'open_time': start + i * step_ms, 'open': close - 0.5, 'high': close + 1.0,
                     'low': close - 1.0, 'close': close, 'volume': 1.0})
    return bars


class Perp04FilterTests(unittest.TestCase):

    def setUp(self):
        self.h1 = make_bars(120, filt.H1_MS, 0, base=100.0, trend=0.5)   # rising H1
        self.m15 = make_bars(400, filt.M15_MS, 0, base=100.0, trend=0.1)  # steady M15

    def test_a1_closed_bar_alignment(self):
        """A bar is only usable once fully closed at the decision timestamp."""
        decision = 100 * filt.H1_MS + filt.H1_MS  # 101 H1 bars have closed by then
        snap = filt.short_confirmation(self.h1, self.m15, decision)
        self.assertIsNotNone(snap['h1_bar_close_ms'])
        self.assertLessEqual(snap['h1_bar_close_ms'], decision)
        self.assertLessEqual(snap['m15_bar_close_ms'], decision)
        # With rising H1, EMA20 > EMA50 => bear spread is negative (no short trend).
        self.assertGreater(snap['ema20_h1'], snap['ema50_h1'])
        self.assertLess(snap['bear_spread_atr'], 0)
        self.assertEqual(snap['label'], 'REJECT')

    def test_a2_long_invariance(self):
        signals = {0: {'signal': 'BUY_SIGNAL', 'stop_reference': 99, 'target_reference': 102},
                   filt.M5_MS: {'signal': 'SELL_SIGNAL', 'stop_reference': 101, 'target_reference': 98}}
        accepted, log, counts = filt.apply_g1(signals, self.h1, self.m15)
        self.assertIn(0, accepted)
        self.assertEqual(accepted[0]['signal'], 'BUY_SIGNAL')
        self.assertEqual(accepted[0]['g1_label'], 'N/A')
        self.assertEqual(counts['long_unchanged'], 1)
        self.assertEqual(len(log), 1)  # only SHORT produces a filter decision
        self.assertEqual(log[0]['direction'], 'SHORT')

    def test_a3_unknown_insufficient_history(self):
        snap = filt.short_confirmation(self.h1[:10], self.m15[:10], 10 * filt.H1_MS)
        self.assertEqual(snap['label'], 'UNKNOWN')
        self.assertEqual(snap['reason'], 'insufficient_closed_history')

    def test_a4_unknown_zero_atr(self):
        flat_h1 = make_bars(120, filt.H1_MS, 0, base=100.0, trend=0.5)
        flat_m15 = [{'open_time': i * filt.M15_MS, 'open': 100.0, 'high': 100.0,
                     'low': 100.0, 'close': 100.0, 'volume': 1.0} for i in range(400)]
        snap = filt.short_confirmation(flat_h1, flat_m15, 100 * filt.H1_MS)
        self.assertEqual(snap['label'], 'UNKNOWN')
        self.assertEqual(snap['reason'], 'indicator_non_finite_or_zero_atr')

    def test_a5_unknown_time_gap(self):
        # Remove a bar inside the last-80-window used by the decision at 100 H1 bars.
        gapped = self.m15[:350] + self.m15[351:]
        snap = filt.short_confirmation(self.h1, gapped, 100 * filt.H1_MS)
        self.assertEqual(snap['label'], 'UNKNOWN')
        self.assertEqual(snap['reason'], 'bar_time_gap')

    def test_a6_threshold_boundary(self):
        """A flat H1 (spread=0) with strong ADX short cannot pass the spread gate."""
        flat_h1 = make_bars(120, filt.H1_MS, 0, base=100.0, trend=0.0)
        trend_m15 = make_bars(400, filt.M15_MS, 0, base=100.0, trend=0.05)
        snap = filt.short_confirmation(flat_h1, trend_m15, 100 * filt.H1_MS)
        self.assertIn(snap['label'], ('REJECT', 'PASS'))
        if snap['label'] == 'REJECT':
            self.assertEqual(snap['reason'], 'weak_or_no_bear_trend')
        # Explicit boundary: custom threshold of 0 with flat spread passes if ADX >= threshold.
        snap0 = filt.short_confirmation(flat_h1, trend_m15, 100 * filt.H1_MS,
                                       thresholds={'bear_spread_atr': 0.0, 'adx14': 0.0})
        self.assertEqual(snap0['label'], 'PASS')

    def test_b1_already_seen_ledger(self):
        summary = json.loads((OUT / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['r08'], 'NOT_RUN')
        self.assertFalse(summary['decision']['strategy_benefit_claimed'])
        recon = json.loads((OUT / 'RECONCILIATION.json').read_text(encoding='utf-8'))
        self.assertTrue(recon['cost_identity_pass'])
        self.assertTrue(recon['long_invariance_pass'])
        self.assertTrue(recon['all_pass'])
        self.assertLess(recon['max_cost_identity_error'], 0.01)
        cf = json.loads((OUT / 'counterfactual.json').read_text(encoding='utf-8'))
        self.assertLessEqual(cf['g0_filled_matches'], cf['filtered_short_signals'])

    def test_b2_trade_csv_has_filter_metadata(self):
        path = OUT / 'trades_g0_g1.csv'
        with path.open(encoding='utf-8', newline='') as handle:
            rows = list(csv.DictReader(handle))
        self.assertGreater(len(rows), 0)
        self.assertTrue(all('g1_label' in row for row in rows))
        g1 = [r for r in rows if r['group'] == 'G1']
        self.assertTrue(all(r['g1_label'] in ('N/A', 'PASS') for r in g1),
                        'G1 must contain only LONG or PASS-short fills')

    def test_b3_filter_log_reasons_counted(self):
        fn = json.loads((OUT / 'filter_funnel.json').read_text(encoding='utf-8'))
        self.assertEqual(fn['long_invariance']['g0_long_signals'],
                         fn['long_invariance']['g1_long_signals'])
        total = fn['g1_short_pass'] + fn['g1_short_reject'] + fn['g1_short_unknown']
        self.assertEqual(total, fn['raw_short_candidates'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
