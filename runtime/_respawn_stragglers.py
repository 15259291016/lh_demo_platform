"""错峰重新拉起真钱切换时因 mt5.initialize 并发冲突退出的策略。
每个策略间隔 8 秒，给足终端授权握手时间。启动后核对 PID 存活。
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = r"D:\Miniconda3\envs\lh-demo-0.1\python.exe"
SETTING = ROOT / "setting.json"
FLAGS = 0x01000000 | 0x00000008 | 0x00000200  # BREAKAWAY|DETACHED|NEW_GROUP
STRATS = ["gold_trade", "gold_box_hedge", "gold_donchian"]

cfg = json.loads(SETTING.read_text(encoding="utf-8"))["EXNESS"]
env = os.environ.copy()
for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
    env.pop(k, None)
env.update({
    "PYTHONUNBUFFERED": "1",
    "PYTHONIOENCODING": "utf-8",
    "EXNESS_EXPECTED_LOGIN": str(cfg["login"]),
    "EXNESS_EXPECTED_SERVER": str(cfg["server"]),
    "EXNESS_ACCOUNT_MODE": "real",
    "EXNESS_ACCOUNT_VERIFIED_AT": datetime.now(timezone.utc).isoformat(timespec="seconds"),
})

pidfile = ROOT / "runtime" / "exness_strategy_pids.json"
pids = json.loads(pidfile.read_text(encoding="utf-8")) if pidfile.exists() else {}

result = {}
for s in STRATS:
    script = ROOT / "strategies" / "gold_trade" / f"{s}.py"
    out = open(ROOT / "logs" / "exness" / f"{s}.log", "a", encoding="utf-8", errors="replace")
    err = open(ROOT / "runtime" / f"_respawn_{s}.err", "w", encoding="utf-8", errors="replace")
    try:
        p = subprocess.Popen(
            [PY, "-u", str(script), "--setting", str(SETTING)],
            cwd=str(ROOT / "strategies" / "gold_trade"),
            stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
            creationflags=FLAGS,
        )
    finally:
        out.close()
        err.close()
    result[s] = p.pid
    print(f"[SPAWN] {s}: pid={p.pid}", flush=True)
    time.sleep(8)  # 错峰，避免并发 initialize 抢终端授权
    alive = p.poll() is None
    print(f"[CHECK] {s}: pid={p.pid} alive_after_8s={alive} rc={p.poll()}", flush=True)

# 合并进 PID 文件
pids.update(result)
pidfile.write_text(json.dumps(pids, ensure_ascii=False, indent=2), encoding="utf-8")
print("pids=" + json.dumps(result), flush=True)
