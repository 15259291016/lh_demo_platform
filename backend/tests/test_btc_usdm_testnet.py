import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from binance_usdm_testnet import ENTRY_WINDOW_MS, TestnetExecution
from btc_perpetual_backtest import BAR_MS
from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
from strategy_management.binance_btc_range_config import BinanceBtcRangeConfig


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'state.json'
        self.client = Mock()
        self.client.futures_exchange_info.return_value = {'symbols': [
            {'symbol': 'BTCUSDT', 'status': 'TRADING', 'contractType': 'PERPETUAL', 'filters': [
                {'filterType': 'LOT_SIZE', 'stepSize': '0.001', 'minQty': '0.001', 'maxQty': '100'},
                {'filterType': 'MARKET_LOT_SIZE', 'stepSize': '0.001', 'minQty': '0.001', 'maxQty': '20'},
                {'filterType': 'MIN_NOTIONAL', 'notional': '100'},
            ]},
        ]}
        self.client.futures_orderbook_ticker.return_value = {'askPrice': '50000', 'bidPrice': '50000'}
        self.client.futures_get_open_orders.return_value = []
        self.client.futures_position_information.return_value = []
        self.bar = BAR_MS
        self.now = self.bar + BAR_MS
        self.client.futures_create_order.return_value = {
            'status': 'FILLED', 'executedQty': '0.004', 'updateTime': self.now,
        }
        self.executor = TestnetExecution(self.client, self.path, 'account')
        self.fast_cfg = BinanceBtcPerpetualConfig(execute_testnet=True)
        self.range_cfg = BinanceBtcRangeConfig(execute_testnet=True)
        self.long = {'signal': 'BUY_SIGNAL', 'stop_reference': 49800.0, 'target_reference': 51500.0,
                     'min_reward_risk': 1.2, 'max_bars': 12}
        self.short = {'signal': 'SELL_SIGNAL', 'stop_reference': 50200.0, 'target_reference': 48500.0,
                      'max_bars': 6}

    def tick_signal(self, strategy, cfg, signal, *, now=None):
        self.executor.tick(strategy, cfg, self.now if now is None else now, bar=self.bar, signal=signal)

    def set_position(self, amount):
        self.client.futures_position_information.return_value = [
            {'positionSide': 'BOTH', 'positionAmt': amount},
        ]

    def test_fast_entry_shared_with_range_and_closed_reduce_only(self):
        self.tick_signal('btc_perpetual', self.fast_cfg, self.long)
        order = self.client.futures_create_order.call_args.kwargs
        self.assertEqual(order['side'], 'BUY')
        self.assertEqual(Decimal(order['quantity']), Decimal('0.004'))
        self.set_position('0.004')
        self.client.futures_mark_price.return_value = {'markPrice': '50000'}
        second = TestnetExecution(self.client, self.path, 'account')
        second.tick('btc_range', self.range_cfg, self.now + 5_000, bar=self.bar, signal=self.short)
        self.assertEqual(self.client.futures_create_order.call_count, 1)
        self.client.futures_mark_price.return_value = {'markPrice': '49800'}
        second.tick('btc_range', self.range_cfg, self.now + 10_000)
        close = self.client.futures_create_order.call_args.kwargs
        self.assertEqual((close['side'], close['reduceOnly'], close['quantity']), ('SELL', 'true', '0.004'))
        self.assertEqual(close['newClientOrderId'], f'lh-fast-{self.bar}-x1')
        self.set_position('0')
        second.tick('btc_range', self.range_cfg, self.now + 15_000)
        self.tick_signal('btc_perpetual', self.fast_cfg, self.long, now=self.now + 15_000)
        self.assertEqual(self.client.futures_create_order.call_count, 2)

    def test_range_short_entry_and_timeout(self):
        self.tick_signal('btc_range', self.range_cfg, self.short)
        self.assertEqual(self.client.futures_create_order.call_args.kwargs['side'], 'SELL')
        self.set_position('-0.004')
        self.client.futures_mark_price.return_value = {'markPrice': '49900'}
        self.executor.tick('btc_range', self.range_cfg, self.now + 6 * BAR_MS)
        close = self.client.futures_create_order.call_args.kwargs
        self.assertEqual((close['side'], close['reduceOnly']), ('BUY', 'true'))

    def test_concurrent_workers_submit_only_one_order_while_account_is_flat(self):
        submitting = Event()
        finish_submission = Event()
        filled = self.client.futures_create_order.return_value

        def delayed_fill(**kwargs):
            submitting.set()
            if not finish_submission.wait(timeout=3):
                raise TimeoutError('test did not release entry submission')
            return filled

        self.client.futures_create_order.side_effect = delayed_fill
        second = TestnetExecution(self.client, self.path, 'account')
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.tick_signal, 'btc_perpetual', self.fast_cfg, self.long)
            try:
                self.assertTrue(submitting.wait(timeout=3))
                second.tick('btc_range', self.range_cfg, self.now, bar=self.bar, signal=self.short)
            finally:
                finish_submission.set()
            first.result()
        self.assertEqual(self.client.futures_create_order.call_count, 1)

    def test_timeout_after_entry_submission_is_reconciled_without_resubmission(self):
        filled = self.client.futures_create_order.return_value
        self.client.futures_create_order.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.tick_signal('btc_range', self.range_cfg, self.short)
        order_id = self.client.futures_create_order.call_args.kwargs['newClientOrderId']
        self.client.futures_get_order.return_value = filled
        restarted = TestnetExecution(self.client, self.path, 'account')
        restarted.tick('btc_range', self.range_cfg, self.now + 5000, bar=self.bar, signal=self.short)
        self.client.futures_get_order.assert_called_once_with(symbol='BTCUSDT', origClientOrderId=order_id)
        self.assertEqual(self.client.futures_create_order.call_count, 1)

    def test_rejects_stale_signal_existing_positions_and_low_reward(self):
        self.tick_signal('btc_perpetual', self.fast_cfg, self.long, now=self.now + ENTRY_WINDOW_MS)
        self.tick_signal('btc_perpetual', self.fast_cfg, {**self.long, 'target_reference': 50010})
        self.set_position('0.004')
        self.tick_signal('btc_range', self.range_cfg, self.short)
        self.client.futures_create_order.assert_not_called()

    def test_validation_request_never_uses_matching_endpoint(self):
        self.executor.check_order(self.range_cfg)
        self.client.futures_create_test_order.assert_called_once()
        self.client.futures_create_order.assert_not_called()

    def test_defaults_and_mainnet_execution_rejection(self):
        for config in (BinanceBtcRangeConfig, BinanceBtcPerpetualConfig):
            self.assertFalse(config().execute_testnet)
            with self.assertRaisesRegex(ValueError, 'execution is only available'):
                config(mode='mainnet', execute_testnet=True)

    def test_signed_client_targets_demo_futures(self):
        self.client.futures_get_position_mode.return_value = {'dualSidePosition': False}
        self.client.futures_account.return_value = {'canTrade': True}

        def position_mode():
            self.assertEqual(self.client.FUTURES_TESTNET_URL, 'https://demo-fapi.binance.com/fapi')
            return {'dualSidePosition': False}

        self.client.futures_get_position_mode.side_effect = position_mode
        settings = {'BINANCE_FUTURES_TESTNET': {'API_Key': 'fake-key', 'Secret_Key': 'fake-secret'}}
        with patch('binance_usdm_testnet.Client', return_value=self.client) as client_factory:
            TestnetExecution.connect(self.path.parent, settings)
        self.assertTrue(client_factory.call_args.kwargs['testnet'])
