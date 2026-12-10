"""运营一期 A01–A11 自测（全部使用隔离账本，绝不触碰运行实例）。

运行：python backend/verify_event_operations.py
资金样本：初始 500.00 U，每笔 10.00 U，赔付率 0.80，时间可冻结。
A01–A10 使用固定行情、受控时钟和临时 SQLite；A11 单独判定，不把
“证据文件已写入”当成通过。证据目录可用 EVENT_OPS_EVIDENCE_DIR 覆盖。
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import requests
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from event_contracts import EventContracts, MarketUnavailable  # noqa: E402
from event_operations import EventOperations, utc_day_start  # noqa: E402
from event_risk import EventRisk  # noqa: E402

EVIDENCE_DIR = Path(os.getenv(
    'EVENT_OPS_EVIDENCE_DIR', str(ROOT / 'docs' / 'acceptance_evidence' / '2026-12-10-self-acceptance')))
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
RESULTS = []
EVIDENCE = {}


def check(name, ok, detail='', evidence=None):
    RESULTS.append((name, bool(ok), detail))
    if evidence is not None:
        EVIDENCE[name] = evidence
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"  [{detail}]" if detail else ''))


def fresh_db():
    return tempfile.mkdtemp(prefix='event_ops_verify_')


def quote_at(now, price='100'):
    return {'symbol': 'BTCUSDT', 'price': price, 'time': now, 'source': 'fixed-futures'}


def diag_stub(as_of):
    return {
        'process': {'sampled_at': as_of, 'freshness': {'BTCUSDT': 'fresh', 'ETHUSDT': 'fresh'}},
        'current_status': {'code': 'ready', 'label': '策略正在评估新信号'},
        'window': {'coverage': {'status': 'complete', 'intervals': [], 'gaps': []}},
    }


def _order(row):
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in dict(row).items()}


def a01_funds_and_payouts():
    """三笔 BTCUSDT 看涨、开仓价 100，到期首笔合格成交 101/99/100。"""
    tmp = fresh_db()
    c = EventContracts(tmp)
    now = 1_800_000_000_000
    with patch.object(c, 'quote', return_value=quote_at(now)), patch('event_contracts.time.time', return_value=now / 1000):
        orders = [c.open('BTCUSDT', 'UP', 10) for _ in range(3)]
        before = c.account()
    expiry = now + 600000

    class Client:
        def __init__(self):
            self.seq = iter([('101', expiry + 1), ('99', expiry + 2), ('100', expiry + 3)])

        def futures_aggregate_trades(self, **kwargs):
            price, trade_at = next(self.seq)
            return [{'p': price, 'T': trade_at}]

    with patch.object(c, '_client', return_value=Client()), patch('event_contracts.time.time', return_value=(expiry + 4) / 1000):
        errors = c.settle_due(as_of=expiry + 4)
        snapshot = c.list()
    rows = {r['id']: r for r in snapshot['contracts']}
    states = [rows[o['id']]['status'] for o in orders]
    check('A01 开仓占用 30.00 U、可用 470.00 U',
          before['reserved'] == Decimal('30.00') and before['available_balance'] == Decimal('470.00'),
          f"reserved={before['reserved']} available={before['available_balance']}",
          {'orders': [_order(o) for o in orders], 'expiry_ms': expiry,
           'account_before': {k: str(v) for k, v in before.items()}})
    check('A01 赢/输/平分别结算', states == ['win', 'loss', 'tie'],
          str(states), {'settlement_trades': ['101', '99', '100'], 'statuses': states})
    check('A01 无结算失败且净盈亏 -2.00 U', errors == [] and snapshot['account']['realized_pnl'] == Decimal('-2.00'),
          f"errors={errors} pnl={snapshot['account']['realized_pnl']}")
    check('A01 结算后账面/可用 498.00 U、占用 0', snapshot['account']['wallet_balance'] == Decimal('498.00')
          and snapshot['account']['available_balance'] == Decimal('498.00') and snapshot['account']['reserved'] == 0,
          str({k: str(v) for k, v in snapshot['account'].items()}),
          {'account_after': {k: str(v) for k, v in snapshot['account'].items()},
           'details': [{k: rows[o['id']][k] for k in ('id', 'status', 'settlement_price', 'settlement_at', 'profit')}
                       for o in orders]})


def a02_concurrent_and_restart():
    """A01 同一样本，两调用方并发处理，再重开 SQLite 重复结算。"""
    tmp = fresh_db()
    c = EventContracts(tmp)
    now = 1_800_000_000_000
    with patch.object(c, 'quote', return_value=quote_at(now)), patch('event_contracts.time.time', return_value=now / 1000):
        orders = [c.open('BTCUSDT', 'UP', 10) for _ in range(3)]
    expiry = now + 600000
    lock = threading.Lock()
    sequence = iter([('101', expiry + 1), ('99', expiry + 2), ('100', expiry + 3)])
    calls = []

    class Client:
        def futures_aggregate_trades(self, **kwargs):
            with lock:
                price, trade_at = next(sequence)
                calls.append({'price': price, 'start_time': kwargs['startTime'], 'at': trade_at})
            return [{'p': price, 'T': trade_at}]

    with patch.object(c, '_client', return_value=Client()):
        results = []
        threads = [threading.Thread(target=lambda: results.append(c.settle_due(as_of=expiry + 10))) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    restarted = EventContracts(tmp)
    with patch.object(restarted, '_client', return_value=Client()):
        again = restarted.settle_due(as_of=expiry + 20)
    with c._db() as db:
        rows = {r['id']: dict(r) for r in db.execute('SELECT * FROM contracts')}
    states = [rows[o['id']]['status'] for o in orders]
    profits = [rows[o['id']]['profit'] for o in orders]
    times = [rows[o['id']]['settlement_at'] for o in orders]
    wallet = EventContracts(tmp).account()['wallet_balance']
    check('A02 并发+重启三笔只入账一次', states == ['win', 'loss', 'tie'] and sorted(profits) == ['-10.00', '0.00', '8.00']
          and again == [], f'states={states} profits={profits} again={again}',
          {'callers': len(threads), 'market_calls': calls, 'again_errors': again,
           'final': [{k: rows[o['id']][k] for k in ('id', 'status', 'settlement_price', 'settlement_at', 'profit')}
                     for o in orders]})
    check('A02 入账时间与首次成功一致且余额不重复变化', len(set(times)) == 3 and all(t <= expiry + 10 for t in times)
          and wallet == Decimal('498.00'), f'times={times} wallet={wallet}',
          {'settlement_at_ms': times, 'wallet_balance': str(wallet)})


def a03_quote_failure_blocks_both_entries():
    tmp = fresh_db()
    c = EventContracts(tmp)
    r = EventRisk(c)
    now = 1_800_000_000_000

    class GoodClient:
        def futures_recent_trades(self, **kwargs):
            return [{'price': '100', 'time': now}]

    class TimeoutClient:
        def futures_recent_trades(self, **kwargs):
            raise requests.exceptions.ReadTimeout('simulated timeout')

    class ForbiddenClient:
        def futures_recent_trades(self, **kwargs):
            raise AssertionError('read path must not request market')

    with patch.object(c, '_client', return_value=GoodClient()):
        good = c.quote('BTCUSDT')
    with patch.object(c, '_client', return_value=TimeoutClient()):
        try:
            c.quote('BTCUSDT')
            blocked = False
        except MarketUnavailable:
            blocked = True
    status = c.quote_status('BTCUSDT', now + 1000)
    check('A03 故障可见且保留最后成功价', blocked and status['status'] == 'unavailable'
          and status['last_price'] == '100' and status['last_trade_at_ms'] == now,
          str(status), {'last_success_quote': good, 'quote_status': status})
    with patch.object(c, '_client', return_value=TimeoutClient()):
        try:
            c.open('BTCUSDT', 'UP', 10)
            manual_blocked = False
        except MarketUnavailable:
            manual_blocked = True
    candle = (now // 60000 - 1) * 60000
    with patch('event_risk.time.time', return_value=now / 1000), patch.object(c, '_client', return_value=TimeoutClient()):
        try:
            r.open_signal('BTCUSDT', 'UP', candle)
            auto_blocked = False
        except MarketUnavailable:
            auto_blocked = True
    with patch.object(c, '_client', return_value=ForbiddenClient()):
        read_only = {'quote_status': c.quote_status('BTCUSDT', now + 1000),
                     'operations': EventOperations(c).snapshot(diagnosis=diag_stub(now), as_of=now),
                     'orders': c.list()}
    with c._db() as db:
        count = db.execute('SELECT COUNT(*) FROM contracts').fetchone()[0]
    check('A03 手动/自动均不得用缓存价开仓', manual_blocked and auto_blocked and count == 0,
          f'contracts={count}', {'manual_blocked': manual_blocked, 'auto_blocked': auto_blocked, 'contract_count': count})
    check('A03 运营卡与报价详情只读、不触发外部行情', read_only['operations']['quotes']['BTCUSDT']['status'] == 'unavailable'
          and read_only['orders']['contracts'] == [], str(read_only['operations']['quotes']['BTCUSDT']['status']),
          {'quote_status': read_only['quote_status'], 'orders_count': 0})


def a04_backlog_and_retry():
    tmp = fresh_db()
    c = EventContracts(tmp)
    ops = EventOperations(c)
    now = 1_800_000_000_000
    with patch.object(c, 'quote', return_value=quote_at(now)), patch('event_contracts.time.time', return_value=now / 1000):
        order = c.open('BTCUSDT', 'UP', 10)
    expiry = now + 600000

    class DownClient:
        def futures_aggregate_trades(self, **kwargs):
            raise requests.exceptions.ReadTimeout('simulated timeout')

    with patch.object(c, '_client', return_value=DownClient()), patch('event_contracts.time.time', return_value=(expiry + 1) / 1000):
        errors = c.settle_due(as_of=expiry + 1)
        failed = c.by_id(order['id'])
        reserved = c.account()['reserved']
    check('A04 失败保持 open 且占用本金、记录重试计划',
          errors == [order['id']] and failed['status'] == 'open' and reserved == Decimal('10.00')
          and failed['failure_count'] == 1 and failed['next_attempt_at_ms'] == expiry + 1 + 15000,
          f"count={failed['failure_count']} next={failed['next_attempt_at_ms']}",
          {'contract_id': order['id'], 'failure': failed, 'reserved': str(reserved)})
    at_60 = ops.snapshot(diagnosis=diag_stub(expiry + 60000), as_of=expiry + 60000)
    at_300 = ops.snapshot(diagnosis=diag_stub(expiry + 300000), as_of=expiry + 300000)
    check('A04 到期 60 秒提示、300 秒高亮积压口径正确',
          at_60['settlement']['overdue_count'] == 1 and at_60['settlement']['oldest_delay_ms'] == 60000
          and at_300['settlement']['overdue_count'] == 1 and at_300['settlement']['oldest_delay_ms'] == 300000,
          f"60s={at_60['settlement']['oldest_delay_ms']} 300s={at_300['settlement']['oldest_delay_ms']}",
          {'at_60s': at_60['settlement'], 'at_300s': at_300['settlement']})

    seen = []

    class RecoveredClient:
        def futures_aggregate_trades(self, **kwargs):
            seen.append(kwargs['startTime'])
            return [{'p': '99', 'T': kwargs['startTime'] - 1},
                    {'p': '110', 'T': kwargs['startTime']}]

    with patch.object(c, '_client', return_value=RecoveredClient()):
        c.settle_due(as_of=expiry + 300000)
        again = c.settle_due(as_of=expiry + 300001)
    with c._db() as db:
        status, trade_at = db.execute('SELECT status,settlement_at FROM contracts WHERE id=?', (order['id'],)).fetchone()
    check('A04 恢复后按原到期点首笔合格成交、只结算一次', seen == [expiry] and again == []
          and status == 'win' and trade_at == expiry, f'seen={seen} status={status}',
          {'requested_start_times': seen, 'again_errors': again, 'status': status, 'settlement_at_ms': trade_at})


def a05_source_isolation():
    tmp = fresh_db()
    c = EventContracts(tmp)
    now = 1_800_000_000_000
    with c._db() as db:
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,price_source)
                      VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'spot')""", (now, now + 600000))
    with patch.object(c, 'quote', return_value=quote_at(now)), patch('event_contracts.time.time', return_value=now / 1000):
        futures = c.open('BTCUSDT', 'UP', 10)
    expiry = now + 600000
    calls = []

    class Client:
        def get_aggregate_trades(self, **kwargs):
            calls.append({'market': 'spot', 'symbol': kwargs['symbol'], 'start_time': kwargs['startTime']})
            return [{'p': '99', 'T': kwargs['startTime'] - 1},
                    {'p': '110', 'T': kwargs['startTime']}]

        def futures_aggregate_trades(self, **kwargs):
            calls.append({'market': 'usdm_futures', 'symbol': kwargs['symbol'], 'start_time': kwargs['startTime']})
            return [{'p': '110', 'T': kwargs['startTime'] - 1},
                    {'p': '90', 'T': kwargs['startTime']}]

    with patch.object(c, '_client', return_value=Client()):
        c.settle_due(as_of=expiry + 1)
    rows = c.list()['contracts']
    by_source = {r['price_source']: r for r in rows}
    check('A05 现货单按现货价、合约单按合约价各自结算',
          by_source['spot']['status'] == 'win' and by_source['spot']['settlement_price'] == '110'
          and by_source['usdm_futures']['status'] == 'loss' and by_source['usdm_futures']['settlement_price'] == '90',
          str(calls), {'market_calls': calls,
                       'spot': {k: by_source['spot'][k] for k in ('id', 'price_source', 'status', 'settlement_price', 'settlement_at')},
                       'futures': {k: by_source['usdm_futures'][k] for k in ('id', 'price_source', 'status', 'settlement_price', 'settlement_at')}})
    check('A05 两条行情入口分别调用且忽略到期前候选',
          {c0['market'] for c0 in calls} == {'spot', 'usdm_futures'}
          and all(c0['start_time'] == expiry for c0 in calls), str(calls))


