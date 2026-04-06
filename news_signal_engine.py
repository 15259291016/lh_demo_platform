#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
新闻信号引擎（读取 news_realtime_analyzer.py 输出的 JSONL）

功能：
1) 读取打分后的新闻数据
2) 按阈值过滤（score / confidence）
3) 按 ticker/theme 冷却去重（避免重复触发）
4) 在滑动时间窗内聚合成可交易信号
5) 输出 signals.jsonl
6) 支持实时跟随模式（follow）

示例：
python news_signal_engine.py --in data/cls_scored.jsonl --out data/signals.jsonl --reset-out
python news_signal_engine.py --in data/cls_scored.jsonl --out data/signals.jsonl --follow --poll-seconds 1.0
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple


@dataclass
class NewsAnalysis:
    ts: datetime
    news_id: str
    title: str
    content: str
    score: int
    confidence: float
    direction: str
    themes: List[str]
    sectors: List[str]
    tickers: List[str]
    reasoning: str


@dataclass
class EngineParams:
    min_abs_score: int = 2
    min_confidence: float = 0.6
    cooldown_seconds: int = 300
    aggregate_seconds: int = 300
    aggregate_threshold: float = 2.5


def parse_dt(s: str) -> Optional[datetime]:
    if not s:
        return None
    s = s.strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def read_jsonl(path: Path) -> Iterable[Dict[str, Any]]:
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
            except Exception:
                continue
    return rows


def normalize_row(row: Dict[str, Any]) -> Optional[NewsAnalysis]:
    a = row.get("analysis")
    if not isinstance(a, dict):
        return None

    score_raw = a.get("score", 0)
    conf_raw = a.get("confidence", 0.0)

    try:
        score = int(score_raw)
    except Exception:
        score = 0
    score = max(-5, min(5, score))

    try:
        confidence = float(conf_raw)
    except Exception:
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    ts = parse_dt(str(row.get("ts") or "")) or datetime.now(timezone.utc)

    def list_str(v: Any) -> List[str]:
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    return NewsAnalysis(
        ts=ts,
        news_id=str(row.get("news_id") or ""),
        title=str(row.get("title") or ""),
        content=str(row.get("content") or ""),
        score=score,
        confidence=confidence,
        direction=str(a.get("direction") or "neutral"),
        themes=list_str(a.get("themes")),
        sectors=list_str(a.get("affected_sectors")),
        tickers=list_str(a.get("affected_tickers")),
        reasoning=str(a.get("reasoning") or ""),
    )


def signal_side(score: int) -> str:
    if score > 0:
        return "long"
    if score < 0:
        return "short"
    return "neutral"


def append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def build_key(item: NewsAnalysis) -> List[str]:
    keys: List[str] = []
    for t in item.tickers:
        keys.append(f"ticker:{t}")
    for th in item.themes:
        keys.append(f"theme:{th}")
    if not keys:
        keys.append(f"dir:{signal_side(item.score)}")
    return keys


class SignalEngine:
    def __init__(self, params: EngineParams, out_file: Path):
        self.params = params
        self.out_file = out_file
        self.last_signal_time: Dict[str, datetime] = {}
        self.window: Dict[str, Deque[Tuple[datetime, float, str]]] = defaultdict(deque)
        self.processed_news_ids: set[str] = set()
        self.emitted = 0
        self.scanned = 0

    def process(self, item: NewsAnalysis) -> int:
        self.scanned += 1
        if not item.news_id or item.news_id in self.processed_news_ids:
            return 0
        self.processed_news_ids.add(item.news_id)

        p = self.params
        if abs(item.score) < p.min_abs_score or item.confidence < p.min_confidence:
            return 0

        side = signal_side(item.score)
        if side == "neutral":
            return 0

        contribution = float(item.score) * float(item.confidence)
        keys = build_key(item)
        emitted_now = 0

        for key in keys:
            dq = self.window[key]
            cutoff_ts = item.ts.timestamp() - p.aggregate_seconds
            while dq and dq[0][0].timestamp() < cutoff_ts:
                dq.popleft()
            dq.append((item.ts, contribution, item.news_id))

            agg_value = sum(v for _, v, _ in dq)
            if abs(agg_value) < p.aggregate_threshold:
                continue

            lt = self.last_signal_time.get(key)
            if lt is not None and (item.ts.timestamp() - lt.timestamp()) < p.cooldown_seconds:
                continue

            record = {
                "signal_ts": item.ts.astimezone().isoformat(timespec="seconds"),
                "key": key,
                "side": side,
                "strength": round(agg_value, 4),
                "trigger": {
                    "news_id": item.news_id,
                    "score": item.score,
                    "confidence": item.confidence,
                    "direction": item.direction,
                    "themes": item.themes,
                    "affected_tickers": item.tickers,
                    "reasoning": item.reasoning,
                    "title": item.title,
                },
                "window_size": len(dq),
                "params": {
                    "min_abs_score": p.min_abs_score,
                    "min_confidence": p.min_confidence,
                    "cooldown_seconds": p.cooldown_seconds,
                    "aggregate_seconds": p.aggregate_seconds,
                    "aggregate_threshold": p.aggregate_threshold,
                },
            }
            append_jsonl(self.out_file, record)
            emitted_now += 1
            self.emitted += 1
            self.last_signal_time[key] = item.ts
            print(f"[SIGNAL] {record['signal_ts']} {key} {side} strength={record['strength']}")

        return emitted_now


