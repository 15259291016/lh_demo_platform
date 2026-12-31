#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日 07:00 重置：把日亏限额改回标准值，并在条件满足时自动解除账户熔断。

运行时机
--------
每个交易日 07:00 之后（交易日边界也在 07:00，见 strategies/common/trading_day.py）。
建议由定时任务调用；也可以手动执行。

做什么
------
1. 把 ``runtime/account_risk.json`` 的 ``daily_loss_limit`` 改回标准值 12.0 USD
   （= 净值的 12%）。临时放宽过的额度不会跨日保留。
2. 如果账户级熔断仍处于锁定状态，**且**下列条件全部满足，则解除锁定：
   - 账户无持仓；
   - 净值 ≥ 100 USD；
   - 预期在跑的策略进程都存活；
   - 这些策略的日志尾部没有 Traceback。
   任何一条不满足都**只报告、不解除**，留给人判断。
3. 打印一份可读报告。

不做什么
--------
* 不下单、不平仓、不改手数、不改 SL/TP。
* 不改任何策略参数，不重启策略进程。
* 后端不可用时直接报错退出，不做任何写入。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "strategies" / "common"))
import trading_day  # noqa: E402  交易日边界（每日 07:00 切日）

BASE = "http://127.0.0.1:8000"
TIMEOUT = 20
DRY_RUN = "--dry-run" in sys.argv

# 标准日亏限额：12 USD ≈ 净值 100.38 的 12%，落在回测最优区间 10–15 USD 内。
STANDARD_DAILY_LOSS_LIMIT = 12.0
MIN_EQUITY = 100.0
# 预期在跑的策略（其余策略已人工停用，不纳入判定）。
EXPECTED_RUNNING = ["gold_score_gate", "gold_trade_candle_confirm"]
LOG_TAIL_BYTES = 50_000


def _req(method: str, path: str, payload: dict | None = None) -> dict:
    url = BASE + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw.strip() else {}


def _log_has_traceback(log_path: Path) -> tuple[bool, str]:
    """只看日志尾部，避免把历史遗留的 Traceback 当成本次故障。"""
    if not log_path.exists():
        return False, "日志文件不存在"
    try:
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - LOG_TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
        mtime = datetime.fromtimestamp(log_path.stat().st_mtime)
    except OSError as exc:
        return True, f"读取日志失败: {exc}"
    count = tail.count("Traceback")
    age_min = (datetime.now() - mtime).total_seconds() / 60.0
    if count:
        return True, f"尾部 {LOG_TAIL_BYTES} 字节内出现 {count} 次 Traceback"
    return False, f"尾部无 Traceback（日志 {age_min:.0f} 分钟前更新）"


