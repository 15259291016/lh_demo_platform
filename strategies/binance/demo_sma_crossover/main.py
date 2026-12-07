#!/usr/bin/env python3
"""Binance SMA crossover demo: reads public candles and logs paper signals only."""
from __future__ import annotations
import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence
from binance.client import Client

LOG = logging.getLogger("binance.demo_sma_crossover")

def crossover_signal(closes: Sequence[float], fast_period: int, slow_period: int) -> tuple[str, float, float]:
    """Return a fresh SMA crossover signal using the latest two closed-candle windows."""
    if fast_period < 1 or slow_period <= fast_period:
        raise ValueError("periods must satisfy 1 <= fast_period < slow_period")
    if len(closes) < slow_period + 1:
        return "HOLD", 0.0, 0.0
    previous = closes[:-1]
    fast_prev = sum(previous[-fast_period:]) / fast_period
    slow_prev = sum(previous[-slow_period:]) / slow_period
    fast_now = sum(closes[-fast_period:]) / fast_period
    slow_now = sum(closes[-slow_period:]) / slow_period
    if fast_prev <= slow_prev and fast_now > slow_now:
        signal = "BUY_SIGNAL"
    elif fast_prev >= slow_prev and fast_now < slow_now:
        signal = "SELL_SIGNAL"
    else:
        signal = "HOLD"
    return signal, fast_now, slow_now

def load_settings(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as stream:
        settings = json.load(stream)
    if not isinstance(settings, dict):
        raise ValueError("setting.json must contain a JSON object")
    return settings

def run(setting_path: Path) -> None:
    settings = load_settings(setting_path)
    raw_cfg = settings.get("BINANCE_DEMO", {})
    if not isinstance(raw_cfg, dict):
        raise ValueError("BINANCE_DEMO must be a JSON object")
    backend_path = setting_path.resolve().parent / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))
    from strategy_management.binance_demo_config import BinanceDemoConfig
    cfg = BinanceDemoConfig.model_validate(raw_cfg)
    mode = str(settings.get("DEFAULT_MODE", "testnet")).lower()
    testnet = mode != "mainnet"
    # Public market-data calls only: API keys are not loaded and no create_order method is used.
    client = Client(api_key=None, api_secret=None, testnet=testnet, requests_params={"timeout": 10})
    LOG.info("started platform=binance strategy=demo_sma_crossover mode=%s symbol=%s interval=%s order_mode=PAPER_ONLY", "testnet" if testnet else "mainnet", cfg.symbol, cfg.interval)
    last_candle_open = None
    while True:
        try:
            rows = client.get_klines(symbol=cfg.symbol, interval=cfg.interval, limit=cfg.slow_period + 2)
            closed = rows[:-1]  # discard the last, still-forming candle
            if len(closed) >= cfg.slow_period + 1:
                candle_open = int(closed[-1][0])
                closes = [float(row[4]) for row in closed]
                signal, fast_sma, slow_sma = crossover_signal(closes, cfg.fast_period, cfg.slow_period)
                if candle_open != last_candle_open:
                    LOG.info("candle=%s symbol=%s close=%.8f fast_sma=%.8f slow_sma=%.8f signal=%s action=NO_ORDER", datetime.fromtimestamp(candle_open / 1000, tz=timezone.utc).isoformat(), cfg.symbol, closes[-1], fast_sma, slow_sma, signal)
                    last_candle_open = candle_open
            else:
                LOG.info("waiting_for_history symbol=%s got=%s required=%s", cfg.symbol, len(closed), cfg.slow_period + 1)
        except Exception as exc:
            LOG.warning("market_data_error type=%s message=%s", type(exc).__name__, exc)
        time.sleep(cfg.poll_seconds)

def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setting", required=True, type=Path, help="project setting.json")
    parser.add_argument("--self-test", action="store_true", help="run signal calculation without network access")
    args = parser.parse_args()
    if args.self_test:
        signal, fast_sma, slow_sma = crossover_signal([10, 10, 10, 10, 10, 10, 14], 2, 4)
        print(f"signal={signal} fast_sma={fast_sma:.4f} slow_sma={slow_sma:.4f} action=NO_ORDER")
        return
    run(args.setting)

if __name__ == "__main__":
    main()
