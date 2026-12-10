"""运营一期只读聚合：UTC 自然日漏斗、结算积压、共用账本资金。

与本项目的其它只读视图一致：不请求行情、不触发结算、不调用模型。
所有金额以十进制字符串返回，所有时间统一 UTC 毫秒。
"""
import time
from datetime import datetime, timezone
from decimal import Decimal

from event_diagnosis import REASON_LABELS, SYMBOLS, beijing


def utc_day_start(ms):
    return int(datetime.fromtimestamp(ms / 1000, timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def _blank_stats():
    return {'hold': 0, 'directional': 0, 'opened': 0, 'blocked': 0,
            'failed_attempts': 0, 'settled': 0, 'wins': 0, 'losses': 0, 'ties': 0,
            'realized_pnl': '0.00'}


class EventOperations:
    def __init__(self, contracts):
        self.contracts = contracts

    def snapshot(self, diagnosis=None, as_of=None):
        as_of = int(time.time() * 1000) if as_of is None else int(as_of)
        day_start = utc_day_start(as_of)
        diagnosis = diagnosis or {}
        with self.contracts._db() as db:
            db.execute('BEGIN')
            # 与决策明细接口统一使用 [UTC 日起点, as_of) 左闭右开；
            # 恰好等于采样时刻的记录留给下一次采样，卡片与明细以同一边界对账。
            decisions = [dict(r) for r in db.execute('''SELECT symbol, result, reason_code
                FROM event_strategy_decisions
                WHERE strategy_id='event_direction' AND decided_at_ms>=? AND decided_at_ms<?''',
                                                      (day_start, as_of))]
            errors = [dict(r) for r in db.execute('''SELECT symbol FROM event_strategy_errors
                WHERE at_ms>=? AND at_ms<?''', (day_start, as_of))]
            settled = [dict(r) for r in db.execute('''SELECT symbol, status, profit
                FROM contracts WHERE strategy_id='event_direction' AND status!='open'
                  AND settlement_at>=? AND settlement_at<?''', (day_start, as_of))]
            overdue = [dict(r) for r in db.execute('''SELECT id, amount, strategy_id, expires_at
                FROM contracts WHERE status='open' AND expires_at<=?''', (as_of,))]
            account = self.contracts._account(db)

        symbols = {}
        for symbol in SYMBOLS:
            stats = _blank_stats()
            rows = [d for d in decisions if d['symbol'] == symbol]
            stats['hold'] = sum(d['result'] == 'hold' for d in rows)
            stats['opened'] = sum(d['result'] == 'opened' for d in rows)
            stats['blocked'] = sum(d['result'] == 'blocked' for d in rows)
            stats['directional'] = stats['opened'] + stats['blocked']
            stats['blocked_by_reason'] = {}
            for d in rows:
                if d['result'] == 'blocked' and d['reason_code']:
                    code = d['reason_code']
                    stats['blocked_by_reason'][code] = stats['blocked_by_reason'].get(code, 0) + 1
            stats['failed_attempts'] = sum(e['symbol'] == symbol for e in errors)
            payouts = [Decimal(r['profit']) for r in settled if r['symbol'] == symbol]
            stats['settled'] = len(payouts)
            stats['wins'] = sum(r['status'] == 'win' for r in settled if r['symbol'] == symbol)
            stats['losses'] = sum(r['status'] == 'loss' for r in settled if r['symbol'] == symbol)
            stats['ties'] = sum(r['status'] == 'tie' for r in settled if r['symbol'] == symbol)
            stats['realized_pnl'] = str(sum(payouts, Decimal('0')).quantize(Decimal('0.01')))
            stats['decision_freshness'] = (diagnosis.get('process', {}).get('freshness') or {}).get(symbol)
            symbols[symbol] = stats

        quotes = {symbol: self.contracts.quote_status(symbol, as_of) for symbol in SYMBOLS}
        process = {
            'code': (diagnosis.get('current_status') or {}).get('code', 'unknown'),
            'label': (diagnosis.get('current_status') or {}).get('label', '无法确认策略进程状态'),
            'sampled_at_ms': (diagnosis.get('process') or {}).get('sampled_at', as_of),
            'coverage_60m': (diagnosis.get('window') or {}).get('coverage'),
        }
        oldest = min((r['expires_at'] for r in overdue), default=None)
        return {
            'as_of_ms': as_of, 'as_of_beijing': beijing(as_of),
            'utc_day_start_ms': day_start, 'utc_day': datetime.fromtimestamp(
                day_start / 1000, timezone.utc).strftime('%Y-%m-%d'),
            'process': process, 'quotes': quotes, 'symbols': symbols,
            'unattributed_failed_attempts': sum(e['symbol'] not in SYMBOLS for e in errors),
            'settlement': {
                'overdue_count': len(overdue),
                'oldest_delay_ms': as_of - oldest if oldest is not None else None,
                'manual_count': sum(r['strategy_id'] is None for r in overdue),
                'strategy_count': sum(r['strategy_id'] is not None for r in overdue),
                'overdue_principal': str(sum((Decimal(r['amount']) for r in overdue), Decimal('0')).quantize(Decimal('0.01'))),
            },
            'account': {k: str(v.quantize(Decimal('0.01'))) for k, v in account.items()},
        }

    def decisions(self, *, symbol=None, result=None, from_ms=None, to_ms=None,
                  page=1, page_size=50):
        if result is not None and result not in ('hold', 'opened', 'blocked', 'directional'):
            raise ValueError('result 无效')
        if from_ms is not None and to_ms is not None and from_ms >= to_ms:
            raise ValueError('时间范围无效，from_ms 必须小于 to_ms')
        conditions = ["strategy_id='event_direction'"]
        params = []
        if symbol is not None:
            conditions.append('symbol=?')
            params.append(symbol)
        if result == 'directional':
            conditions.append("result IN ('opened','blocked')")
        elif result is not None:
            conditions.append('result=?')
            params.append(result)
        if from_ms is not None:
            conditions.append('decided_at_ms>=?')
            params.append(int(from_ms))
        if to_ms is not None:
            conditions.append('decided_at_ms<?')
            params.append(int(to_ms))
        where = ' WHERE ' + ' AND '.join(conditions)
        with self.contracts._db() as db:
            db.execute('BEGIN')
            total = db.execute(f'SELECT COUNT(*) FROM event_strategy_decisions{where}', params).fetchone()[0]
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            rows = [dict(r) for r in db.execute(
                f'''SELECT * FROM event_strategy_decisions{where}
                    ORDER BY decided_at_ms DESC,id DESC LIMIT ? OFFSET ?''',
                (*params, page_size, (page - 1) * page_size))]
        return {
            'decisions': [{
                'id': r['id'], 'symbol': r['symbol'], 'direction': r['direction'],
                'result': r['result'], 'reason_code': r['reason_code'],
                'reason': REASON_LABELS.get(r['reason_code'], r['reason_code']),
                'decided_at_ms': r['decided_at_ms'], 'decided_beijing': beijing(r['decided_at_ms']),
                'candle_open_ms': r['candle_open_ms'], 'contract_id': r['contract_id'],
                'probability': r['probability'],
            } for r in rows],
            'pagination': {'page': page, 'pages': pages, 'matches': total},
        }
