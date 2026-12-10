import sys
import tempfile
import unittest
import threading
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_contracts import EventContracts


class EventContractsTests(unittest.TestCase):
    def test_order_summary_counts_all_history_and_filters_before_paginating(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            with service._db() as db:
                db.executemany(
                    """INSERT INTO contracts
                       (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,profit,strategy_id)
                       VALUES (?,'UP','10','0.8','100',0,600000,?,?,?)""",
                    [('BTCUSDT', 'win', '8.00', 'event_direction')] * 205
                    + [('ETHUSDT', 'loss', '-10.00', None), ('ETHUSDT', 'tie', '0.00', None)],
                )
            with patch.object(service, 'settle_due', return_value=[]) as settle:
                default = service.list()
                settle.assert_not_called()  # 查询接口只读，不触发外部行情或结算
                self.assertEqual(len(default['contracts']), 200)
                stats = {'total': 207, 'strategy': 205, 'manual': 2, 'pending': 0,
                         'wins': 205, 'losses': 1, 'ties': 1}
                self.assertEqual(default['summary'], stats)
                filtered = service.list(page=7, page_size=1, source='manual', symbol='ETHUSDT', status='loss')
                self.assertEqual(filtered['summary'], stats)
                self.assertEqual(filtered['pagination'], {'page': 1, 'pages': 1, 'matches': 1})
                self.assertEqual([row['id'] for row in filtered['contracts']], [206])
                second = service.list(page=2, page_size=1, source='manual')
                self.assertEqual([row['id'] for row in second['contracts']], [206])

    def test_contracts_settle_once_and_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            with patch.object(service, 'quote', return_value={'price': '100', 'time': 1000000}), patch('event_contracts.time.time', return_value=1000):
                up = service.open('BTCUSDT', 'UP', 10)
                down = service.open('ETHUSDT', 'DOWN', 10)
                tie = service.open('BTCUSDT', 'UP', '3.25')
                with service._db() as db:
                    db.execute('UPDATE contracts SET entry_price=? WHERE id=?', ('110', tie['id']))
                self.assertEqual(service.account()['reserved'], Decimal('23.25'))
                self.assertEqual(service.account()['available_balance'], Decimal('476.75'))
            class Client:
                def futures_aggregate_trades(self, **kwargs):
                    return [{'p': '110', 'T': kwargs['startTime'] + 5}]
            with patch.object(service, '_client', return_value=Client()), patch('event_contracts.time.time', return_value=1601):
                self.assertEqual(service.settle_due(), [])
                snapshot = service.list()
                result = {r['id']: r for r in snapshot['contracts']}
                self.assertEqual((result[up['id']]['status'], result[up['id']]['profit']), ('win', '8.00'))
                self.assertEqual((result[down['id']]['status'], result[down['id']]['profit']), ('loss', '-10.00'))
                self.assertEqual((result[tie['id']]['status'], result[tie['id']]['profit']), ('tie', '0.00'))
                self.assertEqual(snapshot['account']['realized_pnl'], Decimal('-2.00'))
                self.assertEqual(snapshot['account']['reserved'], Decimal('0'))
                self.assertEqual(snapshot['account']['available_balance'], Decimal('498.00'))
                self.assertEqual(service.list()['settlement_errors'], [])
            restarted = EventContracts(tmp)
            self.assertEqual(len(restarted.list()['contracts']), 3)
            self.assertEqual(restarted.account(), snapshot['account'])

    def test_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            for direction, amount in [('UP', 0), ('UP', 'NaN'), ('UP', '0.001'), ('SIDE', 1)]:
                with self.assertRaises(ValueError):
                    service.open('BTCUSDT', direction, amount)
            with self.assertRaises(ValueError):
                service.quote('SOLUSDT')

    def test_worker_retries_without_page_access_and_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            retried = threading.Event()
            calls = []
            def settle():
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError('temporary failure')
                retried.set()
            with patch.object(service, 'settle_due', side_effect=settle):
                service.start_settlement_worker(interval=0.01)
                self.assertTrue(retried.wait(2))
                service.stop_settlement_worker()
                self.assertFalse(service._worker.is_alive())

    def test_empty_settlement_response_remains_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            with patch.object(service, 'quote', return_value={'price': '100', 'time': 1000000}), patch('event_contracts.time.time', return_value=1000):
                contract = service.open('BTCUSDT', 'UP', 10)
            class Client:
                def futures_aggregate_trades(self, **kwargs):
                    return []
            with patch.object(service, '_client', return_value=Client()), patch('event_contracts.time.time', return_value=1601):
                self.assertEqual(service.settle_due(), [contract['id']])
                snapshot = service.list()
                self.assertEqual(snapshot['contracts'][0]['status'], 'open')
                self.assertEqual(snapshot['contracts'][0]['failure_count'], 1)
                self.assertEqual(snapshot['settlement_errors'], [contract['id']])

    def test_trade_before_expiry_is_not_used_for_settlement(self):
        """结算只认成交时间 >= 到期点的首笔成交，不能用到期前候选价。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            with patch.object(service, 'quote', return_value={'price': '100', 'time': 1000000}), patch('event_contracts.time.time', return_value=1000):
                contract = service.open('BTCUSDT', 'UP', 10)
            class Client:
                def futures_aggregate_trades(self, **kwargs):
                    return [{'p': '99', 'T': kwargs['startTime'] - 1},
                            {'p': '110', 'T': kwargs['startTime']}]
            with patch.object(service, '_client', return_value=Client()), patch('event_contracts.time.time', return_value=1601):
                self.assertEqual(service.settle_due(), [])
                result = service.by_id(contract['id'])
            self.assertEqual((result['status'], result['settlement_price']), ('win', '110'))

    def test_legacy_spot_position_keeps_original_price_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            with service._db() as db:
                db.execute("INSERT INTO contracts (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,price_source) VALUES ('BTCUSDT','UP','10','0.8','100',0,600000,'spot')")
            class Client:
                def get_aggregate_trades(self, **kwargs):
                    return [{'p': '110', 'T': 600001}]
                def futures_aggregate_trades(self, **kwargs):
                    raise AssertionError('legacy spot contracts must not use futures')
            with patch.object(service, '_client', return_value=Client()), patch('event_contracts.time.time', return_value=601):
                service.settle_due()
                result = service.list()['contracts'][0]
            self.assertEqual((result['price_source'], result['status']), ('spot', 'win'))


if __name__ == '__main__':
    unittest.main()
