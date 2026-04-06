#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
实时新闻分析（AkShare 财联社电报 + Ollama）

功能：
1) 使用 AkShare 获取财联社电报数据
2) 调用本地 Ollama（默认 qwen3:8b）进行交易相关打分
3) 输出结构化结果（JSONL），便于后续接入交易系统

运行示例：
python news_realtime_analyzer.py --model qwen3:8b --interval 2 --out data/cls_scored.jsonl
python news_realtime_analyzer.py --once --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests

OLLAMA_CHAT_API = "http://127.0.0.1:11434/api/chat"
OLLAMA_TAGS_API = "http://127.0.0.1:11434/api/tags"

SYSTEM_PROMPT = (
    "你是A股短线事件驱动分析助手。"
    "请根据新闻文本评估对中国A股未来1个交易日的影响。"
    "输出必须是严格JSON，不要输出任何额外文字。"
)

USER_PROMPT_TEMPLATE = """
请你对下面新闻进行交易打分，并输出JSON。

【新闻】
{news_text}

【输出字段】
- score: 整数，范围 -5 到 +5（-5极空，+5极多）
- direction: 只能是 ["bearish", "neutral", "bullish"]
- confidence: 0-1 之间的小数（保留2位）
- horizon: 固定输出 "T+1"
- themes: 数组，给出涉及的主题，如 ["半导体", "新能源", "券商"]
- affected_sectors: 数组，受影响板块
- affected_tickers: 数组，A股代码优先，如 ["600519", "300750"]
- reasoning: 不超过80字，简述理由

【硬性规则】
1. 必须输出严格JSON对象。
2. 如果信息不足，score=0 且 direction="neutral"。
3. 禁止编造不存在的公司代码。
4. score与direction要一致：
   - score > 0 => bullish
   - score = 0 => neutral
   - score < 0 => bearish
""".strip()


@dataclass
class NewsItem:
    uid: str
    title: str
    content: str
    published_at: str
    raw: Dict[str, Any]


class AkshareCLSTelegraphFetcher:
    """通过 AkShare 获取财联社电报。"""

    # 考虑不同 AkShare 版本中函数命名可能有差异
    FUNC_CANDIDATES = [
        "stock_info_global_cls",
        "stock_info_global_cls_news",
        "news_cls",
    ]

    def __init__(self, verbose: bool = True) -> None:
        try:
            import akshare as ak  # type: ignore
        except Exception as e:
            raise RuntimeError(
                "未检测到可用的 akshare 环境，请先安装依赖：pip install akshare pandas"
            ) from e

        self.ak = ak
        self.verbose = verbose
        self.selected_function: Optional[str] = None

    def fetch_once(self) -> List[NewsItem]:
        rows, fn_name = self._fetch_rows_from_akshare()
        if self.selected_function is None:
            self.selected_function = fn_name
            if self.verbose:
                print(f"[INFO] AkShare function selected: {self.selected_function}")
        return self._rows_to_news_items(rows)

    def _fetch_rows_from_akshare(self) -> Tuple[List[Dict[str, Any]], str]:
        last_err: Optional[Exception] = None

        for fn_name in self.FUNC_CANDIDATES:
            fn = getattr(self.ak, fn_name, None)
            if not callable(fn):
                continue

            call_variants = [
                ("no-args", lambda f=fn: f()),
                ("symbol=全部", lambda f=fn: f(symbol="全部")),
                ("symbol=财联社", lambda f=fn: f(symbol="财联社")),
            ]

            for variant_name, caller in call_variants:
                try:
                    df = caller()
                    if df is None:
                        continue
                    if hasattr(df, "to_dict"):
                        records = df.to_dict(orient="records")
                    else:
                        records = []
                    if records:
                        if self.verbose and self.selected_function is None:
                            print(f"[INFO] AkShare call success: {fn_name} ({variant_name}), rows={len(records)}")
                        return records, fn_name
                except Exception as e:
                    last_err = e
                    continue

        msg = "无法通过 AkShare 获取财联社电报，请确认 akshare 版本和接口可用性。"
        if last_err:
            msg += f" 最后错误: {last_err}"
        raise RuntimeError(msg)

    @staticmethod
    def _pick_field(row: Dict[str, Any], keys: List[str], default: str = "") -> str:
        for k in keys:
            if k in row and row[k] is not None:
                v = str(row[k]).strip()
                if v:
                    return v
        return default

    def _rows_to_news_items(self, rows: List[Dict[str, Any]]) -> List[NewsItem]:
        result: List[NewsItem] = []

        for row in rows:
            if not isinstance(row, dict):
                continue

            title = self._pick_field(row, ["标题", "title", "Title", "headline"])
            content = self._pick_field(row, ["内容", "正文", "content", "Content", "brief"], default=title)
            published_at = self._pick_field(
                row,
                ["发布时间", "时间", "datetime", "time", "pub_time", "created_at"],
                default="",
            )
            uid = self._pick_field(
                row,
                ["id", "ID", "news_id", "序号", "item_id"],
                default="",
            )

            if not uid:
                seed = f"{published_at}|{title}|{content}"
                uid = str(abs(hash(seed)))

            if not content:
                continue

            result.append(
                NewsItem(
                    uid=uid,
                    title=title,
                    content=content,
                    published_at=published_at,
                    raw=row,
                )
            )

        return result


