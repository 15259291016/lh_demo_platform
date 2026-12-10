"""事件合约诊断 v1.1 可复现验收（spec §6.1 固定脱敏样本，隔离账本）。

用法：
  conda env lh-demo-0.1 下  python backend/verify_event_diagnosis.py
  --no-ai 跳过 Ollama 调用，只跑系统诊断部分。

固定样本：采样 2026-12-09 07:00 UTC（北京 15:00），三笔连亏订单 101/102/103，
两条决策 301/302（BTC blocked / ETH hold），可靠记录从 06:30 UTC 起。
每个变体从原样本重新开始，退出码 0 表示全部通过。
"""
import argparse
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from event_contracts import EventContracts
from event_diagnosis import EventDiagnosis
from event_risk import EventRisk
from event_strategy import handle_signal

# 2026-12-09 07:00:00 UTC，n 分钟前用减法（spec §6.1 固定样本日期）。
NOW = 1_796_799_600_000
RELIABLE_FROM = NOW - 30 * 60_000  # 06:30 UTC
CANDLE = NOW - 120_000             # 06:58 UTC，上一根完整收盘 K 线


class FakeManager:
    def __init__(self, **status):
        self.status = {'running': True, 'identity_unknown': False, 'last_log_at': None}
        self.status.update(status)

    def list_status(self, persist=True):
        assert persist is False, '诊断必须禁用 PID 持久化'
        return {'event_direction': self.status}


