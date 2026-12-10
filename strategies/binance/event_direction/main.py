"""BTC/ETH 10-minute USD-M signal, paper orders only (local simulated ledger)."""
import argparse
import logging
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--setting', required=True, type=Path)
args = parser.parse_args()
sys.path.insert(0, str(args.setting.resolve().parent / 'backend'))
from event_contracts import EventContracts
from event_strategy import fetch_decision, handle_signal
from event_risk import EventRisk

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
log = logging.getLogger('binance.event_direction')
last = {}
contracts = EventContracts(args.setting.resolve().parent)
risk = EventRisk(contracts)
log.info('started mode=PAPER_ONLY symbols=BTCUSDT,ETHUSDT horizon=10m')
while True:
    try:
        contracts.settle_due()
    except Exception as exc:
        log.exception('settlement failed')
        risk.record_error(None, 'settlement', exc)
    for symbol in ('BTCUSDT', 'ETHUSDT'):
        collection_started_at_ms = int(time.time() * 1000)
        try:
            client = EventContracts._client()
        except Exception as exc:
            log.exception('quote client failed symbol=%s', symbol)
            risk.record_error(symbol, 'quote', exc, collection_started_at_ms=collection_started_at_ms)
            continue
        try:
            result = fetch_decision(client, symbol)
        except Exception as exc:
            log.exception('signal unavailable symbol=%s', symbol)
            risk.record_error(symbol, 'signal', exc, collection_started_at_ms=collection_started_at_ms)
            continue
        risk.record_collection_success(symbol)
        candle = result['candle_open']
        if last.get(symbol) == candle:
            continue
        log.info('symbol=%s result=%s', symbol, result)
        try:
            outcome = handle_signal(risk, symbol, result, last)
            if outcome is not None:
                log.info('symbol=%s paper_order=%s', symbol, outcome)
        except Exception as exc:
            # 开仓阶段异常单独记录，不推进 last，下一轮对该 K 线重试。
            log.exception('order execution failed symbol=%s', symbol)
            risk.record_error(symbol, 'open', exc, candle)
    time.sleep(30)
