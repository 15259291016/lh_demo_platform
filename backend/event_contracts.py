"""Local paper event contracts, independent of Binance trading accounts.

一期 P0 口径：
  * 新模拟单、K 线、开仓报价和结算都使用 Binance U 本位永续主网公开行情，
    旧现货模拟单继续按订单记录的 spot 来源结算，不做跨市场自动兜底。
  * 行情健康由后台采样和订单执行路径写入 event_market_quotes；查询只读。
  * 结算失败留在 open、占用本金，按 15/30/60s 退避重试；领取租约和条件更新
    保证同一订单只入账一次，进程重启后可继续。
"""
import os
import sqlite3
import logging
import threading
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from binance.client import Client

logger = logging.getLogger(__name__)
INITIAL_BALANCE = Decimal('500.00')

SPOT_API_URL = 'https://data-api.binance.vision/api'
FUTURES_API_URL = 'https://fapi.binance.com/fapi'
FUTURES_SOURCE = 'usdm_futures'
QUOTE_DISPLAY_FRESH_MS = 30_000
SETTLE_BASE_MS = 15_000
SETTLE_MAX_MS = 60_000
SETTLE_LEASE_MS = 45_000


class MarketUnavailable(ValueError):
    """行情读取失败或报价超过入口时效；调用方不得用缓存价开仓。"""

    def __init__(self, message, failure_code=None):
        super().__init__(message)
        self.failure_code = failure_code or type(self).__name__


class SettlementTradeUnavailable(Exception):
    """到期后还没有合格成交；按失败类别记录并退避重试。"""

    def __init__(self, failure_code):
        super().__init__(failure_code)
        self.failure_code = failure_code


