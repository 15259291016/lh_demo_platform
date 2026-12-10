"""Local paper event contracts, independent of Binance trading accounts."""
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


class EventContracts:
    def __init__(self, root):
        self._stop = threading.Event()
        self._worker = None
        self.path = Path(root) / 'runtime' / 'binance_event_paper.sqlite3'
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
        client = Client(api_key=None, api_secret=None, requests_params={'timeout': 8}, ping=False)
        client.API_URL = 'https://data-api.binance.vision/api'
        return client

    def quote(self, symbol):
        if symbol not in ('BTCUSDT', 'ETHUSDT'):
            raise ValueError('仅支持 BTCUSDT 和 ETHUSDT')
        row = self._client().futures_recent_trades(symbol=symbol, limit=1)[-1]
        return {'symbol': symbol, 'price': str(row['price']), 'time': int(row['time']),
                'source': 'Binance U本位永续合约主网公开成交价'}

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
        q = self.quote(symbol)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time.time() * 1000)
            if abs(now - q['time']) > 30000:
                raise ValueError('行情已过期，请稍后重试')
            if value > self._account(db)['available_balance']:
                raise ValueError('事件合约模拟账户可用余额不足')
            cur = db.execute('INSERT INTO contracts (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at,price_source) VALUES (?,?,?,?,?,?,?,?)',
                             (symbol, direction, str(value), '0.8', q['price'], now, now + 600000, 'usdm_futures'))
            return dict(db.execute('SELECT * FROM contracts WHERE id=?', (cur.lastrowid,)).fetchone())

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

    def stop_settlement_worker(self):
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=10)

    def settle_due(self):
        now = int(time.time() * 1000)
        with self._db() as db:
            due = db.execute("SELECT * FROM contracts WHERE status='open' AND expires_at<=?", (now,)).fetchall()
        errors = []
        for row in due:
            try:
                client = self._client()
                if row['price_source'] == 'spot':
                    trades = client.get_aggregate_trades(symbol=row['symbol'], startTime=row['expires_at'], limit=1)
                elif row['price_source'] == 'usdm_futures':
                    trades = client.futures_aggregate_trades(symbol=row['symbol'], startTime=row['expires_at'], limit=1)
                else:
                    raise ValueError('unknown price source')
                if not trades or int(trades[0]['T']) < row['expires_at']:
                    errors.append(row['id'])
                    continue
                price, stamp = Decimal(trades[0]['p']), int(trades[0]['T'])
                entry, amount = Decimal(row['entry_price']), Decimal(row['amount'])
                result = 'tie' if price == entry else ('win' if (price > entry) == (row['direction'] == 'UP') else 'loss')
                profit = amount * Decimal(row['payout_rate']) if result == 'win' else (-amount if result == 'loss' else Decimal('0'))
                with self._db() as db:
                    db.execute("UPDATE contracts SET status=?, settlement_price=?, settlement_at=?, settled_recorded_at=?, profit=? WHERE id=? AND status='open'", (result, str(price), stamp, int(time.time() * 1000), str(profit.quantize(Decimal('0.01'))), row['id']))
            except Exception:
                errors.append(row['id'])
                logger.warning('模拟事件合约 %s 结算行情不可用，将重试', row['id'], exc_info=True)
        return errors

    def by_id(self, contract_id):
        """按订单 ID 直接定位，不受分页/筛选影响（诊断跳转用）。"""
        with self._db() as db:
            row = db.execute('SELECT * FROM contracts WHERE id=?', (contract_id,)).fetchone()
            return dict(row) if row else None

    def list(self, *, page=1, page_size=200, source='all', symbol=None, status=None):
        errors = self.settle_due()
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
                conditions.append('strategy_id IS NOT NULL')
            elif source == 'manual':
                conditions.append('strategy_id IS NULL')
            for column, value in (('symbol', symbol), ('status', status)):
                if value is not None:
                    conditions.append(f'{column}=?')
                    params.append(value)
            where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
            matches = db.execute(f'SELECT COUNT(*) FROM contracts{where}', params).fetchone()[0]
            pages = max(1, (matches + page_size - 1) // page_size)
            page = min(page, pages)
            rows = [dict(row) for row in db.execute(
                f'SELECT * FROM contracts{where} ORDER BY id DESC LIMIT ? OFFSET ?',
                (*params, page_size, (page - 1) * page_size),
            )]
            account = self._account(db)
        return {
            'contracts': rows, 'settlement_errors': errors, 'server_time': now, 'account': account,
            'summary': summary, 'pagination': {'page': page, 'pages': pages, 'matches': matches},
        }
