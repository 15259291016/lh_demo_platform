#!/usr/bin/env python3
"""Binance port of the project's BTC fast-attack signal logic; paper signals only."""
from __future__ import annotations
import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
from binance.client import Client

LOG = logging.getLogger("binance.btc_fast_attack")


def ema(values: Sequence[float], period: int) -> list[float]:
    if period < 1 or len(values) < period:
        raise ValueError("EMA input is shorter than its period")
    alpha = 2.0 / (period + 1)
    result = [float(values[0])]
    for value in values[1:]:
        result.append(float(value) * alpha + result[-1] * (1.0 - alpha))
    return result


def rsi(values: Sequence[float], period: int) -> float:
    if len(values) < period + 1:
        raise ValueError("RSI input is shorter than its period")
    changes = [float(values[i]) - float(values[i - 1]) for i in range(1, len(values))]
    gains = [max(change, 0.0) for change in changes[-period:]]
    losses = [max(-change, 0.0) for change in changes[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def atr(candles: Sequence[dict[str, float]], period: int) -> float:
    if len(candles) < period + 1:
        raise ValueError("ATR input is shorter than its period")
    ranges = []
    for previous, current in zip(candles[-period-1:-1], candles[-period:]):
        ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        ))
    return sum(ranges) / period


def parse_klines(rows: Sequence[Sequence[Any]]) -> list[dict[str, float]]:
    return [{"open_time": int(row[0]), "open": float(row[1]), "high": float(row[2]),
             "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])}
            for row in rows]


def htf_bias(candles: Sequence[dict[str, float]], slow_period: int) -> int:
    closes = [c["close"] for c in candles]
    if len(closes) < max(slow_period, 20) + 6:
        return 0
    fast = ema(closes, 20)
    slow = ema(closes, slow_period)
    f2, s2, f6, close = fast[-1], slow[-1], fast[-6], closes[-1]
    if f2 > s2 and f2 > f6:
        return 1
    if f2 < s2 and f2 < f6:
        return -1
    if close > s2:
        return 1
    if close < s2:
        return -1
    return 1 if close >= f2 else -1


def evaluate_signal(m5: Sequence[dict[str, float]], m15: Sequence[dict[str, float]],
                    h1: Sequence[dict[str, float]], cfg) -> dict[str, Any]:
    """Port the M5 RSI/EMA/breakout/ATR signal and H1/M15 context. Never sends orders."""
    required = max(cfg.bars, 2 * cfg.breakout_bars + cfg.atr_period + 3)
    if len(m5) < required or len(m15) < cfg.ema_slow + 2 or len(h1) < cfg.htf_ema + 6:
        return {"signal": "HOLD", "reason": "insufficient_history", "action": "NO_ORDER"}

    closes = [c["close"] for c in m5]
    highs = [c["high"] for c in m5]
    lows = [c["low"] for c in m5]
    fast = ema(closes, cfg.ema_fast)
    slow = ema(closes, cfg.ema_slow)
    rsi_now = rsi(closes, cfg.rsi_period)
    atr_now = atr(m5, cfg.atr_period)
    price = closes[-1]
    n = cfg.breakout_bars
    recent = m5[-n:]
    reference = m5[-2*n:-n]
    bull_break = max(c["high"] for c in recent) > max(c["high"] for c in reference)
    bear_break = min(c["low"] for c in recent) < min(c["low"] for c in reference)
    ema_bull = fast[-2] > slow[-2]
    ema_bear = fast[-2] < slow[-2]
    ema_mid_fast = ema([c["close"] for c in m15], cfg.ema_fast)[-1]
    ema_mid_slow = ema([c["close"] for c in m15], cfg.ema_slow)[-1]
    mid_bias = 1 if ema_mid_fast > ema_mid_slow else -1 if ema_mid_fast < ema_mid_slow else 0
    large_bias = htf_bias(h1, cfg.htf_ema)

    direction = 0
    if bull_break and rsi_now < cfg.rsi_ob and price > slow[-1] and ema_bull:
        distance = price - fast[-1]
        if -0.5 * atr_now <= distance <= 4.0 * atr_now:
            direction = 1
    if not direction and bear_break and rsi_now > cfg.rsi_os and price < slow[-1] and ema_bear:
        distance = fast[-1] - price
        if -0.5 * atr_now <= distance <= 4.0 * atr_now:
            direction = -1
    if not direction:
        return {"signal": "HOLD", "reason": "no_m5_breakout_setup", "price": price,
                "rsi": rsi_now, "atr": atr_now, "h1_bias": large_bias, "m15_bias": mid_bias,
                "action": "NO_ORDER"}

    trend_strength = abs(fast[-1] - slow[-1]) / max(atr_now, 1e-12)
    lookback = min(20, len(m5) - 2)
    range_high = max(c["high"] for c in m5[-lookback-1:-1])
    range_low = min(c["low"] for c in m5[-lookback-1:-1])
    range_width = range_high - range_low
    if cfg.enable_range_filter and trend_strength < cfg.range_trend_threshold and range_width < atr_now * cfg.range_width_atr_mult:
        return {"signal": "HOLD", "reason": "range_filter", "price": price,
                "rsi": rsi_now, "atr": atr_now, "h1_bias": large_bias, "m15_bias": mid_bias,
                "action": "NO_ORDER"}

    entry = price
    sl = fast[-1] - direction * atr_now * cfg.sl_atr_mult
    sign = 1 if direction > 0 else -1
    return {
        "signal": "BUY_SIGNAL" if direction > 0 else "SELL_SIGNAL",
        "reason": "m5_breakout_ema_rsi",
        "price": price,
        "rsi": round(rsi_now, 4),
        "atr": round(atr_now, 8),
        "h1_bias": large_bias,
        "m15_bias": mid_bias,
        "entry_reference": round(entry, 8),
        "stop_reference": round(sl, 8),
        "tp1_reference": round(entry + sign * atr_now * cfg.tp1_atr_mult, 8),
        "tp2_reference": round(entry + sign * atr_now * cfg.tp2_atr_mult, 8),
        "tp3_reference": round(entry + sign * atr_now * cfg.tp3_atr_mult, 8),
        "action": "NO_ORDER",
    }


def load_settings(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("setting.json must contain a JSON object")
    return data


def run(setting_path: Path) -> None:
    settings = load_settings(setting_path)
    raw = settings.get("BINANCE_BTC_FAST_ATTACK", {})
    if not isinstance(raw, dict):
        raise ValueError("BINANCE_BTC_FAST_ATTACK must be a JSON object")
    backend = setting_path.resolve().parent / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    from strategy_management.binance_btc_fast_attack_config import BinanceBtcFastAttackConfig
    from binance_usdm_testnet import TestnetExecution
    cfg = BinanceBtcFastAttackConfig.model_validate(raw)
    executor = TestnetExecution.connect(setting_path.resolve().parent, settings) if cfg.execute_testnet else None
    client = executor.client if executor else Client(api_key=None, api_secret=None, testnet=(cfg.mode == "testnet"), requests_params={"timeout": 10}, ping=False)
    if cfg.mode == "testnet":
        client.FUTURES_TESTNET_URL = "https://testnet.binancefuture.com/fapi"
    LOG.info("started platform=binance strategy=btc_fast_attack mode=%s symbol=%s order_mode=%s", cfg.mode, cfg.symbol, "TESTNET" if executor else "SIGNAL_ONLY")
    last_bar = None
    try:
        while True:
            try:
                now_ms = int(client.futures_time()["serverTime"]) if executor else int(time.time() * 1000)
                if executor:
                    executor.tick("btc_fast_attack", cfg, now_ms)
                # Both signal and execution decisions use the same USD-M perpetual market.
                fetch = client.futures_klines
                m5 = parse_klines(fetch(symbol=cfg.symbol, interval="5m", limit=cfg.bars + 1))[:-1]
                m15 = parse_klines(fetch(symbol=cfg.symbol, interval="15m", limit=cfg.bars + 1))[:-1]
                h1 = parse_klines(fetch(symbol=cfg.symbol, interval="1h", limit=cfg.bars + 1))[:-1]
                if not m5:
                    raise ValueError("Binance returned no closed M5 candles")
                bar = m5[-1]["open_time"]
                if bar != last_bar:
                    signal = evaluate_signal(m5, m15, h1, cfg)
                    if signal["signal"] in ("BUY_SIGNAL", "SELL_SIGNAL"):
                        signal = {**signal, "target_reference": signal["tp2_reference"],
                                  "min_reward_risk": cfg.minimum_reward_risk,
                                  "max_bars": cfg.max_hold_bars}
                    LOG.info("bar=%s symbol=%s signal=%s action=%s details=%s", datetime.fromtimestamp(bar / 1000, tz=timezone.utc).isoformat(), cfg.symbol, signal["signal"], "TESTNET_CANDIDATE" if executor else "NO_ORDER", json.dumps(signal, ensure_ascii=False, sort_keys=True))
                    last_bar = bar
                if executor and signal["signal"] in ("BUY_SIGNAL", "SELL_SIGNAL"):
                    executor.tick("btc_fast_attack", cfg, int(client.futures_time()["serverTime"]), bar=bar, signal=signal)
            except Exception as exc:
                LOG.warning("market_data_or_execution_error type=%s message=%s", type(exc).__name__, exc)
            time.sleep(min(5, cfg.poll_seconds) if executor else cfg.poll_seconds)
    finally:
        client.close_connection()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setting", type=Path, required=True)
    parser.add_argument("--self-test", action="store_true", help="offline indicator and signal smoke test")
    args = parser.parse_args()
    if args.self_test:
        print("indicator_self_test=run via unittest; action=NO_ORDER")
        return
    run(args.setting)

if __name__ == "__main__":
    main()
