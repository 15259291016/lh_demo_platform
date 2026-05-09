import json
import os
import time
import uuid
from pathlib import Path


class Mt5BridgeClient:
    """通过文件队列与 MT5 EA 执行层通信。"""

    def __init__(
        self,
        root_dir: str,
        bridge_root: str | None = None,
        timeout_sec: float = 5.0,
        poll_sec: float = 0.1,
    ) -> None:
        # 优先使用配置 EXNESS.bridge_root（建议指向 MT5 FILE_COMMON 对应目录）
        # 其次使用环境变量 MT5_BRIDGE_ROOT
        # 最后回落到项目内 runtime/mt5_bridge
        selected_root = (bridge_root or "").strip()
        if not selected_root:
            selected_root = os.getenv("MT5_BRIDGE_ROOT", "").strip()
        if not selected_root:
            selected_root = str(Path(root_dir) / "runtime" / "mt5_bridge")

        base = Path(selected_root)
        self.commands_dir = base / "commands"
        self.results_dir = base / "results"
        self.commands_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.timeout_sec = float(timeout_sec)
        self.poll_sec = float(poll_sec)

    def send_command(self, action: str, payload: dict) -> dict:
        command_id = uuid.uuid4().hex
        now = time.time()
        cmd = {
            "command_id": command_id,
            "action": action,
            "payload": payload,
            "created_at": now,
        }

        cmd_path = self.commands_dir / f"{command_id}.json"
        tmp_path = self.commands_dir / f"{command_id}.tmp"
        tmp_path.write_text(json.dumps(cmd, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(cmd_path)

        deadline = now + self.timeout_sec
        result_path = self.results_dir / f"{command_id}.json"

        while time.time() < deadline:
            if result_path.exists():
                raw = result_path.read_text(encoding="utf-8", errors="ignore")
                try:
                    data = json.loads(raw)
                finally:
                    try:
                        result_path.unlink()
                    except Exception:
                        pass
                return data
            time.sleep(self.poll_sec)

        raise TimeoutError(f"EA bridge 超时，未收到回执: action={action}, command_id={command_id}")

    def place_order(
        self,
        symbol: str,
        side: str,
        lot: float,
        sl_points: int,
        tp_points: int,
        deviation: int,
        magic: int,
        comment: str = "bidemo_bridge_order",
    ) -> dict:
        payload = {
            "symbol": symbol,
            "side": side.upper(),
            "lot": float(lot),
            "sl_points": int(sl_points),
            "tp_points": int(tp_points),
            "deviation": int(deviation),
            "magic": int(magic),
            "comment": comment,
        }
        return self.send_command("PLACE_ORDER", payload)

    def close_position(self, ticket: int) -> dict:
        return self.send_command("CLOSE_POSITION", {"ticket": int(ticket)})

    def close_all_by_symbol(self, symbol: str) -> dict:
        return self.send_command("CLOSE_ALL_BY_SYMBOL", {"symbol": str(symbol)})

    def close_all_by_symbol(self, symbol: str) -> dict:
        payload = {"symbol": symbol}
        return self.send_command("CLOSE_ALL_BY_SYMBOL", payload)
