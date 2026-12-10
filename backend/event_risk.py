"""Atomic risk controls for event_direction paper orders (UTC trading day)."""
import json
import time
from datetime import datetime, timezone
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

STRATEGY_ID = 'event_direction'
_PAUSE_LABELS = {
    'daily_loss_limit': '已达每日止损',
    'daily_profit_limit': '已达每日止盈',
    'consecutive_losses': '连续亏损暂停',
}


def _day_start(now):
    return int(datetime.fromtimestamp(now / 1000, timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def _daily_pnl(db, now):
    rows = db.execute("""SELECT profit FROM contracts WHERE strategy_id='event_direction'
                         AND status!='open' AND settlement_at>=?""", (_day_start(now),))
    return sum((Decimal(row['profit']) for row in rows), Decimal(0))


def _daily_pause(cfg, daily):
    if daily <= -cfg.daily_loss_limit:
        return 'daily_loss_limit'
    if cfg.daily_profit_limit is not None and daily >= cfg.daily_profit_limit:
        return 'daily_profit_limit'
    return None


class EventRiskConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    btc_amount: Decimal = Field(default=Decimal('10'), gt=0, le=100000, decimal_places=2)
    eth_amount: Decimal = Field(default=Decimal('10'), gt=0, le=100000, decimal_places=2)
    daily_loss_limit: Decimal = Field(default=Decimal('30'), gt=0, le=100000, decimal_places=2)
    daily_profit_limit: Decimal | None = Field(default=None, gt=0, le=100000, decimal_places=2)
    consecutive_losses: int = Field(default=3, ge=1, le=100)


class EventRisk:
    @staticmethod
    def _record_decision(db, symbol, candle, decided_at, direction, result, reason, contract_id,
                         probability=None, threshold_up=None, threshold_down=None):
        """在调用方的事务里写一条最终决策。唯一键保证同根 K 线只留一条。

        v1.1 §2.1：重复收到已完成的决策时保留原结果、决策时间与订单关联，只补空关联。
        因此 ON CONFLICT 不覆盖结果/时间/原因，仅当原记录没有订单号时补上。
        否则 07:00 重放一根已拦截的 K 线会把 decided_at_ms 移到窗口边缘，
        同一笔决策被算进两个统计窗口（文档 §6.1 明确禁止）。
        """
        db.execute('''INSERT INTO event_strategy_decisions
            (strategy_id,symbol,candle_open_ms,decided_at_ms,direction,probability,
             threshold_up,threshold_down,result,reason_code,contract_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(strategy_id,symbol,candle_open_ms) DO UPDATE SET
             contract_id=COALESCE(event_strategy_decisions.contract_id, excluded.contract_id)''',
                   (STRATEGY_ID, symbol, candle, decided_at, direction,
                    str(probability) if probability is not None else None,
                    str(threshold_up) if threshold_up is not None else None,
                    str(threshold_down) if threshold_down is not None else None,
                    result, reason, contract_id))

    @staticmethod
    def _record_risk_event(db, at_ms, kind, source, reason, cfg, daily_pnl, contract_ids=None):
        """暂停/恢复与状态变更同事务写入，config_json 是触发时刻的快照。"""
        db.execute('''INSERT INTO event_strategy_risk_events
            (at_ms,kind,source,reason,config_json,daily_pnl,contract_ids)
            VALUES (?,?,?,?,?,?,?)''',
                   (at_ms, kind, source, reason, cfg.model_dump_json(), str(daily_pnl),
                    json.dumps(contract_ids) if contract_ids is not None else None))

    def record_error(self, symbol, stage, error, candle=None, *, collection_started_at_ms=None):
        """记录失败尝试，行情失败同时开启或延续该标的采集缺口。"""
        now = int(time.time() * 1000)
        with self.contracts._db() as db:
            gap_id = None
            if collection_started_at_ms is not None:
                db.execute('''INSERT INTO event_strategy_collection_gaps(symbol, started_at_ms)
                    VALUES (?, ?) ON CONFLICT(symbol) WHERE recovered_at_ms IS NULL DO NOTHING''',
                           (symbol, collection_started_at_ms))
                gap_id = db.execute('''SELECT id FROM event_strategy_collection_gaps
                    WHERE symbol=? AND recovered_at_ms IS NULL''', (symbol,)).fetchone()['id']
            db.execute('''INSERT INTO event_strategy_errors
                (at_ms,symbol,stage,error_class,candle_open_ms,collection_gap_id) VALUES (?,?,?,?,?,?)''',
                       (now, symbol, stage, type(error).__name__, candle, gap_id))

    def record_collection_success(self, symbol):
        """采集和信号评估成功后结束该标的缺口，包括同一根 K 线的重复轮询。"""
        now = int(time.time() * 1000)
        with self.contracts._db() as db:
            db.execute('''UPDATE event_strategy_collection_gaps SET recovered_at_ms=?
                WHERE symbol=? AND recovered_at_ms IS NULL AND started_at_ms<=?''',
                       (now, symbol, now))

    def record_hold(self, symbol, candle, decision):
        """HOLD 不经过风控，但也是一次最终决策，单独写一条供诊断统计。"""
        decided_at = int(time.time() * 1000)
        with self.contracts._db() as db:
            self._record_decision(db, symbol, candle, decided_at, 'HOLD', 'hold', None, None,
                                  probability=decision.get('up_probability_uncalibrated'),
                                  threshold_up=decision.get('threshold_up'),
                                  threshold_down=decision.get('threshold_down'))

    def __init__(self, contracts):
        self.contracts = contracts
        with contracts._db() as db:
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS event_signal_unique ON contracts(strategy_id,symbol,signal_candle) WHERE strategy_id IS NOT NULL')
            db.execute('CREATE TABLE IF NOT EXISTS event_strategy_state (id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, paused TEXT, streak_reset_id INTEGER NOT NULL DEFAULT 0)')
            state_cols = {r['name'] for r in db.execute('PRAGMA table_info(event_strategy_state)')}
            if 'streak_reset_at' not in state_cols:
                db.execute('ALTER TABLE event_strategy_state ADD COLUMN streak_reset_at INTEGER NOT NULL DEFAULT 0')
            db.execute('INSERT OR IGNORE INTO event_strategy_state(id,config) VALUES (1,?)', (EventRiskConfig().model_dump_json(),))
            # 运营一期：配置保存与恢复分开审计。actor 只有项目提供可信身份时才写；当前恒为 NULL。
            db.execute('''CREATE TABLE IF NOT EXISTS event_strategy_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL,
                action TEXT NOT NULL, channel TEXT NOT NULL, actor TEXT,
                before_json TEXT, after_json TEXT, result TEXT NOT NULL, reason TEXT)''')

    @staticmethod
    def _record_audit(db, at_ms, action, channel, actor, before, after, result, reason=None):
        db.execute('''INSERT INTO event_strategy_audit
            (at_ms,action,channel,actor,before_json,after_json,result,reason)
            VALUES (?,?,?,?,?,?,?,?)''',
                   (at_ms, action, channel, actor,
                    json.dumps(before, ensure_ascii=False) if before is not None else None,
                    json.dumps(after, ensure_ascii=False) if after is not None else None,
                    result, reason))

    def status(self):
        now = int(time.time() * 1000)
        with self.contracts._db() as db:
            db.execute('BEGIN')
            status = self._status(db)
            return {**status, 'resume_preview': self._resume_preview(db, status, now)}

    def _resume_preview(self, db, status, now):
        """恢复确认页展示的当前事实；最终仍由 POST 在事务内重新校验。"""
        cfg = EventRiskConfig.model_validate(status['config'])
        daily = _daily_pnl(db, now)
        overdue_count = db.execute(
            "SELECT COUNT(*) FROM contracts WHERE status='open' AND expires_at<=?", (now,)).fetchone()[0]
        blockers = []
        if overdue_count:
            blockers.append({'code': 'settlement_pending', 'label': '存在到期待结算订单',
                             'count': overdue_count})
        reason = _daily_pause(cfg, daily)
        if reason:
            field = 'daily_profit_limit' if reason == 'daily_profit_limit' else 'daily_loss_limit'
            blockers.append({'code': reason, 'label': _PAUSE_LABELS.get(reason, reason),
                             'limit': status['config'][field], 'daily_pnl': str(daily)})
        return {'pause_reason': status['paused'], 'daily_pnl': str(daily),
                'daily_loss_limit': status['config']['daily_loss_limit'],
                'daily_profit_limit': status['config']['daily_profit_limit'],
                'overdue_count': overdue_count, 'blockers': blockers,
                'can_resume': not blockers}

    @staticmethod
    def _status(db):
        row = dict(db.execute('SELECT * FROM event_strategy_state WHERE id=1').fetchone())
        row['config'] = EventRiskConfig.model_validate_json(row['config']).model_dump(mode='json')
        return row

    def configure(self, data, *, resume=False, channel='web', actor=None):
        """保存配置本身不改变暂停状态；resume=True 仅为兼容旧页面调用。"""
        cfg = EventRiskConfig.model_validate(data)
        with self.contracts._db() as db:
            db.execute('BEGIN IMMEDIATE')
            before = self._status(db)
            db.execute('UPDATE event_strategy_state SET config=? WHERE id=1', (cfg.model_dump_json(),))
            now = int(time.time() * 1000)
            self._record_audit(db, now, 'configure', channel, actor,
                               before['config'], cfg.model_dump(mode='json'),
                               'saved', None)
            if not resume:
                status = self._status(db)
                return {**status, 'resume_preview': self._resume_preview(db, status, now),
                        'resume_blocked': None}
            blocked = self._resume(db, cfg, now, source='confirm_save')
            status = self._status(db)
            self._record_audit(db, now, 'resume', 'confirm_save', actor,
                               before['paused'], status['paused'],
                               'blocked' if blocked else 'resumed', blocked)
            return {**status, 'resume_preview': self._resume_preview(db, status, now),
                    'resume_blocked': blocked}

    def resume(self, *, channel='web', actor=None):
        # resume_blocked 审计事件必须随事务提交：先让 with 正常结束，
        # 再在事务外抛出 409，否则 ValueError 会把事件一起回滚掉。
        marker = None
        with self.contracts._db() as db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time.time() * 1000)
            status = self._status(db)
            blocked = self._resume(db, EventRiskConfig.model_validate(status['config']), now)
            marker = blocked
            after = self._status(db)
            self._record_audit(db, now, 'resume', channel, actor,
                               status['paused'], after['paused'],
                               'blocked' if blocked else 'resumed', blocked)
            result = {**after, 'resume_preview': self._resume_preview(db, after, now),
                      'resume_blocked': blocked}
        if marker == 'settlement_pending':
            raise ValueError('存在到期未结算订单，请等待结算后恢复')
        return result

    def audit(self, page=1, page_size=20, action=None):
        offsets = (page - 1) * page_size
        with self.contracts._db() as db:
            db.execute('BEGIN')
            where = ' WHERE action=?' if action else ''
            params = (action,) if action else ()
            total = db.execute(f'SELECT COUNT(*) FROM event_strategy_audit{where}', params).fetchone()[0]
            rows = [dict(r) for r in db.execute(
                f'''SELECT * FROM event_strategy_audit{where}
                    ORDER BY at_ms DESC,id DESC LIMIT ? OFFSET ?''',
                (*params, page_size, offsets))]
        pages = max(1, (total + page_size - 1) // page_size)
        return {'events': rows, 'pagination': {'page': min(page, pages), 'pages': pages, 'matches': total}}

    @staticmethod
    def _has_overdue(db, now):
        # 共用账本：手动单和自动单到期未结算都阻止新开仓/恢复。
        return db.execute("""SELECT 1 FROM contracts
                             WHERE status='open' AND expires_at<=? LIMIT 1""", (now,)).fetchone() is not None

    def _resume(self, db, cfg, now, source='manual'):
        if self._has_overdue(db, now):
            self._record_risk_event(db, now, 'resume_blocked', source, 'settlement_pending',
                                    cfg, _daily_pnl(db, now))
            return 'settlement_pending'
        daily = _daily_pnl(db, now)
        reason = _daily_pause(cfg, daily)
        if reason:
            db.execute('UPDATE event_strategy_state SET paused=? WHERE id=1', (reason,))
            self._record_risk_event(db, now, 'pause', source, reason, cfg, daily)
            return reason
        max_id = db.execute("SELECT COALESCE(MAX(id),0) FROM contracts WHERE strategy_id='event_direction' AND status!='open'").fetchone()[0]
        db.execute("""UPDATE event_strategy_state SET paused=NULL,streak_reset_id=?,streak_reset_at=?
                      WHERE id=1 AND paused IS NOT NULL""", (max_id, now))
        self._record_risk_event(db, now, 'resume', source, None, cfg, daily)
        return None

    def open_signal(self, symbol, direction, candle, decision=None):
        """处理一根已收盘 K 线的方向信号。decision 是决策上下文（分数/阈值），
        由调用方传入并记录；风控拦截、开仓与决策在同一事务内落库。
        """
        if symbol not in ('BTCUSDT', 'ETHUSDT') or direction not in ('UP', 'DOWN'):
            raise ValueError('invalid signal')
        decision = decision or {}
        quote = self.contracts.quote(symbol)
        now = int(time.time() * 1000)
        if abs(now - quote['time']) > 2000 or now - (candle + 60000) > 120000 or candle + 60000 > now:
            raise ValueError('stale quote or candle')
        with self.contracts._db() as db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time.time() * 1000)
            if abs(now - quote['time']) > 2000 or now - (candle + 60000) > 120000:
                raise ValueError('stale quote or candle after waiting for lock')

            def finish(outcome):
                # 每个分支都在这里写最终决策，blocked 用 reason，opened 带订单号。
                blocked = outcome['status'] != 'opened'
                self._record_decision(
                    db, symbol, candle, now, direction,
                    'blocked' if blocked else 'opened',
                    outcome.get('reason'), outcome.get('id'),
                    probability=decision.get('up_probability_uncalibrated'),
                    threshold_up=decision.get('threshold_up'),
                    threshold_down=decision.get('threshold_down'),
                )
                return outcome

            state = db.execute('SELECT * FROM event_strategy_state WHERE id=1').fetchone()
            cfg = EventRiskConfig.model_validate_json(state['config'])
            # 幂等闸门必须在暂停检查之前：暂停期间重放旧账本已有的订单时，
            # 若先看 paused 就会给历史 K 线补写一条错误的 blocked 决策。
            # 第一道闸门看「决策」而不是「订单」：被风控拦截的信号只有决策、没有订单，
            # 若只查 contracts，恢复后重放这根 K 线会漏过去重新开仓，并由 COALESCE 把新订单
            # 补挂到原 blocked 决策上。任何已落库的最终决策（opened/blocked/hold）都直接短路。
            prior = db.execute("""SELECT contract_id, result FROM event_strategy_decisions
                                  WHERE strategy_id=? AND symbol=? AND candle_open_ms=?""",
                               (STRATEGY_ID, symbol, candle)).fetchone()
            if prior:
                # 已有订单关联的重复信号沿用旧 reason，保持既有接口语义。
                return {'status': 'skipped',
                        'reason': 'duplicate_signal' if prior['contract_id'] else 'duplicate_decision'}
            if db.execute("SELECT 1 FROM contracts WHERE strategy_id='event_direction' AND symbol=? AND signal_candle=?", (symbol, candle)).fetchone():
                # 重启后认领已有账本：这根 K 线已有订单，不重复写决策，避免被误记成新信号。
                return {'status': 'skipped', 'reason': 'duplicate_signal'}
            if state['paused']:
                return finish({'status': 'paused', 'reason': state['paused']})
            if db.execute("SELECT 1 FROM contracts WHERE strategy_id='event_direction' AND symbol=? AND status='open'", (symbol,)).fetchone():
                return finish({'status': 'skipped', 'reason': 'open_position'})
            # Pending settlements block new positions: risk cannot be reliably assessed.
            if self._has_overdue(db, now):
                return finish({'status': 'skipped', 'reason': 'settlement_pending'})
            settled = db.execute("SELECT id,status,profit,settlement_at,expires_at FROM contracts WHERE strategy_id='event_direction' AND status!='open' ORDER BY expires_at DESC,id DESC").fetchall()
            daily = _daily_pnl(db, now)
            streak = 0
            for row in settled:
                if row['expires_at'] <= state['streak_reset_at'] or row['status'] != 'loss':
                    break
                streak += 1
            reason = _daily_pause(cfg, daily)
            if reason is None and streak >= cfg.consecutive_losses:
                reason = 'consecutive_losses'
            if reason:
                db.execute('UPDATE event_strategy_state SET paused=? WHERE id=1', (reason,))
                involved = [row['id'] for row in settled if row['status'] == 'loss'][:cfg.consecutive_losses] if reason == 'consecutive_losses' else None
                self._record_risk_event(db, now, 'pause', 'signal', reason, cfg, daily, involved)
                return finish({'status': 'paused', 'reason': reason})
            amount = cfg.btc_amount if symbol == 'BTCUSDT' else cfg.eth_amount
            # Count pending stakes as potential loss to avoid exceeding the daily limit.
            reserved = sum((Decimal(r['amount']) for r in db.execute("SELECT amount FROM contracts WHERE strategy_id='event_direction' AND status='open'")), Decimal(0))
            if -daily + reserved + amount > cfg.daily_loss_limit:
                return finish({'status': 'skipped', 'reason': 'daily_risk_budget'})
            if amount > self.contracts._account(db)['available_balance']:
                return finish({'status': 'skipped', 'reason': 'insufficient_balance'})
            cur = db.execute("INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,price_source,strategy_id,signal_candle) VALUES (?,?,?,?,?,?,?,?,?,?)", (symbol,direction,str(amount),'0.8',quote['price'],now,now+600000,'usdm_futures','event_direction',candle))
            return finish({'status': 'opened', 'id': cur.lastrowid})
