import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_contracts import EventContracts


class EventContractsTests(unittest.TestCase):
    def test_contracts_settle_once_and_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            with patch.object(service, 'quote', return_value={'price': '100', 'time': 1000000}), patch('event_contracts.time.time', return_value=1000):
                up = service.open('BTCUSDT', 'UP', 10)
                down = service.open('ETHUSDT', 'DOWN', 10)
            class Client:
                def get_aggregate_trades(self, **kwargs):
                    return [{'p': '110', 'T': kwargs['startTime'] + 5}]
            with patch.object(service, '_client', return_value=Client()), patch('event_contracts.time.time', return_value=1601):
                result = {r['id']: r for r in service.list()['contracts']}
                self.assertEqual((result[up['id']]['status'], result[up['id']]['profit']), ('win', '8.00'))
                self.assertEqual((result[down['id']]['status'], result[down['id']]['profit']), ('loss', '-10.00'))
                self.assertEqual(service.list()['settlement_errors'], [])
            self.assertEqual(len(EventContracts(tmp).list()['contracts']), 2)

    def test_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = EventContracts(tmp)
            for direction, amount in [('UP', 0), ('UP', 'NaN'), ('UP', '0.001'), ('SIDE', 1)]:
                with self.assertRaises(ValueError):
                    service.open('BTCUSDT', direction, amount)
            with self.assertRaises(ValueError):
                service.quote('SOLUSDT')


if __name__ == '__main__':
    unittest.main()
