"""Local paper event contracts, independent of Binance trading accounts."""
import sqlite3
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from binance.client import Client


class EventContracts:
    def __init__(self, root):
        self.path = Path(root) / 'runtime' / 'binance_event_paper.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS contracts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, direction TEXT NOT NULL,
                amount TEXT NOT NULL, payout_rate TEXT NOT NULL, entry_price TEXT NOT NULL,
                opened_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'open', settlement_price TEXT, settlement_at INTEGER,
                profit TEXT)''')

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
        row = self._client().get_recent_trades(symbol=symbol, limit=1)[-1]
        return {'symbol': symbol, 'price': str(row['price']), 'time': int(row['time']),
                'source': 'Binance 现货主网公开成交价'}

    def open(self, symbol, direction, amount):
        if direction not in ('UP', 'DOWN'):
            raise ValueError('方向必须为 UP 或 DOWN')
        value = Decimal(str(amount))
        if not value.is_finite() or value <= 0 or value > 100000 or value.as_tuple().exponent < -2:
            raise ValueError('模拟金额须大于 0、最多两位小数且不超过 100000 USDT')
        q = self.quote(symbol)
        now = int(time.time() * 1000)
        if abs(now - q['time']) > 30000:
            raise ValueError('行情已过期，请稍后重试')
        with self._db() as db:
            cur = db.execute('INSERT INTO contracts (symbol,direction,amount,payout_rate,entry_price,opened_at,expires_at) VALUES (?,?,?,?,?,?,?)',
                             (symbol, direction, str(value), '0.8', q['price'], now, now + 600000))
            return dict(db.execute('SELECT * FROM contracts WHERE id=?', (cur.lastrowid,)).fetchone())

    def list(self):
        now = int(time.time() * 1000)
        with self._db() as db:
            due = db.execute("SELECT * FROM contracts WHERE status='open' AND expires_at<=?", (now,)).fetchall()
        errors = []
        for row in due:
            try:
                trades = self._client().get_aggregate_trades(symbol=row['symbol'], startTime=row['expires_at'], limit=1)
                if not trades or int(trades[0]['T']) < row['expires_at']:
                    continue
                price, stamp = Decimal(trades[0]['p']), int(trades[0]['T'])
                entry, amount = Decimal(row['entry_price']), Decimal(row['amount'])
                result = 'tie' if price == entry else ('win' if (price > entry) == (row['direction'] == 'UP') else 'loss')
                profit = amount * Decimal(row['payout_rate']) if result == 'win' else (-amount if result == 'loss' else Decimal('0'))
                with self._db() as db:
                    db.execute("UPDATE contracts SET status=?, settlement_price=?, settlement_at=?, profit=? WHERE id=? AND status='open'", (result, str(price), stamp, str(profit.quantize(Decimal('0.01'))), row['id']))
            except Exception:
                errors.append(row['id'])
        with self._db() as db:
            rows = [dict(row) for row in db.execute('SELECT * FROM contracts ORDER BY id DESC LIMIT 200')]
        return {'contracts': rows, 'settlement_errors': errors, 'server_time': now}
