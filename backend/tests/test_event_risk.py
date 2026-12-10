import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_contracts import EventContracts
from event_risk import EventRisk


class EventRiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.contracts = EventContracts(self.tmp.name)
        self.risk = EventRisk(self.contracts)
        self.now = 1_800_000_000_000
        self.candle = (self.now // 60000 - 1) * 60000

    def open(self, symbol, candle=None):
        with patch('event_risk.time.time', return_value=self.now / 1000), patch.object(self.contracts, 'quote', return_value={'price':'100','time':self.now}):
            return self.risk.open_signal(symbol, 'UP', self.candle if candle is None else candle)

    def test_deduplication_open_position_and_pending_settlement(self):
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        self.assertEqual(self.open('BTCUSDT')['reason'], 'duplicate_signal')
        self.assertEqual(self.open('BTCUSDT', self.candle - 60000)['reason'], 'open_position')
        with self.contracts._db() as db:
            db.execute('UPDATE contracts SET expires_at=?', (self.now - 1,))
        self.assertEqual(self.open('ETHUSDT')['reason'], 'settlement_pending')

    def test_risk_budget_and_resume_does_not_bypass_daily_loss(self):
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        self.assertEqual(self.open('ETHUSDT')['status'], 'opened')
        with self.contracts._db() as db:
            db.execute("UPDATE contracts SET status='loss', profit='-20', settlement_at=?, settled_recorded_at=?", (self.now, self.now))
        self.assertEqual(self.open('BTCUSDT', self.candle - 60000)['reason'], 'daily_loss_limit')
        self.risk.resume()
        self.assertEqual(self.open('ETHUSDT', self.candle - 60000)['reason'], 'daily_loss_limit')

    def test_consecutive_loss_pause_and_manual_resume(self):
        self.risk.configure({'btc_amount': '1', 'eth_amount': '1', 'daily_loss_limit': '30', 'consecutive_losses': 1})
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        with self.contracts._db() as db:
            db.execute("UPDATE contracts SET status='loss', profit='-1', settlement_at=?, settled_recorded_at=?, expires_at=?", (self.now - 1, self.now - 1, self.now - 1))
        self.assertEqual(self.open('ETHUSDT')['reason'], 'consecutive_losses')
        with patch('event_risk.time.time', return_value=self.now / 1000):
            self.risk.resume()
        # 同一根 candle 已被 blocked 决策占用，重放必须幂等跳过；新 candle 才允许开仓。
        self.assertEqual(self.open('ETHUSDT')['reason'], 'duplicate_decision')
        self.assertEqual(self.open('ETHUSDT', self.candle - 60000)['status'], 'opened')

    def test_daily_profit_limit_counts_only_todays_strategy_settlements(self):
        self.risk.configure({'daily_profit_limit': '100', 'daily_loss_limit': '100'})
        with self.contracts._db() as db:
            db.executemany(
                """INSERT INTO contracts
                   (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,profit,settlement_at,strategy_id)
                   VALUES ('BTCUSDT','UP','125','0.8','100',0,600000,'win',?,?,?)""",
                [('100.00', self.now - 86_400_000, 'event_direction'),
                 ('100.00', self.now, None), ('99.99', self.now, 'event_direction')],
            )
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        with self.contracts._db() as db:
            db.execute("UPDATE contracts SET profit='100.00' WHERE profit='99.99'")
        self.assertEqual(self.open('ETHUSDT')['reason'], 'daily_profit_limit')
        with patch('event_risk.time.time', return_value=self.now / 1000):
            self.assertEqual(self.risk.resume()['resume_blocked'], 'daily_profit_limit')
        # 同一根 K 线已有最终决策，重放会被幂等拦截；用下一根 K 线验证限额仍生效。
        self.assertEqual(self.open('ETHUSDT', self.candle - 60000)['reason'], 'daily_profit_limit')

    def test_confirm_new_limits_and_resume_preserves_daily_accounting(self):
        config = self.risk.status()['config']
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        with self.contracts._db() as db:
            db.execute("""UPDATE contracts SET status='loss', profit='-30.00',
                          settlement_at=?, expires_at=?""", (self.now - 1, self.now - 1))
        self.assertEqual(self.open('ETHUSDT')['reason'], 'daily_loss_limit')
        with patch('event_risk.time.time', return_value=self.now / 1000):
            blocked = self.risk.configure(config | {'daily_profit_limit': '100'}, resume=True)
            self.assertEqual(blocked['paused'], 'daily_loss_limit')
            self.assertEqual(blocked['resume_blocked'], 'daily_loss_limit')
            self.assertEqual(blocked['config']['daily_profit_limit'], '100')
            resumed = self.risk.configure(blocked['config'] | {'daily_loss_limit': '100'}, resume=True)
        self.assertIsNone(resumed['paused'])
        self.assertIsNone(resumed['resume_blocked'])
        self.assertEqual(resumed['streak_reset_at'], self.now)
        self.assertEqual(self.contracts.account()['realized_pnl'], Decimal('-30.00'))
        # ETH 那根 candle 已被 daily_loss_limit 拦截并留决策；新 candle 才验证恢复后可开仓。
        self.assertEqual(self.open('ETHUSDT')['reason'], 'duplicate_decision')
        self.assertEqual(self.open('ETHUSDT', self.candle - 60000)['status'], 'opened')

    def test_confirm_saves_config_without_resetting_pause_if_order_is_overdue(self):
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        with self.contracts._db() as db:
            db.execute('UPDATE contracts SET expires_at=?', (self.now - 1,))
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        config = self.risk.status()['config'] | {'daily_loss_limit': '100'}
        with patch('event_risk.time.time', return_value=self.now / 1000):
            result = self.risk.configure(config, resume=True)
        self.assertEqual(result['config']['daily_loss_limit'], '100')
        self.assertEqual(result['paused'], 'consecutive_losses')
        self.assertEqual(result['streak_reset_at'], 0)
        self.assertEqual(result['resume_blocked'], 'settlement_pending')

    def test_simultaneous_signals_only_open_one_order(self):
        with patch('event_risk.time.time', return_value=self.now / 1000), patch.object(self.contracts, 'quote', return_value={'price': '100', 'time': self.now}):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: self.risk.open_signal('BTCUSDT', 'UP', self.candle), range(8)))
        self.assertEqual(sum(result['status'] == 'opened' for result in results), 1)
        with self.contracts._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contracts WHERE strategy_id='event_direction'").fetchone()[0], 1)

    def test_manual_and_strategy_orders_share_balance_under_concurrency(self):
        def manual_order():
            try:
                self.contracts.open('BTCUSDT', 'UP', 10)
                return True
            except ValueError as exc:
                self.assertIn('可用余额不足', str(exc))
                return False

        with patch('event_risk.time.time', return_value=self.now / 1000), patch.object(
                self.contracts, 'quote', return_value={'price': '100', 'time': self.now}):
            self.contracts.open('ETHUSDT', 'UP', 490)
            with ThreadPoolExecutor(max_workers=2) as pool:
                manual = pool.submit(manual_order)
                strategy = pool.submit(self.risk.open_signal, 'BTCUSDT', 'UP', self.candle)
                self.assertNotEqual(manual.result(), strategy.result()['status'] == 'opened')
            self.assertEqual(self.risk.open_signal('ETHUSDT', 'UP', self.candle)['reason'], 'insufficient_balance')
        self.assertEqual(self.contracts.account()['available_balance'], Decimal('0'))

    def test_rejects_quote_expiring_while_waiting_for_lock(self):
        with patch('event_risk.time.time', side_effect=[self.now / 1000, (self.now + 3000) / 1000]), patch.object(self.contracts, 'quote', return_value={'price': '100', 'time': self.now}):
            with self.assertRaisesRegex(ValueError, 'after waiting'):
                self.risk.open_signal('BTCUSDT', 'UP', self.candle)

    def test_late_settlements_follow_expiry_order(self):
        self.risk.configure({'btc_amount':'1', 'eth_amount':'1', 'daily_loss_limit':'30', 'consecutive_losses':3})
        with self.contracts._db() as db:
            for idx, status in enumerate(('win', 'loss', 'loss', 'loss')):
                expiry = self.now - (4 - idx) * 1000
                db.execute("INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,status,profit,settlement_at,settled_recorded_at,strategy_id) VALUES ('BTCUSDT','UP','1','0.8','100',0,?,?,?,?,?, 'event_direction')", (expiry, status, '-1' if status == 'loss' else '0.8', expiry, self.now - idx))
        self.assertEqual(self.open('ETHUSDT')['reason'], 'consecutive_losses')

    def test_resume_rejects_overdue_unsettled(self):
        self.open('BTCUSDT')
        with self.contracts._db() as db:
            db.execute('UPDATE contracts SET expires_at=?', (self.now - 1,))
        with patch('event_risk.time.time', return_value=self.now / 1000):
            with self.assertRaisesRegex(ValueError, '未结算'):
                self.risk.resume()

    def test_risk_persists_across_recreation_and_limits_open_exposure(self):
        self.risk.configure({'btc_amount': '20', 'eth_amount': '20', 'daily_loss_limit': '30', 'consecutive_losses': 3})
        self.assertEqual(self.open('BTCUSDT')['status'], 'opened')
        self.contracts = EventContracts(self.tmp.name)
        self.risk = EventRisk(self.contracts)
        self.assertEqual(self.open('ETHUSDT')['reason'], 'daily_risk_budget')
        self.assertEqual(self.risk.status()['config']['btc_amount'], '20')


    def test_resume_blocked_event_survives_409(self):
        """复验：到期未结算导致恢复 409 时，审计事件不能随事务回滚。"""
        with self.contracts._db() as db:
            db.execute('''INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,strategy_id,signal_candle)
                VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'open','event_direction',?)''',
                       (self.now - 20 * 60000, self.now - 10 * 60000, self.now - 21 * 60000))
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        with patch('event_risk.time.time', return_value=self.now / 1000), self.assertRaises(ValueError):
            self.risk.resume()
        with self.contracts._db() as db:
            rows = db.execute('SELECT * FROM event_strategy_risk_events').fetchall()
        self.assertTrue(any(r['kind'] == 'resume_blocked' and r['reason'] == 'settlement_pending'
                            for r in rows))

    def test_replay_existing_order_while_paused_writes_no_blocked_decision(self):
        """复验：暂停期间重放旧账本已有订单的信号，不得补写 blocked 决策。"""
        with self.contracts._db() as db:
            db.execute('''INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,strategy_id,signal_candle)
                VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'loss','event_direction',?)''',
                       (self.now - 20 * 60000, self.now - 10 * 60000, self.candle))
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        out = self.open('BTCUSDT')
        self.assertEqual(out['status'], 'skipped')
        with self.contracts._db() as db:
            rows = db.execute('SELECT * FROM event_strategy_decisions').fetchall()
        self.assertEqual(rows, [])


if __name__ == '__main__':
    unittest.main()
