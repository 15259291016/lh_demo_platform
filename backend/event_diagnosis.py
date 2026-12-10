"""事件合约自动策略的系统诊断：只读查询 + 快照缓存（v1.1 契约）。

设计红线：
  1. 只读 —— 本模块所有查询都不写账本；进程状态查询从管理器初始化开始就禁用 PID 持久化。
  2. 单一版本 —— 一次诊断在同一 SQLite 事务里读决策、订单、风控、异常，避免拼出跨版本事实。
  3. 不触发结算 —— 不调用 EventContracts.list()/settle_due()；读订单只用 SELECT。
  4. 快照证据 —— 对外发的是带 evidence_id 的快照，AI 解读只能引用快照内的 ID。

v1.1 相对旧口径的差异见 docs/BINANCE_EVENT_AGENT_IMPLEMENTATION.md §5.1：
七主状态、逐标的 freshness、window 字段改名与失败计数、coverage 区间、
结构化证据与订单证据、target.type。金额/分数走十进制字符串，计数走整数。
"""
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from strategy_management.process_manager import StrategyProcessManager
from strategy_management.registries import build_binance_registry

STRATEGY_ID = 'event_direction'
SYMBOLS = ('BTCUSDT', 'ETHUSDT')
WINDOW_MS = 60 * 60 * 1000
STALE_MS = 120 * 1000
SNAPSHOT_TTL = 5 * 60
SNAPSHOT_LIMIT = 20
# 旧账本只记录失败时刻，保留原有估算口径。新策略记录实际故障区间。
LEGACY_SAMPLE_MS = 30_000
LEGACY_MERGE_MS = 62_000

REASON_LABELS = {
    'consecutive_losses': '连续亏损暂停',
    'daily_profit_limit': '已达每日止盈',
    'daily_loss_limit': '已达每日止损',
    'daily_risk_budget': '当日风险预算不足',
    'settlement_pending': '有到期订单待结算',
    'open_position': '该标的已有持仓',
    'insufficient_balance': '模拟账户余额不足',
    'duplicate_signal': '同一根 K 线已处理',
    'duplicate_decision': '同一根 K 线已决策',
}
STAGE_LABELS = {'quote': '行情读取', 'signal': '信号计算', 'open': '开仓执行', 'settlement': '到期结算'}
PAUSE_REASONS = ('consecutive_losses', 'daily_profit_limit', 'daily_loss_limit')
MAIN_STATUS_LABELS = {
    'stopped': '策略已停止',
    'unknown': '无法确认策略进程状态',
    'risk_paused': '风控暂停',
    'settlement_pending': '有到期订单待结算',
    'no_decisions': '暂无决策记录',
    'stale_data': '部分或全部信号数据待更新',
    'ready': '策略正在评估新信号',
}


def beijing(ms):
    """UTC 毫秒 → 北京时间字符串，页面统一用这个口径。"""
    if ms is None:
        return None
    return (datetime.fromtimestamp(ms / 1000, timezone.utc) + timedelta(hours=8)).strftime(
        '%Y-%m-%d %H:%M:%S')


def _dec(v):
    try:
        return Decimal(str(v)) if v is not None else None
    except (InvalidOperation, TypeError, ValueError):
        return None


class SnapshotCache:
    """进程内缓存，5 分钟过期 + 条数上限，后端重启即失效。"""

    def __init__(self, ttl=SNAPSHOT_TTL, limit=SNAPSHOT_LIMIT):
        self.ttl = ttl
        self.limit = limit
        self._lock = threading.Lock()
        self._items = {}

    def put(self, snapshot):
        with self._lock:
            expired = [k for k, v in self._items.items() if time.monotonic() - v[0] > self.ttl]
            for k in expired:
                self._items.pop(k, None)
            while len(self._items) >= self.limit:
                oldest = min(self._items, key=lambda k: self._items[k][0])
                self._items.pop(oldest, None)
            self._items[snapshot['snapshot_id']] = (time.monotonic(), snapshot)
        return snapshot

    def get(self, snapshot_id):
        if not isinstance(snapshot_id, str) or not snapshot_id:
            return None
        with self._lock:
            item = self._items.get(snapshot_id)
            if not item:
                return None
            if time.monotonic() - item[0] > self.ttl:
                self._items.pop(snapshot_id, None)
                return None
            return item[1]


