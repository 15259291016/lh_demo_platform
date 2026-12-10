#!/usr/bin/env python3
"""BTC perpetual Bollinger mean-reversion signals and optional testnet execution."""
import importlib.util
import logging
from pathlib import Path

spec = importlib.util.spec_from_file_location('btc_perpetual_common', Path(__file__).resolve().parents[1] / 'btc_perpetual/main.py')
common = importlib.util.module_from_spec(spec)
spec.loader.exec_module(common)
from btc_perpetual_regime import market_regime, range_signal
from strategy_management.binance_btc_range_config import BinanceBtcRangeConfig

LOG = logging.getLogger('binance.btc_range')


def snapshot(client, cfg, now_ms):
    m5 = common.checked_candles(client, '5m', cfg.bars, now_ms)
    m15 = common.checked_candles(client, '15m', cfg.bars, now_ms)
    return m5[-1]['open_time'], range_signal(m5, market_regime(m15))


def main():
    common.run('btc_range', 'BINANCE_BTC_RANGE', BinanceBtcRangeConfig, snapshot, LOG)


if __name__ == '__main__':
    main()