def a06_utc_boundary_and_mixed_ledger():
    tmp = fresh_db()
    c = EventContracts(tmp)
    ops = EventOperations(c)
    now = 1_800_000_000_000
    day_start = utc_day_start(now)
    prev_end = day_start - 1  # 23:59:59.999
    as_of = day_start + 660000
    with c._db() as db:
        # 决策早于采样 1ms，按 [日起点, as_of) 应计入前一日。
        db.execute("""INSERT INTO event_strategy_decisions
            (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,contract_id)
            VALUES ('event_direction','BTCUSDT',?,?,'UP','opened',1)""", (prev_end - 60001, prev_end - 1))
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,profit,settlement_at,strategy_id,price_source)
            VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'win','8.00',?,'event_direction','usdm_futures')""",
                   (prev_end - 600000, prev_end, day_start + 600000))
        # 同标的同日一笔手动已结算单：不进策略漏斗，也不得出现在策略结算下钻。
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,profit,settlement_at,price_source)
            VALUES ('BTCUSDT','DOWN','10','0.8','100',?,?,'loss','-10.00',?,'usdm_futures')""",
                   (day_start + 120000, day_start + 420000, day_start + 620000))
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,price_source)
            VALUES ('ETHUSDT','DOWN','10','0.8','100',?,?,'open','usdm_futures')""",
                   (day_start + 60000, day_start + 659999))
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,price_source,strategy_id)
            VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'open','usdm_futures','event_direction')""",
                   (day_start - 600000, prev_end - 1))
    previous = ops.snapshot(diagnosis=diag_stub(prev_end), as_of=prev_end)
    current = ops.snapshot(diagnosis=diag_stub(as_of), as_of=as_of)
    check('A06 上一天只记开仓、不记次日收益',
          previous['symbols']['BTCUSDT']['opened'] == 1 and previous['symbols']['BTCUSDT']['settled'] == 0)
    check('A06 次日记策略结算收益、手动单不进策略漏斗',
          current['symbols']['BTCUSDT']['settled'] == 1 and current['symbols']['BTCUSDT']['realized_pnl'] == '8.00'
          and current['symbols']['ETHUSDT']['opened'] == 0,
          str(current['symbols']['BTCUSDT']))
    check('A06 手动与跨日积压共用资金/积压',
          current['account']['reserved'] == '20.00' and current['settlement']['manual_count'] == 1
          and current['settlement']['strategy_count'] == 1, str(current['settlement']),
          {'utc_day_start_ms': day_start, 'previous_day': previous['utc_day'], 'current_day': current['utc_day'],
           'boundary_open_at_ms': prev_end, 'settlement': current['settlement'], 'account': current['account']})
    # 独立验收退回项 1/2：卡片与明细按同一来源、同一积压口径对账。
    with patch('event_contracts.time.time', return_value=as_of / 1000):
        strategy_rows = c.list(source='strategy', time_field='settled', symbol='BTCUSDT',
                               from_ms=day_start, to_ms=as_of)
        all_rows = c.list(source='all', time_field='settled', symbol='BTCUSDT',
                          from_ms=day_start, to_ms=as_of)
        overdue_rows = c.list(overdue_only=True)
        inherited_rows = c.list(overdue_only=True, from_ms=day_start, to_ms=as_of)
    check('A06 策略结算下钻与卡片同口径（策略 1 / 全部 2）',
          current['symbols']['BTCUSDT']['settled'] == 1
          and strategy_rows['pagination']['matches'] == 1
          and all_rows['pagination']['matches'] == 2,
          f"card=1 strategy={strategy_rows['pagination']['matches']} all={all_rows['pagination']['matches']}",
          {'card_settled': current['symbols']['BTCUSDT']['settled'],
           'strategy_matches': strategy_rows['pagination']['matches'],
           'all_matches': all_rows['pagination']['matches']})
    check('A06 跨日积压下钻覆盖全部到期单（卡 2 / 明细 2）',
          current['settlement']['overdue_count'] == 2
          and overdue_rows['pagination']['matches'] == 2
          and inherited_rows['pagination']['matches'] == 1,
          f"card={current['settlement']['overdue_count']} overdue_only={overdue_rows['pagination']['matches']}"
          f" inherited_window={inherited_rows['pagination']['matches']}",
          {'card_overdue': current['settlement']['overdue_count'],
           'overdue_only_matches': overdue_rows['pagination']['matches'],
           'inherited_window_matches': inherited_rows['pagination']['matches']})


