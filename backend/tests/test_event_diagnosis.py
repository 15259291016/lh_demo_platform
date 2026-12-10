"""系统诊断 v1.1 验收：七状态、逐标的新鲜度、window 字段、coverage 区间、证据、只读性。"""
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_contracts import EventContracts
from event_diagnosis import EventDiagnosis, SnapshotCache, beijing
from event_risk import EventRisk


class FakeProcessManager:
    def __init__(self, **status):
        self.status = {'running': True, 'identity_unknown': False,
                       'last_log_at': None, 'last_signal_at': None, 'stale': False}
        self.status.update(status)
        self.calls = []

    def list_status(self, persist=True):
        self.calls.append(persist)
        return {'event_direction': self.status}


class DiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.contracts = EventContracts(self.tmp.name)
        self.risk = EventRisk(self.contracts)
        self.pm = FakeProcessManager()
        self.diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm)
        self.now = 1_800_000_000_000

    def seed(self, symbol, result, code, minutes_ago, direction='UP', decided=None):
        at = decided if decided is not None else self.now - minutes_ago * 60000
        with self.contracts._db() as db:
            db.execute('''INSERT INTO event_strategy_decisions
                (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,reason_code,probability)
                VALUES ('event_direction',?,?,?,?,?,?,?)''',
                       (symbol, at - 60000, at, direction, result, code, '0.66'))

    def snapshot_at(self, ts=None):
        with patch('event_diagnosis.time.time', return_value=(ts or self.now) / 1000):
            return self.diag.snapshot()

    def test_empty_ledger_is_no_decisions_with_none_coverage(self):
        s = self.snapshot_at()
        self.assertEqual(s['current_status']['code'], 'no_decisions')
        self.assertEqual(s['process']['freshness'], {'BTCUSDT': 'missing', 'ETHUSDT': 'missing'})
        self.assertEqual(s['window']['coverage']['status'], 'none')
        self.assertEqual(s['window']['coverage']['intervals'], [])
        self.assertEqual(s['coverage'], '详细决策记录从功能上线后开始')
        self.assertFalse(any(s['window']['symbols'][k]['directional'] for k in ('BTCUSDT', 'ETHUSDT')))
        self.assertEqual(self.pm.calls, [False])  # 诊断全程禁用 PID 回写

    def test_window_v11_fields_and_failed_attempts(self):
        # BTC：2 hold + 1 opened + 1 连续亏损拦截；ETH：1 拦截；另有一条超窗。
        self.seed('BTCUSDT', 'hold', None, 5)
        self.seed('BTCUSDT', 'hold', None, 10)
        self.seed('BTCUSDT', 'opened', None, 15)
        self.seed('BTCUSDT', 'blocked', 'consecutive_losses', 20)
        self.seed('ETHUSDT', 'blocked', 'daily_loss_limit', 25)
        self.seed('ETHUSDT', 'hold', None, 90)
        with patch('event_risk.time.time', return_value=(self.now - 6 * 60000) / 1000):
            self.risk.record_error('BTCUSDT', 'quote', RuntimeError('timeout'), self.now - 6 * 60000)
        with patch('event_risk.time.time', return_value=(self.now - 7 * 60000) / 1000):
            self.risk.record_error(None, 'signal', RuntimeError('boom'), self.now - 7 * 60000)
        s = self.snapshot_at()
        btc, eth = s['window']['symbols']['BTCUSDT'], s['window']['symbols']['ETHUSDT']
        self.assertEqual((btc['hold'], btc['directional'], btc['opened'], btc['blocked']), (2, 2, 1, 1))
        self.assertEqual(btc['blocked_by_reason'], {'consecutive_losses': 1})
        self.assertEqual(btc['directional'], btc['opened'] + btc['blocked'])
        self.assertEqual((eth['hold'], eth['directional']), (0, 1))
        self.assertEqual(btc['failed_attempts'], 1)
        self.assertEqual(s['window']['unattributed_failed_attempts'], 1)
        self.assertNotIn('signal', btc)
        self.assertNotIn('block_reasons', btc)
        self.assertEqual(s['last_block']['reason_code'], 'consecutive_losses')
        # 样本决策都在 5 分钟以上，超过 120s 阈值 → stale_data（七状态见另一用例）。
        self.assertEqual(s['current_status']['code'], 'stale_data')
        self.assertEqual(s['process']['freshness']['BTCUSDT'], 'stale')

    def test_seven_main_statuses_in_priority_order(self):
        # 3) 风控暂停：主状态 risk_paused，原因进 reasons，历史拦截进 last_block。
        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        self.seed('BTCUSDT', 'blocked', 'consecutive_losses', 1)
        s = self.snapshot_at()
        self.assertEqual(s['current_status']['code'], 'risk_paused')
        self.assertEqual(s['current_status']['reasons'][0]['code'], 'consecutive_losses')
        self.assertEqual(s['current_status']['label'], '风控暂停')

        # 1) 已确认停止；2) 身份未知优先于停止。
        self.pm.status = {'running': False, 'identity_unknown': False, 'last_log_at': None}
        self.assertEqual(self.snapshot_at()['current_status']['code'], 'stopped')
        self.pm.status = {'running': False, 'identity_unknown': True, 'last_log_at': None}
        self.assertEqual(self.snapshot_at()['current_status']['code'], 'unknown')
        self.pm.status = {'running': None, 'identity_unknown': False, 'last_log_at': None}
        self.assertEqual(self.snapshot_at()['current_status']['code'], 'unknown')
        self.pm.status = {'running': True, 'identity_unknown': False, 'last_log_at': None}

        # 6) 数据过期：至少一标的超 120s。
        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused=NULL")
        self.seed('ETHUSDT', 'opened', None, 5)
        far = self.snapshot_at(self.now + 300000)
        self.assertEqual(far['current_status']['code'], 'stale_data')
        self.assertEqual(far['process']['freshness'], {'BTCUSDT': 'stale', 'ETHUSDT': 'stale'})
        self.assertIsNotNone(far['process']['last_decided_at'])

        # 7) ready：两标的都在 120s 内。
        self.seed('BTCUSDT', 'hold', None, 1, decided=self.now + 300000 - 1000)
        self.seed('ETHUSDT', 'hold', None, 1, decided=self.now + 300000 - 1000)
        ready = self.snapshot_at(self.now + 300000)
        self.assertEqual(ready['current_status']['code'], 'ready')
        self.assertEqual(ready['process']['freshness'], {'BTCUSDT': 'fresh', 'ETHUSDT': 'fresh'})

    def test_settlement_pending_is_distinct_and_both_reasons_can_coexist(self):
        past = self.now - 20 * 60000
        with self.contracts._db() as db:
            db.execute('''INSERT INTO contracts
                (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,
                 price_source,strategy_id,status)
                VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'usdm_futures','event_direction','open')''',
                       (past - 600000, past))
        self.seed('BTCUSDT', 'opened', None, 1)
        s = self.snapshot_at()
        self.assertEqual(s['current_status']['code'], 'settlement_pending')
        self.assertEqual([r['code'] for r in s['current_status']['reasons']], ['settlement_pending'])
        self.assertTrue(any(e['kind'] == 'order' and e['target']['type'] == 'order'
                            for e in s['evidence']))

        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='daily_loss_limit'")
        both = self.snapshot_at()
        self.assertEqual(both['current_status']['code'], 'risk_paused')
        self.assertEqual([r['code'] for r in both['current_status']['reasons']],
                         ['daily_loss_limit', 'settlement_pending'])

    def test_coverage_intervals_and_status(self):
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 30 * 60000)
        self.seed('BTCUSDT', 'hold', None, 1)
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            s = diag.snapshot()
        cov = s['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertEqual([(i['from_ms'], i['to_ms']) for i in cov['intervals']],
                         [(self.now - 30 * 60000, self.now)])
        # 页面直接展示区间，必须带北京时分而不是把毫秒时间戳抛给用户。
        self.assertTrue(all(i.get('from_beijing') and i.get('to_beijing')
                            for i in cov['intervals']))

        full = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 70 * 60000)
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            c = full.snapshot()['window']['coverage']
        self.assertEqual(c['status'], 'complete')
        self.assertEqual([(i['from_ms'], i['to_ms']) for i in c['intervals']],
                         [(self.now - 60 * 60000, self.now)])

    def test_collection_failure_creates_gap_and_partial_coverage(self):
        """§2 rule6：行情采集连续失败要从可靠区间挖缺口，状态降 partial。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 60 * 60000)
        # BTC/ETH 每 30s 一轮连续失败 10 分钟，落在窗口 [now-20min, now-10min)。
        with self.contracts._db() as db:
            for i in range(20):
                for symbol in ('BTCUSDT', 'ETHUSDT'):
                    db.execute('''INSERT INTO event_strategy_errors
                        (at_ms,symbol,stage,error_class,candle_open_ms)
                        VALUES (?,?,?,?,?)''',
                               (self.now - 20 * 60000 + i * 30000, symbol, 'quote',
                                'ReadTimeout', self.now - 20 * 60000 + i * 30000))
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            cov = diag.snapshot()['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertEqual(len(cov['gaps']), 1)
        gap = cov['gaps'][0]
        self.assertEqual(gap['from_ms'], self.now - 20 * 60000)
        self.assertEqual(gap['to_ms'], self.now - 10 * 60000)  # 末失败点 +1 采样周期
        self.assertTrue(gap['from_beijing'] and gap['to_beijing'])
        # 可靠区间被挖成两段，缺口内不再算覆盖。
        self.assertEqual([(iv['from_ms'], iv['to_ms']) for iv in cov['intervals']],
                         [(self.now - 60 * 60000, gap['from_ms']),
                          (gap['to_ms'], self.now)])
        covered = sum(iv['to_ms'] - iv['from_ms'] for iv in cov['intervals'])
        self.assertEqual(covered + (gap['to_ms'] - gap['from_ms']), 60 * 60000)

    def test_serial_poll_timeouts_merge_into_one_gap(self):
        """真实轮询：BTC/ETH 串行各超时 8s + sleep 30s，10 分钟故障仍是一段缺口。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 60 * 60000)
        with self.contracts._db() as db:
            at = self.now - 20 * 60000
            while at < self.now - 10 * 60000:
                # 一轮内 BTC 超时 8s → ETH 超时 8s → sleep 30s。
                for offset, symbol in ((0, 'BTCUSDT'), (8000, 'ETHUSDT')):
                    db.execute('''INSERT INTO event_strategy_errors
                        (at_ms,symbol,stage,error_class,candle_open_ms)
                        VALUES (?,?,?,?,?)''',
                               (at + offset, symbol, 'signal', 'ReadTimeout', None))
                at += 8_000 + 8_000 + 30_000
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            cov = diag.snapshot()['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertEqual(len(cov['gaps']), 1, cov['gaps'])  # 不按标的/按轮切成多段
        self.assertEqual(len(cov['intervals']), 2)
        self.assertGreaterEqual(cov['gaps'][0]['to_ms'] - cov['gaps'][0]['from_ms'], 9 * 60000)

    def test_settlement_timeout_poll_merges_into_one_gap(self):
        """结算超时计入轮询节奏：每轮两笔结算 8s+8s + BTC/ETH 8s+8s + sleep 30s，
        故障期 10 轮仍是一段缺口，中间时段不再被误标为可靠覆盖。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 60 * 60000)
        round_ms = 8_000 + 8_000 + 8_000 + 8_000 + 30_000  # 62s/轮
        with self.contracts._db() as db:
            at = self.now - 20 * 60000
            rounds = 0
            while at < self.now - 10 * 60000:
                # 一轮内先两笔结算超时（settlement 阶段，不计缺口但计入间隔），
                # 再 BTC/ETH 行情超时（signal 阶段，形成缺口点）。
                for off in (0, 8_000):
                    db.execute('''INSERT INTO event_strategy_errors
                        (at_ms,symbol,stage,error_class,candle_open_ms)
                        VALUES (?,?,?,?,?)''',
                               (at + off, None, 'settlement', 'ReadTimeout', None))
                for offset, symbol in ((16_000, 'BTCUSDT'), (24_000, 'ETHUSDT')):
                    db.execute('''INSERT INTO event_strategy_errors
                        (at_ms,symbol,stage,error_class,candle_open_ms)
                        VALUES (?,?,?,?,?)''',
                               (at + offset, symbol, 'signal', 'ReadTimeout', None))
                at += round_ms
                rounds += 1
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            cov = diag.snapshot()['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertEqual(len(cov['gaps']), 1, cov['gaps'])  # 10 轮不切成 10 段
        self.assertGreaterEqual(cov['gaps'][0]['to_ms'] - cov['gaps'][0]['from_ms'],
                                9 * 60000)
        self.assertEqual(len(cov['intervals']), 2)  # 缺口前后各一段，中间无误标可靠

    def test_gap_crossing_window_start_is_kept(self):
        """故障从窗口开始前 15s 延续到窗口内 15s → 保留窗口内缺口，不报 complete。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 70 * 60000)
        with self.contracts._db() as db:
            for j in range(3):
                at = self.now - 60 * 60000 - 15_000 + j * 15_000
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms)
                    VALUES (?,?,?,?,?)''', (at, 'BTCUSDT', 'quote', 'ReadTimeout', None))
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            cov = diag.snapshot()['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertEqual(len(cov['gaps']), 1)
        self.assertEqual(cov['gaps'][0]['from_ms'], self.now - 60 * 60000)  # 裁剪到窗口左界
        self.assertGreater(cov['gaps'][0]['to_ms'], self.now - 60 * 60000)

    def test_collection_gap_survives_slow_rounds_and_restart_until_each_symbol_recovers(self):
        start = self.now - 40 * 60_000
        self.diag.reliable_from_ms = self.now - 60 * 60_000
        for i in range(10):
            for offset, symbol in ((0, 'BTCUSDT'), (8_000, 'ETHUSDT')):
                attempt = start + i * 78_000 + offset
                with patch('event_risk.time.time', return_value=(attempt + 8_000) / 1000):
                    self.risk.record_error(symbol, 'signal', TimeoutError(),
                                           collection_started_at_ms=attempt)

        def bounds(coverage):
            return [(item['from_ms'], item['to_ms']) for item in coverage['gaps']]

        window = self.snapshot_at()['window']
        self.assertEqual(bounds(window['coverage']), [(start, self.now)])
        self.assertEqual([window['symbols'][s]['failed_attempts'] for s in ('BTCUSDT', 'ETHUSDT')],
                         [10, 10])

        restarted = EventRisk(EventContracts(self.tmp.name))
        with patch('event_risk.time.time', return_value=(self.now + 12_000) / 1000):
            restarted.record_collection_success('BTCUSDT')
        self.assertEqual(bounds(self.snapshot_at(self.now + 15_000)['window']['coverage']),
                         [(start, self.now + 15_000)])
        with patch('event_risk.time.time', return_value=(self.now + 18_000) / 1000):
            restarted.record_collection_success('ETHUSDT')
        with patch('event_risk.time.time', return_value=(self.now + 35_000) / 1000):
            restarted.record_error('BTCUSDT', 'quote', TimeoutError(),
                                   collection_started_at_ms=self.now + 35_000)
        coverage = self.snapshot_at(self.now + 45_000)['window']['coverage']
        self.assertEqual(bounds(coverage), [(start, self.now + 18_000),
                                           (self.now + 35_000, self.now + 45_000)])
        self.assertEqual((coverage['intervals'][-1]['from_ms'], coverage['intervals'][-1]['to_ms']),
                         (self.now + 18_000, self.now + 35_000))

    def test_full_window_failure_is_partial_not_none(self):
        """自查：缺口吃掉整个可靠区间时是「整窗故障 partial」，不是「无从判断 none」。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 60 * 60000)
        with self.contracts._db() as db:
            for i in range(120):  # 30s 一条铺满 60min
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms)
                    VALUES (?,?,?,?,?)''',
                           (self.now - 60 * 60000 + i * 30000, 'BTCUSDT', 'signal',
                            'ReadTimeout', None))
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            cov = diag.snapshot()['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertEqual(cov['intervals'], [])
        self.assertTrue(cov['gaps'])

    def test_open_stage_failure_does_not_create_coverage_gap(self):
        """开仓阶段失败不影响「是否记录决策」，不挖覆盖缺口。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 60 * 60000)
        with self.contracts._db() as db:
            for i in range(5):
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms)
                    VALUES (?,?,?,?,?)''',
                           (self.now - 20 * 60000 + i * 60000, 'BTCUSDT', 'open', 'Timeout', None))
        with patch('event_diagnosis.time.time', return_value=self.now / 1000):
            cov = diag.snapshot()['window']['coverage']
        self.assertEqual(cov['status'], 'complete')
        self.assertEqual(cov['gaps'], [])

    def test_evidence_ids_unique_beijing_and_structured_fields(self):
        with self.contracts._db() as db:
            db.execute('''INSERT INTO event_strategy_risk_events
                (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
                VALUES (?,?,?,?,?,?,?)''',
                       (self.now - 60000, 'pause', 'signal', 'consecutive_losses',
                        '{"btc_amount":"10.00"}', '-30.00', '[101]'))
        self.seed('BTCUSDT', 'blocked', 'consecutive_losses', 1)
        s = self.snapshot_at()
        ids = [e['evidence_id'] for e in s['evidence']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(e['at_beijing'] for e in s['evidence']))
        dec = next(e for e in s['evidence'] if e['evidence_id'].startswith('dec:'))
        self.assertIn('reason_code', dec['fields'])
        self.assertIn('candle_open_ms', dec['fields'])
        risk = next(e for e in s['evidence'] if e['evidence_id'].startswith('risk:'))
        self.assertEqual(risk['fields']['action'], 'pause')
        self.assertEqual(risk['fields']['config'], {'btc_amount': '10.00'})
        self.assertEqual(risk['target'], {'type': 'risk_section'})
        self.assertEqual(beijing(0), '1970-01-01 08:00:00')

    def test_snapshot_cache_expiry_and_limit(self):
        cache = SnapshotCache(ttl=0.01, limit=2)
        base = {'snapshot_id': ''}
        for i in range(3):
            cache.put({**base, 'snapshot_id': f's{i}'})
        self.assertIsNone(cache.get('s0'))
        self.assertIsNotNone(cache.get('s2'))
        time.sleep(0.02)
        self.assertIsNone(cache.get('s2'))
        self.assertIsNone(cache.get(''))

    def test_snapshot_does_not_write_ledger(self):
        with self.contracts._db() as db:
            before = db.execute('SELECT COUNT(*) FROM contracts').fetchone()[0]
        self.snapshot_at()
        with self.contracts._db() as db:
            after = db.execute('SELECT COUNT(*) FROM contracts').fetchone()[0]
        self.assertEqual(before, after)

    def test_diagnosis_route_502_returns_fixed_message(self):
        """账本读取失败时 502 只回固定提示，不把内部异常文本抛给前端。"""
        import main
        from fastapi import HTTPException

        class Broken:
            def snapshot(self):
                raise sqlite3.OperationalError('database disk image is malformed at /secret/path.db')

        with patch.object(main, '_get_event_diagnosis', return_value=Broken()):
            try:
                main.event_contracts_diagnosis()
                self.fail('应抛出 HTTPException')
            except HTTPException as e:
                self.assertEqual(e.status_code, 502)
                self.assertEqual(e.detail, '事件合约诊断失败，请稍后重试')
                self.assertNotIn('malformed', e.detail)
                self.assertNotIn('/secret', e.detail)


    def test_stopped_keeps_pause_and_settlement_reasons_with_gap(self):
        """复验：stopped 压过风控主状态，但两项目前仍成立的原因都要列出，停机算缺口。"""
        self.seed('BTCUSDT', 'blocked', 'consecutive_losses', 5)
        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
            db.execute('''INSERT INTO event_strategy_risk_events
                (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
                VALUES (?,?,?,?,?,?,?)''',
                       (self.now - 4 * 60000, 'pause', 'signal', 'consecutive_losses', '{}', '-30.00', '[]'))
            db.execute('''INSERT INTO contracts(id,symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,strategy_id)
                VALUES (104,'BTCUSDT','UP','10','0.8','100',?,?,'open','event_direction')''',
                       (self.now - 20 * 60000, self.now - 10 * 60000))
        self.pm.status['running'] = False
        s = self.snapshot_at()
        self.assertEqual(s['current_status']['code'], 'stopped')
        self.assertEqual([r['code'] for r in s['current_status']['reasons']],
                         ['consecutive_losses', 'settlement_pending'])
        cov = s['window']['coverage']
        self.assertEqual(cov['status'], 'partial')
        self.assertTrue(cov['gaps'])
        self.assertEqual(cov['gaps'][-1]['to_ms'], s['window']['to_ms'])

    def test_sampled_at_is_request_time_not_decision_or_log_time(self):
        """复验：采样时刻是本次诊断请求时刻，决策时刻与日志时刻分别单列。"""
        self.seed('BTCUSDT', 'hold', None, 5)
        log_iso = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime((self.now - 2 * 3600_000) / 1000))
        self.pm.status['last_log_at'] = log_iso
        s = self.snapshot_at()
        self.assertEqual(s['process']['sampled_at'], self.now)
        self.assertEqual(s['process']['last_log_at'], log_iso)
        self.assertEqual(s['process']['last_decided_at'], self.now - 5 * 60000)

    def test_identity_unknown_does_not_deduct_stopped_gap(self):
        """复验：身份未知不等于确认停机，不能从最后采样扣掉尾段覆盖。"""
        diag = EventDiagnosis(self.contracts, self.tmp.name, process_manager=self.pm,
                              reliable_from_ms=self.now - 60 * 60000)
        self.seed('BTCUSDT', 'hold', None, 1)
        def snap():
            with patch('event_diagnosis.time.time', return_value=self.now / 1000):
                return diag.snapshot()
        # 确认停机：扣尾段缺口，partial。
        self.pm.status = {'running': False, 'identity_unknown': False,
                          'last_log_at': None, 'last_signal_at': None, 'stale': False}
        stopped = snap()
        self.assertEqual(stopped['current_status']['code'], 'stopped')
        self.assertEqual(stopped['window']['coverage']['status'], 'partial')
        self.assertTrue(stopped['window']['coverage']['gaps'])
        # 身份未知：主状态 unknown，覆盖不按停机扣，仍完整。
        self.pm.status = {'running': False, 'identity_unknown': True,
                          'last_log_at': None, 'last_signal_at': None, 'stale': False}
        unknown = snap()
        self.assertEqual(unknown['current_status']['code'], 'unknown')
        self.assertEqual(unknown['window']['coverage']['status'], 'complete')
        self.assertEqual(unknown['window']['coverage']['gaps'], [])

    def test_current_pause_references_only_latest_pause_evidence(self):
        """复验：历史同原因暂停已恢复，新暂停不能挂旧证据。"""
        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
            db.executemany('''INSERT INTO event_strategy_risk_events
                (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
                VALUES (?,?,?,?,?,?,?)''', [
                    (self.now - 50 * 60000, 'pause', 'signal', 'consecutive_losses', '{}', '-30.00', '[]'),
                    (self.now - 40 * 60000, 'resume', 'manual', None, '{}', '0', '[]'),
                    (self.now - 5 * 60000, 'pause', 'signal', 'consecutive_losses', '{}', '-30.00', '[]'),
                ])
        s = self.snapshot_at()
        codes = [r['code'] for r in s['current_status']['reasons']]
        self.assertIn('consecutive_losses', codes)
        reason = next(r for r in s['current_status']['reasons'] if r['code'] == 'consecutive_losses')
        self.assertEqual(len(reason['evidence_ids']), 1)
        self.assertNotIn('risk:1', reason['evidence_ids'])

    def test_current_pause_evidence_survives_many_newer_resume_blocked(self):
        """复验：大量较新的恢复受阻事件不能把当前暂停证据挤出，否则原因引用悬空。"""
        with self.contracts._db() as db:
            db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
            # 一条较旧的当前暂停证据（risk:1）。
            db.execute('''INSERT INTO event_strategy_risk_events
                (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
                VALUES (?,?,?,?,?,?,?)''',
                       (self.now - 30 * 60000, 'pause', 'signal', 'consecutive_losses',
                        '{"daily_loss_limit":"100"}', '-30.00', '[]'))
            # 22 条较新的恢复受阻事件，会把 pause 挤出按时间取的前 20 条。
            db.executemany('''INSERT INTO event_strategy_risk_events
                (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
                VALUES (?,?,?,?,?,?,?)''', [
                    (self.now - i * 60000, 'resume_blocked', 'manual', 'settlement_pending',
                     '{}', '-30.00', '[]') for i in range(1, 23)])
        s = self.snapshot_at()
        reason = next(r for r in s['current_status']['reasons']
                      if r['code'] == 'consecutive_losses')
        ids = {e['evidence_id'] for e in s['evidence']}
        self.assertIn('risk:1', ids)  # 当前暂停证据仍在
        for ref in reason['evidence_ids']:
            self.assertIn(ref, ids)  # 原因引用不悬空

    def test_evidence_bounded_and_current_risk_first(self):
        """复验：大量历史决策不进快照，当前风控证据排在最前。"""
        with self.contracts._db() as db:
            db.execute('''INSERT INTO event_strategy_risk_events
                (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
                VALUES (?,?,?,?,?,?,?)''',
                       (self.now - 60000, 'pause', 'signal', 'consecutive_losses', '{}', '-30.00', '[]'))
            db.executemany('''INSERT INTO event_strategy_decisions
                (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,reason_code)
                VALUES ('event_direction','BTCUSDT',?,?,'UP','hold',NULL)''',
                       [(self.now - 90 * 60000 - i * 60000, self.now - 90 * 60000 - i * 60000) for i in range(50)])
        self.seed('BTCUSDT', 'hold', None, 1)
        s = self.snapshot_at()
        kinds = [e['kind'] for e in s['evidence']]
        self.assertLessEqual(kinds.count('decision'), 61)
        self.assertEqual(kinds[0], 'risk')


if __name__ == '__main__':
    unittest.main()