def main() -> int:
    lines: list[str] = []
    problems: list[str] = []

    def say(msg: str) -> None:
        print(msg, flush=True)
        lines.append(msg)

    say(f"=== 每日重置 {datetime.now():%Y-%m-%d %H:%M:%S} ===")
    if DRY_RUN:
        say("*** dry-run 模式：只检查与报告，不做任何写入 ***")
    say(f"交易日标签 {trading_day.day_str()}（区间 {trading_day.day_start():%m-%d %H:%M} → "
        f"{trading_day.day_end():%m-%d %H:%M}）")

    # 1) 后端可用性
    try:
        health = _req("GET", "/api/health")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[失败] 后端不可用，未做任何改动: {exc}", flush=True)
        return 1
    if not health.get("ok") or health.get("mt5") != "connected":
        print(f"[失败] 后端或 MT5 未就绪，未做任何改动: {health}", flush=True)
        return 1
    say(f"后端就绪（mt5={health.get('mt5')}）")

    # 2) 账户与持仓
    try:
        account = _req("GET", "/api/exness/account")
        positions = _req("GET", "/api/exness/positions")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[失败] 读取账户/持仓失败，未做任何改动: {exc}", flush=True)
        return 1
    pos_list = positions if isinstance(positions, list) else positions.get("positions", [])
    equity = float(account.get("equity", 0.0))
    balance = float(account.get("balance", 0.0))
    say(f"账户 balance={balance:.2f} equity={equity:.2f} 持仓={len(pos_list)}")

    # 3) 策略存活与日志
    try:
        status = _req("GET", "/api/exness/strategies/status")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[失败] 读取策略状态失败，未做任何改动: {exc}", flush=True)
        return 1
    strats = status.get("strategies", {}) if isinstance(status, dict) else {}
    alive_ok = True
    for name in EXPECTED_RUNNING:
        info = strats.get(name) or {}
        running = bool(info.get("running"))
        log_path = Path(info.get("log") or (ROOT / "logs" / "exness" / f"{name}.log"))
        bad, detail = _log_has_traceback(log_path)
        say(f"策略 {name}: running={running} pid={info.get('pid')} {detail}")
        if not running:
            alive_ok = False
            problems.append(f"{name} 未在运行")
        if bad:
            alive_ok = False
            problems.append(f"{name} 日志异常：{detail}")

    # 4) 当前风控状态
    try:
        risk = _req("GET", "/api/exness/risk/account")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[失败] 读取账户风控失败，未做任何改动: {exc}", flush=True)
        return 1
    cfg = risk.get("config", {}) or {}
    locked = bool(risk.get("locked"))
    agg = risk.get("aggregates", {}) or {}
    current_limit = float(cfg.get("daily_loss_limit", 0.0) or 0.0)
    say(f"风控 locked={locked} daily_loss_limit={current_limit:.2f} "
        f"本交易日已实现={agg.get('realized')} 浮动={agg.get('floating')}")

    # 5) 限额改回标准值
    if abs(current_limit - STANDARD_DAILY_LOSS_LIMIT) > 1e-9:
        if DRY_RUN:
            say(f"[dry-run] 将把日亏限额 {current_limit:.2f} → {STANDARD_DAILY_LOSS_LIMIT:.2f}")
        else:
            try:
                _req("POST", "/api/exness/risk/account",
                     {"daily_loss_limit": STANDARD_DAILY_LOSS_LIMIT})
                say(f"[动作] 日亏限额 {current_limit:.2f} → {STANDARD_DAILY_LOSS_LIMIT:.2f}")
            except (urllib.error.URLError, OSError, ValueError) as exc:
                problems.append(f"改回标准限额失败: {exc}")
                say(f"[警告] 改回标准限额失败: {exc}")
    else:
        say(f"日亏限额已是标准值 {STANDARD_DAILY_LOSS_LIMIT:.2f}，无需改动")

    # 改完限额后必须重新读一次：保存接口会立刻按当前盈亏重判，锁定状态可能已变。
    if not DRY_RUN:
        try:
            risk = _req("GET", "/api/exness/risk/account")
            locked = bool(risk.get("locked"))
            cfg = risk.get("config", {}) or {}
            agg = risk.get("aggregates", {}) or {}
            say(f"改后复核 locked={locked} daily_loss_limit={cfg.get('daily_loss_limit')} "
                f"本交易日已实现={agg.get('realized')}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            problems.append(f"改后复核失败: {exc}")
            say(f"[警告] 改后复核失败: {exc}")

    # 6) 熔断解除判定
    if not locked:
        say("[结果] 熔断未锁定，无需解除")
    else:
        no_positions = len(pos_list) == 0
        equity_ok = equity >= MIN_EQUITY
        if not no_positions:
            problems.append(f"仍有 {len(pos_list)} 笔持仓")
        if not equity_ok:
            problems.append(f"净值 {equity:.2f} 低于 {MIN_EQUITY:.2f}")
        if problems:
            say("[结果] 熔断仍锁定，条件未全部满足，保持锁定：")
            for p in problems:
                say(f"       - {p}")
        elif DRY_RUN:
            say("[dry-run] 条件全部满足，将会解除账户熔断")
        else:
            note = (f"07:00 每日重置自动解除：无持仓、净值 {equity:.2f}、"
                    f"策略存活且日志正常；日亏限额已回到 {STANDARD_DAILY_LOSS_LIMIT:.2f}")
            try:
                _req("POST", "/api/exness/risk/account/resume", {"note": note})
                say("[动作] 条件全部满足，已解除账户熔断")
            except (urllib.error.URLError, OSError, ValueError) as exc:
                say(f"[警告] 解除熔断失败: {exc}")
                return 1

    # 7) 复核
    time.sleep(2)
    try:
        after = _req("GET", "/api/exness/risk/account")
        say(f"复核 locked={after.get('locked')} "
            f"daily_loss_limit={(after.get('config') or {}).get('daily_loss_limit')}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        say(f"[警告] 复核读取失败: {exc}")

    say("=== 结束 ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
