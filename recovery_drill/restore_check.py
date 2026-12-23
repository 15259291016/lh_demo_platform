#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E4 只读恢复核对：检查当日锁是否保留，打印人工对账清单。

安全声明：
  - 只发送 HTTP GET、只读取 runtime 状态文件；不登录、不下单、不关闭终端、不 kill 进程；
  - 不写 runtime/daily_risk_state.json，不重置任何锁；
  - --include-positions 会 GET /api/exness/positions（可能触发后端 MT5 连接初始化），默认关闭。

用法示例：
  python recovery_drill/restore_check.py --baseline recovery_drill/evidence/baseline.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from preflight_check import (
    DEFAULT_API,
    LOCKED_STRATEGIES,
    ROOT,
    STRATEGY_IDS,
    collect,
    http_get,
    read_json,
    utc_now,
)

LOCK_FIELDS = ("date", "triggered", "kind", "reason", "at")


def safe_get(mapping: Any, key: str, default: Any = None) -> Any:
    return mapping.get(key, default) if isinstance(mapping, dict) else default


def load_baseline(path: str | None) -> tuple[dict[str, Any] | None, str]:
    if not path:
        return None, "未提供 baseline；只能打印当前锁，需人工与断线前记录逐项比对"
    file_path = Path(path).expanduser()
    if not file_path.is_absolute():
        file_path = ROOT / file_path
    try:
        return json.loads(file_path.read_text(encoding="utf-8")), str(file_path)
    except Exception as exc:
        return None, f"无法读取 baseline ({file_path}): {type(exc).__name__}: {exc}"


def baseline_locks(baseline: dict[str, Any] | None) -> dict[str, Any]:
    """兼容 preflight_check 快照（runtime）与 capture_evidence 输出（acceptance[].daily_lock）。"""
    if not isinstance(baseline, dict):
        return {}
    runtime = safe_get(baseline, "runtime")
    record = safe_get(runtime, "runtime/daily_risk_state.json")
    data = safe_get(record, "data")
    merged: dict[str, Any] = dict(data) if isinstance(data, dict) else {}
    if merged:
        return merged
    for item in safe_get(baseline, "acceptance") or []:
        if not isinstance(item, dict):
            continue
        locks = item.get("daily_lock")
        if not isinstance(locks, dict):
            continue
        for strategy_id in LOCKED_STRATEGIES:
            value = safe_get(locks, strategy_id)
            if isinstance(value, dict):
                merged[strategy_id] = value
    return merged


def compare_locks(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    for strategy_id in LOCKED_STRATEGIES:
        old = safe_get(before, strategy_id)
        new = safe_get(after, strategy_id)
        if not isinstance(old, dict) or not isinstance(new, dict):
            findings.append(f"[人工核对] {strategy_id}: 基线或当前锁缺失（before={old is not None}, after={new is not None}）")
            continue
        diffs = [field for field in LOCK_FIELDS if old.get(field) != new.get(field)]
        if diffs:
            findings.append(f"[异常] {strategy_id}: 当日锁字段变化 {diffs}")
            for field in diffs:
                findings.append(f"    {field}: {old.get(field)!r} -> {new.get(field)!r}")
        else:
            findings.append(f"[OK] {strategy_id}: 当日锁与 baseline 一致（kind={new.get('kind')}, at={new.get('at')}）")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E4 只读恢复核对（不重置锁、不下单）")
    parser.add_argument("--baseline", default=None, help="preflight_check.py 生成的 baseline.json 路径")
    parser.add_argument("--api-base", default=os.getenv("EXNESS_DRILL_API_BASE", DEFAULT_API))
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument(
        "--include-positions",
        action="store_true",
        help="额外 GET /api/exness/positions（可能触发后端 MT5 连接初始化，需负责人批准）",
    )
    args = parser.parse_args(argv)

    baseline, baseline_note = load_baseline(args.baseline)
    snapshot = collect(args.api_base, args.timeout)
    current_record = snapshot["runtime"]["runtime/daily_risk_state.json"]
    current_locks = current_record.get("data") if isinstance(current_record.get("data"), dict) else {}

    print("=" * 72)
    print(f"E4 恢复后只读核对 | {snapshot['generated_at']}")
    print("=" * 72)
    print(f"baseline: {baseline_note}")
    print("\n[当日锁比对]")
    for line in compare_locks(baseline_locks(baseline), current_locks):
        print(f"  {line}")

    print("\n[当前 API 状态]")
    health = snapshot["http"]["/api/exness/health"]
    response = health.get("response") if isinstance(health.get("response"), dict) else {}
    for key in ("mt5", "mt5_available", "account_login_masked", "server", "trade_mode", "checked_at"):
        print(f"  {key}: {response.get(key, '未提供')}")

    print("\n[五支策略当前身份/心跳（用于确认新 boot_id 与 PID 匹配）]")
    status = snapshot["http"]["/api/exness/strategies/status"]
    body = status.get("response") if isinstance(status.get("response"), dict) else {}
    strategies = body.get("strategies") if isinstance(body.get("strategies"), dict) else {}

    for strategy_id in STRATEGY_IDS:
        item = strategies.get(strategy_id) if isinstance(strategies.get(strategy_id), dict) else {}
        lock = item.get("daily_lock") if isinstance(item.get("daily_lock"), dict) else {}
        print(
            f"  {strategy_id}: pid={item.get('pid', '未提供')} boot_id={item.get('boot_id', '未提供')} "
            f"connection={item.get('connection', '未提供')} heartbeat_at={item.get('heartbeat_at', '未提供')} "
            f"data_at={item.get('data_at', '未提供')} daily_locked={lock.get('locked', '未提供')} "
            f"positions_unprotected={item.get('positions_unprotected', '未提供')}"
        )

    positions: Any = None
    if args.include_positions:
        record = http_get("/api/exness/positions", args.api_base, args.timeout)
        positions = record.get("response")
        print(f"\n[持仓快照] HTTP={record.get('http_status')}")
        if isinstance(positions, list):
            for position in positions:
                if not isinstance(position, dict):
                    continue
                print(
                    f"  ticket={position.get('ticket')} symbol={position.get('symbol')} "
                    f"magic={position.get('magic')} strategy={position.get('strategy')} "
                    f"sl={position.get('sl')} tp={position.get('tp')}"
                )
            print(f"  持仓数: {len(positions)}")
        else:
            print("  响应非列表，未打印")

    print("\n[人工核对清单（脚本不判定）]")
    checklist = [
        "[ ] 账户掩码 ***0373 / server Exness-MT5Trial5 / trade_mode demo",
        "[ ] 持仓按 account+symbol+magic 归属原策略（对照 strategy_magics）",
        "[ ] 断线期间成交按 ticket 逐笔核对，无重复委托",
        "[ ] 单笔风控继续生效；无服务器端 SL/TP 的持仓有保护提示",
        "[ ] 策略重启后状态文件 pid/boot_id 与当前进程一致，旧实例未被误判",
        "[ ] 三条已锁策略 locked/kind/at 与 baseline 一致",
    ]
    for line in checklist:
        print(f"  {line}")
    if not args.include_positions:
        print("  注：默认未抓取持仓；如需快照由负责人决定是否加 --include-positions")
    print("\n本脚本只做 GET + 文件读取：不登录、不下单、不关闭终端、不终止任何进程。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