class OllamaScorer:
    def __init__(self, model: str = "qwen3:8b", timeout: int = 45):
        self.model = model
        self.timeout = timeout
        self.session = requests.Session()

    def score(self, news_text: str) -> Dict[str, Any]:
        payload = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": USER_PROMPT_TEMPLATE.format(news_text=news_text)},
            ],
            "options": {
                "temperature": 0.1,
                "top_p": 0.9,
            },
        }

        r = self.session.post(OLLAMA_CHAT_API, json=payload, timeout=self.timeout)
        r.raise_for_status()
        data = r.json()

        content = ""
        if isinstance(data, dict):
            msg = data.get("message")
            if isinstance(msg, dict):
                content = str(msg.get("content") or "").strip()

        parsed = self._extract_json(content)
        return self._normalize_output(parsed, raw_text=content)

    @staticmethod
    def _extract_json(text: str) -> Dict[str, Any]:
        text = text.strip()
        if not text:
            return {}

        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass

        match = re.search(r"\{[\s\S]*\}", text)
        if match:
            candidate = match.group(0)
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
        return {}

    @staticmethod
    def _normalize_output(obj: Dict[str, Any], raw_text: str = "") -> Dict[str, Any]:
        score = obj.get("score", 0)
        try:
            score = int(score)
        except Exception:
            score = 0
        score = max(-5, min(5, score))

        if score > 0:
            direction = "bullish"
        elif score < 0:
            direction = "bearish"
        else:
            direction = "neutral"

        confidence = obj.get("confidence", 0.5)
        try:
            confidence = float(confidence)
        except Exception:
            confidence = 0.5
        confidence = max(0.0, min(1.0, confidence))

        def as_list(v: Any) -> List[str]:
            if isinstance(v, list):
                return [str(x).strip() for x in v if str(x).strip()]
            return []

        reasoning = str(obj.get("reasoning") or "").strip()[:80]

        return {
            "score": score,
            "direction": direction,
            "confidence": round(confidence, 2),
            "horizon": "T+1",
            "themes": as_list(obj.get("themes")),
            "affected_sectors": as_list(obj.get("affected_sectors")),
            "affected_tickers": as_list(obj.get("affected_tickers")),
            "reasoning": reasoning,
            "_raw_model_output": raw_text,
        }


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    ensure_parent(path)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def compose_input_text(item: NewsItem) -> str:
    if item.title and item.title not in item.content:
        return f"{item.title}。{item.content}"
    return item.content


