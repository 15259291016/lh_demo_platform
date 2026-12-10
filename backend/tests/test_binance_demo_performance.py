import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from binance_demo_performance import build_report, history


def order(number, client_id, time, side, quantity='0.0053', reduce_only=False):
    return {'orderId': number, 'clientOrderId': client_id, 'time': time, 'updateTime': time,
            'side': side, 'executedQty': quantity, 'reduceOnly': reduce_only, 'status': 'FILLED'}


def fill(number, timestamp, price, quantity, fee, pnl='0', asset='USDT'):
    return {'orderId': number, 'time': timestamp, 'price': price, 'qty': quantity,
            'commission': fee, 'commissionAsset': asset, 'realizedPnl': pnl}


class DemoPerformanceTests(unittest.TestCase):
    def test_legacy_close_matches_only_with_unique_log_evidence(self):
        entry = order(1, 'lh-range-1000', 1000, 'BUY')
        close = order(2, 'legacy', 26_000, 'SELL', reduce_only=True)
        manual = order(3, 'manual', 48_000, 'SELL', reduce_only=True)
        fills = [fill(1, 1001, '47125.8', '0.0053', '0.09990669'),
                 fill(2, 26_001, '46999.1', '0.0053', '0.09963809', '-0.67151')]
        report = build_report([entry, close, manual], fills, {}, None,
                              {'lh-range-1000': [(26_020, 'stop')]}, 2000)
        self.assertEqual(report['strategies']['btc_range']['net_pnl'], Decimal('-0.87105478'))
        self.assertEqual(report['strategies']['btc_perpetual']['entries'], 0)
        self.assertEqual(report['trades'][0]['exit_reason'], 'stop')
        uncertain = build_report([entry, close, {**manual, 'updateTime': 27_000}], fills, {}, None,
                                 {'lh-range-1000': [(26_020, 'stop')]}, 0)
        self.assertEqual(uncertain['trades'][0]['state'], 'unmatched')
        self.assertIsNone(uncertain['trades'][0]['net_pnl'])

    def test_named_partial_closes_use_actual_fills_and_commissions(self):
        entry = order(1, 'lh-fast-1000', 1000, 'SELL')
        first = order(2, 'lh-fast-1000-x1', 2000, 'BUY', '0.0030', True)
        last = order(3, 'lh-fast-1000-x2', 4000, 'BUY', '0.0023', True)
        fills = [fill(1, 1000, '47000', '0.0053', '0.10'),
                 fill(2, 2000, '46000', '0.0030', '0.07', '3.0'),
                 fill(3, 4000, '46000', '0.0023', '0.05', '2.30')]
        report = build_report([entry, first, last], fills, {}, None, {}, 0)
        self.assertEqual(report['trades'][0]['net_pnl'], Decimal('5.08'))
        self.assertEqual(report['strategies']['btc_perpetual']['wins'], 1)
        fills[-1]['commissionAsset'] = 'BNB'
        report = build_report([entry, first, last], fills, {}, None, {}, 0)
        self.assertIsNone(report['strategies']['btc_perpetual']['net_pnl'])

    def test_open_positions_require_matching_runtime_owner_and_size(self):
        entry = order(1, 'lh-fast-1000', 1000, 'BUY')
        fills = [fill(1, 1000, '47000', '0.0053', '0.10')]
        positions = {'BOTH': {'positionAmt': '0.0053', 'entryPrice': '47000', 'markPrice': '47100',
                              'unRealizedProfit': '0.53'}}
        report = build_report([entry], fills, positions, {'id': 'lh-fast-1000', 'owner': 'btc_perpetual'}, {}, 0)
        self.assertEqual(report['position']['unrealized_pnl'], Decimal('0.53'))
        self.assertEqual(report['trades'][0]['state'], 'open')
        report = build_report([entry], fills, positions, None, {}, 0)
        self.assertTrue(report['unattributed_position'])
        self.assertIsNone(report['position'])

    def test_queries_split_full_pages_without_missing_boundary_rows(self):
        def fetch(*, startTime, endTime, **kwargs):
            return list(range(startTime, endTime + 1))

        with patch('binance_demo_performance.PAGE_SIZE', 3):
            self.assertEqual(history(fetch, 1, 8), list(range(1, 9)))