def run_batch(in_file: Path, out_file: Path, params: EngineParams, reset_out: bool) -> Tuple[int, int]:
    rows = list(read_jsonl(in_file))
    items: List[NewsAnalysis] = []
    for r in rows:
        x = normalize_row(r)
        if x is not None:
            items.append(x)

    items.sort(key=lambda x: x.ts)

    if reset_out and out_file.exists():
        out_file.unlink()

    engine = SignalEngine(params=params, out_file=out_file)
    for item in items:
        engine.process(item)

    return engine.scanned, engine.emitted


def run_follow(in_file: Path, out_file: Path, params: EngineParams, poll_seconds: float, from_end: bool) -> None:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    engine = SignalEngine(params=params, out_file=out_file)

    print(f"[INFO] follow mode start, in={in_file}, out={out_file}, poll={poll_seconds}s")

    in_file.parent.mkdir(parents=True, exist_ok=True)
    if not in_file.exists():
        in_file.touch()

    with in_file.open("r", encoding="utf-8") as f:
        if from_end:
            f.seek(0, 2)
        while True:
            line = f.readline()
            if not line:
                time.sleep(poll_seconds)
                continue

            line = line.strip()
            if not line:
                continue

            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                item = normalize_row(row)
                if item is None:
                    continue
                engine.process(item)
            except KeyboardInterrupt:
                print("\n[INFO] follow mode stopped by user")
                break
            except Exception:
                continue


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build tradable signals from scored news jsonl")
    p.add_argument("--in", dest="in_file", default="data/cls_scored.jsonl", help="input scored jsonl")
    p.add_argument("--out", dest="out_file", default="data/signals.jsonl", help="output signals jsonl")
    p.add_argument("--min-abs-score", type=int, default=2, help="min abs(score) to pass filter")
    p.add_argument("--min-confidence", type=float, default=0.6, help="min confidence to pass filter")
    p.add_argument("--cooldown-seconds", type=int, default=300, help="same key cooldown seconds")
    p.add_argument("--aggregate-seconds", type=int, default=300, help="aggregation window seconds")
    p.add_argument("--aggregate-threshold", type=float, default=2.5, help="abs(aggregated contribution) trigger")
    p.add_argument("--reset-out", action="store_true", help="clear output file before writing")

    p.add_argument("--follow", action="store_true", help="follow input jsonl continuously")
    p.add_argument("--poll-seconds", type=float, default=1.0, help="follow mode polling interval")
    p.add_argument("--from-end", action="store_true", help="follow mode starts from file end (ignore history)")
    return p.parse_args(argv)


def main() -> int:
    args = parse_args()

    in_file = Path(args.in_file)
    out_file = Path(args.out_file)

    params = EngineParams(
        min_abs_score=max(0, args.min_abs_score),
        min_confidence=max(0.0, min(1.0, args.min_confidence)),
        cooldown_seconds=max(0, args.cooldown_seconds),
        aggregate_seconds=max(1, args.aggregate_seconds),
        aggregate_threshold=max(0.1, args.aggregate_threshold),
    )

    if args.follow:
        try:
            run_follow(
                in_file=in_file,
                out_file=out_file,
                params=params,
                poll_seconds=max(0.2, args.poll_seconds),
                from_end=args.from_end,
            )
        except KeyboardInterrupt:
            print("\n[INFO] stopped by user")
        return 0

    if not in_file.exists():
        print(f"[ERROR] input not found: {in_file}")
        return 1

    scanned, emitted = run_batch(
        in_file=in_file,
        out_file=out_file,
        params=params,
        reset_out=args.reset_out,
    )
    print(f"[INFO] scanned={scanned}, emitted_signals={emitted}, out={out_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