def a07_sampling_boundary_edges():
    """独立验收退回项 3：卡片与明细统一 [UTC 日起点, as_of)。"""
    def seeded(decided_at):
        dbdir = fresh_db()
        contract = EventContracts(dbdir)
        with contract._db() as db:
            db.execute("""INSERT INTO event_strategy_decisions
                (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result)
                VALUES ('event_direction','BTCUSDT',?,?,'UP','hold')""",
                       (decided_at - 60000, decided_at))
        return contract, EventOperations(contract)

    base = 1_800_000_000_000
    day_start = utc_day_start(base)
    as_of = day_start + 3_600_000

    # 场景 1：决策恰好等于采样时刻 -> 右开，不计入。
    c1, o1 = seeded(as_of)
    equal_card = o1.snapshot(as_of=as_of)['symbols']['BTCUSDT']['hold']
    equal_detail = o1.decisions(symbol='BTCUSDT', result='hold', from_ms=day_start, to_ms=as_of)
    check('A07 采样边界：恰好等于采样时刻不计入',
          equal_card == 0 and equal_detail['pagination']['matches'] == 0,
          f"card={equal_card} detail={equal_detail['pagination']['matches']}",
          {'decided_at_ms': as_of, 'as_of_ms': as_of, 'card': equal_card,
           'detail_matches': equal_detail['pagination']['matches']})

    # 场景 2：决策早于采样 1ms -> 计入，且卡片与明细一致。
    c2, o2 = seeded(as_of - 1)
    early_card = o2.snapshot(as_of=as_of)['symbols']['BTCUSDT']['hold']
    early_detail = o2.decisions(symbol='BTCUSDT', result='hold', from_ms=day_start, to_ms=as_of)
    check('A07 采样边界：早 1 毫秒计入且卡片明细一致',
          early_card == 1 and early_detail['pagination']['matches'] == 1,
          f"card={early_card} detail={early_detail['pagination']['matches']}",
          {'decided_at_ms': as_of - 1, 'as_of_ms': as_of, 'card': early_card,
           'detail_matches': early_detail['pagination']['matches']})

    # 场景 3：前一日 23:59:59.998 的决策只归属前一日，次日不串日。
    c3, o3 = seeded(day_start - 2)
    prev_end = day_start - 1
    prev_card = o3.snapshot(as_of=prev_end)['symbols']['BTCUSDT']['hold']
    prev_detail = o3.decisions(symbol='BTCUSDT', result='hold',
                               from_ms=utc_day_start(prev_end), to_ms=prev_end)
    next_card = o3.snapshot(as_of=as_of)['symbols']['BTCUSDT']['hold']
    next_detail = o3.decisions(symbol='BTCUSDT', result='hold', from_ms=day_start, to_ms=as_of)
    check('A07 采样边界：UTC 跨日归属不串日',
          prev_card == 1 and prev_detail['pagination']['matches'] == 1
          and next_card == 0 and next_detail['pagination']['matches'] == 0,
          f"prev={prev_card}/{prev_detail['pagination']['matches']}"
          f" next={next_card}/{next_detail['pagination']['matches']}",
          {'decided_at_ms': day_start - 2, 'previous_as_of_ms': prev_end,
           'previous_day_card': prev_card, 'previous_day_matches': prev_detail['pagination']['matches'],
           'next_as_of_ms': as_of, 'next_day_card': next_card,
           'next_day_matches': next_detail['pagination']['matches']})


