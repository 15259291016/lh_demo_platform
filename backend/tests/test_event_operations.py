import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_contracts import EventContracts, MarketUnavailable  # noqa: E402
from event_operations import EventOperations, utc_day_start  # noqa: E402
from event_risk import EventRisk  # noqa: E402


class EventOperationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.contracts = EventContracts(self.tmp.name)
        self.ops = EventOperations(self.contracts)
        self.now = 1_800_000_000_000
        self.day = utc_day_start(self.now)

    def quote(self, price='100'):
        return {'price': price, 'time': self.now}

    def test_quote_health_is_readonly_and_keeps_last_success(self):
        now = self.now

        class Good:
            def futures_recent_trades(self, **kwargs):
                return [{'price': '100', 'time': now}]

        class Down:
            def futures_recent_trades(self, **kwargs):
                raise requests.exceptions.ReadTimeout('timeout')

        with patch.object(self.contracts, '_client', return_value=Good()):
            self.contracts.quote('BTCUSDT')
        with patch.object(self.contracts, '_client', return_value=Down()):
            with self.assertRaises(MarketUnavailable):
                self.contracts.quote('BTCUSDT')
        status = self.contracts.quote_status('BTCUSDT', self.now)
        self.assertEqual(status['status'], 'unavailable')
        self.assertEqual(status['last_price'], '100')
        self.assertEqual(status['failure_code'], 'ReadTimeout')
        self.assertIsNone(self.contracts.quote_status('ETHUSDT', self.now)['last_price'])
        self.assertEqual(self.contracts.quote_status('ETHUSDT', self.now)['status'], 'unknown')

    def test_settlement_failure_backoff_and_list_is_readonly(self):
        with patch.object(self.contracts, 'quote', return_value=self.quote()), \
             patch('event_contracts.time.time', return_value=self.now / 1000):
            order = self.contracts.open('BTCUSDT', 'UP', 10)
        expiry = self.now + 600000

        class Down:
            def futures_aggregate_trades(self, **kwargs):
                raise requests.exceptions.ReadTimeout('timeout')

        with patch.object(self.contracts, '_client', return_value=Down()):
            self.assertEqual(self.contracts.settle_due(as_of=expiry), [order['id']])
        with patch.object(self.contracts, 'settle_due', side_effect=AssertionError('query must not settle')), \
             patch('event_contracts.time.time', return_value=expiry / 1000):
            snapshot = self.contracts.list()
        row = snapshot['contracts'][0]
        self.assertEqual(row['status'], 'open')
        self.assertEqual(row['failure_count'], 1)
        self.assertEqual(row['next_attempt_at_ms'], expiry + 15000)
        self.assertEqual(snapshot['settlement_errors'], [order['id']])
        self.assertEqual(snapshot['account']['reserved'], Decimal('10.00'))

    def test_operations_summarize_utc_day_and_shared_ledger(self):
        with self.contracts._db() as db:
            db.executemany("""INSERT INTO event_strategy_decisions
                (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result)
                VALUES ('event_direction','BTCUSDT',?,?,'UP',?)""",
                           [(self.day + i, self.day + i + 1, result)
                            for i, result in enumerate(('hold', 'hold', 'opened', 'blocked', 'blocked'))])
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,
                status,profit,settlement_at,strategy_id,price_source)
                VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'win','8.00',?,'event_direction','usdm_futures')""",
                       (self.day, self.day + 600000, self.day + 700000))
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,
                status,price_source)
                VALUES ('ETHUSDT','DOWN','10','0.8','100',?,?,'open','usdm_futures')""",
                       (self.day, self.day - 1000))
            db.execute("INSERT INTO event_strategy_errors(at_ms,symbol,stage,error_class) VALUES (?,?,'signal','Timeout')",
                       (self.day + 2, 'BTCUSDT'))
        snap = self.ops.snapshot(as_of=self.day + 800000)
        btc = snap['symbols']['BTCUSDT']
        self.assertEqual((btc['hold'], btc['directional'], btc['opened'], btc['blocked']), (2, 3, 1, 2))
        self.assertEqual((btc['settled'], btc['realized_pnl'], btc['failed_attempts']), (1, '8.00', 1))
        self.assertEqual(snap['settlement']['manual_count'], 1)
        self.assertEqual(snap['settlement']['strategy_count'], 0)
        self.assertEqual(snap['account']['reserved'], '10.00')

    def test_decision_filters_and_ordering(self):
        with self.contracts._db() as db:
            db.executemany("""INSERT INTO event_strategy_decisions
                (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,reason_code)
                VALUES ('event_direction',?,?,?,'UP',?,?)""",
                           [('BTCUSDT', 1, self.day + 10, 'blocked', 'daily_loss_limit'),
                            ('BTCUSDT', 2, self.day + 10, 'opened', None),
                            ('ETHUSDT', 3, self.day + 20, 'hold', None)])
        directional = self.ops.decisions(result='directional', from_ms=self.day, to_ms=self.day + 100)
        self.assertEqual(directional['pagination']['matches'], 2)
        self.assertEqual([r['id'] for r in directional['decisions']], [2, 1])
        self.assertEqual(self.ops.decisions(result='hold', from_ms=self.day, to_ms=self.day + 100)['pagination']['matches'], 1)
        with self.assertRaises(ValueError):
            self.ops.decisions(result='bogus')

    def test_sampling_boundary_is_left_closed_right_open(self):
        """卡片与明细统一 [UTC 日起点, as_of)：等于采样时刻不计，早 1ms 计入，跨日不串日。"""
        def seed(at_ms):
            with self.contracts._db() as db:
                db.execute("""INSERT INTO event_strategy_decisions
                    (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result)
                    VALUES ('event_direction','BTCUSDT',?,?,'UP','hold')""", (at_ms - 60000, at_ms))

        as_of = self.day + 3_600_000
        seed(as_of)
        self.assertEqual(self.ops.snapshot(as_of=as_of)['symbols']['BTCUSDT']['hold'], 0)
        self.assertEqual(self.ops.decisions(result='hold', from_ms=self.day, to_ms=as_of)['pagination']['matches'], 0)

        seed(as_of - 1)
        self.assertEqual(self.ops.snapshot(as_of=as_of)['symbols']['BTCUSDT']['hold'], 1)
        self.assertEqual(self.ops.decisions(result='hold', from_ms=self.day, to_ms=as_of)['pagination']['matches'], 1)

        seed(self.day - 2)
        prev_end = self.day - 1
        self.assertEqual(self.ops.snapshot(as_of=prev_end)['symbols']['BTCUSDT']['hold'], 1)
        self.assertEqual(self.ops.snapshot(as_of=as_of)['symbols']['BTCUSDT']['hold'], 1)  # 仍是早 1ms 那条
        self.assertEqual(self.ops.decisions(result='hold', from_ms=self.day, to_ms=as_of)['pagination']['matches'], 1)

    def test_settlement_drilldown_source_and_overdue_window(self):
        """策略结算下钻只取策略单；待结算下钻不受今日开仓时间窗约束。"""
        with self.contracts._db() as db:
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,profit,settlement_at,strategy_id,price_source)
                VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'win','8.00',?,'event_direction','usdm_futures')""",
                       (self.day + 60000, self.day + 360000, self.day + 600000))
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,profit,settlement_at,price_source)
                VALUES ('BTCUSDT','DOWN','10','0.8','100',?,?,'loss','-10.00',?,'usdm_futures')""",
                       (self.day + 120000, self.day + 420000, self.day + 620000))
            db.execute("""INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,price_source)
                VALUES ('ETHUSDT','DOWN','10','0.8','100',?,?,'open','usdm_futures')""",
                       (self.day - 600000, self.day - 1000))
        as_of = self.day + 660000
        snap = self.ops.snapshot(as_of=as_of)
        with patch('event_contracts.time.time', return_value=as_of / 1000):
            strategy = self.contracts.list(source='strategy', time_field='settled',
                                           from_ms=self.day, to_ms=as_of)
            all_rows = self.contracts.list(source='all', time_field='settled',
                                           from_ms=self.day, to_ms=as_of)
            overdue = self.contracts.list(overdue_only=True)
            inherited = self.contracts.list(overdue_only=True, from_ms=self.day, to_ms=as_of)
        self.assertEqual(snap['symbols']['BTCUSDT']['settled'], 1)
        self.assertEqual(strategy['pagination']['matches'], 1)
        self.assertEqual(all_rows['pagination']['matches'], 2)
        self.assertEqual(snap['settlement']['overdue_count'], 1)
        self.assertEqual(overdue['pagination']['matches'], 1)
        self.assertEqual(inherited['pagination']['matches'], 0)

    def test_configure_and_resume_audit(self):
        risk = EventRisk(self.contracts)
        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        cfg = risk.status()['config'] | {'daily_loss_limit': '50.00'}
        with patch('event_risk.time.time', return_value=self.now / 1000):
            saved = risk.configure(cfg)
            self.assertEqual(saved['paused'], 'consecutive_losses')
            resumed = risk.resume()
        self.assertIsNone(resumed['paused'])
        events = [(e['action'], e['result']) for e in risk.audit()['events']]
        self.assertIn(('configure', 'saved'), events)
        self.assertIn(('resume', 'resumed'), events)


if __name__ == '__main__':
    unittest.main()
