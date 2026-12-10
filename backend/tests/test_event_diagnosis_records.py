"""记录层验收：决策去重、订单关联、风控快照、异常与统计分母。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_contracts import EventContracts
from event_risk import EventRisk
from event_strategy import handle_signal


class DecisionRecordsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.contracts = EventContracts(self.tmp.name)
        self.risk = EventRisk(self.contracts)
        self.now = 1_800_000_000_000
        self.candle = (self.now // 60000 - 1) * 60000
        self.decision = {'candle_open': self.candle, 'direction': 'UP',
                         'up_probability_uncalibrated': 0.71,
                         'threshold_up': 0.6, 'threshold_down': 0.4}

    def open(self, symbol='BTCUSDT'):
        with patch('event_risk.time.time', return_value=self.now / 1000), patch.object(
                self.contracts, 'quote', return_value={'price': '100', 'time': self.now}):
            return self.risk.open_signal(symbol, 'UP', self.candle, self.decision)

    def rows(self, table):
        with self.contracts._db() as db:
            return [dict(r) for r in db.execute(f'SELECT * FROM {table} ORDER BY id')]

    def test_opened_decision_links_order_and_retry_is_idempotent(self):
        out = self.open()
        self.assertEqual(out['status'], 'opened')
        rows = self.rows('event_strategy_decisions')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['result'], 'opened')
        self.assertEqual(rows[0]['contract_id'], out['id'])
        self.assertEqual(rows[0]['probability'], '0.71')
        self.assertEqual(rows[0]['threshold_up'], '0.6')
        # 重试同根 K 线：账本不重复开仓，决策仍是一条且仍指向原订单。
        self.assertEqual(self.open()['reason'], 'duplicate_signal')
        rows = self.rows('event_strategy_decisions')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['contract_id'], out['id'])

    def test_resume_then_replay_blocked_candle_does_not_open_order(self):
        """风控暂停→真实恢复→重放已拦截 K 线：不得多开一单，也不得改写原决策关联。"""
        with self.contracts._db() as db:
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                          opened_at,expires_at,status,profit,settlement_at,settled_recorded_at,strategy_id,signal_candle)
                          VALUES ('BTCUSDT','UP','1','0.8','100',?,?,?,?,?,?,'event_direction',?)""",
                       (self.now - 600000, self.now - 1, 'loss', '-1', self.now - 1, self.now - 1,
                        self.candle - 60000))
        self.risk.configure({'btc_amount': '1', 'eth_amount': '1',
                             'daily_loss_limit': '30', 'consecutive_losses': 1})
        first = self.open()
        self.assertEqual(first['reason'], 'consecutive_losses')
        with self.contracts._db() as db:
            before = dict(db.execute(
                "SELECT * FROM event_strategy_decisions WHERE symbol='BTCUSDT'").fetchone())
        with patch('event_risk.time.time', return_value=self.now / 1000):
            resumed = self.risk.resume()
        self.assertIsNone(resumed['paused'])
        # 恢复后重放同一根已被拦截的 K 线。
        replay = self.open()
        self.assertEqual(replay['status'], 'skipped')
        self.assertEqual(replay['reason'], 'duplicate_decision')
        with self.contracts._db() as db:
            rows = db.execute("SELECT * FROM event_strategy_decisions WHERE symbol='BTCUSDT'").fetchall()
        self.assertEqual(len(rows), 1)
        after = dict(rows[0])
        self.assertEqual(after['result'], before['result'])
        self.assertEqual(after['decided_at_ms'], before['decided_at_ms'])
        self.assertEqual(after['contract_id'], before['contract_id'])
        # 账本仍只有那笔历史亏损单，没有新开仓。
        self.assertEqual(len(self.rows('contracts')), 1)

    def test_blocked_records_reason_and_pause_snapshot(self):
        with self.contracts._db() as db:
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                          opened_at,expires_at,status,profit,settlement_at,settled_recorded_at,strategy_id,signal_candle)
                          VALUES ('BTCUSDT','UP','1','0.8','100',?,?,?,?,?,?,'event_direction',?)""",
                       (self.now - 600000, self.now - 1, 'loss', '-1', self.now - 1, self.now - 1,
                        self.candle - 60000))
        self.risk.configure({'btc_amount': '1', 'eth_amount': '1',
                             'daily_loss_limit': '30', 'consecutive_losses': 1})
        out = self.open()
        self.assertEqual(out['reason'], 'consecutive_losses')
        rows = self.rows('event_strategy_decisions')
        self.assertEqual(rows[0]['result'], 'blocked')
        self.assertEqual(rows[0]['reason_code'], 'consecutive_losses')
        events = self.rows('event_strategy_risk_events')
        self.assertEqual(events[-1]['kind'], 'pause')
        self.assertEqual(events[-1]['source'], 'signal')
        self.assertIn('consecutive_losses', events[-1]['config_json'])

    def test_hold_is_a_decision_without_order(self):
        last = {}
        handle_signal(self.risk, 'BTCUSDT',
                      {**self.decision, 'direction': 'HOLD'}, last)
        rows = self.rows('event_strategy_decisions')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['result'], 'hold')
        self.assertIsNone(rows[0]['contract_id'])
        self.assertEqual(self.rows('event_strategy_risk_events'), [])

    def test_error_is_recorded_separately_not_as_decision(self):
        self.risk.record_error('BTCUSDT', 'quote', TimeoutError('futures_klines timeout'))
        errors = self.rows('event_strategy_errors')
        self.assertEqual(errors[0]['stage'], 'quote')
        self.assertEqual(errors[0]['error_class'], 'TimeoutError')
        self.assertEqual(self.rows('event_strategy_decisions'), [])

    def test_migration_idempotent_on_existing_ledger(self):
        # 重复构造即重放迁移；旧账本的记录不能被破坏。
        self.open()
        EventContracts(self.tmp.name)
        EventRisk(self.contracts)
        self.assertEqual(len(self.rows('event_strategy_decisions')), 1)
        self.assertEqual(len(self.rows('contracts')), 1)


if __name__ == '__main__':
    unittest.main()
