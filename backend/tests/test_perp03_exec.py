"""BN-PERP-03-EXEC stage-1 A01–A04 self-tests. Offline, deterministic.

A01 reconnect/snapshot via isolated synthetic sample (real perpetual WS BLOCKED).
A02 queue & timing boundaries via pure matching functions.
A03 per-signal and group reconciliation recomputed from the ledger.
A04 clean-directory reproducibility of outputs.
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'strategies' / 'binance'))

import perp03_exec_data as ddata  # noqa: E402
import perp03_exec_engine as eng  # noqa: E402
import perp03_exec_cli as cli  # noqa: E402

OUT = ROOT / 'docs' / 'perp_research' / 'output_perp03_exec'


class Perp03ExecTests(unittest.TestCase):

    def test_a01_reconnect_snapshot(self):
        s = ddata.reconnect_sample()
        self.assertTrue(s['pass'])
        self.assertEqual(s['final_book']['bids']['5000'], '0.7')
        self.assertGreaterEqual(s['dropped_before_snapshot'], 1)
        self.assertGreaterEqual(s['skipped_discontinuous'], 1)
        self.assertGreaterEqual(s['duplicate_dropped'], 1)
        self.assertGreaterEqual(s['gap_detected_count'], 1)
        # real perpetual integration is explicitly BLOCKED, not silently passed
        blocked = json.loads((OUT / 'BLOCKED_live_perpetual.json').read_text(encoding='utf-8'))
        self.assertEqual(blocked['status'], 'BLOCKED')
        self.assertIn('502', blocked['rest_perpetual']['observed'])
        self.assertIn('timed out', blocked['ws_perpetual']['observed'])
        self.assertFalse(blocked['spot_stream_excluded']['included_in_perpetual_matching'])

    def test_a01_official_aggtrades_integrity(self):
        gaps = json.loads((OUT / 'gap_report.json').read_text(encoding='utf-8'))
        self.assertGreater(gaps['count'], 2_000_000)
        self.assertEqual(gaps['id_reversals'], 0)
        self.assertEqual(gaps['time_reversals'], 0)
        self.assertEqual(gaps['duplicate_ids'], 0)
        self.assertEqual(gaps['contiguous_id_gaps'], 0)
        self.assertIn('MAKER_SELL', gaps['direction_counts'])
        self.assertIn('TAKER_BUY', gaps['direction_counts'])

    def test_a02_queue_and_timing_boundaries(self):
        cfg = eng.ExecConfig(submit_latency_ms=250, passive_wait_ms=5000,
                             queue_front_multiplier=1.0, half_spread_ticks=1,
                             depth_per_level_btc=0.5, visible_levels=5,
                             price_step=0.1, maker_fee_rate=0.0002, taker_fee_rate=0.0005)
        book = eng.synthetic_book(100.0, cfg)
        # touch but wrong aggressor -> no fill
        wrong = [{'transact_time': 1100, 'price': 99.9, 'quantity': 2.0, 'is_buyer_maker': False}]
        self.assertEqual(eng.passive_maker_fill(book, 1, 1.0, cfg, 1000, wrong).status, 'no_fill')
        # pre-submit event ignored
        pre = [{'transact_time': 900, 'price': 99.9, 'quantity': 2.0, 'is_buyer_maker': True}]
        self.assertEqual(eng.passive_maker_fill(book, 1, 1.0, cfg, 1000, pre).status, 'no_fill')
        # queue then partial fill: queue 0.5 consumed, 0.8 filled of 1.0
        seq = [{'transact_time': 1100, 'price': 99.9, 'quantity': 0.5, 'is_buyer_maker': True},
               {'transact_time': 1200, 'price': 99.9, 'quantity': 0.8, 'is_buyer_maker': True}]
        r = eng.passive_maker_fill(book, 1, 1.0, cfg, 1000, seq)
        self.assertEqual(r.status, 'partial')
        self.assertAlmostEqual(r.filled_qty, 0.8, places=6)
        self.assertAlmostEqual(r.queue_consumed, 0.5, places=6)
        # depth-insufficient taker
        deep = eng.active_taker_fill(book, -1, 10.0, cfg, 1000)
        self.assertEqual(deep.status, 'depth_insufficient')
        self.assertGreater(deep.excess_depth, 0)

    def test_a02_sample_cases_hit_intended_statuses(self):
        with (OUT / 'signal_fills.csv').open(encoding='utf-8') as fh:
            rows = list(csv.DictReader(fh))
        passive = {r['signal_tag']: r['status'] for r in rows
                   if r['path'] == 'passive' and r['scenario'] == 'base'}
        self.assertEqual(passive['maker_full_after_queue'], 'filled')
        self.assertEqual(passive['maker_partial_then_timeout'], 'partial')
        self.assertEqual(passive['wrong_direction_no_fill'], 'no_fill')
        self.assertEqual(passive['pre_submit_ignored'], 'no_fill')
        self.assertEqual(passive['touch_but_wrong_aggressor'], 'no_fill')
        self.assertEqual(passive['maker_no_trade_timeout'], 'no_fill')

    def test_a03_reconciliation_recomputable(self):
        with (OUT / 'signal_fills.csv').open(encoding='utf-8') as fh:
            rows = list(csv.DictReader(fh))
        recon = json.loads((OUT / 'reconciliation.json').read_text(encoding='utf-8'))
        for scenario in ('base', 'stress'):
            sub = [r for r in rows if r['scenario'] == scenario]
            for path in ('active', 'passive'):
                pr = [r for r in sub if r['path'] == path]
                filled = [r for r in pr if float(r['filled_qty']) > 0]
                net = sum(float(r['net_pnl']) for r in filled)
                fee = sum(float(r['entry_fee']) + float(r['exit_fee']) for r in filled)
                rec = recon['scenarios'][scenario]['paths'][path]
                self.assertAlmostEqual(net, rec['net_pnl_by_fills'], delta=0.01)
                self.assertAlmostEqual(fee, rec['total_fee'], delta=0.01)
                self.assertEqual(len(filled), rec['filled'])
        # per-trade identity: net = gross - entry_fee - exit_fee
        for r in rows:
            if float(r.get('filled_qty') or 0) > 0:
                expect = (float(r['gross_pnl']) - float(r['entry_fee']) - float(r['exit_fee']))
                self.assertAlmostEqual(float(r['net_pnl']), expect, delta=0.01)

    def test_a04_clean_rerun_reproducible(self):
        summary = json.loads((OUT / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['stage'], 'stage1_engineering')
        self.assertEqual(summary['r08'], 'NOT_RUN')
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            cfg = json.loads(cli.DEFAULT_CONFIG.read_text(encoding='utf-8'))
            cli.fetch(cfg, out)
            cli.blocked_evidence(out)
            sample = cli.run_sample(cfg, out, {'rows': 0, 'sha256': ''})
            recon = cli.reconcile(cfg, sample, out)
            with (OUT / 'signal_fills.csv').open(encoding='utf-8') as fh:
                ref_rows = list(csv.DictReader(fh))
            self.assertEqual(len(sample['rows']), len(ref_rows))
            self.assertEqual(recon['scenarios']['base']['paths']['active']['filled'],
                             json.loads((OUT / 'reconciliation.json').read_text(encoding='utf-8'))
                             ['scenarios']['base']['paths']['active']['filled'])


if __name__ == '__main__':
    unittest.main()
