import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel, ConfigDict, ValidationError
from strategy_management.models import StrategyRegistry, StrategySpec
from strategy_management.process_manager import StrategyProcessManager
from strategy_management.registries import build_binance_registry, build_exness_registry

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class DemoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval: int


class StrategyRegistryTests(unittest.TestCase):
    def test_read_only_manager_never_creates_pid_file_when_discovering_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            definitions = {"demo": {"script": root / "main.py", "cwd": root}}
            with patch.object(StrategyProcessManager, "_discover_pids", return_value={"demo": 42}), patch.object(
                StrategyProcessManager, "_strategy_process", side_effect=lambda name, pid: (pid == 42, None)
            ):
                reader = StrategyProcessManager(tmp, "binance", definitions, persist=False)
                self.assertFalse((root / "runtime").exists())
                self.assertTrue(reader.list_status()["demo"]["running"])
                self.assertFalse((root / "runtime").exists())
                manager = StrategyProcessManager(tmp, "binance", definitions)
                self.assertTrue(manager.list_status()["demo"]["running"])
                self.assertTrue((root / "runtime" / "binance_strategy_pids.json").is_file())

    def test_builtin_registries_are_platform_separated(self):
        binance = build_binance_registry(PROJECT_ROOT)
        exness = build_exness_registry(PROJECT_ROOT)
        self.assertEqual(set(binance.process_definitions()), {"demo_sma_crossover", "btc_fast_attack", "event_direction", "btc_perpetual", "btc_range"})
        self.assertEqual({x["qualified_id"] for x in binance.catalog()}, {
            "binance.demo_sma_crossover", "binance.btc_fast_attack", "binance.event_direction", "binance.btc_perpetual", "binance.btc_range",
        })
        self.assertTrue(all(x["configurable"] for x in binance.catalog() if x['strategy_id'] != 'event_direction'))
        self.assertEqual(set(exness.process_definitions()), {
            "gold_trade", "gold_box_hedge", "gold_donchian",
            "gold_score_gate", "gold_trade_guard",
            "gold_trade_candle_confirm", "gold_score_gate_candle_confirm",
            "gold_trade_guard_candle_confirm", "usoil_volrisk",
        })
        self.assertTrue(all(x["qualified_id"].startswith("exness.") for x in exness.catalog()))
        manager = StrategyProcessManager(PROJECT_ROOT, "exness", exness.process_definitions())
        for removed in ("btc_trade", "btc_scalp"):
            with self.assertRaisesRegex(ValueError, "未知策略"):
                manager.start(removed)

    def test_binance_demo_config_schema(self):
        registry = build_binance_registry(PROJECT_ROOT)
        self.assertEqual(
            registry.validate_config("demo_sma_crossover", {"symbol": "BTCUSDT", "fast_period": 5, "slow_period": 20}),
            {"symbol": "BTCUSDT", "interval": "1m", "fast_period": 5, "slow_period": 20, "poll_seconds": 30},
        )
        with self.assertRaises(ValidationError):
            registry.validate_config("demo_sma_crossover", {"fast_period": 20, "slow_period": 5})

    def test_binance_fast_attack_config_and_signal_math(self):
        registry = build_binance_registry(PROJECT_ROOT)
        config = registry.validate_config("btc_fast_attack", {})
        self.assertEqual(config["symbol"], "BTCUSDT")
        self.assertEqual(config["mode"], "testnet")
        with self.assertRaises(ValidationError):
            registry.validate_config("btc_fast_attack", {"ema_fast": 21, "ema_slow": 21})

        import importlib.util
        script = PROJECT_ROOT / "strategies" / "binance" / "btc_fast_attack" / "main.py"
        spec = importlib.util.spec_from_file_location("binance_btc_fast_attack", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cfg_type = __import__("strategy_management.binance_btc_fast_attack_config", fromlist=["BinanceBtcFastAttackConfig"]).BinanceBtcFastAttackConfig
        cfg = cfg_type.model_validate({"bars": 200, "breakout_bars": 10})

        def candles(count, slope, oscillation=0.0):
            rows = []
            for i in range(count):
                close = 100 + slope * i + (oscillation if i % 2 == 0 else -oscillation)
                rows.append({"open_time": i * 300000, "open": close - 0.02,
                             "high": close + 0.3, "low": close - 0.3,
                             "close": close, "volume": 10 + i})
            return rows

        result = module.evaluate_signal(candles(200, 0.08, 0.25), candles(80, 0.5), candles(80, 1.0), cfg)
        self.assertEqual(result["signal"], "BUY_SIGNAL")
        self.assertEqual(result["action"], "NO_ORDER")
        self.assertLess(result["stop_reference"], result["entry_reference"])
        self.assertLess(result["tp1_reference"], result["tp2_reference"])
        self.assertLess(result["tp2_reference"], result["tp3_reference"])

    def test_demo_crossover_math_without_network(self):
        import importlib.util
        script = PROJECT_ROOT / "strategies" / "binance" / "demo_sma_crossover" / "main.py"
        spec = importlib.util.spec_from_file_location("binance_demo_strategy", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        buy, _, _ = module.crossover_signal([10, 10, 10, 10, 10, 10, 14], 2, 4)
        sell, _, _ = module.crossover_signal([10, 10, 10, 10, 10, 10, 6], 2, 4)
        self.assertEqual(buy, "BUY_SIGNAL")
        self.assertEqual(sell, "SELL_SIGNAL")

    def test_config_is_validated_by_registered_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "strategies" / "binance" / "demo"
            work.mkdir(parents=True)
            script = work / "main.py"
            script.write_text("# test entrypoint", encoding="utf-8")
            spec = StrategySpec("demo", "binance", "Demo", "test", "python-binance", script, work, config_model=DemoConfig)
            registry = StrategyRegistry("binance", root, [spec])
            self.assertEqual(registry.validate_config("demo", {"interval": 5}), {"interval": 5})
            with self.assertRaises(ValidationError):
                registry.validate_config("demo", {"interval": "bad"})
            with self.assertRaises(ValidationError):
                registry.validate_config("demo", {"interval": 5, "unexpected": True})

    def test_cross_platform_registration_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "strategies" / "exness" / "demo"
            work.mkdir(parents=True)
            script = work / "main.py"
            script.write_text("# test entrypoint", encoding="utf-8")
            spec = StrategySpec("demo", "exness", "Demo", "test", "mt5", script, work)
            with self.assertRaisesRegex(ValueError, "不能注册到 binance"):
                StrategyRegistry("binance", root, [spec])

    def test_binance_manager_has_isolated_state_and_rejects_exness_id(self):
        manager = StrategyProcessManager(PROJECT_ROOT, "binance", {})
        self.assertEqual(manager._state_path, PROJECT_ROOT / "runtime" / "binance_strategy_pids.json")
        self.assertNotEqual(manager._state_path, PROJECT_ROOT / "runtime" / "exness_strategy_pids.json")
        with self.assertRaisesRegex(ValueError, "未知策略"):
            manager.start("btc_trade")

    def test_entrypoint_cannot_escape_strategy_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "strategies" / "binance" / "demo"
            work.mkdir(parents=True)
            script = root / "outside.py"
            script.write_text("# test entrypoint", encoding="utf-8")
            spec = StrategySpec("demo", "binance", "Demo", "test", "python-binance", script, work)
            with self.assertRaisesRegex(ValueError, "必须位于项目 strategies"):
                StrategyRegistry("binance", root, [spec])


if __name__ == "__main__":
    unittest.main()
