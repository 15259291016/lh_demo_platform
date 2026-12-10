import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
spec = importlib.util.spec_from_file_location('btc_perpetual', ROOT / 'strategies/binance/btc_perpetual/main.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PerpetualTests(unittest.TestCase):
    def test_uses_futures_and_discards_unclosed_candle(self):
        class Client:
            def futures_klines(self, **kwargs):
                self.args = kwargs
                return [[i * 60000, '1', '2', '0.5', '1', '1', (i+1)*60000-1] for i in range(4)]
        client = Client()
        result = module.closed_candles(client, '1m', 3, 180000)
        self.assertEqual(client.args['symbol'], 'BTCUSDT')
        self.assertEqual([x['open_time'] for x in result], [0, 60000, 120000])

    def test_missing_history_fails_closed(self):
        class Client:
            def futures_klines(self, **kwargs):
                return []
        with self.assertRaisesRegex(ValueError, 'insufficient'):
            module.closed_candles(Client(), '5m', 3, 1000000)

    def test_shared_reader_rejects_gaps_and_stale_candles(self):
        from btc_perpetual_market import checked_candles

        class Client:
            def futures_klines(self, **kwargs):
                return [[i * 900000, '1', '2', '0.5', '1', '1', (i+1)*900000-1] for i in self.indices]

        client = Client()
        for indices, error in (([1, 2, 3], 'stale'), ([1, 2, 4], 'unordered')):
            client.indices = indices
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                checked_candles(client, 'ETHUSDT', '15m', 3, 4500000)


if __name__ == '__main__':
    unittest.main()
