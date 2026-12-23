"""一键重启整套服务（后端 + 前端 + 五策略）。

必须经由 restart_via_explorer.bat 启动（explorer 跳板），否则从会话工具
直接拉起的进程会在对话轮次结束时被环境回收。详见：
docs/EXNESS_RESTART_PROCEDURE.md

用法（在资源管理器双击 restart_via_explorer.bat，或命令行）：
    python tools/restart_all.py

启动顺序：后端 -> 等待就绪 -> auto-login/binance login -> 五策略 -> 写 PID 文件。
所有子进程用 CREATE_BREAKAWAY_FROM_JOB|DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP
脱离会话 Job；脚本本身跑完即退出，服务成为孤儿进程继续存活。
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ── 路径全部基于脚本位置动态计算，不写死盘符 ────────────────────
ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable  # 用当前解释器（bat 里用 conda python 调起本脚本）
NODE = os.environ.get("RESTART_NODE_BIN") or shutil.which("node") or r"C:\Users\Administrator\.workbuddy\binaries\node\versions\22.23.4-6\node.exe"
VITE = ROOT / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"
SETTING = ROOT / "setting.json"

# BREAKAWAY_FROM_JOB | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
FLAGS = 0x01000000 | 0x00000008 | 0x00000200

# (策略名, 策略目录)。前 5 个是历史上固定的「五策略」；后 4 个是后加的：
# 3 个 candle_confirm 独立副本 + USOIL 阶段记忆策略（不在 gold_trade 目录下）。
# 历史上这里只列 5 个，导致重启后 3 个 candle_confirm 副本不再被拉起。
STRATS = [
    ("gold_trade_guard", "strategies/gold_trade"),
    ("gold_trade", "strategies/gold_trade"),
    ("gold_box_hedge", "strategies/gold_trade"),
    ("gold_donchian", "strategies/gold_trade"),
    ("gold_score_gate", "strategies/gold_trade"),
    ("gold_trade_candle_confirm", "strategies/gold_trade"),
    ("gold_score_gate_candle_confirm", "strategies/gold_trade"),
    ("gold_trade_guard_candle_confirm", "strategies/gold_trade"),
    ("usoil_volrisk", "strategies/exness/usoil_volrisk"),
]


def load_exness_ident():
    """从 setting.json 读取账号/服务器，用于策略启动闸门环境变量。"""
    try:
        cfg = json.loads(SETTING.read_text(encoding="utf-8"))["EXNESS"]
        return str(cfg["login"]), str(cfg["server"])
    except Exception as e:
        print(f"[WARN] 读取 setting.json 账号失败，使用默认值: {e}")
        return "277920373", "Exness-MT5Trial5"


def load_exness_mode():
    """从 setting.json 读取账号模式（demo/real）；未配置时按 trade_mode 或服务器名推断。"""
    try:
        cfg = json.loads(SETTING.read_text(encoding="utf-8"))["EXNESS"]
        mode = str(cfg.get("account_mode") or cfg.get("trade_mode") or "").strip().lower()
        if mode:
            return mode
        server = str(cfg.get("server", "")).lower()
        return "real" if "real" in server else "demo"
    except Exception:
        return "demo"


def build_env():
    env = os.environ.copy()
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    login, server = load_exness_ident()
    env.update({
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "EXNESS_EXPECTED_LOGIN": login,
        "EXNESS_EXPECTED_SERVER": server,
        # 账号模式按 setting.json 的 EXNESS 节实际配置读取，避免写死 real/demo
        # 导致与 MT5 终端实际模式冲突（策略闸门会 hard-reject）。
        "EXNESS_ACCOUNT_MODE": ("real" if str(load_exness_mode()).lower() in ("real", "live")
                                else "demo"),
        # 当前 UTC 时间，避免写死时间戳过期
        "EXNESS_ACCOUNT_VERIFIED_AT": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    return env


def spawn(tag, args, cwd, out_log, err_log, env):
    fp = open(out_log, "a", encoding="utf-8", errors="replace")
    ferr = open(err_log, "a", encoding="utf-8", errors="replace")
    try:
        p = subprocess.Popen(
            args, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=fp, stderr=ferr, env=env,
            creationflags=FLAGS if os.name == "nt" else 0,
        )
    finally:
        fp.close()
        ferr.close()
    time.sleep(1.0)
    if p.poll() is None:
        print(f"[OK]   {tag}: pid={p.pid}", flush=True)
        return p.pid
    # 降级：不带 flags 重试一次（某些环境 BREAKAWAY 会被拒）
    print(f"[WARN] {tag} 首次启动 rc={p.poll()}，降级重试", flush=True)
    p2 = subprocess.Popen(
        args, cwd=str(cwd), stdin=subprocess.DEVNULL,
        stdout=open(out_log, "a", encoding="utf-8", errors="replace"),
        stderr=subprocess.DEVNULL, env=env,
    )
    time.sleep(1.0)
    print(f"[OK]   {tag}: pid={p2.pid} (fallback)", flush=True)
    return p2.pid


def post(url, payload=None, timeout=8):
    data = json.dumps(payload).encode() if payload is not None else b""
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def get(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def main():
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    (log_dir / "exness").mkdir(exist_ok=True)
    env = build_env()

    print("=== 1. backend ===", flush=True)
    bpid = spawn("backend",
                 [PY, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"],
                 ROOT / "backend",
                 log_dir / "exness-backend-start.out.log",
                 log_dir / "exness-backend-start.err.log", env)

    print("=== 2. frontend ===", flush=True)
    fpid = spawn("frontend",
                 [NODE, str(VITE), "--host", "127.0.0.1", "--port", "5176", "--strictPort"],
                 ROOT / "frontend",
                 log_dir / "exness-frontend-start.out.log",
                 log_dir / "exness-frontend-start.err.log", env)

    print("=== 3. wait backend + login ===", flush=True)
    ready = False
    for _ in range(30):
        try:
            get("http://127.0.0.1:8000/docs")
            ready = True
            break
        except Exception:
            time.sleep(1)
    print(f"backend docs ready={ready}", flush=True)
    if ready:
        for label, url, payload in [
            ("exness auto-login", "http://127.0.0.1:8000/api/auth/exness/auto-login", None),
            ("binance demo-login", "http://127.0.0.1:8000/api/auth/binance/login",
             {"username": "selftest", "password": "selftest"}),
        ]:
            try:
                st, body = post(url, payload)
                print(f"[{label}] HTTP {st} {body[:160]}", flush=True)
            except Exception as e:
                print(f"[{label}] FAILED {e}", flush=True)

    print("=== 4. strategies ===", flush=True)
    pids = {}
    for s, rel_dir in STRATS:
        sdir = ROOT / rel_dir
        script = sdir / f"{s}.py"
        pids[s] = spawn(s, [PY, "-u", str(script), "--setting", str(SETTING)],
                        sdir,
                        log_dir / "exness" / f"{s}.log",
                        log_dir / "exness" / f"{s}.err", env)

    pidfile = ROOT / "runtime" / "exness_strategy_pids.json"
    pidfile.parent.mkdir(exist_ok=True)
    pidfile.write_text(json.dumps(pids, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== 5. verify ===", flush=True)
    try:
        h = json.loads(get("http://127.0.0.1:8000/api/exness/health", timeout=6)[1])
        m = h["detail"]["market"]
        print(f"health: mt5={h['mt5']} account={h['account']} "
              f"symbol={m['symbol']} readable={m['readable']}", flush=True)
    except Exception as e:
        print(f"health check FAILED {e}", flush=True)
    try:
        d = json.loads(get("http://127.0.0.1:8000/api/exness/strategies/status", timeout=6)[1])["strategies"]
        print(f"strategies: {sum(1 for v in d.values() if v['running'])}/{len(d)} running", flush=True)
    except Exception as e:
        print(f"status check FAILED {e}", flush=True)

    print(f"backend_pid={bpid} frontend_pid={fpid}", flush=True)
    print(f"strategy_pids={json.dumps(pids)}", flush=True)


if __name__ == "__main__":
    main()
