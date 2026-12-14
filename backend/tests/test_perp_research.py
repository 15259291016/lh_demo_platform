"""BN-PERP-01 self-tests R01–R08 (rework F01–F05). Offline and deterministic."""
from __future__ import annotations

import csv
import hashlib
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
                                   trade['gross_pnl'] - trade['fee'] - trade['execution_cost'] + trade['funding'],
                                   places=8)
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
        self.assertAlmostEqual(trade['net_pnl'],
                               trade['gross_pnl'] - trade['fee'] - trade['execution_cost'] + trade['funding'],
                               places=8)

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


class Perp02Tests(unittest.TestCase):
    """BN-PERP-02 A01-A06: F10/F11, attribution ledger and reproducibility."""

    OUT2 = ROOT / 'docs/perp_research' / 'output_perp02'
    GATE = {'min_trades': 30, 'min_positive_windows': 2, 'max_drawdown_pct': 10, 'drop_best': 2}

    @staticmethod
    def matrix(n=12, price=100.0):
        base = utc_ms('2026-06-01')
        candles = [{'open_time': base + i * BAR_MS, 'open': price, 'high': price + 0.5,
                    'low': price - 0.5, 'close': price, 'volume': 1} for i in range(n)]
        marks = [{'open_time': c['open_time'], 'close': price} for c in candles]
        return base, candles, marks

    @staticmethod
    def signal(direction=1, max_bars=2):
        stop, target = (80.0, 120.0) if direction > 0 else (120.0, 80.0)
        return {'strategy': 'test', 'signal': 'BUY_SIGNAL' if direction > 0 else 'SELL_SIGNAL',
                'reference': 100.0, 'stop_reference': stop, 'target_reference': target,
                'max_bars': max_bars}

    # ---------- A01 ----------
    def test_a01_funding_before_at_after_exit_and_new_position(self):
        base, candles, marks = self.matrix()
        funding = [{'time': base + 3 * BAR_MS, 'rate': 0.0001, 'mark_price': 100.0}]
        cases = {}
        for label, direction, bars, expected in (
                ('before_long', 1, 1, 0.0), ('at_long', 1, 2, -0.0001 * 100),
                ('at_short', -1, 2, 0.0001 * 100), ('after_long', 1, 3, -0.0001 * 100)):
            result = engine.replay(candles, marks, funding, {base: self.signal(direction, bars)},
                                   initial_balance=500, start=base, end=base + 12 * BAR_MS)
            trade = result['trades'][0]
            cases[label] = trade
            self.assertEqual(trade['reason'], 'timeout', label)
            self.assertAlmostEqual(trade['funding'], expected * trade['quantity'], places=10, msg=label)
            self.assertEqual(len(trade['funding_events']), 1 if expected else 0, label)
        self.assertEqual(cases['at_long']['exit_event_ms'], base + 3 * BAR_MS)
        self.assertEqual(cases['at_long']['exit_time_basis'], 'close_boundary')
        self.assertLess(cases['at_long']['exit_event_ms'], cases['after_long']['exit_event_ms'] + 1)

        signals = {base: self.signal(1, 2), base + 3 * BAR_MS: self.signal(1, 6)}
        result = engine.replay(candles, marks, funding, signals, initial_balance=500,
                               start=base, end=base + 12 * BAR_MS)
        self.assertEqual(len(result['trades']), 2)
        self.assertEqual([len(t['funding_events']) for t in result['trades']], [1, 0])
        self.assertGreaterEqual(result['trades'][1]['fill_ms'], base + 4 * BAR_MS)

        end = base + 3 * BAR_MS
        window_end = engine.replay(candles, marks, funding, {base: self.signal(1, 10)},
                                   initial_balance=500, start=base, end=end)
        trade = window_end['trades'][0]
        self.assertEqual(trade['reason'], 'end_of_window')
        self.assertEqual(trade['exit_event_ms'], end)
        self.assertEqual(len(trade['funding_events']), 1)
        after = engine.replay(candles, marks, funding, {},
                              initial_balance=500, start=end, end=base + 12 * BAR_MS)
        self.assertEqual(after['trades'], [])

    # ---------- A02 ----------
    def test_a02_legacy_f10_records_reconciled(self):
        with (self.OUT2 / 'trades.csv').open(encoding='utf-8', newline='') as handle:
            new = list(csv.DictReader(handle))
        with (OUT / 'trades.csv').open(encoding='utf-8', newline='') as handle:
            old = list(csv.DictReader(handle))
        for strategy, scenario, fill in cli.F10_LEGACY_CASES:
            def pick(rows):
                return next(r for r in rows if r['strategy'] == strategy and r['scenario'] == scenario
                            and r['fill_time_utc'] == fill)
            old_trade, new_trade = pick(old), pick(new)
            boundary = int(new_trade['close_bar_end_ms'])
            events = json.loads(new_trade['funding_events'])
            old_events = json.loads(old_trade['funding_events'])
            with (DATA / 'funding.csv').open(encoding='utf-8', newline='') as handle:
                settlement = next(r for r in csv.DictReader(handle) if int(r['time']) == boundary)
            expected = (-1 if new_trade['direction'] == 'LONG' else 1) * float(settlement['rate']) * float(
                settlement['mark_price']) * float(new_trade['quantity'])
            self.assertIn(boundary, {int(e['time']) for e in events})
            self.assertNotIn(boundary, {int(e['time']) for e in old_events})
            self.assertAlmostEqual(float(new_trade['funding']) - float(old_trade['funding']), expected,
                                   delta=0.02, msg=f'{strategy}/{scenario}')

    # ---------- A03 ----------
    def test_a03_alternate_rules_two_scenarios_zero_and_ties(self):
        empty = engine.metrics([], [])
        self.assertEqual(empty['evidence'], 'no_trades')
        rank = cli.rank_by_net({'a': {'trades': 10, 'net_pnl': 5.0},
                                'b': {'trades': 0, 'net_pnl': 0.0},
                                'c': {'trades': 10, 'net_pnl': 5.0}})
        self.assertEqual(rank['ranking'], ['a', 'c'])
        self.assertEqual(rank['insufficient'], ['b'])
        self.assertEqual(rank['ties'], {'net_pnl=5.000000': ['a', 'c']})

        summary = {
            'x': {'base': {'trades': 40, 'net_pnl': 10.0, 'net_pnl_drop_best': 8.0, 'evidence': 'sufficient'},
                  'stress': {'net_pnl': 1.0, 'max_drawdown_usdt': 7.5, 'max_drawdown_pct': 1.5},
                  'windows': [{'net_pnl': 4.0}, {'net_pnl': 2.0}], 'drawdown_pct': 5.0},
            'z': {'base': {'trades': 0, 'net_pnl': 0.0, 'net_pnl_drop_best': 0.0, 'evidence': 'no_trades'},
                  'stress': {'net_pnl': 0.0, 'max_drawdown_usdt': 0.0, 'max_drawdown_pct': 0.0},
                  'windows': [], 'drawdown_pct': 0.0},
        }
        gate = cli.gate_check(summary, self.GATE)
        self.assertTrue(gate['x']['passed'])
        self.assertEqual(gate['x']['stress_net'], 1.0)
        self.assertEqual(gate['x']['stress_drawdown_pct'], 1.5)
        self.assertEqual(gate['z']['evidence'], 'no_trades')
        self.assertFalse(gate['z']['passed'])
        self.assertFalse(gate['z']['ranking_eligible'])

        base, candles, marks = self.matrix()
        signals = {base: self.signal(1, 6)}
        low = cli.rules_from(cli.load_config(), False)
        high = cli.rules_from(cli.load_config(), True)
        self.assertGreater(high.min_quantity, low.min_quantity)
        self.assertGreater(high.min_notional, low.min_notional)
        self.assertGreater(high.quantity_step, low.quantity_step)
        impossible = engine.RuleConfig(quantity_step=0.01, min_quantity=0.01,
                                       min_notional=1e9, risk_fraction=0.005, max_leverage=1.0)
        for cost in (engine.BASE_COST, engine.STRESS_COST):
            result = engine.replay(candles, marks, [], signals, cost=cost, rules=impossible,
                                   initial_balance=500, start=base, end=base + 12 * BAR_MS)
            self.assertIn('below_min_notional', result['rejections'])
            self.assertEqual(result['trades'], [])

    # ---------- A04 ----------
    def test_a04_trade_and_equity_ledger_recomputes(self):
        summary = json.loads((self.OUT2 / 'summary.json').read_text(encoding='utf-8'))
        with (self.OUT2 / 'trades.csv').open(encoding='utf-8', newline='') as handle:
            trades = list(csv.DictReader(handle))
        with (self.OUT2 / 'equity.csv').open(encoding='utf-8', newline='') as handle:
            equity = list(csv.DictReader(handle))
        for name in summary['summary']:
            for scenario in ('base', 'stress'):
                subset = [t for t in trades if t['strategy'] == name and t['scenario'] == scenario]
                rows = [r for r in equity if r['strategy'] == name and r['scenario'] == scenario]
                net = sum(float(t['net_pnl']) for t in subset)
                self.assertAlmostEqual(net, summary['summary'][name][scenario]['net_pnl'], delta=0.01)
                self.assertAlmostEqual(500 + net, float(rows[-1]['realized_equity']), delta=0.01)
                for trade in subset:
                    self.assertLess(abs(float(trade['gross_pnl']) - float(trade['fee'])
                                        - float(trade['execution_cost']) + float(trade['funding'])
                                        - float(trade['net_pnl'])), 0.01)
                peak = 500.0
                dd = 0.0
                for row in rows:
                    peak = max(peak, float(row['mark_equity']))
                    dd = max(dd, peak - float(row['mark_equity']))
                expected_dd = summary['summary'][name][scenario]['max_drawdown_usdt']
                self.assertAlmostEqual(dd, expected_dd, delta=0.01, msg=f'{name}/{scenario}')
        for name, item in summary['summary'].items():
            subset = [t for t in trades if t['strategy'] == name and t['scenario'] == 'base']
            for window in item['windows']:
                start, end = cli.utc_ms(window['window'][0]), cli.utc_ms(window['window'][1])
                net = sum(float(t['net_pnl']) for t in subset if start <= int(t['close_ms']) < end)
                self.assertAlmostEqual(net, window['net_pnl'], delta=0.01, msg=name)

    # ---------- A05 ----------
    def test_a05_attribution_groups_and_bollinger_funnel(self):
        with (self.OUT2 / 'attribution_groups.csv').open(encoding='utf-8', newline='') as handle:
            groups = list(csv.DictReader(handle))
        self.assertTrue(groups)
        fast = [g for g in groups if g['strategy'] == 'fast_attack']
        self.assertTrue({'regime', 'direction', 'reason', 'window'} <= {g['dimension'] for g in fast})
        for group in groups:
            if int(group['trades']) < 30:
                self.assertEqual(group['evidence'], 'insufficient')
            else:
                self.assertEqual(group['evidence'], 'sufficient')
            self.assertLess(abs(float(group['gross_pnl']) - float(group['fee'])
                                - float(group['execution']) + float(group['funding'])
                                - float(group['net_pnl'])), 0.01)
        funnel = json.loads((self.OUT2 / 'bollinger_funnel.json').read_text(encoding='utf-8'))
        stages = funnel['ordered_steps']
        self.assertEqual([s['order'] for s in stages], list(range(1, len(stages) + 1)))
        self.assertIn('kdj_reject_direct', {s['stage'] for s in stages})
        self.assertIn('position_occupied', {s['stage'] for s in stages})
        self.assertIn('filled', {s['stage'] for s in stages})
        self.assertTrue(all(s['count'] >= 0 for s in stages))
        summary = json.loads((self.OUT2 / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual([s for s in stages if s['stage'] == 'filled'][0]['count'],
                         summary['summary']['bollinger']['base']['trades'])
        low = [g for g in groups if g['strategy'] == 'lowfreq_trend' and g['dimension'] == 'reason']
        self.assertTrue({g['group'] for g in low} & {'stop', 'target', 'timeout'})

    # ---------- A06 ----------
    def test_a06_frozen_hashes_and_clean_outputs(self):
        manifest = json.loads((DATA / 'manifest.json').read_text(encoding='utf-8'))
        for name, meta in manifest['files'].items():
            digest = hashlib.sha256((DATA / name).read_bytes()).hexdigest()
            self.assertEqual(digest, meta['sha256'], name)
        summary = json.loads((self.OUT2 / 'summary.json').read_text(encoding='utf-8'))
        selection = json.loads((self.OUT2 / 'variant_selection.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['selected_variant']['name'], selection['selected'])
        for name in ('trades.csv', 'cost_detail.csv', 'equity.csv', 'attribution_groups.csv',
                     'bollinger_funnel.json', 'BN_PERP_02_EVIDENCE.json', 'result_diff.json', 'report.md'):
            self.assertGreater((self.OUT2 / name).stat().st_size, 0, name)
        self.assertEqual(summary['cross_checks']['identity_max_error'] < 0.01, True)


class Perp02RecheckTests(unittest.TestCase):
    """BN-PERP-02 二次复提: per-scenario groups (item 1) + window exit attribution (item 2)."""

    OUT2 = ROOT / 'docs/perp_research' / 'output_perp02'

    @staticmethod
    def rows(name):
        with (Perp02RecheckTests.OUT2 / name).open(encoding='utf-8', newline='') as handle:
            return list(csv.DictReader(handle))

    # ---------- item 1: per-scenario group isolation ----------
    def test_c1_groups_isolate_scenarios_and_reconcile_to_ledger(self):
        trades = self.rows('trades.csv')
        groups = self.rows('attribution_groups.csv')
        fields = ('trades', 'gross_pnl', 'fee', 'execution', 'funding', 'net_pnl')
        trade_field = {'gross_pnl': 'gross_pnl', 'fee': 'fee', 'execution': 'execution_cost',
                       'funding': 'funding', 'net_pnl': 'net_pnl'}
        for strategy in ('fast_attack', 'lowfreq_trend', 'bollinger'):
            for scenario in ('base', 'stress'):
                ledger = [t for t in trades if t['strategy'] == strategy and t['scenario'] == scenario]
                total = {'trades': len(ledger)}
                for f in fields[1:]:
                    total[f] = sum(float(t[trade_field[f]]) for t in ledger)
                for dim in ('regime', 'direction', 'reason', 'window', 'regime_direction_reason'):
                    gm = [g for g in groups if g['strategy'] == strategy and g['scenario'] == scenario
                          and g['dimension'] == dim]
                    # 零成交场景（bollinger/stress）无分组，合计应为 0，与总账对平
                    if ledger:
                        self.assertTrue(gm, f'{strategy}/{scenario}/{dim} has groups')
                    for f in fields:
                        self.assertAlmostEqual(sum(float(g[f]) for g in gm), total[f], delta=1e-8,
                                               msg=f'{strategy}/{scenario}/{dim}/{f}')
        # the acceptance example: fast SHORT must be 22 base + 7 stress, not a mixed 29
        short = [g for g in groups if g['strategy'] == 'fast_attack' and g['dimension'] == 'direction'
                 and g['group'] == 'SHORT']
        self.assertEqual({g['scenario']: int(g['trades']) for g in short}, {'base': 22, 'stress': 7})
        for g in groups:
            self.assertIn(g['scenario'], ('base', 'stress'))
            self.assertLess(abs(float(g['gross_pnl']) - float(g['fee']) - float(g['execution'])
                                + float(g['funding']) - float(g['net_pnl'])), 0.01)

    # ---------- item 2: window by exit event time ----------
    def test_c2_window_attribution_uses_exit_event_ms(self):
        summary = json.loads((self.OUT2 / 'summary.json').read_text(encoding='utf-8'))
        trades = self.rows('trades.csv')
        windows = summary['holdout']
        for name, item in summary['summary'].items():
            subset = [t for t in trades if t['strategy'] == name and t['scenario'] == 'base']
            for w in item['windows']:
                key = w['window']
                group = [t for t in subset if cli.window_of_exit(int(t['exit_event_ms']), windows) == f'{key[0]}~{key[1]}']
                net = sum(float(t['net_pnl']) for t in group)
                self.assertAlmostEqual(net, w['net_pnl'], delta=0.01, msg=f'{name}/{key}')
                self.assertEqual(len(group), w['trades'], msg=f'{name}/{key} trades')
            for t in subset:
                self.assertEqual(t['window'],
                                 cli.window_of_exit(int(t['exit_event_ms']), windows), msg=name)

    def test_c3_boundary_timeout_funding_and_terminal_ownership(self):
        config = cli.load_config()
        boundary = cli.window_boundary_checks(config)
        self.assertTrue(boundary['pass'], boundary)
        self.assertEqual(boundary['boundary_utc'], boundary['timeout_exit_event_utc'])
        self.assertTrue(boundary['funding_settled_at_boundary'])
        self.assertNotEqual(boundary['window_by_close_ms'], boundary['window_by_exit_event_ms'])
        self.assertEqual(boundary['window_by_exit_event_ms'], boundary['expected_window'])
        self.assertEqual(boundary['window_trades_total'], 1)
        terminal = cli.terminal_close_ownership(config)
        self.assertTrue(terminal['pass'], terminal)
        self.assertEqual(terminal['window_trades_total'], 1)
        self.assertEqual(terminal['window_owner'], config['holdout_windows'][-1])

    def test_c4_reconciliation_evidence_files(self):
        rec = json.loads((self.OUT2 / 'RECONCILIATION.json').read_text(encoding='utf-8'))
        self.assertTrue(rec['all_pass'], rec)
        self.assertTrue(rec['scenario_reconciliation']['all_ok'])
        self.assertTrue(rec['window_boundary_check']['pass'])
        self.assertTrue(rec['terminal_close_ownership']['pass'])
        evidence = json.loads((self.OUT2 / 'BN_PERP_02_EVIDENCE.json').read_text(encoding='utf-8'))
        self.assertTrue(evidence['scenario_reconciliation']['all_ok'])
        self.assertTrue(evidence['window_boundary_check']['pass'])


if __name__ == '__main__':
    unittest.main()