def seed_sample(con, risk):
    """§6.1：三笔连亏订单 + 两条决策，由既有风控在 BTC 信号时暂停。"""
    risk.configure({'btc_amount': '10', 'eth_amount': '10', 'daily_loss_limit': '100',
                    'daily_profit_limit': '100', 'consecutive_losses': 3})
    with con._db() as db:
        for oid, symbol, minutes in [(101, 'BTCUSDT', 90), (102, 'ETHUSDT', 75), (103, 'BTCUSDT', 60)]:
            opened = NOW - minutes * 60_000 - 10 * 60_000
            settled = NOW - minutes * 60_000
            # signal_candle 必须逐单不同：表上 (strategy_id,symbol,signal_candle) 唯一。
            db.execute('''INSERT INTO contracts(id,symbol,direction,amount,payout_rate,entry_price,
                          opened_at,expires_at,status,profit,settlement_at,settled_recorded_at,strategy_id,signal_candle)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                       (oid, symbol, 'UP', '10', '0.8', '100', opened, settled,
                        'loss', '-10', settled, settled, 'event_direction', settled - 60000))
    # BTC：blocked（连亏 3 笔触发暂停）；ETH：HOLD。
    with patch('event_risk.time.time', return_value=NOW / 1000 - 50), patch.object(
            con, 'quote', return_value={'price': '100', 'time': NOW - 50_000}):
        risk.open_signal('BTCUSDT', 'UP', CANDLE - 60000,
                         {'candle_open': CANDLE - 60000, 'direction': 'UP',
                          'up_probability_uncalibrated': 0.71,
                          'threshold_up': 0.6, 'threshold_down': 0.4})
    with patch('event_risk.time.time', return_value=NOW / 1000 - 45):
        handle_signal(risk, 'ETHUSDT',
                      {'candle_open': CANDLE - 60000, 'direction': 'HOLD',
                       'up_probability_uncalibrated': 0.52,
                       'threshold_up': 0.6, 'threshold_down': 0.4}, {})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-ai', action='store_true')
    args = parser.parse_args()
    ok = True

    def check(name, cond, detail=''):
        nonlocal ok
        ok = ok and bool(cond)
        print(f'[{"PASS" if cond else "FAIL"}] {name}' + (f' — {detail}' if detail else ''))

    def new_case():
        tmp = tempfile.TemporaryDirectory()
        con = EventContracts(tmp.name)
        risk = EventRisk(con)
        fm = FakeManager()
        diag = EventDiagnosis(con, tmp.name, process_manager=fm, reliable_from_ms=RELIABLE_FROM)
        return tmp, con, risk, fm, diag

    def snap(diag, at_ms=NOW):
        with patch('event_diagnosis.time.time', return_value=at_ms / 1000):
            return diag.snapshot()

    # ── 1) 空账本 ──────────────────────────────────────────
    tmp, con, risk, fm, diag = new_case()
    empty = snap(diag)
    check('空账本无决策主状态', empty['current_status']['code'] == 'no_decisions',
          empty['current_status']['code'])
    # 空账本但已声明可靠起点 06:30：采集正常、窗口内无信号，应报 partial 覆盖而非 none。
    check('无信号时按可靠区间报告 partial 覆盖',
          empty['window']['coverage']['status'] == 'partial',
          str(empty['window']['coverage']['status']))
    check('空账本逐标 freshness=missing',
          all(v == 'missing' for v in empty['process']['freshness'].values()))
    # 区间区间带北京时分，页面不显示毫秒时间戳。
    iv = empty['window']['coverage']['intervals'][0]
    check('覆盖区间带北京时分', iv.get('from_beijing') and iv['from_beijing'] != str(iv['from_ms']),
          str(iv))
    tmp.cleanup()

    # ── 1b) 采集窗口完整覆盖 + 窗口内零决策 → complete ──
    tmp = tempfile.TemporaryDirectory()
    con0 = EventContracts(tmp.name)
    EventRisk(con0)  # 触发 event_strategy_state 等诊断依赖表的迁移
    diag_full = EventDiagnosis(con0, tmp.name, process_manager=FakeManager(),
                               reliable_from_ms=NOW - 70 * 60_000)  # 可靠起点早于窗口左界
    full = snap(diag_full)
    check('采集正常无信号 → complete 覆盖',
          full['window']['coverage']['status'] == 'complete',
          str(full['window']['coverage']))
    check('完整覆盖时零笔决策',
          all(v['directional'] == 0 and v['hold'] == 0
              for v in full['window']['symbols'].values()))
    tmp.cleanup()

    # ── 1c) 采集连续失败 → partial + 已知缺口（Spec §2 rule6 / §3.1）──
    tmp = tempfile.TemporaryDirectory()
    con0 = EventContracts(tmp.name)
    EventRisk(con0)  # 迁移诊断依赖表
    diag_gap = EventDiagnosis(con0, tmp.name, process_manager=FakeManager(),
                              reliable_from_ms=NOW - 70 * 60_000)  # 可靠起点早于窗口左界
    with con0._db() as db:
        # BTC/ETH 在窗口内每 30s 一轮连续失败 10 分钟：06:10~06:20 UTC。
        for i in range(20):
            for symbol in ('BTCUSDT', 'ETHUSDT'):
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms) VALUES (?,?,?,?,?)''',
                           (NOW - 50 * 60_000 + i * 30_000, symbol, 'quote',
                            'ReadTimeout', NOW - 50 * 60_000 + i * 30_000))
    gp = snap(diag_gap)
    gap_cov = gp['window']['coverage']
    check('采集失败后覆盖降 partial', gap_cov['status'] == 'partial', str(gap_cov['status']))
    check('标出连续故障缺口', len(gap_cov['gaps']) == 1, str(gap_cov['gaps']))
    check('缺口边界含末次采样周期',
          gap_cov['gaps'][0]['from_ms'] == NOW - 50 * 60_000 and
          gap_cov['gaps'][0]['to_ms'] == NOW - 40 * 60_000,
          str(gap_cov['gaps'][0]))
    check('缺口带北京时间', gap_cov['gaps'][0].get('from_beijing') and
          gap_cov['gaps'][0].get('to_beijing'))
    check('可靠区间被挖成两段',
          [(i['from_ms'], i['to_ms']) for i in gap_cov['intervals']] ==
          [(NOW - 60 * 60_000, NOW - 50 * 60_000), (NOW - 40 * 60_000, NOW)],
          str(gap_cov['intervals']))
    check('失败尝试按发生时间逐笔计数',
          gp['window']['symbols']['BTCUSDT']['failed_attempts'] == 20 and
          gp['window']['symbols']['ETHUSDT']['failed_attempts'] == 20,
          str({k: v['failed_attempts'] for k, v in gp['window']['symbols'].items()}))
    tmp.cleanup()

    # ── 1d) 真实轮询节奏：BTC/ETH 串行各超时 8s + sleep 30s ──
    tmp = tempfile.TemporaryDirectory()
    con0 = EventContracts(tmp.name)
    EventRisk(con0)
    diag_round = EventDiagnosis(con0, tmp.name, process_manager=FakeManager(),
                                reliable_from_ms=NOW - 70 * 60_000)
    with con0._db() as db:
        at = NOW - 50 * 60_000
        rounds = 0
        while at < NOW - 40 * 60_000:
            for offset, symbol in ((0, 'BTCUSDT'), (8_000, 'ETHUSDT')):
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms) VALUES (?,?,?,?,?)''',
                           (at + offset, symbol, 'signal', 'ReadTimeout', None))
            at += 8_000 + 8_000 + 30_000
            rounds += 1
    rc = snap(diag_round)['window']['coverage']
    check('串行超时不被切成多段', rc['status'] == 'partial' and len(rc['gaps']) == 1,
          f"gaps={len(rc['gaps'])} rounds={rounds}")
    check('串行超时覆盖连续 10 分钟',
          rc['gaps'][0]['to_ms'] - rc['gaps'][0]['from_ms'] >= 9 * 60_000,
          str(rc['gaps'][0]))
    tmp.cleanup()

    # ── 1d2) 结算超时计入轮询：两笔 settlement + 两笔行情 + sleep ──
    tmp = tempfile.TemporaryDirectory()
    con0 = EventContracts(tmp.name)
    EventRisk(con0)
    diag_settle = EventDiagnosis(con0, tmp.name, process_manager=FakeManager(),
                                 reliable_from_ms=NOW - 70 * 60_000)
    round_ms = 8_000 + 8_000 + 8_000 + 8_000 + 30_000  # 62s：两结算+两行情+sleep
    with con0._db() as db:
        at = NOW - 50 * 60_000
        rounds = 0
        while at < NOW - 40 * 60_000:
            for off in (0, 8_000):
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms) VALUES (?,?,?,?,?)''',
                           (at + off, None, 'settlement', 'ReadTimeout', None))
            for offset, symbol in ((16_000, 'BTCUSDT'), (24_000, 'ETHUSDT')):
                db.execute('''INSERT INTO event_strategy_errors
                    (at_ms,symbol,stage,error_class,candle_open_ms) VALUES (?,?,?,?,?)''',
                           (at + offset, symbol, 'signal', 'ReadTimeout', None))
            at += round_ms
            rounds += 1
    sc = snap(diag_settle)['window']['coverage']
    check('结算超时不把一段故障切成多段',
          sc['status'] == 'partial' and len(sc['gaps']) == 1,
          f"gaps={len(sc['gaps'])} rounds={rounds}")
    check('结算超时故障期连续覆盖',
          sc['gaps'][0]['to_ms'] - sc['gaps'][0]['from_ms'] >= 9 * 60_000 and
          len(sc['intervals']) == 2,
          f"gap={sc['gaps'][0]} intervals={len(sc['intervals'])}")
    tmp.cleanup()

    # ── 1d3) 自查：整窗故障 → partial（非 none） ──
    tmp = tempfile.TemporaryDirectory()
    con0 = EventContracts(tmp.name)
    EventRisk(con0)
    diag_full = EventDiagnosis(con0, tmp.name, process_manager=FakeManager(),
                               reliable_from_ms=NOW - 60 * 60_000)
    with con0._db() as db:
        for i in range(120):  # 30s 一条铺满窗口
            db.execute('''INSERT INTO event_strategy_errors
                (at_ms,symbol,stage,error_class,candle_open_ms) VALUES (?,?,?,?,?)''',
                       (NOW - 60 * 60_000 + i * 30_000, 'BTCUSDT', 'signal',
                        'ReadTimeout', None))
    fc = snap(diag_full)['window']['coverage']
    check('整窗故障报 partial 不报 none', fc['status'] == 'partial', fc['status'])
    check('整窗故障无可靠区间但有缺口',
          fc['intervals'] == [] and len(fc['gaps']) >= 1, str(fc))
    tmp.cleanup()

    # ── 1e) 跨窗口缺口：故障从窗口开始前 15s 延续到窗口内 ──
    tmp = tempfile.TemporaryDirectory()
    con0 = EventContracts(tmp.name)
    EventRisk(con0)
    diag_cross = EventDiagnosis(con0, tmp.name, process_manager=FakeManager(),
                                reliable_from_ms=NOW - 70 * 60_000)
    with con0._db() as db:
        for j in range(3):
            at = NOW - 60 * 60_000 - 15_000 + j * 15_000
            db.execute('''INSERT INTO event_strategy_errors
                (at_ms,symbol,stage,error_class,candle_open_ms) VALUES (?,?,?,?,?)''',
                       (at, 'BTCUSDT', 'quote', 'ReadTimeout', None))
    cross = snap(diag_cross)['window']['coverage']
    check('跨窗口故障不报 complete', cross['status'] == 'partial', str(cross))
    check('保留窗口内缺口且裁剪到左界',
          len(cross['gaps']) == 1 and cross['gaps'][0]['from_ms'] == NOW - 60 * 60_000 and
          cross['gaps'][0]['to_ms'] > NOW - 60 * 60_000,
          str(cross['gaps']))
    tmp.cleanup()

    # ── 1f) 复验：停机原因/缺口、采样时间、当前暂停证据、证据聚合 ──
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    with con._db() as db:
        db.execute("UPDATE event_strategy_state SET paused='consecutive_losses'")
        db.execute('''INSERT INTO contracts(id,symbol,direction,amount,payout_rate,entry_price,
            opened_at,expires_at,status,strategy_id,signal_candle)
            VALUES (105,'BTCUSDT','UP','10','0.8','100',?,?,'open','event_direction',?)''',
                   (NOW - 20 * 60_000, NOW - 10 * 60_000, NOW - 21 * 60_000))
        db.executemany('''INSERT INTO event_strategy_decisions
            (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,result,reason_code)
            VALUES ('event_direction','BTCUSDT',?,?,'UP','hold',NULL)''',
                       [(NOW - 90 * 60_000 - i * 60_000, NOW - 90 * 60_000 - i * 60_000)
                        for i in range(120)])
    log_iso = datetime.fromtimestamp((NOW - 2 * 3600_000) / 1000, timezone.utc).isoformat()
    fm.status = {'running': False, 'identity_unknown': False, 'last_log_at': log_iso}
    stopped = snap(diag)
    codes = [r['code'] for r in stopped['current_status']['reasons']]
    check('停机主状态但保留两个仍成立原因',
          stopped['current_status']['code'] == 'stopped' and
          'consecutive_losses' in codes and 'settlement_pending' in codes, str(codes))
    check('停机区间计入缺口',
          stopped['window']['coverage']['status'] == 'partial' and
          stopped['window']['coverage']['gaps'][-1]['to_ms'] == stopped['window']['to_ms'],
          str(stopped['window']['coverage']['status']))
    check('采样时间为请求时刻且日志/决策时刻分别保留',
          stopped['process']['sampled_at'] == NOW and
          stopped['process']['sampled_at'] != int(datetime.fromisoformat(log_iso).timestamp() * 1000) and
          stopped['process']['last_log_at'] == log_iso,
          str(stopped['process']['sampled_at']))
    pause_reason = next(r for r in stopped['current_status']['reasons']
                        if r['code'] == 'consecutive_losses')
    risk_refs = [x for x in pause_reason['evidence_ids'] if x.startswith('risk:')]
    check('当前暂停只引用本轮证据', len(risk_refs) == 1 and risk_refs[0] == 'risk:1',
          str(pause_reason['evidence_ids']))
    check('大量历史决策不撑爆证据集', len(stopped['evidence']) < 100,
          str(len(stopped['evidence'])))
    check('当前风控证据排在最前', stopped['evidence'][0]['kind'] == 'risk',
          str(stopped['evidence'][0]['kind']))
    # 复验：身份未知不等于确认停机，不扣尾段覆盖。
    fm.status = {'running': False, 'identity_unknown': True, 'last_log_at': None}
    unknown = snap(diag)
    check('身份未知不按停机扣覆盖',
          unknown['current_status']['code'] == 'unknown' and
          unknown['window']['coverage']['gaps'] == [],
          str(unknown['window']['coverage']['gaps']))
    # 复验：22 条较新的恢复受阻不能把当前暂停证据挤出，原因引用不悬空。
    with con._db() as db:
        db.executemany('''INSERT INTO event_strategy_risk_events
            (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
            VALUES (?,?,?,?,?,?,?)''',
                       [(NOW - i * 60000, 'resume_blocked', 'manual', 'settlement_pending',
                         '{}', '-30.00', '[]') for i in range(1, 23)])
    fm.status = {'running': True, 'identity_unknown': False, 'last_log_at': None}
    crowded = snap(diag)
    ev_ids = {e['evidence_id'] for e in crowded['evidence']}
    pause_r = next((r for r in crowded['current_status']['reasons']
                    if r['code'] == 'consecutive_losses'), None)
    check('当前暂停证据抗裁剪且原因引用不悬空',
          'risk:1' in ev_ids and pause_r is not None and
          all(x in ev_ids for x in pause_r['evidence_ids']),
          str(pause_r['evidence_ids'] if pause_r else None))
    tmp.cleanup()

    # ── 2) §6.1 固定样本 ──────────────────────────────────
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    s = snap(diag)
    check('主状态 risk_paused', s['current_status']['code'] == 'risk_paused', s['current_status']['code'])
    from decimal import Decimal
    check('日盈亏 -30 U', Decimal(s['current_status']['daily_pnl']) == Decimal('-30'),
          s['current_status']['daily_pnl'])
    check('暂停原因为连续亏损', any(r['code'] == 'consecutive_losses' for r in s['current_status']['reasons']))
    risk_ev = next(e for e in s['evidence'] if e['kind'] == 'risk' and e['fields']['action'] == 'pause')
    check('暂停证据引用三笔订单', set(risk_ev['fields']['contract_ids']) == {101, 102, 103},
          str(risk_ev['fields']['contract_ids']))
    check('三笔订单均可定位', all(con.by_id(i) is not None for i in (101, 102, 103)))
    check('订单证据可跳 ID', all(
        any(e['kind'] == 'order' and e['target'] == {'type': 'order', 'contract_id': i}
            for e in s['evidence']) for i in (101, 102, 103)))
    btc, eth = s['window']['symbols']['BTCUSDT'], s['window']['symbols']['ETHUSDT']
    check('60min 窗口边界', s['window']['from_ms'] == NOW - 60 * 60_000 and s['window']['to_ms'] == NOW)
    _cov = s['window']['coverage']
    check('覆盖 partial 且区间 [06:30,07:00)',
          _cov['status'] == 'partial' and
          [(i['from_ms'], i['to_ms']) for i in _cov['intervals']] == [(RELIABLE_FROM, NOW)],
          str(_cov))
    check('覆盖区间带北京时间文本',
          all(i.get('from_beijing') and i.get('to_beijing') for i in _cov['intervals']),
          str(_cov['intervals']))
    check('BTC 方向1/拦截1/开仓0',
          (btc['directional'], btc['blocked'], btc['opened']) == (1, 1, 0), str(btc))
    check('ETH 观望1/方向0', (eth['hold'], eth['directional']) == (1, 0), str(eth))
    check('directional = opened + blocked', btc['directional'] == btc['opened'] + btc['blocked'])
    check('blocked = 原因之和', btc['blocked'] == sum(btc['blocked_by_reason'].values()))
    check('失败尝试为 0',
          all(s['window']['symbols'][k]['failed_attempts'] == 0 for k in ('BTCUSDT', 'ETHUSDT')) and
          s['window']['unattributed_failed_attempts'] == 0)
    check('订单仍为 3 笔', len(con.list()['contracts']) == 3, str(len(con.list()['contracts'])))

    # ── 3) 变体：重放不覆盖已完成决策 ─────────────────────
    original = None
    with con._db() as db:
        original = dict(db.execute("SELECT * FROM event_strategy_decisions WHERE symbol='BTCUSDT'").fetchone())
    # 重放发生在 07:00:01，但同一根 K 线相对该时刻偏旧；用 06:59:59 时点为写入时钟，
    # 满足风控的 candle 新鲜度窗口，仍晚于原决策时间，能验证"不覆盖原记录"。
    with patch('event_risk.time.time', return_value=NOW / 1000 - 1), patch.object(
            con, 'quote', return_value={'price': '100', 'time': NOW - 1000}):
        risk.open_signal('BTCUSDT', 'UP', CANDLE - 60000,
                         {'candle_open': CANDLE - 60000, 'direction': 'UP',
                          'up_probability_uncalibrated': 0.71,
                          'threshold_up': 0.6, 'threshold_down': 0.4})
    with con._db() as db:
        rows = db.execute("SELECT * FROM event_strategy_decisions WHERE symbol='BTCUSDT'").fetchall()
        replay = dict(rows[0])
    check('重放仍只有一条 BTC 决策', len(rows) == 1, str(len(rows)))
    check('重放保留原决策时间', replay['decided_at_ms'] == original['decided_at_ms'])
    check('重放保留原结果', replay['result'] == original['result'])
    tmp.cleanup()

    # ── 4) 变体：确认恢复 → 重放已拦截 K 线 → 订单仍为 3 笔 ──
    # 走真实 resume 路径，不再直接改库；恢复后重放同一根被拦截的 K 线，
    # 验证不会多开一单，且原 blocked 决策的订单关联保持不变（验收高优先级项）。
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    with con._db() as db:
        btc_before = dict(db.execute(
            "SELECT * FROM event_strategy_decisions WHERE symbol='BTCUSDT'").fetchone())
    with patch('event_risk.time.time', return_value=NOW / 1000 - 1):
        resumed = risk.resume()
    check('真实恢复后暂停已清除', resumed['paused'] is None and resumed['resume_blocked'] is None,
          str(resumed.get('paused')))
    # 恢复后重放同一根 Btc K 线（原决策是 blocked，账本里没有对应订单）。
    with patch('event_risk.time.time', return_value=NOW / 1000 - 1), patch.object(
            con, 'quote', return_value={'price': '100', 'time': NOW - 1000}):
        replay = risk.open_signal('BTCUSDT', 'UP', CANDLE - 60000,
                                  {'candle_open': CANDLE - 60000, 'direction': 'UP',
                                   'up_probability_uncalibrated': 0.71,
                                   'threshold_up': 0.6, 'threshold_down': 0.4})
    check('恢复后重放被幂等跳过', replay['status'] == 'skipped' and
          replay['reason'] == 'duplicate_decision', str(replay))
    check('恢复+重放后订单仍为 3 笔', len(con.list()['contracts']) == 3,
          str(len(con.list()['contracts'])))
    with con._db() as db:
        btc_rows = db.execute("SELECT * FROM event_strategy_decisions WHERE symbol='BTCUSDT'").fetchall()
    check('恢复后 BTC 仍只有一条决策', len(btc_rows) == 1, str(len(btc_rows)))
    btc_after = dict(btc_rows[0])
    check('重放未覆盖原决策结果', btc_after['result'] == btc_before['result'] == 'blocked')
    check('重放未改写原决策时间', btc_after['decided_at_ms'] == btc_before['decided_at_ms'])
    check('重放未给原拦截决策挂新订单', btc_after['contract_id'] == btc_before['contract_id'])
    restored = snap(diag)
    check('恢复后主状态 ready', restored['current_status']['code'] == 'ready',
          restored['current_status']['code'])
    check('恢复后历史拦截仍在', restored['last_block'] is not None and
          restored['last_block']['reason_code'] == 'consecutive_losses')
    tmp.cleanup()

    # ── 5) 变体：到期待结算 ────────────────────────────────
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    with con._db() as db:
        db.execute("UPDATE event_strategy_state SET paused=NULL")
        db.execute('''INSERT INTO contracts(id,symbol,direction,amount,payout_rate,entry_price,
                      opened_at,expires_at,status,strategy_id)
                      VALUES (104,'BTCUSDT','UP','10','0.8','100',?,?,'open','event_direction')''',
                   (NOW - 20 * 60_000, NOW - 10 * 60_000))
    pending = snap(diag)
    check('到期待结算主状态', pending['current_status']['code'] == 'settlement_pending',
          pending['current_status']['code'])
    check('订单 104 可定位', con.by_id(104) is not None)
    check('待结算仍为 open', con.by_id(104)['status'] == 'open')
    tmp.cleanup()

    # ── 6) 变体：暂停 + 待结算同时存在 ────────────────────
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    with con._db() as db:
        db.execute('''INSERT INTO contracts(id,symbol,direction,amount,payout_rate,entry_price,
                      opened_at,expires_at,status,strategy_id)
                      VALUES (104,'BTCUSDT','UP','10','0.8','100',?,?,'open','event_direction')''',
                   (NOW - 20 * 60_000, NOW - 10 * 60_000))
    both = snap(diag)
    check('双阻塞主状态仍 risk_paused', both['current_status']['code'] == 'risk_paused')
    check('当前原因含连亏与待结算',
          [r['code'] for r in both['current_status']['reasons']] ==
          ['consecutive_losses', 'settlement_pending'],
          str([r['code'] for r in both['current_status']['reasons']]))
    tmp.cleanup()

    # ── 7) 变体：逐标的 fresh/stale ────────────────────────
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    one = snap(diag, NOW - 70_000)  # 决策为 06:59，采样 06:58:50 → BTC 仍 fresh
    check('采样早于决策时 fresh', one['process']['freshness']['BTCUSDT'] == 'fresh')
    tmp.cleanup()

    # ── 8) 变体：进程停止 / 身份未知 / 过期快照 ───────────
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    fm.status = {'running': False, 'identity_unknown': False, 'last_log_at': None}
    check('进程停止 stopped', snap(diag)['current_status']['code'] == 'stopped')
    fm.status = {'running': False, 'identity_unknown': True, 'last_log_at': None}
    check('身份未知 unknown', snap(diag)['current_status']['code'] == 'unknown')
    fm.status = {'running': True, 'identity_unknown': False, 'last_log_at': None}
    check('过期快照查无此 ID', diag.cache.get('missing') is None)
    tmp.cleanup()

    # ── 9a) 解读事实校验：连亏暂停却说触及日亏限额 → 拒绝 ──
    # 用 §6.1 固定样本的系统状态（reasons 只有 consecutive_losses），离线验证。
    tmp, con, risk, fm, diag = new_case()
    seed_sample(con, risk)
    s_fact = snap(diag)
    from event_explain import IncompleteExplain, _validate
    bad_answer = ('【发生了什么】当前触及 100 U 日亏损限额而暂停。\n'
                  '【依据是什么】risk:1: 暂停快照。\n'
                  '【去哪里核对】查看风控区。')
    try:
        _validate(bad_answer, s_fact)
        check('限额误判被校验拦截', False, '错误解读未被拒绝')
    except IncompleteExplain:
        check('限额误判被校验拦截', True)
    # 「每日止损触发」无「限额」二字，但止损即日级阈值语义，同样要拦。
    stop_answer = ('【发生了什么】本次暂停由每日止损触发，累计亏损为 30 U。\n'
                   '【依据是什么】risk:1: 暂停快照。\n'
                   '【去哪里核对】查看风控区。')
    try:
        _validate(stop_answer, s_fact)
        check('每日止损误判被校验拦截', False, '错误解读未被拒绝')
    except IncompleteExplain:
        check('每日止损误判被校验拦截', True)
    # 自查：金额复述与否定描述不得误伤
    result_answer = ('【发生了什么】连续亏损导致当日亏损 30 U，暂停并非由每日止损触发。\n'
                     '【依据是什么】risk:1: 暂停快照。\n'
                     '【去哪里核对】查看三笔亏损订单。')
    try:
        _validate(result_answer, s_fact)
        check('金额复述与否定描述不被误伤', True)
    except IncompleteExplain as exc:
        check('金额复述与否定描述不被误伤', False, str(exc))
    good_answer = ('【发生了什么】连续亏损暂停，日亏损 30 U 未达限额。\n'
                   '【依据是什么】risk:1: 暂停快照。\n'
                   '【去哪里核对】查看三笔亏损订单。')
    try:
        _validate(good_answer, s_fact)
        check('符合证据的解读放行', True)
    except IncompleteExplain as exc:
        check('符合证据的解读放行', False, str(exc))
    # 复验：连亏笔数只认当前暂停引用；历史 5 笔不能覆盖当前 3 笔，中文数字也要拦。
    snap_streak = dict(s_fact)
    snap_streak['current_status'] = dict(s_fact['current_status'])
    snap_streak['current_status']['reasons'] = [
        {'code': 'consecutive_losses', 'evidence_ids': ['risk:1']}]
    snap_streak['evidence'] = [
        {'evidence_id': 'risk:1', 'kind': 'risk',
         'fields': {'reason_code': 'consecutive_losses', 'contract_ids': [101, 102, 103]}},
        {'evidence_id': 'risk:99', 'kind': 'risk',
         'fields': {'reason_code': 'consecutive_losses',
                    'contract_ids': [201, 202, 203, 204, 205]}},  # 历史 5 笔
    ]
    streak_ok = ('【发生了什么】连续亏损三笔暂停。\n'
                 '【依据是什么】risk:1: 当前三笔暂停。\n【去哪里核对】查看风控区。')
    try:
        _validate(streak_ok, snap_streak)
        check('当前连亏 3 笔（中文）放行', True)
    except IncompleteExplain as exc:
        check('当前连亏 3 笔（中文）放行', False, str(exc))
    streak_wrong = ('【发生了什么】连续亏损五笔暂停。\n'
                    '【依据是什么】risk:1: 当前暂停。\n【去哪里核对】查看风控区。')
    try:
        _validate(streak_wrong, snap_streak)
        check('中文五笔与历史 5 笔不覆盖当前笔数', False, '错误笔数未被拒绝')
    except IncompleteExplain:
        check('中文五笔与历史 5 笔不覆盖当前笔数', True)
    # 复验：连亏次数上限是策略计数阈值，不是日限额，正确解读须放行。
    streak_answer = ('【发生了什么】连续亏损次数达到上限，策略因此暂停。\n'
                     '【依据是什么】risk:1: 连亏三笔暂停快照。\n'
                     '【去哪里核对】查看三笔亏损订单。')
    try:
        _validate(streak_answer, s_fact)
        check('连亏次数上限表述不被误判', True)
    except IncompleteExplain as exc:
        check('连亏次数上限表述不被误判', False, str(exc))
    # 复验：ETH 的 HOLD 是观望、无未平仓订单，不得解读成持有。
    hold_bad = ('【发生了什么】ETH 本轮 HOLD 表示保持持有，可继续持仓。\n'
                '【依据是什么】dec:2: ETH 观望决策。\n'
                '【去哪里核对】查看订单列表。')
    try:
        _validate(hold_bad, s_fact)
        check('HOLD 被说成持有被校验拦截', False, '错误解读未被拒绝')
    except IncompleteExplain:
        check('HOLD 被说成持有被校验拦截', True)
    hold_good = ('【发生了什么】ETH 本轮 HOLD 为观望，没有未平仓订单，未持有仓位。\n'
                 '【依据是什么】dec:2: ETH 观望决策。\n'
                 '【去哪里核对】查看订单列表。')
    try:
        _validate(hold_good, s_fact)
        check('HOLD 观望表述放行', True)
    except IncompleteExplain as exc:
        check('HOLD 观望表述放行', False, str(exc))
    # 复验：转折持有、虚构仓位、改写笔数与金额、多行引用与越界引用。
    conflicts = [
        ('转折持有断言被拦截', 'ETH 本轮没有开新仓但继续持有原仓位。'),
        ('虚构未平仓订单被拦截', 'ETH 仍有未平仓订单。'),
        ('连亏笔数改写被拦截', '实际连亏 5 笔、亏损 30 U。'),
        ('亏损金额改写被拦截', '实际连亏 3 笔、亏损 80 U。'),
    ]
    for name, text in conflicts:
        ans = (f'【发生了什么】{text}\n'
               '【依据是什么】risk:1: 三笔连亏。\n'
               '【去哪里核对】查看风控区。')
        try:
            _validate(ans, s_fact)
            check(name, False, '错误解读未被拒绝')
        except IncompleteExplain:
            check(name, True)
    multi = ('【发生了什么】BTC 连亏拦截，ETH 观望。\n'
             '【依据是什么】risk:1: 暂停快照。\norder:103: 亏损订单。\n'
             '【去哪里核对】risk:1: 查看风控区。')
    try:
        _validate(multi, s_fact)
        check('多行引用全部解析', True)
    except IncompleteExplain as exc:
        check('多行引用全部解析', False, str(exc))
    bad_ref = multi.replace('【去哪里核对】risk:1: 查看风控区。', '【去哪里核对】order:999: 编造。')
    try:
        _validate(bad_ref, s_fact)
        check('去哪里核对越界引用被拦截', False, '错误引用未被拒绝')
    except IncompleteExplain:
        check('去哪里核对越界引用被拦截', True)
    tmp.cleanup()

    # ── 9) AI 解读（真实 Ollama + 同快照引用 + snapshot_id）─
    if not args.no_ai:
        tmp, con, risk, fm, diag = new_case()
        seed_sample(con, risk)
        s = snap(diag)
        try:
            from event_explain import explain
            result = explain(s)
            valid = {e['evidence_id'] for e in s['evidence']}
            check('AI 回传 snapshot_id', result.get('snapshot_id') == s['snapshot_id'])
            check('AI 输出三段结构', all(k in result for k in ('summary', 'evidence_ids', 'next_step')))
            check('AI 引用均在本轮快照', set(result['evidence_ids']).issubset(valid),
                  str(result['evidence_ids']))
            print(f'  摘要: {result["summary"][:120]}')
            print(f'  下一步: {result["next_step"][:120]}')
        except Exception as exc:
            check('AI 解读可完成', False, f'{type(exc).__name__}: {exc}')
        tmp.cleanup()

    print('\nRESULT:', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
