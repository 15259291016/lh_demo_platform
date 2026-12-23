#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E4 只读前置/演练期状态检查。

安全声明：
  - 只发送 HTTP GET，不调用任何 POST/PUT/DELETE；
  - 不 import mt5、不触发登录、不下单、不关闭终端、不 kill 进程；
  - 只读取 runtime/ 下的状态文件，不修改它们；
  - 对账户、凭证类字段做脱敏，输出中不含 login 密码 / MT5 path / API key。

用途：在 demo 账户 277920373 / Exness-MT5Trial5 上打印当前状态供人工核对，
可选把快照写到 recovery_drill/evidence/ 供验收 3/5 对比。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_API = "http://127.0.0.1:8000"
STRATEGY_IDS = (
    "gold_trade",
    "gold_trade_guard",
    "gold_score_gate",
    "gold_box_hedge",
    "gold_donchian",
)
LOCKED_STRATEGIES = ("gold_score_gate", "gold_box_hedge", "gold_donchian")
SENSITIVE_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "path",  # 包含 mt5_path / path，防止泄露 MT5 安装路径
)
SENSITIVE_EXACT_KEYS = {"login"}  # 只保留 login_masked / account_login_masked

ENDPOINTS = (
    "/api/health",
    "/api/exness/health",
    "/api/exness/strategies/status",
)
RUNTIME_FILES = (
    "runtime/exness_strategy_pids.json",
    "runtime/daily_risk_state.json",
    "runtime/daily_risk.json",
    "runtime/strategy_registry.json",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def redact(value: Any) -> Any:
    """递归移除凭证类字段；账号只允许已是掩码的字段。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in SENSITIVE_EXACT_KEYS or any(frag in lowered for frag in SENSITIVE_FRAGMENTS):
                out[key] = "<redacted>"
            else:
                out[key] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return [redact(item) for item in value]
    return value


def http_get(endpoint: str, api_base: str, timeout: float) -> dict[str, Any]:
    """仅 GET；失败不抛异常，记录错误供人工判断。"""
    url = api_base.rstrip("/") + endpoint
    request = urllib.request.Request(
        url, method="GET", headers={"Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status: int | None = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = exc.code
    except Exception as exc:  # 网络不可达时仍产出快照
        return {
            "endpoint": endpoint,
            "http_status": None,
            "error": f"{type(exc).__name__}: {exc}",
            "response": None,
        }
    try:
        payload: Any = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError:
        payload = {"raw_unparsed": raw[:500]}
    return {
        "endpoint": endpoint,
        "http_status": status,
        "response": redact(payload),
    }


def read_json(relative_path: str) -> dict[str, Any]:
    path = ROOT / relative_path
    record: dict[str, Any] = {"file": relative_path, "exists": path.exists(), "data": None}
    if not path.exists():
        return record
    try:
        record["data"] = redact(json.loads(path.read_text(encoding="utf-8")))
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


def read_status_dir(relative_dir: str) -> list[dict[str, Any]]:
    directory = ROOT / relative_dir
    result: list[dict[str, Any]] = []
    if not directory.is_dir():
        return result
    for path in sorted(directory.glob("*.json")):
        result.append(read_json(f"{relative_dir}/{path.name}"))
    return result


def magic_map(registry_record: dict[str, Any]) -> dict[str, Any]:
    data = registry_record.get("data") or {}
    if not isinstance(data, dict):
        return {}
    node = data.get("strategies") if isinstance(data.get("strategies"), dict) else data
    if not isinstance(node, dict):
        return {}
    return {
        str(key): value.get("magic")
        for key, value in node.items()
        if isinstance(value, dict) and "magic" in value
    }


def collect(api_base: str, timeout: float) -> dict[str, Any]:
    http_records = {endpoint: http_get(endpoint, api_base, timeout) for endpoint in ENDPOINTS}
    runtime_records = {rel: read_json(rel) for rel in RUNTIME_FILES}
    status_files = read_status_dir("runtime/exness_strategy_status")
    health_files = read_status_dir("runtime/exness_health")

    checklist = [
        "[ ] 负责人已审批演练窗口；未审批不得注入故障",
        "[ ] 账户确认为 demo 277920373 / Exness-MT5Trial5（仅看掩码 ***0373）",
        "[ ] /api/health 可用；/api/exness/health 的 mt5 状态与 mt5_available 一致",
        "[ ] 五支策略 PID 与状态文件 pid/boot_id 属于同一进程实例",
        "[ ] 三条已锁策略的 daily_risk_state 已记录为基线，演练中不重置",
        "[ ] 持仓 ticket 列表与成交数已记录为基线（验收 3 需对比）",
        "[ ] 截图与证据归档前已脱敏（无密码 / MT5 path / API key）",
    ]
    return {
        "generated_at": utc_now(),
        "api_base": api_base,
        "purpose": "E4 只读状态快照，供人工核对；不代表演练通过",
        "http": http_records,
        "runtime": runtime_records,
        "runtime_status_files": status_files,
        "runtime_health_files": health_files,
        "strategy_magics": magic_map(runtime_records["runtime/strategy_registry.json"]),
        "checklist": checklist,
    }


def brief(value: Any) -> str:
    if value is None:
        return "未提供"
    if isinstance(value, str) and not value.strip():
        return "(空)"
    return str(value)


def print_report(snapshot: dict[str, Any]) -> None:
    print("=" * 72)
    print(f"E4 只读状态快照 | {snapshot['generated_at']} | API {snapshot['api_base']}")
    print("=" * 72)
    for endpoint in ENDPOINTS:
        record = snapshot["http"][endpoint]
        print(f"\n[{endpoint}] HTTP {brief(record.get('http_status'))}")
        if record.get("error"):
            print(f"  错误: {record['error']}")
        response = record.get("response")
        if not isinstance(response, dict):
            print(f"  响应: {brief(response)}")
            continue
        if endpoint == "/api/exness/health":
            keys = (
                "ok", "platform", "mt5_available", "api", "mt5", "account",
                "account_login_masked", "server", "trade_mode", "checked_at",
                "reason", "code",
            )
            for key in keys:
                print(f"  {key}: {brief(response.get(key))}")
        elif endpoint == "/api/exness/strategies/status":
            strategies = response.get("strategies")
            if not isinstance(strategies, dict):
                print(f"  strategies: {brief(strategies)}")
                continue
            for strategy_id in STRATEGY_IDS:
                item = strategies.get(strategy_id)
                if not isinstance(item, dict):
                    print(f"  {strategy_id}: 未提供")
                    continue
                recovery = item.get("recovery") if isinstance(item.get("recovery"), dict) else {}
                print(
                    f"  {strategy_id}: connection={brief(item.get('connection') or recovery.get('state'))} "
                    f"heartbeat_at={brief(item.get('heartbeat_at') or recovery.get('heartbeat_at'))} "
                    f"data_at={brief(item.get('data_at') or recovery.get('last_data_at'))} "
                    f"daily_locked={brief((item.get('daily_lock') or {}).get('locked') if isinstance(item.get('daily_lock'), dict) else recovery.get('daily_locked'))} "
                    f"positions_unprotected={brief(item.get('positions_unprotected'))} "
                    f"reason={brief(item.get('reason') or recovery.get('reason_code'))}"
                )
        else:
            for key in ("ok", "mode", "api", "mt5", "checked_at"):
                print(f"  {key}: {brief(response.get(key))}")

    print("\n[runtime 状态文件]")
    for relative_path, record in snapshot["runtime"].items():
        print(f"  {relative_path}: {'存在' if record.get('exists') else '缺失'}"
              + (f" 错误={record['error']}" if record.get("error") else ""))
        if relative_path.endswith("exness_strategy_pids.json") and isinstance(record.get("data"), dict):
            for strategy_id in STRATEGY_IDS:
                print(f"    pid[{strategy_id}] = {brief(record['data'].get(strategy_id))}")
        if relative_path.endswith("daily_risk_state.json") and isinstance(record.get("data"), dict):
            for strategy_id in LOCKED_STRATEGIES:
                lock = record["data"].get(strategy_id)
                if isinstance(lock, dict):
                    print(
                        f"    lock[{strategy_id}] triggered={brief(lock.get('triggered'))} "
                        f"kind={brief(lock.get('kind'))} at={brief(lock.get('at'))}"
                    )
                else:
                    print(f"    lock[{strategy_id}] = 未提供")

    print("\n[策略状态文件（E2 写入）]")
    all_status = snapshot["runtime_status_files"] + snapshot["runtime_health_files"]
    if not all_status:
        print("  目录 runtime/exness_strategy_status/ 与 runtime/exness_health/ 下暂无 JSON")
    for record in all_status:
        data = record.get("data")
        if not isinstance(data, dict):
            print(f"  {record['file']}: 无法解析")
            continue
        print(
            f"  {record['file']}: pid={brief(data.get('pid'))} boot_id={brief(data.get('boot_id'))} "
            f"connection={brief(data.get('connection') or data.get('state'))} "
            f"heartbeat_at={brief(data.get('heartbeat_at'))} data_at={brief(data.get('data_at'))} "
            f"positions_unprotected={brief(data.get('positions_unprotected'))}"
        )

    print("\n[magic 映射（用于持仓归属人工核对）]")
    for strategy_id in STRATEGY_IDS:
        print(f"  {strategy_id}: magic={brief(snapshot['strategy_magics'].get(strategy_id))}")

    print("\n[人工核对清单]")
    for item in snapshot["checklist"]:
        print(f"  {item}")
    print("\n本脚本只做 GET + 文件读取：不登录、不下单、不关闭终端、不终止任何进程。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E4 只读状态检查（demo 账户，人工核对用）")
    parser.add_argument(
        "--api-base",
        default=os.getenv("EXNESS_DRILL_API_BASE", DEFAULT_API),
        help=f"后端地址，默认 {DEFAULT_API}（可用环境变量 EXNESS_DRILL_API_BASE）",
    )
    parser.add_argument("--timeout", type=float, default=5.0, help="GET 超时秒数，默认 5")
    parser.add_argument("--out", default=None, help="可选：把快照写到指定 JSON 路径（相对路径按项目根目录解析）")
    args = parser.parse_args(argv)

    snapshot = collect(args.api_base, args.timeout)
    print_report(snapshot)

    if args.out:
        out_path = Path(args.out).expanduser()
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n快照已写入: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