def check_ollama_ready(model: str, timeout: int = 5) -> None:
    try:
        r = requests.get(OLLAMA_TAGS_API, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        names: List[str] = []
        if isinstance(data, dict) and isinstance(data.get("models"), list):
            for m in data["models"]:
                if isinstance(m, dict) and m.get("name"):
                    names.append(str(m["name"]))

        if names and model not in names:
            print(f"[WARN] Ollama is running, but model '{model}' not found in local models.")
            print(f"[INFO] Available models: {', '.join(names[:10])}")
            print(f"[INFO] You may need: ollama pull {model}")
        else:
            print("[INFO] Ollama connectivity check passed")
    except Exception as e:
        raise RuntimeError(
            f"Ollama 连通性检查失败: {e}. 请确认 Ollama 已启动 (默认地址 {OLLAMA_TAGS_API})"
        ) from e


def check_akshare_ready() -> None:
    try:
        import akshare as _  # type: ignore
        import pandas as _  # type: ignore
    except Exception as e:
        raise RuntimeError("AkShare 依赖检查失败，请执行: pip install akshare pandas") from e
    print("[INFO] AkShare dependency check passed")


def run_loop(
    model: str,
    interval: float,
    out_file: Path,
    once: bool,
    max_items: int,
    dry_run: bool,
) -> None:
    fetcher = AkshareCLSTelegraphFetcher(verbose=True)
    scorer = OllamaScorer(model=model)
    seen: Set[str] = set()
    no_new_rounds = 0

    print(f"[INFO] start realtime analyzer, model={model}, interval={interval}s, dry_run={dry_run}")
    print(f"[INFO] output => {out_file}")

    while True:
        try:
            items = fetcher.fetch_once()
        except Exception as e:
            print(f"[WARN] fetch failed: {e}")
            items = []

        new_items = [x for x in items if x.uid not in seen]
        if max_items > 0:
            new_items = new_items[:max_items]

        fetched = len(items)
        new_count = len(new_items)
        dedup = max(0, fetched - new_count)
        print(f"[INFO] heartbeat: fetched={fetched}, new={new_count}, dedup={dedup}")

        if new_count == 0:
            no_new_rounds += 1
            if no_new_rounds % 5 == 0:
                print("[INFO] 当前无新增快讯（接口正常，可能尚未推新）")
        else:
            no_new_rounds = 0

        for item in new_items:
            seen.add(item.uid)
            text = compose_input_text(item)

            if dry_run:
                score_obj = {
                    "score": 0,
                    "direction": "neutral",
                    "confidence": 0.0,
                    "horizon": "T+1",
                    "themes": [],
                    "affected_sectors": [],
                    "affected_tickers": [],
                    "reasoning": "dry_run: skipped model inference",
                    "_raw_model_output": "",
                }
            else:
                try:
                    score_obj = scorer.score(text)
                except Exception as e:
                    score_obj = {
                        "score": 0,
                        "direction": "neutral",
                        "confidence": 0.0,
                        "horizon": "T+1",
                        "themes": [],
                        "affected_sectors": [],
                        "affected_tickers": [],
                        "reasoning": f"model_error: {e}",
                        "_raw_model_output": "",
                    }

            record = {
                "ts": now_iso(),
                "source": "akshare_cls_telegraph",
                "news_id": item.uid,
                "published_at": item.published_at,
                "title": item.title,
                "content": item.content,
                "analysis": score_obj,
            }
            append_jsonl(out_file, record)

            short = (item.content[:42] + "...") if len(item.content) > 45 else item.content
            print(
                f"[OK] {record['news_id']} | score={score_obj['score']} | "
                f"{score_obj['direction']} | conf={score_obj['confidence']} | {short}"
            )

        if once:
            print("[INFO] once mode finished")
            break

        time.sleep(interval)


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Realtime news analyzer with AkShare + Ollama")
    parser.add_argument("--model", default="qwen3:8b", help="Ollama model name, e.g. qwen3:8b")
    parser.add_argument("--interval", type=float, default=2.0, help="polling interval seconds")
    parser.add_argument("--out", default="data/cls_scored.jsonl", help="output jsonl file path")
    parser.add_argument("--once", action="store_true", help="run one fetch cycle and exit")
    parser.add_argument("--max-items", type=int, default=20, help="max new items per cycle (0=unlimited)")
    parser.add_argument("--dry-run", action="store_true", help="only fetch and dump news, skip model inference")
    parser.add_argument("--skip-check", action="store_true", help="skip startup dependency/connectivity checks")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    out_file = Path(args.out)

    try:
        if not args.skip_check:
            check_akshare_ready()
            if not args.dry_run:
                check_ollama_ready(args.model)

        run_loop(
            model=args.model,
            interval=max(0.5, args.interval),
            out_file=out_file,
            once=args.once,
            max_items=max(0, args.max_items),
            dry_run=args.dry_run,
        )
    except KeyboardInterrupt:
        print("\n[INFO] stopped by user")
        return 0
    except Exception as e:
        print(f"[ERROR] {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
