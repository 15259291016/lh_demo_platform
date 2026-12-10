"""为浏览器自测生成隔离账本样本（不触碰运行账本）。

用法：python seed_browser_evidence.py <sqlite_path> <scenario>
scenario: overview | reserve_ok | reserve_overdue | reserve_daily_loss
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / 'backend'
DB = Path(sys.argv[1]).resolve()
SCENARIO = sys.argv[2]
DB.parent.mkdir(parents=True, exist_ok=True)
os.environ['BINANCE_EVENT_DB'] = str(DB)
sys.path.insert(0, str(BACKEND))

from event_contracts import EventContracts  # noqa: E402
from event_risk import EventRisk  # noqa: E402

now = int(time.time() * 1000)
day_start = int(datetime.fromtimestamp(now / 1000, timezone.utc).replace(
    hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
prev_end = day_start - 1
c = EventContracts(ROOT)
risk = EventRisk(c)


def decision(symbol, candle, at, result, reason=None, contract_id=None):
    with c._db() as db:
        db.execute("""INSERT OR IGNORE INTO event_strategy_decisions
            (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,reason_code,contract_id)
            VALUES ('event_direction',?,?,?,'UP',?,?,?)""",
                   (symbol, candle, at, result, reason, contract_id))


def contract(**kw):
    fields = ['symbol', 'direction', 'amount', 'payout_rate', 'entry_price', 'opened_at',
              'expires_at', 'status', 'settlement_price', 'settlement_at', 'profit',
              'settled_recorded_at', 'price_source', 'strategy_id', 'signal_candle']
    values = {'symbol': 'BTCUSDT', 'direction': 'UP', 'amount': '10', 'payout_rate': '0.8',
              'entry_price': '100', 'opened_at': now - 1200000, 'expires_at': now - 600000,
              'status': 'open', 'settlement_price': None, 'settlement_at': None, 'profit': None,
              'settled_recorded_at': None, 'price_source': 'usdm_futures',
              'strategy_id': None, 'signal_candle': None}
    values.update(kw)
    with c._db() as db:
        cur = db.execute(f"INSERT INTO contracts({','.join(fields)}) VALUES ({','.join('?' * len(fields))})",
                         [values[k] for k in fields])
        return cur.lastrowid


def pause(reason):
    with c._db() as db:
        db.execute("UPDATE event_strategy_state SET paused=?,streak_reset_id=0,streak_reset_at=0 WHERE id=1",
                   (reason,))


def quote(unavailable=False):
    with c._db() as db:
        db.execute("""INSERT INTO event_market_quotes
            (symbol,source,status,last_price,last_trade_at_ms,last_success_at_ms,
             last_attempt_at_ms,failure_code,failure_count)
            VALUES ('BTCUSDT',? ,?,?,?,?,?,?,?)""",
                   ('Binance U本位永续合约主网公开成交价',
                    'unavailable' if unavailable else 'fresh', '100', now - 5000,
                    None if unavailable else now - 5000, now - 1000,
                    'ReadTimeout' if unavailable else None, 1 if unavailable else 0))
        db.execute('''INSERT INTO event_market_quotes
            (symbol,source,status,last_price,last_trade_at_ms,last_success_at_ms,
             last_attempt_at_ms,failure_code,failure_count)
            VALUES ('ETHUSDT',?,'fresh','200',?,?,?,NULL,0)''',
                   ('Binance U本位永续合约主网公开成交价', now - 5000, now - 5000, now - 1000))


if SCENARIO == 'overview':
    quote(unavailable=True)
    # A06: 上一 UTC 日 23:59:59.999 开仓，当日 00:10 结算收益。
    first = contract(opened_at=prev_end - 600000, expires_at=prev_end, status='win',
                     settlement_price='110', settlement_at=day_start + 600000,
                     settled_recorded_at=day_start + 600010, profit='8.00',
                     strategy_id='event_direction')
    decision('BTCUSDT', prev_end - 60000, prev_end, 'opened', contract_id=first)
    # A04: 手动与策略各一笔到期待结算，策略单带失败/下次尝试信息。
    contract(opened_at=now - 900000, expires_at=now - 300000, status='open')
    overdue = contract(opened_at=now - 900000, expires_at=now - 300000,
                       strategy_id='event_direction')
    with c._db() as db:
        db.execute('''INSERT INTO event_settlement_attempts
            (contract_id,failure_code,last_attempt_at_ms,next_attempt_at_ms,failure_count,lease_until_ms,updated_at_ms)
            VALUES (?,?,?,?,1,NULL,?)''',
                   (overdue, 'ReadTimeout', now - 299000, now + 60000, now - 299000))
    # A07: BTC 2 观望、1 开仓、2 拦截、1 失败；ETH 无记录。
    samples = [('hold', None), ('hold', None), ('opened', None),
               ('blocked', 'daily_loss_limit'), ('blocked', 'consecutive_losses')]
    for i, (result, reason) in enumerate(samples):
        at = day_start + 60000 + i
        decision('BTCUSDT', at - 60000, at, result, reason, first if result == 'opened' else None)
    with c._db() as db:
        db.execute("INSERT INTO event_strategy_errors(at_ms,symbol,stage,error_class) VALUES (?,?,'signal','Timeout')",
                   (day_start + 70000, 'BTCUSDT'))
    pause('consecutive_losses')

elif SCENARIO == 'reserve_ok':
    quote()
    contract(status='win', settlement_price='110', settlement_at=now - 3600000,
             settled_recorded_at=now - 3600000 + 10, profit='8.00', strategy_id='event_direction')
    pause('consecutive_losses')
    with c._db() as db:
        db.execute("UPDATE event_strategy_state SET streak_reset_id=7,streak_reset_at=123 WHERE id=1")

elif SCENARIO == 'reserve_overdue':
    quote()
    overdue = contract(opened_at=now - 900000, expires_at=now - 300000, strategy_id='event_direction')
    with c._db() as db:
        db.execute("""INSERT INTO event_settlement_attempts
            (contract_id,failure_code,last_attempt_at_ms,next_attempt_at_ms,failure_count,updated_at_ms)
            VALUES (?,'ReadTimeout',?,?,1,?)""", (overdue, now - 5000, now + 60000, now - 5000))
    pause('consecutive_losses')

elif SCENARIO == 'reserve_daily_loss':
    quote()
    contract(opened_at=now - 900000, expires_at=now - 600000, status='loss',
             settlement_price='60', settlement_at=now - 599000,
             settled_recorded_at=now - 599000, profit='-40.00', strategy_id='event_direction')
    pause('consecutive_losses')

elif SCENARIO == 'reconcile':
    # 独立验收整改复验样本：同标的策略/手动各一笔已结算、跨日积压、采样边界决策。
    quote()
    # 策略结算卡样本：BTC 同日 strategy 1 笔 + manual 1 笔。
    contract(opened_at=now - 1200000, expires_at=now - 900000, status='win',
             settlement_price='110', settlement_at=now - 600000,
             settled_recorded_at=now - 599990, profit='8.00',
             strategy_id='event_direction')
    contract(opened_at=now - 1200000, expires_at=now - 900000, status='loss',
             settlement_price='60', settlement_at=now - 500000,
             settled_recorded_at=now - 499990, profit='-10.00')
    # 积压卡样本：一笔前一日开仓并到期（跨日）、一笔当日到期，均仍未结算。
    contract(opened_at=day_start - 600000, expires_at=day_start - 10000, status='open')
    contract(opened_at=now - 900000, expires_at=now - 300000, status='open',
             strategy_id='event_direction')
    # 决策边界样本：两条早于采样（计入），一条恰好等于构造基准（留作后端边界断言）。
    decision('BTCUSDT', now - 180000, now - 120000, 'hold')
    decision('BTCUSDT', now - 120000, now - 60000, 'hold')
    decision('BTCUSDT', now - 60000, now, 'hold')

else:
    raise SystemExit(f'unknown scenario: {SCENARIO}')

print(json.dumps({'db': str(DB), 'scenario': SCENARIO, 'now_ms': now,
                  'utc_day_start_ms': day_start}, ensure_ascii=False))