def a07_funnel_and_drilldown():
    tmp = fresh_db()
    c = EventContracts(tmp)
    ops = EventOperations(c)
    now = 1_800_000_000_000
    day_start = utc_day_start(now)
    rows = []
    for i, (symbol, result, reason) in enumerate([
        ('BTCUSDT', 'hold', None), ('BTCUSDT', 'hold', None),
        ('BTCUSDT', 'opened', None), ('BTCUSDT', 'blocked', 'daily_loss_limit'),
        ('BTCUSDT', 'blocked', 'consecutive_losses'),
    ]):
        rows.append((symbol, day_start + 60000 + i, result, reason))
    with c._db() as db:
        db.executemany("""INSERT INTO event_strategy_decisions
            (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,reason_code)
            VALUES ('event_direction',?,?,?,'UP',?,?)""",
                       [(s, d - 60000, d, result, reason) for s, d, result, reason in rows])
        db.execute("INSERT INTO event_strategy_errors(at_ms,symbol,stage,error_class) VALUES (?,?,'signal','Timeout')",
                   (day_start + 70000, 'BTCUSDT'))
    snapshot = ops.snapshot(diagnosis=diag_stub(now), as_of=now)
    btc = snapshot['symbols']['BTCUSDT']
    eth = snapshot['symbols']['ETHUSDT']
    check('A07 BTC 漏斗计数正确', (btc['hold'], btc['directional'], btc['opened'], btc['blocked'], btc['failed_attempts']) == (2, 3, 1, 2, 1))
    check('A07 ETH 无决策与覆盖情况', all(eth[k] == 0 for k in ('hold', 'directional', 'opened', 'blocked', 'failed_attempts'))
          and eth['decision_freshness'] == 'fresh', str(eth))
    results = {key: ops.decisions(symbol='BTCUSDT', result=key, from_ms=day_start, to_ms=now)
               for key in ('hold', 'directional', 'opened', 'blocked')}
    failed = ops.decisions(from_ms=day_start, to_ms=now)
    eth_rows = ops.decisions(symbol='ETHUSDT', from_ms=day_start, to_ms=now)
    matches = {k: v['pagination']['matches'] for k, v in results.items()}
    check('A07 明细与卡片同口径', (matches['hold'], matches['directional'], matches['opened'], matches['blocked'],
                             failed['pagination']['matches'], eth_rows['pagination']['matches']) == (2, 3, 1, 2, 5, 0),
          str(matches), {'matches': matches, 'all_decisions': failed['pagination']['matches'],
                         'coverage': snapshot['window_coverage'] if 'window_coverage' in snapshot else btc['decision_freshness']})


