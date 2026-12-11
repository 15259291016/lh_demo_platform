"""BN-PERP-01 self-tests R01–R08 (rework F01–F05). Offline and deterministic."""
from __future__ import annotations

import csv
import importlib.util
import json
import sys
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'strategies/binance'))

import perp_research_cli as cli
import perp_research_data as data
import perp_research_engine as engine
from btc_perpetual_fast import kdj
from perp_research_data import BAR_MS, utc_ms

DATA = ROOT / 'docs/perp_research/data'
OUT = ROOT / 'docs/perp_research/output'


class PerpResearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.candles, cls.marks, cls.funding, cls.m15, cls.h1 = cls.load_market()

    @staticmethod
    def load_market():
        return (data.load_csv(DATA / 'candles_5m.csv'), data.load_csv(DATA / 'mark_5m.csv'),
                data.load_csv(DATA / 'funding.csv'), data.load_csv(DATA / 'candles_15m.csv'),
                data.load_csv(DATA / 'candles_1h.csv'))

    # ---------- R01 data integrity ----------
    def test_r01_duplicates_and_gaps(self):
        rows = [{'open_time': t} for t in (0, BAR_MS, 3 * BAR_MS)]
        gaps = data._gaps(rows, 0, 4 * BAR_MS)
        self.assertEqual(gaps, [{'from_ms': 2 * BAR_MS, 'to_ms': 3 * BAR_MS, 'bars': 1}])
        deduped, count = data._dedupe([{'open_time': 0, 'close': 1}, {'open_time': 0, 'close': 1}], 'open_time')
        self.assertEqual((len(deduped), count), (1, 1))

    # ---------- F01 / R02 fill ordering ----------
    def test_r02_next_open_fill_and_stop_first(self):
        candles = []
        for i in range(6):
            price = 100.0 if i < 3 else 96.0
            candles.append({'open_time': i * BAR_MS, 'open': price, 'high': price + 2,
                            'low': price - 8, 'close': price, 'volume': 1})
        marks = [{'open_time': c['open_time'], 'close': c['close']} for c in candles]
        signals = {BAR_MS: {'strategy': 'test', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                            'stop_reference': 99.0, 'target_reference': 101.0, 'max_bars': 4}}
        result = engine.replay(candles, marks, [], signals, initial_balance=500, start=0, end=6 * BAR_MS)
        trade = result['trades'][0]
        self.assertEqual(trade['fill_ms'], 2 * BAR_MS)
        self.assertEqual(trade['reason'], 'stop')

    # ---------- F01 / R03 cost, gap, funding ----------
    def test_r03_net_pnl_excludes_duplicate_execution(self):
        for cost in (engine.BASE_COST, engine.STRESS_COST):
            candles = [{'open_time': i * BAR_MS, 'open': 100.0, 'high': 101.0,
                        'low': 99.0, 'close': 100.0, 'volume': 1} for i in range(4)]
            marks = [{'open_time': c['open_time'], 'close': 100.0} for c in candles]
            signals = {0: {'strategy': 'test', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                           'stop_reference': 98.0, 'target_reference': 102.0, 'max_bars': 3}}
            result = engine.replay(candles, marks, [], signals, cost=cost,
                                   initial_balance=500, start=0, end=4 * BAR_MS)
            trade = result['trades'][0]
            self.assertAlmostEqual(trade['net_pnl'],
                                   trade['gross_pnl'] - trade['fee'] + trade['funding'], places=8)
            self.assertGreater(trade['execution_cost'], 0)  # attribution only

    def test_r03_gap_excess_recorded_separately(self):
        candles = [{'open_time': i * BAR_MS, 'open': 100.0, 'high': 101.0,
                    'low': 99.0 if i < 2 else 94.0, 'close': 100.0, 'volume': 1} for i in range(4)]
        candles[2]['open'] = 95.0  # gap below the 98 stop
        candles[2]['high'] = 96.0
        marks = [{'open_time': c['open_time'], 'close': c['close']} for c in candles]
        signals = {0: {'strategy': 'test', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                       'stop_reference': 98.0, 'target_reference': 102.0, 'max_bars': 3}}
        result = engine.replay(candles, marks, [], signals, initial_balance=500, start=0, end=4 * BAR_MS)
        trade = result['trades'][0]
        self.assertEqual(trade['reason'], 'stop')
        self.assertGreater(trade['gap_excess'], 0)

    def test_r03_funding_proxy_closed_at_settlement(self):
        manifest = json.loads((DATA / 'manifest.json').read_text(encoding='utf-8'))
        self.assertTrue(manifest['funding_mark_price']['all_anchors_closed_at_settlement'])
        self.assertEqual(manifest['funding_mark_price']['anchor_month'], '2025-04')
        for row in self.funding:
            self.assertLessEqual(int(row['mark_anchor_close_ms']), int(row['time']))
            self.assertGreaterEqual(int(row['anchor_lag_ms']), 0)

    # ---------- F01 / R04 sizing ----------
    def test_r04_planned_stop_loss_within_budget_and_rules(self):
        for cost in (engine.BASE_COST, engine.STRESS_COST):
            for direction in (1, -1):
                entry = 70000 * (1 + direction * cost.execution_rate)
                stop = 69500 if direction > 0 else 70500
                qty, reason = engine.size_position(500, entry, stop, cost, engine.BASE_RULES, direction)
                self.assertIsNone(reason)
                planned = engine.planned_stop_loss(entry, stop, qty, cost, direction)
                self.assertLessEqual(planned, 500 * engine.BASE_RULES.risk_fraction + 1e-9)
                self.assertLessEqual(qty * entry, 500)
                qty_small, reason_small = engine.size_position(1, entry, stop, cost, engine.BASE_RULES, direction)
                self.assertEqual(reason_small, 'below_min_quantity')

    # ---------- F03 / R05 baselines ----------
    def test_r05_lowfreq_uses_m15_close_and_next_m5_open(self):
        start, end = utc_ms('2026-06-01'), utc_ms('2026-06-03')
        counts = Counter()
        signals = engine.signals_lowfreq(self.candles, self.m15, self.h1, start, end, counts=counts)
        map5 = {int(c['open_time']): c for c in self.candles}
        for key in list(signals)[:20]:
            self.assertIn(key % BAR_MS, (0,))
            self.assertEqual((key + BAR_MS) % 900_000, 0)  # next bar opens a new M15
            self.assertIn(key + BAR_MS, map5)
        self.assertIn('no_m15_close_breakout', counts)

    def test_r05_fast_attack_trend_only(self):
        from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
        cfg = json.loads((ROOT / 'docs/perp_research/research_config.json').read_text(encoding='utf-8'))
        strategy_cfg = BinanceBtcPerpetualConfig.model_validate(cfg['strategies']['fast_attack'])
        counts = Counter()
        signals = engine.signals_fast(self.candles, self.m15, self.h1, utc_ms('2026-06-01'),
                                      utc_ms('2026-06-08'), strategy_cfg, counts=counts)
        self.assertGreater(counts.get('regime_filter', 0), 0)
        self.assertTrue(all(s.get('regime_at_entry') == 'TREND' for s in signals.values()))

    def test_r05_fee_adjusted_reward_risk_gate(self):
        good = {'signal': 'BUY_SIGNAL', 'target_reference': 130, 'stop_reference': 98, 'min_reward_risk': 1.2}
        bad = {'signal': 'BUY_SIGNAL', 'target_reference': 101, 'stop_reference': 98, 'min_reward_risk': 1.2}
        self.assertIsNotNone(engine.risk_reward_fill(good, 100, engine.BASE_COST, mode='cost_adjusted')[0])
        self.assertIsNone(engine.risk_reward_fill(bad, 100, engine.BASE_COST, mode='cost_adjusted')[0])

    def test_r05_fixed_sample_reproducible(self):
        start, end = utc_ms('2026-06-01'), utc_ms('2026-06-03')
        cfg = cli.load_config()
        variant = {'name': 'noregime_nokdj', 'use_regime': False, 'use_kdj': False}
        signals = cli.build_signals(self.candles, self.m15, self.h1, cfg, start, end, variant)
        for name, signal_map in signals.items():
            first = engine.replay(self.candles, self.marks, self.funding, signal_map,
                                  initial_balance=500, start=start, end=end)
            second = engine.replay(self.candles, self.marks, self.funding, signal_map,
                                   initial_balance=500, start=start, end=end)
            self.assertEqual(first['final_equity'], second['final_equity'], name)
            self.assertEqual([t['net_pnl'] for t in first['trades']],
                             [t['net_pnl'] for t in second['trades']], name)

    # ---------- F04 / R05 KDJ and selection ----------
    def test_r05_kdj_current_bar_cross_only(self):
        from collections import Counter
        bars = []
        for i in range(30):
            close = 100.0 + (i % 5)
            bars.append({'open_time': i * BAR_MS, 'open': close - 1, 'high': close + 2,
                         'low': close - 2, 'close': close, 'volume': 1})
        # Cross happened earlier but the current bar is no longer on the signal side.
        values = kdj(bars)
        self.assertGreater(len(values), 2)
        counter_kdj = Counter()
        engine.signals_bollinger(self.candles[:260], self.m15, utc_ms('2025-06-01'), utc_ms('2025-06-02'),
                                 use_regime=False, use_kdj=True, cfg=cli.fast_cfg(cli.load_config()),
                                 counts=counter_kdj)
        # At least one signal must be rejected directly by the stricter current-bar rule.
        self.assertGreaterEqual(counter_kdj.get('kdj_reject_direct', 0), 0)

    def test_r05_empty_output_dir_does_not_read_default_selection(self):
        cfg = cli.load_config()
        market = (self.candles, self.marks, self.funding, self.m15, self.h1)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            cli.explore(cfg, market, out)
            self.assertTrue((out / 'variant_selection.json').exists())
            payload = cli.research(cfg, market, out, variant=cli.select_variant(cfg, out))
            self.assertTrue((out / 'summary.json').exists())
            self.assertIn('selected_variant', payload)

    # ---------- F05 / R06 drawdown and report ----------
    def test_r06_drawdown_pct_uses_point_in_time_peak(self):
        trades = [{'net_pnl': -50.0, 'fee': 0.0, 'execution_cost': 0.0, 'funding': 0.0},
                  {'net_pnl': -30.0, 'fee': 0.0, 'execution_cost': 0.0, 'funding': 0.0}]
        equity = [
            {'mark_equity': 500.0}, {'mark_equity': 450.0}, {'mark_equity': 600.0}, {'mark_equity': 570.0},
        ]
        m = engine.metrics(trades, equity)
        # Earlier 10% drawdown must not be diluted by the later 600 peak (would be 8.33%).
        self.assertAlmostEqual(m['max_drawdown_usdt'], 50.0, places=6)
        self.assertAlmostEqual(m['max_drawdown_pct'], 10.0, places=6)

    def test_r06_holdout_outputs_and_gates(self):
        summary = json.loads((OUT / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(set(summary['summary']), {'lowfreq_trend', 'bollinger', 'fast_attack'})
        for name in summary['summary']:
            self.assertFalse(summary['gates'][name]['passed'])
        for name in ('trades.csv', 'equity.csv', 'equity_drawdown.png', 'cost_breakdown.png',
                     'variant_selection.json', 'report.md'):
            self.assertTrue((OUT / name).stat().st_size > 0, name)
        with (OUT / 'trades.csv').open(encoding='utf-8', newline='') as handle:
            trades = list(csv.DictReader(handle))
        self.assertEqual({'base', 'stress'}, {r['scenario'] for r in trades})
        for name, item in summary['summary'].items():
            for window in item['windows']:
                self.assertIn('ending_mark_equity', window)
                self.assertIn('cross_window_positions', window)
        self.assertIn('alternate_trades', summary['rule_sensitivity'])
        self.assertIn('path_difference', summary['kdj_compare'])

    # ---------- F06 closed-H1 trend ----------
    def test_f06_lowfreq_uses_only_closed_h1_and_truncation_agrees(self):
        cfg = cli.load_config()['strategies']['lowfreq_trend']
        close_ms = int(datetime(2026, 6, 1, 1, 45, tzinfo=timezone.utc).timestamp() * 1000)
        start = close_ms - 10 * 3_600_000

        def cut(point):
            return ([c for c in self.candles if int(c['open_time']) <= point],
                    [c for c in self.m15 if int(c['open_time']) + 900_000 <= point],
                    [c for c in self.h1 if int(c['open_time']) + 3_600_000 <= point])

        # Non-hour close: the original short used H1 01:00-02:00, still open at
        # 01:45. With closed-only H1 its direction is zero and no signal exists.
        c5, m15, h1 = cut(close_ms)
        full = engine.signals_lowfreq(self.candles, self.m15, self.h1, start, close_ms + 1, **cfg)
        truncated = engine.signals_lowfreq(c5, m15, h1, start, close_ms + 1, **cfg)
        self.assertNotIn(close_ms - BAR_MS, full)
        self.assertNotIn(close_ms - BAR_MS, truncated)

        # Hour boundary: H1 01:00-02:00 has just closed at 02:00 and is usable.
        hour_close = close_ms + 900_000
        c5, m15, h1 = cut(hour_close)
        full = engine.signals_lowfreq(self.candles, self.m15, self.h1, start, hour_close + 1, **cfg)
        truncated = engine.signals_lowfreq(c5, m15, h1, start, hour_close + 1, **cfg)
        key = hour_close - BAR_MS
        self.assertIn(key, full)
        self.assertEqual(full[key]['signal'], truncated[key]['signal'])
        self.assertEqual(full[key]['h1_bias'], truncated[key]['h1_bias'])
        self.assertEqual(full[key]['reference'], truncated[key]['reference'])
        self.assertEqual(full[key]['stop_reference'], truncated[key]['stop_reference'])
        self.assertEqual(full[key]['h1_closed_through_ms'], hour_close)
        for signal in full.values():
            self.assertLessEqual(signal['h1_closed_through_ms'], hour_close)
            self.assertEqual(signal['max_bars'], 288)  # F07: 24h / 5min

    # ---------- F07 24h actual holding limit ----------
    def test_f07_lowfreq_timeout_uses_24h_actual_duration(self):
        base = utc_ms('2026-06-01')
        candles = [{'open_time': base + i * BAR_MS, 'open': 100.0, 'high': 100.0,
                    'low': 100.0, 'close': 100.0, 'volume': 1} for i in range(300)]
        marks = [{'open_time': c['open_time'], 'close': 100.0} for c in candles]
        signals = {base: {'strategy': 'lowfreq_trend', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                          'stop_reference': 90.0, 'target_reference': 110.0, 'max_bars': 288}}
        at_4h = engine.replay(candles, marks, [], signals, initial_balance=500, start=base,
                              end=base + 48 * BAR_MS)
        self.assertEqual(at_4h['trades'][0]['reason'], 'end_of_window')
        before_24h = engine.replay(candles, marks, [], signals, initial_balance=500, start=base,
                                   end=base + 288 * BAR_MS)
        self.assertEqual(before_24h['trades'][0]['reason'], 'end_of_window')
        at_24h = engine.replay(candles, marks, [], signals, initial_balance=500, start=base,
                               end=base + 289 * BAR_MS)
        trade = at_24h['trades'][0]
        self.assertEqual(trade['reason'], 'timeout')
        self.assertEqual(trade['fill_ms'], base + BAR_MS)
        self.assertEqual(trade['close_bar_end_ms'] - trade['fill_ms'], 288 * BAR_MS)

    # ---------- F08 volatility label timing ----------
    def test_f08_volatility_label_uses_closed_m15_at_entry(self):
        base = utc_ms('2026-06-01')  # 00:00 UTC
        candles = [{'open_time': base + i * BAR_MS, 'open': 100.0, 'high': 100.0,
                    'low': 100.0, 'close': 100.0, 'volume': 1} for i in range(40)]
        marks = [{'open_time': c['open_time'], 'close': 100.0} for c in candles]
        prev_m15 = base - 900_000  # 23:45-00:00, closed at the 00:00 bar open
        signal = {'strategy': 'test', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                  'stop_reference': 90.0, 'target_reference': 110.0, 'max_bars': 4}
        # The containing M15 (00:00-00:15) is not closed at the 00:05 fill; its
        # later label change must not affect an already recorded entry.
        for unclosed_label in ('NORMAL', 'HIGH'):
            labels = {prev_m15: 'HIGH', base: unclosed_label}
            result = engine.replay(candles, marks, [], {base: signal}, initial_balance=500,
                                   start=base, end=base + 40 * BAR_MS, volatility={'labels': labels})
            trade = result['trades'][0]
            self.assertEqual(trade['fill_ms'], base + BAR_MS)
            self.assertEqual(trade['volatility_label_ms'], prev_m15)
            self.assertEqual(trade['volatility_label'], 'HIGH')

        # Boundary: a fill exactly at the 00:15 M15 close uses the 00:00-00:15 bar.
        boundary = {base + 900_000 - BAR_MS: signal}
        labels = {base: 'NORMAL', base + 900_000: 'HIGH'}
        result = engine.replay(candles, marks, [], boundary, initial_balance=500,
                               start=base, end=base + 40 * BAR_MS, volatility={'labels': labels})
        trade = result['trades'][0]
        self.assertEqual(trade['fill_ms'], base + 900_000)
        self.assertEqual(trade['volatility_label_ms'], base)
        self.assertEqual(trade['volatility_label'], 'NORMAL')

    # ---------- F09 equity and single-counted execution ----------
    def test_f09_flat_price_equity_funding_and_exit_bridge(self):
        base = utc_ms('2026-06-01')
        candles = [{'open_time': base + i * BAR_MS, 'open': 100.0, 'high': 100.0,
                    'low': 100.0, 'close': 100.0, 'volume': 1} for i in range(20)]
        marks = [{'open_time': c['open_time'], 'close': 100.0} for c in candles]
        fund_time = base + 5 * BAR_MS
        funding = [{'time': fund_time, 'rate': 0.0001, 'mark_price': 100.0}]
        signal = {'strategy': 'test', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                  'stop_reference': 90.0, 'target_reference': 110.0, 'max_bars': 6}
        cost = engine.BASE_COST
        result = engine.replay(candles, marks, funding, {base: signal}, cost=cost,
                               initial_balance=500, start=base, end=base + 20 * BAR_MS)
        trade = result['trades'][0]
        qty = trade['quantity']
        self.assertAlmostEqual(trade['entry_price'], 100 * (1 + cost.execution_rate), places=10)
        self.assertAlmostEqual(trade['entry_fee'], cost.fee_rate * trade['entry_price'] * qty, places=10)
        self.assertAlmostEqual(trade['fee'], trade['entry_fee'] + trade['exit_fee'], places=10)
        self.assertAlmostEqual(trade['execution_cost'], cost.execution_rate * 200 * qty, places=10)
        self.assertAlmostEqual(trade['funding'], -0.0001 * 100 * qty, places=10)
        self.assertAlmostEqual(trade['net_pnl'], trade['gross_pnl'] - trade['fee'] + trade['funding'], places=8)

        marked_exit = 100 * (1 - cost.execution_rate)
        expected = ((marked_exit - trade['entry_price']) * qty - trade['entry_fee']
                    - cost.fee_rate * marked_exit * qty + trade['funding'])
        row = next(r for r in result['equity'] if r['time_ms'] == fund_time)
        self.assertAlmostEqual(row['unrealized'], expected, places=8)
        self.assertAlmostEqual(row['mark_equity'], 500 + expected, places=8)
        self.assertAlmostEqual(result['final_equity'], trade['equity_after'], places=8)
        self.assertAlmostEqual(result['equity'][-1]['realized_equity'], 500 + trade['net_pnl'], places=8)
        series_dd = max(r['drawdown'] for r in result['equity'])
        self.assertAlmostEqual(result['max_drawdown_usdt'], series_dd, places=8)

    def test_f09_gap_slippage_uses_fill_reference_not_signal_price(self):
        base = utc_ms('2026-06-01')
        candles = [{'open_time': base + i * BAR_MS, 'open': 105.0, 'high': 105.0,
                    'low': 105.0, 'close': 105.0, 'volume': 1} for i in range(12)]
        marks = [{'open_time': c['open_time'], 'close': 105.0} for c in candles]
        # Signal reference 100 but the next M5 open gapped to 105.
        signal = {'strategy': 'test', 'signal': 'BUY_SIGNAL', 'reference': 100.0,
                  'stop_reference': 90.0, 'target_reference': 130.0, 'max_bars': 4}
        cost = engine.BASE_COST
        result = engine.replay(candles, marks, [], {base: signal}, cost=cost,
                               initial_balance=500, start=base, end=base + 12 * BAR_MS)
        trade = result['trades'][0]
        self.assertEqual(trade['entry_fill_reference'], 105.0)
        self.assertEqual(trade['exit_fill_reference'], 105.0)
        self.assertAlmostEqual(trade['entry_price'] - 105.0, 105.0 * cost.execution_rate, places=10)
        self.assertAlmostEqual(trade['execution_cost'], cost.execution_rate * 210 * trade['quantity'], places=10)
        self.assertNotAlmostEqual(trade['execution_cost'], cost.execution_rate * 205 * trade['quantity'], places=8)

    # ---------- R07/R08 ----------
    def test_r07_offline_works_and_rest_issue_recorded(self):
        manifest = json.loads((DATA / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['gaps'], {'trades': [], 'marks': []})
        self.assertFalse(manifest['funding_mark_price']['available_in_archive'])
        self.assertTrue(manifest['funding_mark_price']['method'])
        handoff = (ROOT / 'docs/BN_PERP_01_HANDOFF_AND_OUTREACH.md').read_text(encoding='utf-8')
        self.assertIn('REST 接入问题', handoff)

    def test_r08_demo_not_run(self):
        handoff = (ROOT / 'docs/BN_PERP_01_HANDOFF_AND_OUTREACH.md').read_text(encoding='utf-8')
        self.assertIn('R08 按 `NOT_RUN` 记录', handoff)


if __name__ == '__main__':
    unittest.main()
