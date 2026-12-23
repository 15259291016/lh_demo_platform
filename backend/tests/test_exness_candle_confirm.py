import importlib
import sys
import unittest
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "strategies" / "gold_trade"))

from candle_confirm_entry import confirms_breakout
from candle_confirm_profit_protection import ProfitStopTracker, advance_live_stop
from strategy_management.registries import build_exness_registry


VARIANTS = {
    "gold_trade_candle_confirm": 2026121701,
    "gold_score_gate_candle_confirm": 2026121702,
    "gold_trade_guard_candle_confirm": 2026121703,
}
SYMBOL = SimpleNamespace(
    point=0.01, digits=2, trade_tick_size=0.01, trade_tick_value=1.0,
    trade_stops_level=0, trade_freeze_level=0,
)


class CandleConfirmTests(unittest.TestCase):
    def setUp(self):
        self.context = self.enterContext(ExitStack())
        self.context.enter_context(redirect_stdout(StringIO()))

    def variants(self):
        for name, magic in VARIANTS.items():
            module = importlib.import_module(name)
            cfg = module.load_config(ROOT / "setting.json")[-1]
            self.assertTrue(cfg.dry_run)
            self.assertEqual(cfg.magic, magic)
            yield module, cfg

    def test_exness_registry_contains_only_the_three_new_exness_variants(self):
        registry = build_exness_registry(ROOT)
        self.assertTrue(set(VARIANTS).issubset(registry.process_definitions()))
        self.assertEqual(
            {spec["qualified_id"] for spec in registry.catalog() if spec["strategy_id"] in VARIANTS},
            {f"exness.{strategy_id}" for strategy_id in VARIANTS},
        )

    def test_entry_filter_uses_same_closed_snapshot_as_base_signal(self):
        cases = {
            1: ((100.0, 102.25, 99.0, 102.0), (99.1, 102.25, 99.0, 100.0)),
            -1: ((100.0, 101.0, 97.75, 98.0), (100.9, 101.0, 97.75, 100.0)),
        }
        for module, cfg in self.variants():
            cfg.enable_range_filter = False
            for direction, (breakout, wick_only) in cases.items():
                with self.subTest(strategy=module.STRATEGY_ID, direction=direction), ExitStack() as mocks:
                    rows = np.array([(100.0, 101.0, 99.0, 100.0)] * 80,
                                    dtype=[(name, "f8") for name in ("open", "high", "low", "close")])
                    rows[-2] = breakout
                    quote = 100 + 2 * direction
                    rates = mocks.enter_context(patch.object(module, "get_rates", return_value=rows))
                    mocks.enter_context(patch.object(module, "get_tick", return_value=SimpleNamespace(
                        bid=quote - 0.01, ask=quote + 0.01)))
                    mocks.enter_context(patch.object(module, "calc_rsi", return_value=np.full(len(rows), 50.0)))
                    mocks.enter_context(patch.object(module, "calc_atr", return_value=np.full(len(rows), 2.0)))
                    mocks.enter_context(patch.object(module, "calc_ema", side_effect=lambda closes, period:
                        np.full(len(closes), 100.0 + direction if period == cfg.ema_fast else 100.0)))
                    mocks.enter_context(patch.object(module, "calc_entry_score", return_value=(7, "")))
                    mocks.enter_context(patch.object(module, "get_symbol_info", return_value=SYMBOL))
                    mocks.enter_context(patch.object(module, "calc_lot", return_value=(0.02, 1.0, 0.0)))
                    if hasattr(module, "_guard_check"):
                        mocks.enter_context(patch.object(module, "_guard_check", return_value=(True, "")))

                    self.assertEqual(module.get_m5_signal(cfg)[0], direction)
                    rates.assert_called_once_with(cfg.symbol, cfg.timeframe, cfg.bars)
                    rates.reset_mock()
                    rows[-2], rows[-1] = wick_only, breakout
                    self.assertIsNone(module.get_m5_signal(cfg))
                    rates.assert_called_once_with(cfg.symbol, cfg.timeframe, cfg.bars)

    def test_directional_body_and_close_location_are_required(self):
        candle = {"open": 101.85, "high": 102.25, "low": 99.0, "close": 102.0}
        self.assertFalse(confirms_breakout(candle, 1, 101, 2, 0.3, 0.75))
        candle.update(open=100, high=105)
        self.assertFalse(confirms_breakout(candle, 1, 101, 2, 0.3, 0.75))
        candle["high"] = float("nan")
        self.assertFalse(confirms_breakout(candle, 1, 101, 2, 0.3, 0.75))

    def test_profit_protection_arms_and_closes_on_retracement_in_simulation(self):
        for module, cfg in self.variants():
            for direction in (1, -1):
                with self.subTest(strategy=module.STRATEGY_ID, direction=direction), ExitStack() as mocks:
                    mocks.enter_context(patch.object(module, "_POSITION_STATE", {}))
                    mocks.enter_context(patch.object(module, "_DRY_HB", {"last": 0.0}))
                    mocks.enter_context(patch.object(module._PROFIT_STOP, "_closed_indicators", return_value=(100, 2)))
                    mocks.enter_context(patch.object(module, "get_symbol_info", return_value=SYMBOL))
                    order = mocks.enter_context(patch.object(module.mt5, "order_send"))
                    record = mocks.enter_context(patch.object(module.STAT, "record"))
                    mocks.enter_context(patch.object(module, "_set_retrace_cooldown"))
                    if hasattr(module, "check_exit_spike"):
                        mocks.enter_context(patch.object(module, "check_exit_spike", return_value=(False, "")))
                        mocks.enter_context(patch.object(module, "_accumulate_score_close"))
                    prices = [100 + direction * delta for delta in (1.9, 2.5, 0.35)]
                    quotes = [SimpleNamespace(bid=price if direction == 1 else price - 0.1,
                                              ask=price if direction == -1 else price + 0.1)
                              for price in prices]
                    mocks.enter_context(patch.object(module.mt5, "symbol_info_tick", side_effect=quotes))
                    module.register_position(cfg, 12, direction, 100.0, 0.02,
                                             100 + direction * 10, 100 + direction * 20,
                                             100 + direction * 30, 100 - direction * 2, 2)
                    state = module._POSITION_STATE[12]
                    module.manage_open_positions(cfg)
                    self.assertEqual(state["sl"], 100 - direction * 2)
                    module.manage_open_positions(cfg)
                    self.assertEqual(state["sl"], 100 + direction * 0.4)
                    module.manage_open_positions(cfg)
                    self.assertNotIn(12, module._POSITION_STATE)
                    record.assert_called_once()
                    order.assert_not_called()

    def test_live_stop_retries_broker_rejection_without_loosening_local_stop(self):
        cfg = importlib.import_module("gold_trade_candle_confirm").FunConfig(dry_run=False)
        tracker = ProfitStopTracker(None, None, None)
        state = {"entry": 100.0, "sl": 98.0, "direction": 1}
        pos = SimpleNamespace(ticket=12, price_open=100.0, sl=98.0)
        modify = Mock(side_effect=[False, True])
        with patch.object(tracker, "_closed_indicators", return_value=(100.0, 2.0)), patch(
            "candle_confirm_profit_protection.time.monotonic", side_effect=[10, 12, 16]
        ):
            self.assertFalse(advance_live_stop(tracker, cfg, state, pos, 102.5, SYMBOL, modify))
            self.assertEqual(state["sl"], 100.4)
            self.assertFalse(advance_live_stop(tracker, cfg, state, pos, 102.0, SYMBOL, modify))
            self.assertTrue(advance_live_stop(tracker, cfg, state, pos, 102.0, SYMBOL, modify))
        self.assertEqual(modify.call_count, 2)

    def test_ema_trailing_ignores_open_candle_and_keeps_stronger_server_stop(self):
        cfg = importlib.import_module("gold_trade_candle_confirm").FunConfig()
        rows = np.full(80, (104.0,), dtype=[("close", "f8")])
        rows[-1]["close"] = 999
        tracker = ProfitStopTracker(lambda *_: rows, lambda closes, _: closes,
                                    lambda candles, _: np.full(len(candles), 2.0))
        state = {"entry": 100.0, "sl": 98.0, "direction": 1}
        tracker.advance(cfg, state, 105, 0.01, 2)
        self.assertEqual(state["sl"], 102.0)
        tracker.advance(cfg, state, 104, 0.01, 2, server_stop=102.5)
        self.assertEqual(state["sl"], 102.5)


if __name__ == "__main__":
    unittest.main()