def a08_a09_risk_flow():
    tmp = fresh_db()
    c = EventContracts(tmp)
    r = EventRisk(c)
    now = 1_800_000_000_000
    with patch('event_risk.time.time', return_value=now / 1000):
        with c._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses', streak_reset_id=7, streak_reset_at=123")
        initial = r.status()
        saved = r.configure({'btc_amount': '12.00', 'eth_amount': '10.00',
                             'daily_loss_limit': '50.00', 'daily_profit_limit': None,
                             'consecutive_losses': 3}, resume=False)
        after_save_audit = r.audit()['events']
        check('A08 保存配置不自动恢复且连亏重置点不变', saved['paused'] == 'consecutive_losses'
              and saved['config']['btc_amount'] == '12.00' and saved['resume_blocked'] is None
              and saved['streak_reset_id'] == initial['streak_reset_id']
              and saved['streak_reset_at'] == initial['streak_reset_at']
              and not any(e['action'] == 'resume' for e in after_save_audit),
              f"paused={saved['paused']} reset={saved['streak_reset_id']}/{saved['streak_reset_at']} audits={len(after_save_audit)}",
              {'initial': {'paused': initial['paused'], 'streak_reset_id': initial['streak_reset_id'], 'streak_reset_at': initial['streak_reset_at']},
               'saved': {'paused': saved['paused'], 'config': saved['config'],
                         'streak_reset_id': saved['streak_reset_id'], 'streak_reset_at': saved['streak_reset_at']},
               'audit_actions': [e['action'] for e in after_save_audit]})
        resumed = r.resume()
        check('A08 显式恢复生效并留痕', resumed['paused'] is None)
    audit = r.audit()['events']
    check('A08 保存与恢复均有审计', any(e['action'] == 'configure' and e['result'] == 'saved' for e in audit)
          and any(e['action'] == 'resume' and e['result'] == 'resumed' for e in audit),
          str([(e['action'], e['result']) for e in audit]),
          {'events': [{k: e[k] for k in ('id', 'at_ms', 'action', 'channel', 'result', 'reason')} for e in audit]})

    tmp2 = fresh_db()
    c2 = EventContracts(tmp2)
    r2 = EventRisk(c2)
    with c2._db() as db:
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,price_source)
                      VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'open','usdm_futures')""",
                   (now - 1200000, now - 600000))
        db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
    with patch('event_risk.time.time', return_value=now / 1000):
        try:
            r2.resume()
            rejected = False
        except ValueError:
            rejected = True
        preview = r2.status()['resume_preview']
    blocked_events = [e for e in r2.audit()['events'] if e['action'] == 'resume' and e['result'] == 'blocked']
    check('A09 新增到期积压使恢复被拒绝', rejected and preview['overdue_count'] == 1
          and preview['blockers'][0]['code'] == 'settlement_pending',
          str(preview['blockers']), {'resume_preview': preview, 'http_semantics': '409'})
    check('A09 阻塞结果进审计', bool(blocked_events) and blocked_events[0]['reason'] == 'settlement_pending',
          str([e['reason'] for e in blocked_events]))

    tmp3 = fresh_db()
    c3 = EventContracts(tmp3)
    r3 = EventRisk(c3)
    with c3._db() as db:
        db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,profit,settlement_at,strategy_id,price_source)
                      VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'loss','-40.00',?,'event_direction','usdm_futures')""",
                   (now - 1200000, now - 600000, now - 1000))
    with patch('event_risk.time.time', return_value=now / 1000):
        limited = r3.resume()
    limit_audit = [e for e in r3.audit()['events'] if e['action'] == 'resume' and e['result'] == 'blocked']
    check('A09 当日亏损仍达限额时保持暂停', limited['resume_blocked'] == 'daily_loss_limit'
          and limited['paused'] == 'daily_loss_limit' and bool(limit_audit)
          and limit_audit[0]['reason'] == 'daily_loss_limit',
          str(limited['resume_blocked']), {'resume_blocked': limited['resume_blocked'],
                                          'paused': limited['paused'], 'audit': limit_audit})


