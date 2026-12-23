#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E4 只读取证：把当前健康/策略状态/当日锁填入 evidence_template.json 结构并落盘。

安全声明：
  - 只发送 HTTP GET（默认仅 /api/health、/api/exness/health、/api/exness/strategies/status）；
  - 不调用 /api/exness/trade 等任何写接口，不下单、不登录、不关闭终端、不 kill 进程；
  - --include-positions 会 GET /api/exness/positions，该接口可能触发后端 MT5 连接初始化，
    仅在负责人批准窗口内使用；默认关闭；
  - 输出脱敏，不含 login 密码 / MT5 path / API key。

注意：脚本只负责“采集”，不判定验收通过与否；result 写为 captured，需人工在
drill_checklist.md 中填写预期/实际并勾选。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from preflight_check import (
    DEFAULT_API,
    LOCKED_STRATEGIES,
    ROOT,
    STRATEGY_IDS,
    http_get,
    read_json,
    read_status_dir,
    redact,
    utc_now,
)

TEMPLATE_PATH = Path(__file__).resolve().parent / "evidence_template.json"
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"
ENDPOINTS_BY_ACCEPTANCE: dict[int, tuple[str, ...]] = {
    1: ("/api/health", "/api/exness/health", "/api/exness/strategies/status"),
    2: ("/api/exness/strategies/status",),
    3: ("/api/exness/health", "/api/exness/strategies/status"),
    4: ("/api/exness/strategies/status",),
    5: ("/api/exness/strategies/status",),
    6: ("/api/health", "/api/exness/health", "/api/exness/strategies/status"),
}


def load_template() -> dict[str, Any]:
    return json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))


def find_acceptance(template: dict[str, Any], acceptance_id: int) -> dict[str, Any]:
    for item in template.get("acceptance", []):
        if isinstance(item, dict) and item.get("id") == acceptance_id:
            return item
    raise ValueError(f"evidence_template.json 中未找到验收项 id={acceptance_id}")


def safe_get(mapping: Any, key: str, default: Any = None) -> Any:
    return mapping.get(key, default) if isinstance(mapping, dict) else default


