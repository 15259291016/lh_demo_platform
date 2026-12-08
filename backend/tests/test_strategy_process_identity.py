import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from strategy_management.process_manager import StrategyProcessManager


class ProcessIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.script = root / "btc" / "main.py"
        with patch.object(StrategyProcessManager, "_discover_pids", return_value={}):
            self.manager = StrategyProcessManager(root, "binance", {
                "btc": {"script": self.script, "cwd": self.script.parent},
            })

    def test_wrong_saved_pid_is_never_stopped_or_reported_running(self):
        self.manager._pids["btc"] = 12345
        with patch.object(self.manager, "_strategy_process", return_value=(False, None)), \
             patch.object(self.manager, "_discover_pids", return_value={}), \
             patch("psutil.Process") as process:
            self.assertFalse(self.manager.list_status()["btc"]["running"])
            self.manager._pids["btc"] = 12345
            self.assertEqual(self.manager.stop("btc")["status"], "not_running")
            process.assert_not_called()

    def test_unverifiable_pid_blocks_start_and_stop(self):
        self.manager._pids["btc"] = 12345
        with patch.object(self.manager, "_strategy_process", return_value=(None, None)):
            self.assertTrue(self.manager.list_status()["btc"]["identity_unknown"])
            with self.assertRaisesRegex(RuntimeError, "无法确认"):
                self.manager.start("btc")
            with self.assertRaisesRegex(RuntimeError, "无法确认"):
                self.manager.stop("btc")

    def test_script_identity_and_safe_stop(self):
        import psutil
        proc = MagicMock()
        proc.is_running.return_value = True
        proc.status.return_value = psutil.STATUS_RUNNING
        proc.name.return_value = "python.exe"
        proc.cmdline.return_value = ["python.exe", "-u", str(self.script)]
        with patch("psutil.Process", return_value=proc):
            self.assertTrue(self.manager._strategy_process("btc", 12345)[0])
            proc.cmdline.return_value = ["python.exe", "-u", str(self.script.parent.parent / "other" / "main.py")]
            self.assertFalse(self.manager._strategy_process("btc", 12345)[0])
            proc.cmdline.return_value = ["python.exe", "-u", str(self.script)]
            self.manager._pids["btc"] = 12345
            self.assertEqual(self.manager.stop("btc")["status"], "stopped")
            proc.kill.assert_called_once()


if __name__ == "__main__":
    unittest.main()