def a10_http_contracts():
    os.environ['BINANCE_EVENT_DB'] = str(Path(fresh_db()) / 'runtime' / 'direct.sqlite3')
    import main as api_main
    with patch.object(api_main.event_operations, 'snapshot', side_effect=RuntimeError('secret /internal/path.db')):
        try:
            api_main.event_contracts_operations()
            detail = ''
        except HTTPException as exc:
            detail = exc.detail
    check('A10 账本读取失败固定提示不泄露路径', detail == '事件合约运营数据读取失败，请稍后重试', detail)

    db_path = Path(fresh_db()) / 'runtime' / 'http.sqlite3'
    env = os.environ.copy()
    env.update({'BINANCE_EVENT_DB': str(db_path), 'BINANCE_EVENT_SAMPLER': '0', 'PYTHONPATH': str(BACKEND)})
    log_path = EVIDENCE_DIR / 'a10_uvicorn.log'
    port = 8011
    with log_path.open('wb') as log:
        proc = subprocess.Popen(
            [sys.executable, '-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', str(port)],
            cwd=str(BACKEND), env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            base = f'http://127.0.0.1:{port}'
            for _ in range(40):
                try:
                    if requests.get(base + '/api/health', timeout=1).status_code == 200:
                        break
                except requests.RequestException:
                    time.sleep(0.25)
            before = requests.get(base + '/api/binance/event-contracts/operations', timeout=5)
            requests.post(base + '/api/auth/binance/login', json={'username': 'selftest', 'password': 'selftest'}, timeout=5)
            codes = {'before_login': before.status_code}
            responses = {}
            for name, path in {
                'operations': '/api/binance/event-contracts/operations',
                'quote': '/api/binance/event-contracts/quote',
                'decisions': '/api/binance/event-contracts/decisions',
                'audit': '/api/binance/event-contracts/risk-audit',
                'bad_result': '/api/binance/event-contracts/decisions?result=bogus',
                'bad_range': '/api/binance/event-contracts?from_ms=10&to_ms=1',
            }.items():
                resp = requests.get(base + path, timeout=8)
                codes[name] = resp.status_code
                responses[name] = resp.text[:300]
            check('A10 HTTP 契约（401/200/422）',
                  codes['before_login'] == 401 and codes['operations'] == 200 and codes['quote'] in (200, 502)
                  and codes['decisions'] == 200 and codes['bad_result'] == 422 and codes['bad_range'] == 422
                  and codes['audit'] == 200, str(codes),
                  {'status_codes': codes, 'response_excerpts': responses})
            leaked = [name for name, body in responses.items()
                      if any(token in body for token in ('/internal/', 'sqlite3', 'Traceback', 'Secret_Key', 'api_key'))]
            check('A10 错误响应不泄露路径或凭据', not leaked, str(leaked))
            check('A10 模型离线时运营与订单可查', codes['operations'] == 200 and codes['decisions'] == 200 and codes['audit'] == 200)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


def a11_live_closed_loop():
    """A11 只报告真实同源闭环；证据写入不等于 PASS。"""
    checked_at = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())
    probes = []
    for label, url in {
        'server_time': 'https://fapi.binance.com/fapi/v1/time',
        'recent_trades': 'https://fapi.binance.com/fapi/v1/recentTrades?symbol=BTCUSDT&limit=1',
        'aggregate_trades': 'https://fapi.binance.com/fapi/v1/aggTrades?symbol=BTCUSDT&limit=1',
    }.items():
        started = time.time()
        item = {'endpoint': url, 'started_at_beijing': checked_at}
        try:
            resp = requests.get(url, timeout=10)
            item.update({'http_status': resp.status_code, 'elapsed_seconds': round(time.time() - started, 3),
                         'body_excerpt': resp.text[:180]})
        except Exception as exc:
            item.update({'error_type': type(exc).__name__, 'error': str(exc)[:240],
                         'elapsed_seconds': round(time.time() - started, 3)})
        probes.append(item)
    reachable = all(p.get('http_status') == 200 for p in probes)
    evidence = {
        'case': 'A11', 'checked_at_beijing': checked_at,
        'environment': '当前自测环境；未使用跨市场兜底',
        'market': 'Binance U 本位永续主网公开行情（fapi.binance.com）',
        'required_flow': '完整 10 分钟 BTCUSDT 本地模拟单：开仓价/成交时间/到期点/结算成交/余额对账',
        'probes': probes,
    }
    if reachable:
        # 只有同源端点全部可达且真实等待完整 10 分钟，才允许判 PASS。
        evidence.update({'result': 'NOT_RUN', 'reason': '端点可达；需在独立计时窗口完成完整 10 分钟闭环，本脚本不加速到期点。',
                         'retest': {'owner': '行情与结算负责人', 'plan': '保持原到期点，等待完整 10 分钟后采集开仓/结算/对账证据。'}})
        print('A11 NOT_RUN 同源行情可达，但未执行完整十分钟闭环（脚本不加速到期）')
    else:
        evidence.update({'result': 'BLOCKED', 'reason': '同源 U 本位主网公开行情端点不可达；未做测试网或现货跨市场兜底。',
                         'retest': {'owner': '行情与结算负责人',
                                    'plan': '在可访问 fapi.binance.com 的环境重复 A11；保持原 600000ms 到期点，等待结算任务正常执行；采集最近成交/聚合成交请求、订单 ID、开仓/结算价与时间、余额前后值。'}})
        print('A11 BLOCKED 同源行情不可达；证据文件仅用于证明探测结果，不代表通过')
    path = EVIDENCE_DIR / 'a11_market_probe.json'
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    EVIDENCE['A11'] = evidence
    print('A11 evidence:', path)