def build_heartbeats(
    api_status: dict[str, Any], status_records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    strategies = safe_get(api_status.get("response"), "strategies") or {}
    file_by_id: dict[str, dict[str, Any]] = {}
    for record in status_records:
        data = record.get("data")
        if isinstance(data, dict) and isinstance(data.get("strategy_id"), str):
            file_by_id[data["strategy_id"]] = data

    result: list[dict[str, Any]] = []
    for strategy_id in STRATEGY_IDS:
        api_item = safe_get(strategies, strategy_id) if isinstance(strategies, dict) else {}
        api_item = api_item if isinstance(api_item, dict) else {}
        file_item = file_by_id.get(strategy_id, {})
        recovery = safe_get(api_item, "recovery") if isinstance(safe_get(api_item, "recovery"), dict) else {}
        daily_lock = safe_get(api_item, "daily_lock")
        daily_lock = daily_lock if isinstance(daily_lock, dict) else {}
        result.append(
            {
                "strategy_id": strategy_id,
                "boot_id": api_item.get("boot_id", file_item.get("boot_id")),
                "pid": api_item.get("pid", file_item.get("pid")),
                "connection": api_item.get("connection", recovery.get("state", file_item.get("connection"))),
                "heartbeat_at": api_item.get("heartbeat_at", recovery.get("heartbeat_at", file_item.get("heartbeat_at"))),
                "data_at": api_item.get("data_at", recovery.get("last_data_at", file_item.get("data_at"))),
                "data_age_seconds": api_item.get("data_age_seconds"),
                "read_failures": file_item.get("read_failures"),
                "reason": api_item.get("reason", recovery.get("reason_code", file_item.get("reason"))),
                "daily_lock": {
                    "locked": daily_lock.get("locked", safe_get(file_item.get("daily_lock"), "locked")),
                    "kind": daily_lock.get("kind", safe_get(file_item.get("daily_lock"), "kind")),
                    "at": daily_lock.get("at", safe_get(file_item.get("daily_lock"), "at")),
                },
                "positions_unprotected": api_item.get("positions_unprotected", file_item.get("positions_unprotected")),
                "sources": ["api:/api/exness/strategies/status", "runtime/exness_strategy_status/*.json"],
            }
        )
    return result


def build_daily_lock() -> dict[str, Any]:
    record = read_json("runtime/daily_risk_state.json")
    data = record.get("data") if isinstance(record.get("data"), dict) else {}
    result: dict[str, Any] = {
        "source": "runtime/daily_risk_state.json（只读）",
        "exists": record.get("exists", False),
        "read_error": record.get("error"),
    }
    for strategy_id in LOCKED_STRATEGIES:
        lock = safe_get(data, strategy_id)
        if isinstance(lock, dict):
            result[strategy_id] = {
                "date": lock.get("date"),
                "triggered": lock.get("triggered"),
                "kind": lock.get("kind"),
                "reason": lock.get("reason"),
                "at": lock.get("at"),
            }
        else:
            result[strategy_id] = None
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E4 只读取证采集（不判定通过）")
    parser.add_argument("--acceptance", type=int, required=True, choices=range(1, 7), help="验收项编号 1-6")
    parser.add_argument("--drill-id", default="DRILL-UNSET", help="演练编号，用于输出文件名")
    parser.add_argument("--note", default="", help="人工观察备注（例如触发时间/现象）")
    parser.add_argument("--screenshot", action="append", default=[], help="截图路径，可多次传")
    parser.add_argument("--actual", default="", help="人工填写的实际状态简述（写入 actual.api）")
    parser.add_argument(
        "--include-positions",
        action="store_true",
        help="额外 GET /api/exness/positions（可能触发后端 MT5 连接初始化，需负责人批准）",
    )
    parser.add_argument("--api-base", default=os.getenv("EXNESS_DRILL_API_BASE", DEFAULT_API))
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--out", default=None, help="输出路径；默认 evidence/evidence_<drill_id>_a<N>_<ts>.json")
    args = parser.parse_args(argv)

    wanted = ENDPOINTS_BY_ACCEPTANCE[args.acceptance]
    fetched: dict[str, dict[str, Any]] = {
        endpoint: http_get(endpoint, args.api_base, args.timeout) for endpoint in wanted
    }

    positions_record: dict[str, Any] | None = None
    if args.include_positions:
        positions_record = http_get("/api/exness/positions", args.api_base, args.timeout)

    status_record = fetched.get("/api/exness/strategies/status", {})
    status_files = read_status_dir("runtime/exness_strategy_status")
    heartbeats = build_heartbeats(status_record, status_files)

    health_response = fetched.get("/api/exness/health", {}).get("response")
    checked_at = safe_get(health_response, "checked_at") or utc_now()

    template = load_template()
    item = find_acceptance(template, args.acceptance)
    item["result"] = "captured"
    item["api_evidence"] = {
        "endpoint": ", ".join(wanted),
        "http_status": {
            endpoint: record.get("http_status") for endpoint, record in fetched.items()
        },
        "response": {
            endpoint: {
                "http_status": record.get("http_status"),
                "error": record.get("error"),
                "data": record.get("response"),
            }
            for endpoint, record in fetched.items()
        },
        "checked_at": checked_at,
    }
    item["strategy_heartbeat"] = heartbeats
    item["daily_lock"] = build_daily_lock()
    item["screenshots"] = list(args.screenshot)
    if args.actual:
        item.setdefault("actual", {})["api"] = args.actual
    mt5_side = item.setdefault("mt5_side", {})
    notes = [args.note] if args.note else []
    if positions_record is not None:
        positions = positions_record.get("response")
        if isinstance(positions, list):
            mt5_side["positions_count"] = len(positions)
            mt5_side["position_tickets"] = [
                safe_get(position, "ticket")
                for position in positions
                if isinstance(position, dict)
            ]
        else:
            notes.append(f"/api/exness/positions 响应非列表: {brief_text(positions)}")
        notes.append(f"/api/exness/positions HTTP={positions_record.get('http_status')}")
    else:
        notes.append("未抓取持仓：默认不调用 /api/exness/positions（需负责人批准）")
    notes.append("成交历史/去重结论需在 MT5 终端人工核对后填写")
    mt5_side["notes"] = "；".join(note for note in notes if note)

    template["generated_at"] = utc_now()
    template["drill"]["drill_id"] = args.drill_id
    template["drill"]["recorder"] = template["drill"].get("recorder") or "E4 只读脚本采集"
    template.setdefault("capture_log", []).append(
        {
            "acceptance_id": args.acceptance,
            "captured_at": template["generated_at"],
            "api_base": args.api_base,
            "endpoints": list(wanted),
            "include_positions": bool(args.include_positions),
            "safety": "GET only; 无下单/无登录/无进程终止",
        }
    )

    if args.out:
        out_path = Path(args.out).expanduser()
        if not out_path.is_absolute():
            out_path = ROOT / out_path
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in args.drill_id)
        out_path = EVIDENCE_DIR / f"evidence_{safe_id}_a{args.acceptance}_{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"验收 {args.acceptance} 证据已采集 -> {out_path}")
    print(f"采集时间: {template['generated_at']}  checked_at: {checked_at}")
    for endpoint, record in fetched.items():
        print(f"  {endpoint}: HTTP {record.get('http_status')}"
              + (f" 错误={record.get('error')}" if record.get("error") else ""))
    print("  五支策略已写入 strategy_heartbeat；当日锁已写入 daily_lock")
    print("  请人工填写 triggered_at / expected / actual / 截图路径，并在 drill_checklist.md 勾选。")
    print("  脚本未判定通过；未发送任何写请求。")
    return 0


def brief_text(value: Any) -> str:
    if value is None:
        return "未提供"
    text = json.dumps(redact(value), ensure_ascii=False)
    return text[:200]


if __name__ == "__main__":
    sys.exit(main())