class EventContracts:
    def __init__(self, root):
        self._stop = threading.Event()
        self._worker = None
        self._sampler = None
        # 验收/回退可用 BINANCE_EVENT_DB 指向隔离账本；默认仍是项目运行账本。
        override = os.getenv('BINANCE_EVENT_DB', '').strip()
        self.path = Path(override) if override else Path(root) / 'runtime' / 'binance_event_paper.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS contracts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, direction TEXT NOT NULL,
                amount TEXT NOT NULL, payout_rate TEXT NOT NULL, entry_price TEXT NOT NULL,
                opened_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'open', settlement_price TEXT, settlement_at INTEGER,
                profit TEXT)''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(contracts)')}
            if 'price_source' not in columns:
                db.execute("ALTER TABLE contracts ADD COLUMN price_source TEXT NOT NULL DEFAULT 'spot' ")
            if 'settled_recorded_at' not in columns:
                db.execute('ALTER TABLE contracts ADD COLUMN settled_recorded_at INTEGER')
            if 'strategy_id' not in columns:
                db.execute('ALTER TABLE contracts ADD COLUMN strategy_id TEXT')
            if 'signal_candle' not in columns:
                db.execute('ALTER TABLE contracts ADD COLUMN signal_candle INTEGER')
            # 诊断记录：与账本同库同事务，旧账本能直接升级（都是 CREATE IF NOT EXISTS）。
            # 金额一律 TEXT 存 Decimal 字符串，时间一律 UTC 毫秒。
            db.execute('''CREATE TABLE IF NOT EXISTS event_strategy_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id TEXT NOT NULL, symbol TEXT NOT NULL, candle_open_ms INTEGER NOT NULL,
                decided_at_ms INTEGER NOT NULL, direction TEXT NOT NULL,
                probability TEXT, threshold_up TEXT, threshold_down TEXT,
                result TEXT NOT NULL, reason_code TEXT, contract_id INTEGER,
                UNIQUE(strategy_id, symbol, candle_open_ms))''')
            db.execute('CREATE INDEX IF NOT EXISTS event_decisions_time ON event_strategy_decisions(decided_at_ms)')
            db.execute('''CREATE TABLE IF NOT EXISTS event_strategy_risk_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL,
                kind TEXT NOT NULL, source TEXT NOT NULL, reason TEXT,
                config_json TEXT NOT NULL, daily_pnl TEXT NOT NULL, contract_ids TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS event_risk_events_time ON event_strategy_risk_events(at_ms)')
            db.execute('''CREATE TABLE IF NOT EXISTS event_strategy_errors (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL,
                symbol TEXT, stage TEXT NOT NULL, error_class TEXT NOT NULL, candle_open_ms INTEGER)''')
            db.execute('CREATE INDEX IF NOT EXISTS event_errors_time ON event_strategy_errors(at_ms)')
            db.execute('''CREATE TABLE IF NOT EXISTS event_strategy_collection_gaps (
                id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, started_at_ms INTEGER NOT NULL,
                recovered_at_ms INTEGER)''')
            db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS event_collection_open_symbol
                ON event_strategy_collection_gaps(symbol) WHERE recovered_at_ms IS NULL''')
            db.execute('''CREATE INDEX IF NOT EXISTS event_collection_gap_time
                ON event_strategy_collection_gaps(started_at_ms)''')
            error_columns = {row['name'] for row in db.execute('PRAGMA table_info(event_strategy_errors)')}
            if 'collection_gap_id' not in error_columns:
                db.execute('ALTER TABLE event_strategy_errors ADD COLUMN collection_gap_id INTEGER')
            db.execute('''CREATE TABLE IF NOT EXISTS paper_account (
                id INTEGER PRIMARY KEY CHECK(id=1), initial_balance TEXT NOT NULL)''')
            db.execute('INSERT OR IGNORE INTO paper_account (id, initial_balance) VALUES (1, ?)',
                       (str(INITIAL_BALANCE),))
            # 一期新增：行情健康（后台采样/开仓路径写，查询只读）。
            db.execute('''CREATE TABLE IF NOT EXISTS event_market_quotes (
                symbol TEXT PRIMARY KEY, source TEXT NOT NULL, status TEXT NOT NULL,
                last_price TEXT, last_trade_at_ms INTEGER, last_success_at_ms INTEGER,
                last_attempt_at_ms INTEGER NOT NULL, failure_code TEXT,
                failure_count INTEGER NOT NULL DEFAULT 0)''')
            # 一期新增：结算重试状态。失败时订单仍 open、本金仍占用。
            db.execute('''CREATE TABLE IF NOT EXISTS event_settlement_attempts (
                contract_id INTEGER PRIMARY KEY, failure_code TEXT,
                last_attempt_at_ms INTEGER NOT NULL, next_attempt_at_ms INTEGER NOT NULL,
                failure_count INTEGER NOT NULL, lease_until_ms INTEGER,
                updated_at_ms INTEGER NOT NULL)''')

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _client():
        """现货公开行情 + U 本位永续主网公开行情，两条路径各自显式指定。"""
        client = Client(api_key=None, api_secret=None, requests_params={'timeout': 8}, ping=False)
        client.API_URL = SPOT_API_URL
        client.FUTURES_URL = FUTURES_API_URL
        return client

    # ── 行情健康 ────────────────────────────────────────────
    def _record_quote_success(self, symbol, source, price, trade_at, attempt_at):
        with self._db() as db:
            db.execute('''INSERT INTO event_market_quotes
                (symbol,source,status,last_price,last_trade_at_ms,last_success_at_ms,
                 last_attempt_at_ms,failure_code,failure_count)
                VALUES (?,?,'fresh',?,?,?,?,NULL,0)
                ON CONFLICT(symbol) DO UPDATE SET
                 source=excluded.source, status='fresh', last_price=excluded.last_price,
                 last_trade_at_ms=excluded.last_trade_at_ms,
                 last_success_at_ms=excluded.last_success_at_ms,
                 last_attempt_at_ms=excluded.last_attempt_at_ms,
                 failure_code=NULL, failure_count=0''',
                       (symbol, source, str(price), int(trade_at), int(attempt_at), int(attempt_at)))

    def _record_quote_failure(self, symbol, source, attempt_at, failure_code):
        with self._db() as db:
            db.execute('''INSERT INTO event_market_quotes
                (symbol,source,status,last_attempt_at_ms,failure_code,failure_count)
                VALUES (?,?,'unavailable',?,?,1)
                ON CONFLICT(symbol) DO UPDATE SET
                 source=excluded.source, status='unavailable',
                 last_attempt_at_ms=excluded.last_attempt_at_ms,
                 failure_code=excluded.failure_code,
                 failure_count=event_market_quotes.failure_count+1''',
                       (symbol, source, int(attempt_at), str(failure_code)))

    def quote(self, symbol, *, max_age_ms=None):
        """实时取 U 本位永续主网成交价；失败或超时不返回缓存价。

        max_age_ms 是下单入口的报价时效：手动 30000ms、自动 2000ms。
        不传时只做健康采样，不因展示新鲜度拒绝。
        """
        if symbol not in ('BTCUSDT', 'ETHUSDT'):
            raise ValueError('仅支持 BTCUSDT 和 ETHUSDT')
        source = 'Binance U本位永续合约主网公开成交价'
        attempt_at = int(time.time() * 1000)
        try:
            trades = self._client().futures_recent_trades(symbol=symbol, limit=1)
            if not trades:
                raise MarketUnavailable('行情无成交记录', 'no_trade')
            row = trades[-1]
            price, trade_at = str(row['price']), int(row['time'])
            if max_age_ms is not None and abs(attempt_at - trade_at) > max_age_ms:
                raise MarketUnavailable('行情已过期，请稍后重试', 'stale_quote')
        except Exception as exc:
            code = exc.failure_code if isinstance(exc, MarketUnavailable) else type(exc).__name__
            self._record_quote_failure(symbol, source, attempt_at, code)
            if isinstance(exc, MarketUnavailable):
                raise
            raise MarketUnavailable('模拟行情获取失败，请稍后重试', code) from exc
        self._record_quote_success(symbol, source, price, trade_at, attempt_at)
        return {'symbol': symbol, 'price': price, 'time': trade_at,
                'fetched_at_ms': attempt_at, 'source': source}

    def quote_status(self, symbol, as_of=None):
        """只读健康视图。fresh 用 30 秒展示阈值，自动开仓另有 2 秒校验。"""
        if symbol not in ('BTCUSDT', 'ETHUSDT'):
            raise ValueError('仅支持 BTCUSDT 和 ETHUSDT')
        as_of = int(time.time() * 1000) if as_of is None else int(as_of)
        with self._db() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT * FROM event_market_quotes WHERE symbol=?', (symbol,)).fetchone()
        if row is None:
            return {'symbol': symbol, 'status': 'unknown', 'source': FUTURES_SOURCE,
                    'last_price': None, 'last_trade_at_ms': None, 'last_success_at_ms': None,
                    'last_attempt_at_ms': None, 'failure_code': None, 'as_of_ms': as_of}
        if row['status'] == 'unavailable':
            status = 'unavailable'
        elif row['last_success_at_ms'] is None or as_of - row['last_success_at_ms'] > QUOTE_DISPLAY_FRESH_MS:
            status = 'stale'
        else:
            status = 'fresh'
        return {'symbol': symbol, 'status': status, 'source': FUTURES_SOURCE,
                'last_price': row['last_price'], 'last_trade_at_ms': row['last_trade_at_ms'],
                'last_success_at_ms': row['last_success_at_ms'],
                'last_attempt_at_ms': row['last_attempt_at_ms'],
                'failure_code': row['failure_code'], 'as_of_ms': as_of}

    def sample_quotes(self):
        """后台采样：逐标的独立更新，单标的失败不影响另一标的。"""
        for symbol in ('BTCUSDT', 'ETHUSDT'):
            try:
                self.quote(symbol)
            except Exception:
                logger.warning('事件合约行情采样失败 symbol=%s', symbol, exc_info=True)

    # ── 账户与开仓 ──────────────────────────────────────────
    @staticmethod
    def _account(db):
        initial = Decimal(db.execute('SELECT initial_balance FROM paper_account WHERE id=1').fetchone()[0])
        reserved = Decimal(0)
        profit = Decimal(0)
        for row in db.execute('SELECT status, amount, profit FROM contracts'):
            if row['status'] == 'open':
                reserved += Decimal(row['amount'])
            else:
                profit += Decimal(row['profit'])
        return {
            'initial_balance': initial, 'reserved': reserved, 'realized_pnl': profit,
            'wallet_balance': initial + profit, 'available_balance': initial + profit - reserved,
        }

    def account(self):
        with self._db() as db:
            db.execute('BEGIN')
            return self._account(db)

    def open(self, symbol, direction, amount):
        if direction not in ('UP', 'DOWN'):
            raise ValueError('方向必须为 UP 或 DOWN')
        value = Decimal(str(amount))
        if not value.is_finite() or value <= 0 or value > 100000 or value.as_tuple().exponent < -2:
            raise ValueError('模拟金额须大于 0、最多两位小数且不超过 100000 USDT')
        # 手动入口提交时重新取价，30 秒时效；不得使用健康表里的最后成功价。
        q = self.quote(symbol, max_age_ms=30000)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time.time() * 1000)
            if abs(now - q['time']) > 30000:
                raise ValueError('行情已过期，请稍后重试')
            if value > self._account(db)['available_balance']:
                raise ValueError('事件合约模拟账户可用余额不足')
            cur = db.execute('INSERT INTO contracts (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,price_source) VALUES (?,?,?,?,?,?,?,?)',
                             (symbol, direction, str(value), '0.8', q['price'], now, now + 600000, FUTURES_SOURCE))
            return dict(db.execute('SELECT * FROM contracts WHERE id=?', (cur.lastrowid,)).fetchone())

    # ── 后台结算 ────────────────────────────────────────────
    def start_settlement_worker(self, interval=15):
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()

        def run():
            while not self._stop.is_set():
                try:
                    self.settle_due()
                except Exception:
                    logger.exception('模拟事件合约结算任务异常')
                self._stop.wait(interval)

        self._worker = threading.Thread(target=run, name='paper-event-settlement', daemon=True)
        self._worker.start()

    def start_market_sampler(self, interval=30):
        """独立后台采样；页面刷新和运营查询都不触发外部行情。"""
        if self._sampler and self._sampler.is_alive():
            return
        self._stop.clear()

        def run():
            self.sample_quotes()
            while not self._stop.is_set():
                self._stop.wait(interval)
                if not self._stop.is_set():
                    self.sample_quotes()

        self._sampler = threading.Thread(target=run, name='paper-event-quote-sampler', daemon=True)
        self._sampler.start()

    def stop_settlement_worker(self):
        self._stop.set()
        for worker in (self._worker, self._sampler):
            if worker:
                worker.join(timeout=10)

    def _claim_settlement(self, contract_id, now):
        """可过期租约；只有拿到租约的调用方可以请求行情。"""
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''INSERT INTO event_settlement_attempts
                (contract_id,last_attempt_at_ms,next_attempt_at_ms,failure_count,updated_at_ms,lease_until_ms)
                SELECT ?,?,?,0,?,?
                WHERE EXISTS (SELECT 1 FROM contracts WHERE id=? AND status='open')
                ON CONFLICT(contract_id) DO UPDATE SET
                 updated_at_ms=excluded.updated_at_ms, lease_until_ms=excluded.lease_until_ms
                 WHERE (event_settlement_attempts.lease_until_ms IS NULL
                        OR event_settlement_attempts.lease_until_ms<=?)
                   AND EXISTS (SELECT 1 FROM contracts WHERE id=? AND status='open')''',
                       (contract_id, now, now, now, now + SETTLE_LEASE_MS, contract_id, now, contract_id))
            return db.total_changes > 0

    def _record_settlement_failure(self, contract_id, exc, now):
        code = exc.failure_code if isinstance(exc, SettlementTradeUnavailable) else type(exc).__name__
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT failure_count FROM event_settlement_attempts WHERE contract_id=?',
                             (contract_id,)).fetchone()
            count = (row['failure_count'] if row else 0) + 1
            delay = min(SETTLE_BASE_MS * (2 ** min(count - 1, 3)), SETTLE_MAX_MS)
            db.execute('''INSERT INTO event_settlement_attempts
                (contract_id,failure_code,last_attempt_at_ms,next_attempt_at_ms,
                 failure_count,lease_until_ms,updated_at_ms)
                VALUES (?,?,?,?,?,NULL,?)
                ON CONFLICT(contract_id) DO UPDATE SET
                 failure_code=excluded.failure_code, last_attempt_at_ms=excluded.last_attempt_at_ms,
                 next_attempt_at_ms=excluded.next_attempt_at_ms,
                 failure_count=excluded.failure_count, lease_until_ms=NULL,
                 updated_at_ms=excluded.updated_at_ms''',
                       (contract_id, code, now, now + delay, count, now))

    def settle_due(self, as_of=None):
        """按订单逐笔推进结算；网络请求期间不持有 SQLite 写锁。"""
        now = int(time.time() * 1000) if as_of is None else int(as_of)
        with self._db() as db:
            db.execute('BEGIN')
            due = db.execute('''SELECT c.* FROM contracts c
                LEFT JOIN event_settlement_attempts a ON a.contract_id=c.id
                WHERE c.status='open' AND c.expires_at<=?
                  AND (a.next_attempt_at_ms IS NULL OR a.next_attempt_at_ms<=?)''',
                             (now, now)).fetchall()
        errors = []
        for row in due:
            contract_id = row['id']
            if not self._claim_settlement(contract_id, now):
                continue
            try:
                client = self._client()
                source = row['price_source'] or 'spot'
                if source == 'spot':
                    trades = client.get_aggregate_trades(symbol=row['symbol'], startTime=row['expires_at'], limit=1)
                elif source == FUTURES_SOURCE:
                    trades = client.futures_aggregate_trades(symbol=row['symbol'], startTime=row['expires_at'], limit=1)
                else:
                    raise SettlementTradeUnavailable('unknown_price_source')
                eligible = [t for t in trades if int(t['T']) >= row['expires_at']]
                if not eligible:
                    raise SettlementTradeUnavailable('no_trade')
                first = eligible[0]
                price, trade_at = Decimal(first['p']), int(first['T'])
                entry, amount = Decimal(row['entry_price']), Decimal(row['amount'])
                result = 'tie' if price == entry else ('win' if (price > entry) == (row['direction'] == 'UP') else 'loss')
                profit = (amount * Decimal(row['payout_rate']) if result == 'win'
                          else (-amount if result == 'loss' else Decimal('0')))
                recorded_at = int(time.time() * 1000)
                with self._db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    cur = db.execute("""UPDATE contracts SET status=?, settlement_price=?, settlement_at=?,
                        settled_recorded_at=?, profit=? WHERE id=? AND status='open'""",
                                     (result, str(price), trade_at, recorded_at,
                                      str(profit.quantize(Decimal('0.01'))), contract_id))
                    if cur.rowcount:
                        db.execute('DELETE FROM event_settlement_attempts WHERE contract_id=?', (contract_id,))
                    # rowcount=0 表示另一调用方已入账，本调用方只放弃，不再改动账本。
            except Exception as exc:
                errors.append(contract_id)
                self._record_settlement_failure(contract_id, exc, now)
                logger.warning('模拟事件合约 %s 结算行情不可用，将重试', contract_id, exc_info=True)
        return errors

    # ── 只读查询 ────────────────────────────────────────────
    def by_id(self, contract_id):
        """按订单 ID 直接定位，不受分页/筛选影响（诊断跳转用）。"""
        with self._db() as db:
            db.execute('BEGIN')
            row = db.execute('''SELECT c.*, a.failure_code, a.last_attempt_at_ms,
                a.next_attempt_at_ms, a.failure_count
                FROM contracts c LEFT JOIN event_settlement_attempts a ON a.contract_id=c.id
                WHERE c.id=?''', (contract_id,)).fetchone()
            return dict(row) if row else None

    def list(self, *, page=1, page_size=200, source='all', symbol=None, status=None,
             time_field=None, from_ms=None, to_ms=None, overdue_only=False):
        """只读列表：不请求行情、不触发结算；失败状态从重试表读取。"""
        now = int(time.time() * 1000)
        with self._db() as db:
            db.execute('BEGIN')
            # Keep the counts independent of the list filters and page size.
            summary = dict(db.execute("""
                SELECT COUNT(*) AS total,
                       COUNT(strategy_id) AS strategy,
                       COUNT(*) - COUNT(strategy_id) AS manual,
                       COUNT(CASE WHEN status='open' THEN 1 END) AS pending,
                       COUNT(CASE WHEN status='win' THEN 1 END) AS wins,
                       COUNT(CASE WHEN status='loss' THEN 1 END) AS losses,
                       COUNT(CASE WHEN status='tie' THEN 1 END) AS ties
                FROM contracts
            """).fetchone())
            conditions = []
            params = []
            if source == 'strategy':
                conditions.append('c.strategy_id IS NOT NULL')
            elif source == 'manual':
                conditions.append('c.strategy_id IS NULL')
            for column, value in (('c.symbol', symbol), ('c.status', status)):
                if value is not None:
                    conditions.append(f'{column}=?')
                    params.append(value)
            column = 'c.opened_at' if time_field != 'settled' else 'c.settlement_at'
            if from_ms is not None:
                conditions.append(f'{column}>=?')
                params.append(int(from_ms))
            if to_ms is not None:
                conditions.append(f'{column}<?')
                params.append(int(to_ms))
            if overdue_only:
                conditions.append("c.status='open' AND c.expires_at<=?")
                params.append(now)
            where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
            matches = db.execute(f'SELECT COUNT(*) FROM contracts c{where}', params).fetchone()[0]
            pages = max(1, (matches + page_size - 1) // page_size)
            page = min(page, pages)
            rows = [dict(row) for row in db.execute(
                f'''SELECT c.*, a.failure_code, a.last_attempt_at_ms,
                    a.next_attempt_at_ms, a.failure_count
                    FROM contracts c LEFT JOIN event_settlement_attempts a ON a.contract_id=c.id
                    {where} ORDER BY c.id DESC LIMIT ? OFFSET ?''',
                (*params, page_size, (page - 1) * page_size),
            )]
            settlement_errors = [row['id'] for row in db.execute('''SELECT c.id FROM contracts c
                JOIN event_settlement_attempts a ON a.contract_id=c.id
                WHERE c.status='open' AND c.expires_at<=? AND a.failure_count>0 ORDER BY c.id''', (now,))]
            account = self._account(db)
        return {
            'contracts': rows, 'settlement_errors': settlement_errors, 'server_time': now,
            'account': account, 'summary': summary,
            'pagination': {'page': page, 'pages': pages, 'matches': matches},
        }
