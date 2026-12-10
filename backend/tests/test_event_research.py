import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_research import Candle, HORIZON, MINUTE_MS, backtest, evaluate, fit_logistic, predict, samples, temporal_split
from event_history import download
from event_strategy import decision, features, handle_signal
from unittest.mock import patch


class EventResearchTests(unittest.TestCase):
    def candles(self):
        return [Candle(i * MINUTE_MS, 100 + i * .02 + (i % 11) * .07, 10 + i % 9) for i in range(300)]

    def test_labels_target_ten_minute_close_and_features_ignore_future(self):
        rows = self.candles()
        x, y, t = samples(rows)
        i = int(t[0] // MINUTE_MS) - 1
        self.assertEqual(y[0], int(rows[i + HORIZON].close > rows[i].close))
        changed = list(rows)
        changed[i + HORIZON] = Candle(changed[i + HORIZON].open_time, rows[i].close * .9, 12)
        x2, y2, t2 = samples(changed)
        self.assertEqual(t[0], t2[0])
        np.testing.assert_allclose(x[0], x2[0])
        self.assertNotEqual(y[0], y2[0])
        np.testing.assert_allclose(x[0], features(rows[:i + 1]))

    def test_shadow_decision_refuses_stale_and_never_orders(self):
        rows = [Candle(i * MINUTE_MS, 100 + (i % 30) * .1, 10 + i % 9) for i in range(300)]
        result = decision(rows, now_ms=rows[-1].open_time + MINUTE_MS)
        self.assertEqual(result['action'], 'SHADOW_ONLY')
        self.assertIn(result['direction'], ('UP', 'DOWN', 'HOLD'))
        with self.assertRaisesRegex(ValueError, 'stale'):
            decision(rows, now_ms=rows[-1].open_time + 4 * MINUTE_MS)

    def test_gaps_and_overlapping_labels_excluded(self):
        rows = self.candles()
        del rows[60]
        x, y, t = samples(rows)
        self.assertFalse(any(51 * MINUTE_MS <= stamp <= 81 * MINUTE_MS for stamp in t))
        train, valid, test = temporal_split(t)
        self.assertLess(t[train[-1]] + HORIZON * MINUTE_MS, t[valid[0]])
        self.assertLess(t[valid[-1]] + HORIZON * MINUTE_MS, t[test[0]])

    def test_probability_and_expected_return(self):
        rng = np.random.default_rng(1)
        x = rng.normal(size=(120, 6))
        y = (x[:, 0] > 0).astype(int)
        p = predict(fit_logistic(x, y), x)
        self.assertTrue(np.all((p > 0) & (p < 1)))
        result = evaluate([.7, .3, .5], [1, 1, 0], .6)
        self.assertEqual(result['signals'], 2)
        self.assertAlmostEqual(result['unit_profit'], -.2)

    def test_backtest_excludes_overlapping_positions(self):
        result = backtest([.8, .8, .2], [1, 0, 1], [0, MINUTE_MS, 10 * MINUTE_MS], .6)
        self.assertEqual(result['trades'], 2)
        self.assertAlmostEqual(result['unit_profit'], -.2)
        self.assertEqual(result['max_drawdown_units'], 1)

    def test_tie_retains_position_and_has_zero_profit(self):
        result = backtest([.8, .8, .8], [-1, 1, 1], [0, MINUTE_MS, 10 * MINUTE_MS], .6)
        self.assertEqual(result['trades'], 2)
        self.assertEqual(result['wins'], 1)
        self.assertAlmostEqual(result['unit_profit'], .8)
        self.assertEqual(evaluate([.8], [-1], .6)['unit_profit'], 0)
        rows = self.candles()
        target = 20
        rows[target + 10] = Candle(rows[target + 10].open_time, rows[target].close, 10)
        _, labels, stamps = samples(rows)
        self.assertEqual(labels[list(stamps).index((target + 1) * MINUTE_MS)], -1)

    def test_failed_signal_can_retry(self):
        class Risk:
            calls = 0
            def open_signal(self, *args):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError('temporary')
                return {'status': 'opened'}
        risk, last = Risk(), {}
        result = {'direction': 'UP', 'candle_open': 42}
        with self.assertRaises(RuntimeError):
            handle_signal(risk, 'BTCUSDT', result, last)
        self.assertEqual(last, {})
        self.assertEqual(handle_signal(risk, 'BTCUSDT', result, last)['status'], 'opened')
        self.assertIsNone(handle_signal(risk, 'BTCUSDT', result, last))

    def test_download_pages_and_rejects_gaps(self):
        class Client:
            def futures_klines(self, **kwargs):
                start, end = kwargs['startTime'], kwargs['endTime']
                return [[t, 0, 0, 0, '100', '2'] for t in range(start, min(end + 1, start + 1000 * MINUTE_MS), MINUTE_MS)]
        with patch('event_history.time.time', return_value=200000):
            rows = download('BTCUSDT', 0, 1001 * MINUTE_MS, Client())
            self.assertEqual(len(rows), 1001)
            class Gap(Client):
                def futures_klines(self, **kwargs):
                    return super().futures_klines(**kwargs)[1:]
            with self.assertRaisesRegex(RuntimeError, 'non-contiguous'):
                download('BTCUSDT', 0, 10 * MINUTE_MS, Gap())


if __name__ == '__main__':
    unittest.main()
