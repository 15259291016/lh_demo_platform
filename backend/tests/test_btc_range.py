import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from btc_perpetual_backtest import cost_adjusted_entry, replay
from btc_perpetual_fast import filter_fast_signal, kdj
from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
from btc_perpetual_regime import market_regime, range_entry, range_signal
from strategy_management.binance_btc_range_config import BinanceBtcRangeConfig


def candles(prices):
    return [{'open_time': i * 300000, 'open': p, 'close': p,
             'high': p + 0.25, 'low': p - 0.25} for i, p in enumerate(prices)]


class RangeTests(unittest.TestCase):
    def test_optimized_fast_requires_fresh_breakout_and_alignment(self):
        cfg = BinanceBtcPerpetualConfig()
        rows = candles([100] * 20 + [102])
        signal = {'signal': 'BUY_SIGNAL', 'h1_bias': 1, 'm15_bias': 1,
                  'tp3_reference': 110, 'stop_reference': 99}
        accepted = filter_fast_signal(signal, rows, cfg)
        self.assertEqual(accepted['target_reference'], 110)
        self.assertEqual(accepted['max_bars'], 12)
        self.assertEqual(filter_fast_signal({**signal, 'h1_bias': -1}, rows, cfg)['signal'], 'HOLD')
        rows[-1]['close'] = 100
        self.assertEqual(filter_fast_signal(signal, rows, cfg)['reason'], 'no_fresh_breakout')

    def test_fast_entry_requires_net_reward_after_costs(self):
        cfg = BinanceBtcRangeConfig(fee_rate=0.0005, slippage_rate=0.0002)
        signal = {'signal': 'BUY_SIGNAL', 'target_reference': 100.2,
                  'stop_reference': 99.9, 'min_reward_risk': 1.2}
        self.assertIsNone(cost_adjusted_entry(signal, 100, cfg))
        self.assertIsNotNone(cost_adjusted_entry({**signal, 'target_reference': 102}, 100, cfg))

    def test_kdj_uses_standard_smoothing_and_flat_seed(self):
        rows = candles([100] * 9 + [101])
        rows[-1]['high'] = 101
        self.assertEqual(kdj(rows)[0], (50, 50, 50))
        k, d, j = kdj(rows)[-1]
        self.assertAlmostEqual(k, 200 / 3)
        self.assertAlmostEqual(d, 500 / 9)
        self.assertAlmostEqual(j, 800 / 9)

    def test_kdj_confirms_recent_cross_and_requires_j_direction(self):
        cfg = BinanceBtcPerpetualConfig()
        rows = candles([100] * 20)
        signal = {'signal': 'BUY_SIGNAL', 'h1_bias': 1, 'm15_bias': 1,
                  'tp3_reference': 110, 'stop_reference': 99}
        values = [(38, 40, 34), (39, 40, 37), (42, 41, 44), (44, 42, 48)]
        with patch('btc_perpetual_fast.kdj', return_value=values):
            accepted = filter_fast_signal(signal, rows, cfg, entry_confirmation='kdj')
        self.assertEqual(accepted['signal'], 'BUY_SIGNAL')
        self.assertEqual(accepted['kdj_j'], 48)
        with patch('btc_perpetual_fast.kdj', return_value=[*values[:-1], (42, 41.9, 42.2)]):
            skipped = filter_fast_signal(signal, rows, cfg, entry_confirmation='kdj')
        self.assertEqual(skipped['reason'], 'no_kdj_confirmation')

    def test_regime_classification(self):
        flat = candles([100 + math.sin(i * math.pi / 2) for i in range(80)])
        trend = candles([100 + i for i in range(80)])
        self.assertEqual(market_regime(flat)['regime'], 'RANGE')
        self.assertEqual(market_regime(trend)['regime'], 'TREND')
        self.assertEqual(market_regime(candles([100] * 80))['regime'], 'RANGE')

    def test_range_filter_and_reentry(self):
        prices = [100 + (i % 2) * 0.4 for i in range(50)] + [96, 98]
        long = range_signal(candles(prices), {'regime': 'RANGE'})
        self.assertEqual(long['signal'], 'BUY_SIGNAL')
        self.assertLess(long['stop_reference'], long['entry_reference'])
        self.assertGreater(long['target_reference'], long['entry_reference'])
        short = range_signal(candles([200-p for p in prices]), {'regime': 'RANGE'})
        self.assertEqual(short['signal'], 'SELL_SIGNAL')
        self.assertEqual(range_signal(candles(prices), {'regime': 'TREND'})['signal'], 'HOLD')

    def test_range_entry_rejects_insufficient_reward(self):
        cfg = BinanceBtcRangeConfig(fee_rate=0, slippage_rate=0)
        signal = {'signal': 'BUY_SIGNAL', 'target_reference': 110, 'stop_reference': 95}
        self.assertEqual(range_entry(signal, 100, cfg), 100)
        self.assertIsNone(range_entry(signal, 109, cfg))
        self.assertIsNone(range_entry(signal, 111, cfg))

    def test_replay_stop_first_and_single_position(self):
        rows = candles([100, 100, 100, 100])
        rows[2].update(high=108, low=94)
        a = {'strategy': 'btc_range', 'signal': 'BUY_SIGNAL', 'target_reference': 108, 'stop_reference': 95, 'max_bars': 6}
        b = {'strategy': 'btc_perpetual', 'signal': 'SELL_SIGNAL', 'tp1_reference': 90, 'stop_reference': 105}
        cfg = BinanceBtcRangeConfig(fee_rate=0, slippage_rate=0)
        result = replay(rows, {0: a, 300000: b}, [], cfg)
        self.assertEqual(result['trade_count'], 1)
        self.assertEqual(result['blocked_signals'], 1)
        self.assertEqual(result['trades'][0]['reason'], 'stop')
        self.assertEqual(result['net_pnl_per_btc'], -5)

    def test_replay_funding_and_timeout(self):
        cfg = BinanceBtcRangeConfig(fee_rate=0, slippage_rate=0)
        rows = candles([100] * 8)
        a = {'strategy': 'btc_range', 'signal': 'BUY_SIGNAL', 'target_reference': 110, 'stop_reference': 95, 'max_bars': 6}
        result = replay(rows, {0: a}, [{'time': 600000, 'rate': 0.001, 'mark_price': 100}], cfg)
        trade = result['trades'][0]
        self.assertEqual(trade['reason'], 'timeout')
        self.assertEqual(trade['closed_bar'], 6 * 300000)
        self.assertAlmostEqual(trade['pnl'], -0.1)

    def test_replay_sizes_fees_and_compounds_from_available_balance(self):
        cfg = BinanceBtcRangeConfig(fee_rate=0.0005, slippage_rate=0.0002)
        rows = candles([100] * 4)
        rows[1]['high'] = rows[3]['high'] = 102
        signal = {'strategy': 'btc_perpetual', 'signal': 'BUY_SIGNAL',
                  'tp1_reference': 102, 'stop_reference': 95}
        result = replay(rows, {0: signal, 600000: signal}, [], cfg,
                        initial_balance=500, leverage=3)
        first, second = result['trades']
        self.assertAlmostEqual(first['entry_notional'] * (1 / 3 + 2 * cfg.fee_rate), 500)
        self.assertAlmostEqual(first['fees'], cfg.fee_rate * (first['entry'] + first['exit']) * first['quantity_btc'])
        self.assertAlmostEqual(first['slippage'], (100 + 102) * cfg.slippage_rate * first['quantity_btc'])
        self.assertAlmostEqual(second['entry_notional'] * (1 / 3 + 2 * cfg.fee_rate), first['equity_after'])
        self.assertAlmostEqual(result['final_balance_usdt'], first['equity_after'] + second['pnl'])


if __name__ == '__main__':
    unittest.main()
