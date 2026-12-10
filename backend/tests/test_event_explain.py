"""AI 解读 v1.1 验收：只读工具集、三段解析、错误契约、引用校验、并发锁。"""
import ast
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import event_explain
from event_explain import (ExplainBusy, IncompleteExplain, ModelUnavailable, _validate,
                           build_registry, explain, explain_safe, fallback)


class ExplainTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            'snapshot_id': 's1', 'as_of_beijing': '2026-12-09 18:00:00',
            'process': {}, 'current_status': {'label': '可评估新信号', 'reasons': []},
            'latest_decisions': {}, 'last_block': None, 'window': {}, 'coverage': {},
            'evidence': [
                {'evidence_id': 'dec:1', 'kind': 'decision', 'at_ms': 1, 'fields': {}, 'target': None},
                {'evidence_id': 'risk:2', 'kind': 'risk', 'at_ms': 2, 'fields': {}, 'target': None},
            ],
        }

    def test_registry_is_readonly_and_has_no_write_tools(self):
        reg = build_registry(self.snapshot)
        self.assertEqual(set(reg.names()), {'get_snapshot', 'get_evidence', 'calculator', 'now'})
        self.assertTrue(all(not s.side_effect for s in reg._tools.values()))
        self.assertNotIn('error', ast.literal_eval(reg.call('get_evidence', {'evidence_id': 'dec:1'})))
        self.assertIn('error', ast.literal_eval(reg.call('get_evidence', {'evidence_id': 'dec:999'})))

    def test_validate_accepts_only_snapshot_ids(self):
        good = ('【发生了什么】连续亏损暂停。\n'
                '【依据是什么】dec:1: 看涨信号被拦截。\n'
                '【去哪里核对】订单 #12。')
        self.assertIsNone(_validate(good, self.snapshot))
        with self.assertRaises(IncompleteExplain):
            _validate(good.replace('dec:1', 'dec:999'), self.snapshot)
        with self.assertRaises(IncompleteExplain):
            _validate('【发生了什么】只有一段', self.snapshot)

    def test_empty_evidence_allows_empty_citation_without_model(self):
        # v1.1 §3.2：空证据快照允许空引用，只说明结构化状态与数据缺口。
        with patch.object(event_explain, 'OllamaLLM') as llm:
            out = explain({'snapshot_id': 'empty', 'evidence': [],
                           'current_status': {'label': '可评估新信号', 'reasons': []},
                           'last_block': None})
        self.assertTrue(out['degraded'])
        self.assertEqual(out['snapshot_id'], 'empty')
        self.assertEqual(out['evidence_ids'], [])
        self.assertIn('可评估新信号', out['summary'])
        self.assertIn('没有可引用证据', out['summary'])
        llm.assert_not_called()

    def test_model_failure_raises_model_unavailable(self):
        with patch.object(event_explain, 'OllamaLLM', side_effect=RuntimeError('ollama offline')):
            with self.assertRaises(ModelUnavailable):
                explain_safe(self.snapshot)

    def test_invalid_citation_raises_incomplete_explain(self):
        bad = ('【发生了什么】暂停。\n【依据是什么】dec:999: 编造。\n【去哪里核对】无。')
        fake_agent = type('A', (), {'run': lambda self, goal: bad})()
        with patch.object(event_explain, 'ReActAgent', return_value=fake_agent), \
             patch.object(event_explain, 'OllamaLLM'):
            with self.assertRaises(IncompleteExplain):
                explain(self.snapshot)

    def test_limit_claim_contradicting_status_is_rejected(self):
        """§3.2 金额/原因以系统证据为准：连亏暂停却说触及 100U 日亏限额 → 拒绝。"""
        snap = dict(self.snapshot)
        snap['current_status'] = {'label': '连续亏损暂停', 'code': 'risk_paused',
                                  'daily_pnl': '-30.00', 'daily_loss_limit': '100.00',
                                  'reasons': [{'code': 'consecutive_losses',
                                               'label': '连续亏损暂停', 'evidence_ids': []}]}
        bad = ('【发生了什么】当前已触及 100 U 日亏损限额而暂停。\n'
               '【依据是什么】risk:2: 触及 100 U 日亏损限额。\n'
               '【去哪里核对】查看风控区。')
        with self.assertRaises(IncompleteExplain):
            _validate(bad, snap)

    def test_daily_stop_loss_claim_contradicting_status_is_rejected(self):
        """§3.2：连亏暂停却说「由每日止损触发，累计亏损 30 U」——无「限额」二字
        但止损本身即日级阈值语义，仍须拒绝。"""
        snap = dict(self.snapshot)
        snap['current_status'] = {'label': '连续亏损暂停', 'code': 'risk_paused',
                                  'daily_pnl': '-30.00', 'daily_loss_limit': '100.00',
                                  'reasons': [{'code': 'consecutive_losses',
                                               'label': '连续亏损暂停', 'evidence_ids': []}]}
        bad = ('【发生了什么】本次暂停由每日止损触发，累计亏损为 30 U。\n'
               '【依据是什么】risk:2: 连亏三笔暂停快照。\n'
               '【去哪里核对】查看风控区。')
        with self.assertRaises(IncompleteExplain):
            _validate(bad, snap)

    def test_result_phrasing_with_daily_pnl_is_allowed(self):
        """§3.2 自查：「连亏造成当日亏损 30 U」是金额复述，不是触发断言，须放行。"""
        snap = dict(self.snapshot, current_status={
            'label': '连续亏损暂停', 'daily_pnl': '-30.00',
            'reasons': [{'code': 'consecutive_losses'}]})
        for text in ('连续亏损导致当日亏损 30 U。', '暂停并非由每日止损触发。'):
            good = (f'【发生了什么】{text}\n'
                    '【依据是什么】dec:1: 连亏 3 笔被拦截。\n'
                    '【去哪里核对】查看风控区。')
            self.assertIsNone(_validate(good, snap), text)

    def test_daily_limit_claim_requires_the_specific_reason_code(self):
        cases = {
            'daily_loss_limit': '本次暂停由每日止损触发。',
            'daily_profit_limit': '本次暂停由每日止盈触发。',
            'daily_risk_budget': '触发当日风险预算，BTC 信号被拦截。',
        }
        for actual_code in cases:
            snapshot = dict(self.snapshot, current_status={'reasons': [{'code': actual_code}]})
            for claimed_code, text in cases.items():
                with self.subTest(actual=actual_code, claimed=claimed_code):
                    answer = (f'【发生了什么】{text}\n'
                              '【依据是什么】risk:2: 风控证据。\n'
                              '【去哪里核对】查看风控区。')
                    if actual_code == claimed_code:
                        self.assertIsNone(_validate(answer, snapshot))
                    else:
                        with self.assertRaises(IncompleteExplain):
                            _validate(answer, snapshot)

    def test_negated_limit_statement_is_allowed(self):
        """「未触及限额」是否定陈述，不应被当成触发断言误伤。"""
        snap = dict(self.snapshot, current_status={
            'label': '连续亏损暂停', 'reasons': [{'code': 'consecutive_losses'}]})
        good = ('【发生了什么】连续亏损暂停，日亏损 30 U，未触及 100 U 限额。\n'
                '【依据是什么】dec:1: 连亏 3 笔被拦截。\n'
                '【去哪里核对】查看风控区。')
        self.assertIsNone(_validate(good, snap))

    def test_conflicting_position_and_amount_claims_are_rejected(self):
        """复验：转折后的持有断言、虚构未平仓订单、改写的笔数与金额都不能通过。"""
        snap = dict(self.snapshot, current_status={
            'label': '连续亏损暂停', 'daily_pnl': '-30.00',
            'reasons': [{'code': 'consecutive_losses'}]})
        snap['evidence'] = [
            {'evidence_id': 'risk:1', 'kind': 'risk',
             'fields': {'reason_code': 'consecutive_losses', 'contract_ids': [101, 102, 103]}},
            {'evidence_id': 'dec:2', 'kind': 'decision',
             'fields': {'symbol': 'ETHUSDT', 'direction': 'HOLD', 'result': 'hold'}},
        ]
        snap['latest_decisions'] = {'ETHUSDT': {'direction': 'HOLD', 'result': 'hold', 'contract': None}}
        for text in ('ETH 本轮没有开新仓但继续持有原仓位。',
                     'ETH 仍有未平仓订单。',
                     '实际连亏 5 笔、亏损 80 U。'):
            answer = (f'【发生了什么】{text}\n'
                      '【依据是什么】risk:1: 三笔连亏。\n'
                      '【去哪里核对】查看风控区。')
            with self.assertRaises(IncompleteExplain):
                _validate(answer, snap)
        good = ('【发生了什么】ETH 观望未开仓，连亏 3 笔、累计亏损 30 U。\n'
                '【依据是什么】risk:1: 三笔连亏。\n'
                '【去哪里核对】查看风控区。')
        self.assertIsNone(_validate(good, snap))

    def test_all_citation_lines_parsed_and_whole_answer_checked(self):
        """多行引用逐条解析、按顺序去重；三段任何一处的越界引用都要拦。"""
        good = ('【发生了什么】BTC 连亏拦截。\n'
                '【依据是什么】risk:2: 暂停快照。\norder:103: 亏损订单。\n'
                '【去哪里核对】risk:2: 查看风控区。')
        snap = dict(self.snapshot, evidence=[{'evidence_id': 'risk:2'},
                                             {'evidence_id': 'order:103'}])
        with patch.object(event_explain, 'OllamaLLM'), patch.object(
                event_explain, 'ReActAgent', return_value=type(
                    'A', (), {'run': lambda self, goal: good})()):
            out = explain(snap)
        self.assertEqual(out['evidence_ids'], ['risk:2', 'order:103'])
        bad = good.replace('【去哪里核对】risk:2: 查看风控区。', '【去哪里核对】order:999: 编造。')
        with self.assertRaises(IncompleteExplain):
            _validate(bad, snap)

    def test_streak_count_uses_current_pause_not_history_and_parses_cn_digits(self):
        """当前连亏 3 笔：中文「五笔」与历史 5 笔证据都不能改写当前笔数。"""
        snap = dict(self.snapshot)
        snap['current_status'] = {
            'label': '连续亏损暂停',
            'reasons': [{'code': 'consecutive_losses', 'label': '连续亏损暂停',
                         'evidence_ids': ['risk:9']}],
            'daily_pnl': '-30.00', 'daily_loss_limit': '100.00',
        }
        snap['evidence'] = [
            {'evidence_id': 'risk:9', 'kind': 'risk',
             'fields': {'reason_code': 'consecutive_losses', 'contract_ids': [1, 2, 3]}},
            {'evidence_id': 'risk:1', 'kind': 'risk',
             'fields': {'reason_code': 'consecutive_losses',
                        'contract_ids': [11, 12, 13, 14, 15]}},  # 历史 5 笔
        ]
        # 正确笔数（阿拉伯与中文）放行。
        for text in ('连亏 3 笔暂停。', '连续亏损三笔暂停。'):
            good = (f'【发生了什么】{text}\n'
                    '【依据是什么】risk:9: 当前暂停。\n【去哪里核对】查看风控区。')
            self.assertIsNone(_validate(good, snap), text)
        # 错误笔数（阿拉伯「5」、中文「五」）必须拦截。
        for text in ('连亏 5 笔暂停。', '连续亏损五笔暂停。'):
            bad = (f'【发生了什么】{text}\n'
                   '【依据是什么】risk:9: 当前暂停。\n【去哪里核对】查看风控区。')
            with self.assertRaises(IncompleteExplain, msg=text):
                _validate(bad, snap)

    def test_streak_count_limit_is_not_a_daily_limit_claim(self):
        """「连亏次数达到上限」是策略计数阈值，不是日限额；正确解读须放行。"""
        snap = dict(self.snapshot, current_status={
            'label': '连续亏损暂停',
            'reasons': [{'code': 'consecutive_losses'}, {'code': 'settlement_pending'}]})
        for text in ('连续亏损次数达到上限，策略因此暂停。',
                     '连亏 3 笔达到上限，策略暂停。',
                     '连续亏损次数已达阈值。'):
            good = (f'【发生了什么】{text}\n'
                    '【依据是什么】risk:2: 连亏三笔暂停。\n'
                    '【去哪里核对】查看风控区。')
            self.assertIsNone(_validate(good, snap), text)
        # 同一快照下真正的日限额误报仍须拒绝，豁免没有放宽日级语义。
        bad = ('【发生了什么】当前触及 100 U 日亏损限额而暂停。\n'
               '【依据是什么】risk:2: 连亏三笔暂停。\n'
               '【去哪里核对】查看风控区。')
        with self.assertRaises(IncompleteExplain):
            _validate(bad, snap)

    def test_hold_decision_must_not_be_described_as_holding_position(self):
        """ETH 的 HOLD 是观望且无未平仓订单，不得解读成持有/持仓。"""
        snap = dict(self.snapshot, current_status={'label': '可评估新信号', 'reasons': []})
        snap['latest_decisions'] = {
            'ETHUSDT': {'direction': 'HOLD', 'result': 'hold', 'contract': None},
            'BTCUSDT': {'direction': 'UP', 'result': 'opened', 'contract': {'id': 101}},
        }
        for text in ('ETH 的 HOLD 表示保持持有，可继续持仓。',
                     '以太坊目前持有仓位。'):
            bad = (f'【发生了什么】{text}\n'
                   '【依据是什么】dec:1: 观望决策。\n'
                   '【去哪里核对】查看订单列表。')
            with self.assertRaises(IncompleteExplain):
                _validate(bad, snap)
        for text in ('ETH 本轮观望，未开仓。',
                     'ETH 不建议持有仓位，保持观望。',
                     'BTC 当前有持仓订单 101。'):
            good = (f'【发生了什么】{text}\n'
                    '【依据是什么】dec:1: 观望决策。\n'
                    '【去哪里核对】查看订单列表。')
            self.assertIsNone(_validate(good, snap), text)

    def test_busy_when_another_explain_running(self):
        with patch.object(event_explain, 'EXPLAIN_LOCK') as lock:
            lock.acquire.return_value = False
            with self.assertRaises(ExplainBusy):
                explain(self.snapshot)

    def test_fallback_mentions_last_block_and_snapshot_id(self):
        snap = {'snapshot_id': 's9',
                'current_status': {'label': '连续亏损暂停', 'reasons': [{'label': '连续亏损暂停'}]},
                'last_block': {'symbol': 'BTCUSDT', 'reason': '连续亏损暂停',
                               'decided_beijing': '2026-12-09 18:00:00'}}
        out = fallback(snap)
        self.assertEqual(out['snapshot_id'], 's9')
        self.assertIn('BTCUSDT', out['summary'])
        self.assertIn('18:00:00', out['summary'])

    def test_explain_returns_snapshot_id_and_parses_sections(self):
        answer = ('【发生了什么】当前连续亏损暂停。\n'
                  '【依据是什么】dec:1: 看涨信号被连续亏损拦截；risk:2: 暂停快照。\n'
                  '【去哪里核对】查看风控区暂停原因。')
        fake_agent = type('A', (), {'run': lambda self, goal: answer})()
        with patch.object(event_explain, 'ReActAgent', return_value=fake_agent), \
             patch.object(event_explain, 'OllamaLLM'):
            out = explain(self.snapshot)
        self.assertEqual(out['snapshot_id'], 's1')
        self.assertEqual(out['evidence_ids'], ['dec:1', 'risk:2'])
        self.assertIn('连续亏损', out['summary'])
        self.assertIn('风控', out['next_step'])


if __name__ == '__main__':
    unittest.main()
