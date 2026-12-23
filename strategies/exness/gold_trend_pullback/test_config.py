import unittest

from pydantic import ValidationError

from config import GoldTrendPullbackConfig, load_config

class GoldTrendPullbackConfigTests(unittest.TestCase):
    def test_project_config_loads_with_expected_simulation_defaults(self):
        config = load_config()
        self.assertEqual(config.mode, "offline_backtest")
        self.assertEqual(config.indicators.ema_fast_period, 20)
        self.assertEqual(config.indicators.ema_slow_period, 60)
        self.assertEqual(config.risk.risk_per_trade, 0.005)
        self.assertEqual(config.signals.execution, "next_bar_open")

    def test_custom_parameters_are_loaded(self):
        config = GoldTrendPullbackConfig.model_validate({
            "indicators": {"ema_fast_period": 10, "ema_slow_period": 45},
            "risk": {"initial_capital": 25000, "risk_per_trade": 0.01},
            "instrument": {"contract_multiplier": 50},
        })
        self.assertEqual(config.indicators.ema_fast_period, 10)
        self.assertEqual(config.risk.initial_capital, 25000)
        self.assertEqual(config.instrument.contract_multiplier, 50)

    def test_invalid_config_and_unknown_keys_are_rejected(self):
        with self.assertRaises(ValidationError):
            GoldTrendPullbackConfig.model_validate({"indicators": {"ema_fast_period": 60, "ema_slow_period": 20}})
        with self.assertRaises(ValidationError):
            GoldTrendPullbackConfig.model_validate({"mode": "live_trading"})
        with self.assertRaises(ValidationError):
            GoldTrendPullbackConfig.model_validate({"risk": {"risk_per_trade": 2}})


if __name__ == "__main__":
    unittest.main()