class EventDiagnosis:
    def __init__(self, contracts, root_dir, process_manager=None,
                 reliable_from_ms=None, coverage_intervals=None):
        """reliable_from_ms / coverage_intervals 用于声明可靠记录区间（§2.6）。

        生产默认 None：覆盖起点取最早决策时间；验收样本显式注入 06:30 UTC 起点。
        coverage_intervals 为已知缺口场景提供多段区间 [(from,to), ...]。
        """
        self.contracts = contracts
        self.root_dir = str(root_dir)
        self.process_manager = process_manager or StrategyProcessManager(
            self.root_dir, platform='binance',
            definitions=build_binance_registry(self.root_dir).process_definitions(),
            persist=False,  # 从初始化起就禁用 PID 回写，诊断全链路无文件系统副作用。
        )
        self.cache = SnapshotCache()
        self.reliable_from_ms = reliable_from_ms
        self.coverage_intervals = coverage_intervals

    # ── 主入口 ──────────────────────────────────────────────
    def snapshot(self):
        as_of = int(time.time() * 1000)
        status = self.process_manager.list_status(persist=False).get(STRATEGY_ID, {})
        with self.contracts._db() as db:
            db.execute('BEGIN')
            state = dict(db.execute('SELECT * FROM event_strategy_state WHERE id=1').fetchone())
            from event_risk import EventRiskConfig, _daily_pause, _daily_pnl
            cfg = EventRiskConfig.model_validate_json(state['config'])
            daily = _daily_pnl(db, as_of)
            paused = state['paused']
            # daily pause 与状态不一致时（例如恢复路径遗留）以触发条件为准，但要标来源。
            effective_pause = paused or _daily_pause(cfg, daily)
            decisions = [dict(r) for r in db.execute('''SELECT * FROM event_strategy_decisions
                WHERE strategy_id=? ORDER BY decided_at_ms DESC,id DESC''', (STRATEGY_ID,))]
            risk_events = [dict(r) for r in db.execute('''SELECT * FROM event_strategy_risk_events
                ORDER BY at_ms DESC,id DESC''')]
            errors = [dict(r) for r in db.execute('''SELECT * FROM event_strategy_errors
                ORDER BY at_ms DESC,id DESC''')]
            collection_gaps = db.execute('''SELECT started_at_ms, recovered_at_ms
                FROM event_strategy_collection_gaps
                WHERE started_at_ms < ? AND (recovered_at_ms IS NULL OR recovered_at_ms > ?)''',
                                         (as_of, as_of - WINDOW_MS)).fetchall()
            contracts = [dict(r) for r in db.execute('''SELECT * FROM contracts
                WHERE strategy_id=? ORDER BY id DESC''', (STRATEGY_ID,))]

        # 证据按窗口聚合，而不是把全部历史决策都塞进快照（§3.1「只返回诊断所需证据」）。
        # 两标的最新决策、最近拦截、当前暂停与待结算订单无论多旧都必须保留。
        window_from = as_of - WINDOW_MS
        recent_decisions = [d for d in decisions if d['decided_at_ms'] >= window_from]
        essential_decisions = []
        for symbol in SYMBOLS:
            row = next((d for d in decisions if d['symbol'] == symbol), None)
            if row:
                essential_decisions.append(row)
        blocked_rows_all = [d for d in decisions if d['result'] == 'blocked']
        if blocked_rows_all:
            essential_decisions.append(blocked_rows_all[0])
        keep_ids = {d['id'] for d in essential_decisions + recent_decisions[:60]}
        selected_decisions = [d for d in decisions if d['id'] in keep_ids]
        # 当前暂停事件按最近一次 pause/resume 状态变更判定；历史同原因暂停不再被引用。
        current_pause_event = None
        for r in risk_events:
            if r['kind'] not in ('pause', 'resume'):
                continue
            if r['kind'] == 'pause' and r['reason'] == effective_pause:
                current_pause_event = r
            break
        keep_risk_ids = {r['id'] for r in risk_events if r['at_ms'] >= window_from}
        selected_risks = [r for r in risk_events if r['id'] in keep_risk_ids][:20]
        # 当前暂停证据无条件保留：它决定 current_status.reasons 的引用，
        # 即使较旧、被窗口内更新的 resume_blocked 挤出前 20 条，也不能让原因指向不存在的证据。
        if current_pause_event and current_pause_event['id'] not in {r['id'] for r in selected_risks}:
            selected_risks.append(current_pause_event)
        selected_errors = [e for e in errors if e['at_ms'] >= window_from][:20]

        evidence = []
        evidence_ids = set()
        order_evidence = {}

        def add_evidence(eid, kind, at_ms, fields, target=None):
            if eid in evidence_ids:
                return
            evidence_ids.add(eid)
            evidence.append({'evidence_id': eid, 'kind': kind, 'at_ms': at_ms,
                             'at_beijing': beijing(at_ms), 'fields': fields, 'target': target})

        def add_order_evidence(cid):
            """关联订单必须能按 ID 跳转，缺失时只省略引用不编造。"""
            if cid is None or cid in order_evidence:
                return
            row = next((c for c in contracts if c['id'] == cid), None)
            if row is None:
                return
            eid = f'order:{cid}'
            order_evidence[cid] = eid
            add_evidence(eid, 'order', row.get('settlement_at') or row.get('opened_at'), {
                'symbol': row['symbol'], 'status': row['status'],
                'amount': str(row['amount']),
                'profit': str(row['profit']) if row.get('profit') is not None else None,
                'opened_at_ms': row['opened_at'], 'expires_at_ms': row['expires_at'],
                'settlement_at_ms': row.get('settlement_at'),
            }, {'type': 'order', 'contract_id': cid})

        # 决策证据：fields 用 reason_code（不是中文 reason），target 带 type。
        for d in selected_decisions:
            cid = d['contract_id']
            add_evidence(f'dec:{d["id"]}', 'decision', d['decided_at_ms'], {
                'symbol': d['symbol'], 'direction': d['direction'],
                'result': d['result'], 'reason_code': d['reason_code'],
                'probability': d['probability'], 'threshold_up': d['threshold_up'],
                'threshold_down': d['threshold_down'], 'candle_open_ms': d['candle_open_ms'],
            }, {'type': 'order', 'contract_id': cid} if cid else None)
            if cid:
                add_order_evidence(cid)

        # 风险证据：config 结构化、contract_ids 整数数组、target.type。
        for r in selected_risks:
            try:
                config = json.loads(r['config_json']) if r['config_json'] else {}
            except (ValueError, TypeError):
                config = {}
            try:
                cids = [int(x) for x in json.loads(r['contract_ids'])] if r['contract_ids'] else []
            except (ValueError, TypeError):
                cids = []
            for cid in cids:
                add_order_evidence(cid)
            add_evidence(f'risk:{r["id"]}', 'risk', r['at_ms'], {
                'action': 'pause' if r['kind'] == 'pause' else (
                    'resume_blocked' if r['kind'] == 'resume_blocked' else 'resume'),
                'source': r['source'], 'reason_code': r['reason'],
                'daily_pnl': str(r['daily_pnl']), 'config': config,
                'contract_ids': cids,
            }, {'type': 'risk_section'})

        for e in selected_errors:
            add_evidence(f'err:{e["id"]}', 'error', e['at_ms'], {
                'symbol': e['symbol'], 'stage': e['stage'],
                'error_class': e['error_class'], 'candle_open_ms': e['candle_open_ms'],
            }, None)

        # 逐标的 freshness：恰好 120s 仍 fresh，用严格大于判定。
        freshness = {}
        last_by_symbol = {}
        for symbol in SYMBOLS:
            row = next((d for d in decisions if d['symbol'] == symbol), None)
            last_by_symbol[symbol] = row
            if row is None:
                freshness[symbol] = 'missing'
            elif as_of - row['decided_at_ms'] > STALE_MS:
                freshness[symbol] = 'stale'
            else:
                freshness[symbol] = 'fresh'
        effective_decided = max((d['decided_at_ms'] for d in decisions), default=None)

        # 到期未结算订单（只读 SELECT，绝不触发结算）。
        overdue = [c for c in contracts if c['status'] == 'open' and c['expires_at'] <= as_of]
        for c in overdue:
            add_order_evidence(c['id'])

        # 当前风控与待结算证据排在最前，避免页面前 20 条上限把它们挡在历史决策之后。
        paused_eid = f'risk:{current_pause_event["id"]}' if current_pause_event else None
        overdue_eids_all = {order_evidence[c['id']] for c in overdue if c['id'] in order_evidence}

        def _evidence_priority(e):
            if e['evidence_id'] == paused_eid:
                return 0
            if e['evidence_id'] in overdue_eids_all:
                return 1
            return {'risk': 2, 'order': 3, 'decision': 4, 'error': 5}.get(e['kind'], 9)

        evidence.sort(key=lambda e: (_evidence_priority(e), -e['at_ms']))

        # 当前状态与原因（§3.1 表格顺序）：当前仍成立的才进 reasons，历史拦截固定在 last_block。
        running = status.get('running')
        identity_unknown = bool(status.get('identity_unknown'))
        # sampled_at 是本次诊断的采样时刻（请求时刻 as_of），不是最近决策时刻；
        # 决策时刻与日志时刻分别放在 last_decided_at / last_log_at，三者不能混用。
        sampled_at = as_of
        # 只有「确认停机」（明确未运行且身份可确认）才从最后采样到本次诊断计缺口。
        # 身份未知时进程状态无法确认，按停机扣覆盖会把不确定当成已知故障。
        stopped_from = None
        if running is False and not identity_unknown:
            stopped_from = effective_decided
            if stopped_from is None:
                stopped_from = self.reliable_from_ms if self.reliable_from_ms is not None else as_of - WINDOW_MS
        reasons = []

        def reason_entry(code, evidence_ids):
            return {'code': code, 'label': REASON_LABELS.get(code, code),
                    'evidence_ids': list(dict.fromkeys(evidence_ids))}

        # 只引用当前一轮暂停的证据；历史同原因暂停已恢复，不能再挂到新暂停上。
        pause_eids = [paused_eid] if paused_eid else []
        pause_order_eids = []
        if effective_pause == 'consecutive_losses' and current_pause_event:
            try:
                for cid in json.loads(current_pause_event['contract_ids'] or '[]'):
                    if cid in order_evidence:
                        pause_order_eids.append(order_evidence[cid])
            except (ValueError, TypeError):
                pass
        overdue_eids = [order_evidence[c['id']] for c in overdue if c['id'] in order_evidence]

        # 1/2 进程层：身份无法确认优先于"已停止"，缺少采样也归 unknown。
        if identity_unknown or running is None:
            main_code = 'unknown'
        elif running is False:
            main_code = 'stopped'
        elif effective_pause:
            main_code = 'risk_paused'
            reasons.append(reason_entry(effective_pause, pause_eids + pause_order_eids))
            if overdue:
                reasons.append(reason_entry('settlement_pending', overdue_eids))
        elif overdue:
            main_code = 'settlement_pending'
            reasons.append(reason_entry('settlement_pending', overdue_eids))
        elif all(freshness[s] == 'missing' for s in SYMBOLS):
            main_code = 'no_decisions'
        elif any(freshness[s] != 'fresh' for s in SYMBOLS):
            main_code = 'stale_data'
        else:
            main_code = 'ready'

        # 主状态优先（stopped/unknown 压过风控），但仍成立的次要原因要分别列出来。
        if main_code != 'risk_paused' and effective_pause:
            reasons.append(reason_entry(effective_pause, pause_eids + pause_order_eids))
        if main_code not in ('risk_paused', 'settlement_pending') and overdue:
            reasons.append(reason_entry('settlement_pending', overdue_eids))

        latest = {s: self._decision_view(last_by_symbol[s], contracts) if last_by_symbol[s] else None
                  for s in SYMBOLS}
        blocked_rows = [d for d in decisions if d['result'] == 'blocked']
        last_block = self._decision_view(blocked_rows[0], contracts) if blocked_rows else None

        window = self._window(decisions, errors, collection_gaps, as_of, stopped_from=stopped_from)
        earliest = min((d['decided_at_ms'] for d in decisions), default=None)
        _cov_status = window['coverage']['status']
        if window['coverage']['gaps']:
            coverage_note = '部分时段行情采集失败，存在数据缺口'
        else:
            coverage_note = ('详细决策记录从功能上线后开始' if _cov_status == 'none'
                             else ('完整覆盖' if _cov_status == 'complete'
                                   else '仅覆盖部分时段'))

        snapshot = {
            'snapshot_id': f'{as_of}-{uuid.uuid4().hex[:8]}',
            'as_of': as_of,
            'as_of_beijing': beijing(as_of),
            'process': {
                'running': running, 'identity_unknown': identity_unknown,
                'sampled_at': sampled_at, 'last_log_at': status.get('last_log_at'),
                'last_decided_at': effective_decided,
                'last_decided_beijing': beijing(effective_decided),
                'freshness': freshness,
            },
            'current_status': {
                'code': main_code, 'label': MAIN_STATUS_LABELS[main_code],
                'reasons': reasons,
                'daily_pnl': str(daily), 'daily_loss_limit': str(cfg.daily_loss_limit),
                'daily_profit_limit': str(cfg.daily_profit_limit) if cfg.daily_profit_limit is not None else None,
            },
            'latest_decisions': latest, 'last_block': last_block,
            'window': window,
            'evidence': evidence,
            'coverage': coverage_note,  # 兼容旧面板的人类可读说明；机器读 window.coverage。
            'earliest_decision_at': earliest,
        }
        return self.cache.put(snapshot)

    # ── 辅助 ───────────────────────────────────────────────
    @staticmethod
    def _last_log_ms(status):
        raw = status.get('last_log_at')
        if not raw:
            return None
        try:
            return int(datetime.fromisoformat(raw).timestamp() * 1000)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _decision_view(row, contracts):
        contract = next((c for c in contracts if c['id'] == row['contract_id']), None) if row['contract_id'] else None
        return {
            'symbol': row['symbol'], 'direction': row['direction'],
            'result': row['result'], 'reason_code': row['reason_code'],
            'reason': REASON_LABELS.get(row['reason_code'], row['reason_code']),
            'candle_open_ms': row['candle_open_ms'], 'candle_beijing': beijing(row['candle_open_ms']),
            'decided_at_ms': row['decided_at_ms'], 'decided_beijing': beijing(row['decided_at_ms']),
            'probability': row['probability'], 'threshold_up': row['threshold_up'],
            'threshold_down': row['threshold_down'],
            'evidence_id': f'dec:{row["id"]}', 'contract_id': row['contract_id'],
            'contract': {'id': contract['id'], 'amount': contract['amount'],
                         'opened_beijing': beijing(contract['opened_at'])} if contract else None,
        }

    @staticmethod
    def _legacy_failure_gaps(errors, from_ms, to_ms):
        """按原口径估算仅记录失败时刻的历史缺口。"""
        points = sorted(e['at_ms'] for e in errors
                        if e['collection_gap_id'] is None and e['stage'] in ('quote', 'signal')
                        and e['at_ms'] + LEGACY_SAMPLE_MS > from_ms
                        and e['at_ms'] < to_ms)
        if not points:
            return []
        chunks = []
        start = prev = points[0]
        for p in points[1:]:
            if p - prev > LEGACY_MERGE_MS:
                chunks.append((start, prev + LEGACY_SAMPLE_MS))
                start = p
            prev = p
        chunks.append((start, prev + LEGACY_SAMPLE_MS))
        return chunks

    def _failure_gaps(self, errors, collection_gaps, from_ms, to_ms):
        """合并任一标的采集中断区间。未恢复的缺口延续到本次采样时刻。"""
        chunks = self._legacy_failure_gaps(errors, from_ms, to_ms)
        chunks.extend((row['started_at_ms'], row['recovered_at_ms'] if row['recovered_at_ms'] is not None else to_ms)
                      for row in collection_gaps)
        gaps = []
        for a, b in sorted(chunks):
            a, b = max(a, from_ms), min(b, to_ms)
            if a >= b:
                continue
            if gaps and a <= gaps[-1]['to_ms']:
                gaps[-1]['to_ms'] = max(gaps[-1]['to_ms'], b)
            else:
                gaps.append({'from_ms': a, 'to_ms': b})
        return gaps

    @staticmethod
    def _subtract(intervals, gaps):
        """区间差集：从每段可靠区间里扣掉缺口，结果仍按时间排列、互不重叠。"""
        pieces = [(iv['from_ms'], iv['to_ms']) for iv in intervals]
        for g in gaps:
            nxt = []
            for a, b in pieces:
                if g['to_ms'] <= a or g['from_ms'] >= b:
                    nxt.append((a, b))
                else:
                    if a < g['from_ms']:
                        nxt.append((a, g['from_ms']))
                    if g['to_ms'] < b:
                        nxt.append((g['to_ms'], b))
            pieces = nxt
        return [{'from_ms': a, 'to_ms': b} for a, b in pieces if b > a]

    def _coverage(self, decisions, errors, collection_gaps, from_ms, to_ms, stopped_from=None):
        """§2.6/§3.1：左闭右开、按时间排列、互不重叠；缺口 = 窗口 - intervals。

        先按可靠起点声明采集区间（与是否有决策无关，§3.1），再扣除行情/信号
        失败形成的缺口（§2 rule6「故障导致记录不完整时用 partial 并标出缺口」）。
        仅当既无显式区间、无可靠起点、也无任何决策时返回 none。
        """
        if self.coverage_intervals is not None:
            baseline = [{'from_ms': max(int(a), from_ms), 'to_ms': min(int(b), to_ms)}
                        for a, b in self.coverage_intervals
                        if int(b) > from_ms and int(a) < to_ms]
        else:
            reliable = self.reliable_from_ms
            if reliable is None:
                # 无显式声明时退回首条决策时间；连决策都没有则无从声明覆盖。
                reliable = min((d['decided_at_ms'] for d in decisions), default=None)
            if reliable is None or reliable >= to_ms:
                baseline = []
            else:
                baseline = [{'from_ms': max(int(reliable), from_ms), 'to_ms': to_ms}]
        baseline.sort(key=lambda x: x['from_ms'])
        merged_base = []
        for iv in baseline:
            if merged_base and iv['from_ms'] <= merged_base[-1]['to_ms']:
                merged_base[-1]['to_ms'] = max(merged_base[-1]['to_ms'], iv['to_ms'])
            else:
                merged_base.append(dict(iv))

        gaps = self._failure_gaps(errors, collection_gaps, from_ms, to_ms)
        if stopped_from is not None:
            # 停机无采样是已知缺口，即使声明过可靠起点也不能报完整覆盖。
            tail = {'from_ms': max(int(stopped_from), from_ms), 'to_ms': to_ms}
            merged_gaps = []
            for g in gaps + [tail]:
                if g['from_ms'] >= g['to_ms']:
                    continue
                if merged_gaps and g['from_ms'] <= merged_gaps[-1]['to_ms']:
                    merged_gaps[-1]['to_ms'] = max(merged_gaps[-1]['to_ms'], g['to_ms'])
                else:
                    merged_gaps.append(dict(g))
            gaps = merged_gaps
        intervals = self._subtract(merged_base, gaps)
        intervals.sort(key=lambda x: x['from_ms'])
        # 页面直接展示区间和缺口，补北京时间字符串，避免暴露毫秒时间戳。
        for iv in intervals + gaps:
            iv['from_beijing'] = beijing(iv['from_ms'])
            iv['to_beijing'] = beijing(iv['to_ms'])
        covered = sum(iv['to_ms'] - iv['from_ms'] for iv in intervals)
        window_len = to_ms - from_ms
        # 有明确缺口时一律 partial（哪怕缺口吃掉了整个可靠区间、intervals 为空）——
        # 「整窗故障」是「采集不可靠且已知缺口」，不是「无从判断覆盖的 none」。
        if gaps:
            status = 'partial'
        elif covered <= 0:
            status = 'none'
        elif covered >= window_len:
            status = 'complete'
        else:
            status = 'partial'
        return {'status': status, 'intervals': intervals, 'gaps': gaps}

    def _window(self, decisions, errors, collection_gaps, as_of, stopped_from=None):
        """§2.5：directional = opened + blocked；blocked = 各原因之和；失败按发生时间统计。"""
        from_ms, to_ms = as_of - WINDOW_MS, as_of
        picked = [d for d in decisions if from_ms <= d['decided_at_ms'] < to_ms]
        out = {
            'from_ms': from_ms, 'to_ms': to_ms,
            'from_beijing': beijing(from_ms), 'to_beijing': beijing(to_ms),
            'coverage': self._coverage(decisions, errors, collection_gaps, from_ms, to_ms,
                                       stopped_from=stopped_from),
            'symbols': {}, 'unattributed_failed_attempts': 0,
        }
        for symbol in SYMBOLS:
            rows = [d for d in picked if d['symbol'] == symbol]
            blocked_by_reason = {}
            for d in rows:
                if d['result'] == 'blocked' and d['reason_code']:
                    blocked_by_reason[d['reason_code']] = blocked_by_reason.get(d['reason_code'], 0) + 1
            opened = sum(d['result'] == 'opened' for d in rows)
            blocked = sum(d['result'] == 'blocked' for d in rows)
            out['symbols'][symbol] = {
                'hold': sum(d['result'] == 'hold' for d in rows),
                'directional': opened + blocked,
                'opened': opened, 'blocked': blocked,
                'blocked_by_reason': blocked_by_reason,
                'failed_attempts': sum(1 for e in errors
                                       if e['symbol'] == symbol and from_ms <= e['at_ms'] < to_ms),
            }
        out['unattributed_failed_attempts'] = sum(
            1 for e in errors
            if e['symbol'] not in SYMBOLS and from_ms <= e['at_ms'] < to_ms)
        return out