def main():
    a01_funds_and_payouts()
    a02_concurrent_and_restart()
    a03_quote_failure_blocks_both_entries()
    a04_backlog_and_retry()
    a05_source_isolation()
    a06_utc_boundary_and_mixed_ledger()
    a07_funnel_and_drilldown()
    a07_sampling_boundary_edges()
    a08_a09_risk_flow()
    a10_http_contracts()
    a11_live_closed_loop()
    failures = [name for name, ok, _ in RESULTS if not ok]
    report = {
        'generated_at_beijing': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime()),
        'a01_to_a10': [{'case': name, 'status': 'PASS' if ok else 'FAIL', 'detail': detail}
                       for name, ok, detail in RESULTS],
        'a01_to_a10_summary': f'{len(RESULTS) - len(failures)}/{len(RESULTS)} PASS',
        'a11': EVIDENCE.get('A11', {}),
        'evidence': EVIDENCE,
    }
    (EVIDENCE_DIR / 'backend_a01_a10_results.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(f"\nRESULT A01-A10: {len(RESULTS) - len(failures)}/{len(RESULTS)} PASS")
    print('RESULT A11:', EVIDENCE.get('A11', {}).get('result', 'NOT_RUN'))
    if failures:
        print('FAILED:', '；'.join(failures))
        sys.exit(1)


if __name__ == '__main__':
    main()
