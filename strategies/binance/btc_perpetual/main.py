#!/usr/bin/env python3
"""BTCUSDT USD-M perpetual fast-attack signals and optional testnet execution."""
import argparse
import importlib.util
import json
import logging
import sys
import time
from pathlib import Path

from binance.client import Client

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'backend'))
from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
from binance_usdm_testnet import TestnetExecution
from btc_perpetual_regime import market_regime
from btc_perpetual_fast import filter_fast_signal
from btc_perpetual_backtest import BAR_MS
import btc_perpetual_market

spec = importlib.util.spec_from_file_location('btc_fast_attack_logic', ROOT / 'strategies/binance/btc_fast_attack/main.py')
logic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logic)
LOG = logging.getLogger('binance.btc_perpetual')


def closed_candles(client, interval, bars, now_ms):
    return btc_perpetual_market.closed_candles(client, 'BTCUSDT', interval, bars, now_ms)


def checked_candles(client, interval, bars, now_ms):
    return btc_perpetual_market.checked_candles(client, 'BTCUSDT', interval, bars, now_ms)


def snapshot(client, cfg, now_ms):
    m5 = checked_candles(client, '5m', cfg.bars, now_ms)
    m15 = checked_candles(client, '15m', cfg.bars, now_ms)
    h1 = checked_candles(client, '1h', cfg.bars, now_ms)
    regime = market_regime(m15)
    if regime['regime'] != 'TREND':
        return m5[-1]['open_time'], {'signal': 'HOLD', 'action': 'NO_ORDER', 'reason': 'regime_filter', **regime}
    signal = logic.evaluate_signal(m5, m15, h1, cfg)
    filtered = filter_fast_signal(signal, m5, cfg, entry_confirmation=cfg.entry_confirmation)
    return m5[-1]['open_time'], {**filtered, **regime}


def run(strategy, config_key, config_model, get_snapshot, logger):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setting', type=Path, required=True)
    parser.add_argument('--check-testnet', action='store_true', help='validate a USD-M testnet order without matching')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    settings = json.loads(args.setting.read_text(encoding='utf-8-sig'))
    cfg = config_model.model_validate(settings.get(config_key, {}))
    executor = None
    if cfg.execute_testnet or args.check_testnet:
        executor = TestnetExecution.connect(args.setting.resolve().parent, settings)
    client = executor.client if executor else Client(
        api_key=None, api_secret=None, testnet=cfg.mode == 'testnet',
        requests_params={'timeout': 10}, ping=False,
    )
    try:
        if args.check_testnet:
            executor.check_order(cfg)
            return
        logger.info('started product=USD_M_PERPETUAL symbol=BTCUSDT mode=%s execution=%s',
                    cfg.mode, 'TESTNET_ORDERS' if executor else 'SIGNAL_ONLY')
        poll(client, executor, strategy, cfg, get_snapshot, logger)
    finally:
        client.close_connection()


def poll(client, executor, strategy, cfg, get_snapshot, logger):
    last_bar = None
    signal = None
    while True:
        try:
            now_ms = int(client.futures_time()['serverTime'])
            if executor:
                executor.tick(strategy, cfg, now_ms)
            expected_bar = (now_ms // BAR_MS - 1) * BAR_MS
            if expected_bar != last_bar:
                last_bar, signal = get_snapshot(client, cfg, now_ms)
                logger.info('bar=%s signal=%s details=%s', last_bar, signal['signal'],
                            json.dumps(signal, ensure_ascii=False, sort_keys=True))
            if executor and signal and signal['signal'] in ('BUY_SIGNAL', 'SELL_SIGNAL'):
                now_ms = int(client.futures_time()['serverTime'])
                executor.tick(strategy, cfg, now_ms, bar=last_bar, signal=signal)
        except Exception:
            logger.exception('futures market data, signal or testnet execution failed')
        time.sleep(min(5, cfg.poll_seconds) if executor else cfg.poll_seconds)


def main():
    run('btc_perpetual', 'BINANCE_BTC_PERPETUAL', BinanceBtcPerpetualConfig, snapshot, LOG)


if __name__ == '__main__':
    main()
