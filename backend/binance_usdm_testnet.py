"""Shared, testnet-only BTCUSDT perpetual execution for two strategy processes."""
import hashlib
import json
import logging
import os
import sqlite3
from contextlib import closing
from decimal import Decimal

from binance.client import Client
from binance.exceptions import BinanceAPIException

from btc_perpetual_backtest import BAR_MS, cost_adjusted_entry
from btc_perpetual_regime import range_entry

SYMBOL = 'BTCUSDT'
DEMO_FUTURES_URL = 'https://testnet.binancefuture.com/fapi'
LOG = logging.getLogger(__name__)
ENTRY_WINDOW_MS = 60_000
RECV_WINDOW_MS = 5_000
STRATEGY_PREFIX = {'btc_perpetual': 'fast', 'btc_range': 'range',
                   'btc_fast_attack': 'attack', 'demo_sma_crossover': 'sma'}


class TestnetExecution:
    @staticmethod
    def demo_client(settings):
        section = settings.get('BINANCE_FUTURES_TESTNET', {})
        api_key = section.get('API_Key') or os.getenv('BINANCE_FUTURES_TESTNET_API_KEY')
        api_secret = section.get('Secret_Key') or os.getenv('BINANCE_FUTURES_TESTNET_SECRET_KEY')
        if not api_key or not api_secret:
            raise ValueError('Configure the USD-M testnet credentials in BINANCE_FUTURES_TESTNET')
        client = Client(api_key, api_secret, testnet=True, ping=False, requests_params={'timeout': 10})
        # python-binance 1.0.29 uses the legacy testnet URL by default.
        client.FUTURES_TESTNET_URL = DEMO_FUTURES_URL
        return client, hashlib.sha256(api_key.encode()).hexdigest()

    @classmethod
    def connect(cls, root, settings):
        client, fingerprint = cls.demo_client(settings)
        try:
            if client.futures_get_position_mode()['dualSidePosition'] is not False:
                raise ValueError('USD-M testnet execution requires one-way position mode')
            if client.futures_account().get('canTrade') is False:
                raise ValueError('USD-M testnet account cannot trade')
            return cls(client, root / 'runtime' / 'binance_usdm_testnet.json', fingerprint)
        except Exception:
            client.close_connection()
            raise

    def __init__(self, client, state_path, fingerprint):
        self.client = client
        self.state_path = state_path
        self.fingerprint = fingerprint
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        symbols = client.futures_exchange_info()['symbols']
        symbol = next(row for row in symbols if row['symbol'] == SYMBOL)
        if symbol['status'] != 'TRADING' or symbol['contractType'] != 'PERPETUAL':
            raise ValueError('BTCUSDT perpetual is unavailable on USD-M testnet')
        filters = {row['filterType']: row for row in symbol['filters']}
        self.lot_size = [filters['LOT_SIZE'], filters['MARKET_LOT_SIZE']]
        self.min_notional = Decimal(filters['MIN_NOTIONAL']['notional'])

    def _save(self, state):
        temporary = self.state_path.with_suffix('.tmp')
        with temporary.open('w', encoding='utf-8') as handle:
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.state_path)

    def _position(self):
        positions = self.client.futures_position_information(symbol=SYMBOL)
        if any(row['positionSide'] != 'BOTH' for row in positions):
            raise ValueError('BTCUSDT position mode changed; execution halted')
        return sum((Decimal(row['positionAmt']) for row in positions), Decimal(0))

    def _reference_price(self, side):
        book = self.client.futures_orderbook_ticker(symbol=SYMBOL)
        price = Decimal(book['askPrice' if side == 'BUY' else 'bidPrice'])
        if not price.is_finite() or price <= 0:
            raise ValueError('invalid BTCUSDT book price')
        return price

    def _size(self, price, cfg):
        steps = [Decimal(row['stepSize']) for row in self.lot_size if Decimal(row['stepSize']) > 0]
        step = max(steps)
        adjusted = price * (1 + Decimal(str(cfg.slippage_rate)))
        limit = min(cfg.testnet_order_notional_cap_usdt / adjusted,
                    *(Decimal(row['maxQty']) for row in self.lot_size))
        quantity = (limit // step) * step
        if (quantity <= 0 or any(quantity % s for s in steps)
                or any(quantity < Decimal(row['minQty']) for row in self.lot_size)
                or quantity * price < self.min_notional):
            raise ValueError('configured notional cap is too small for the BTCUSDT market order filters')
        return format(quantity, 'f')

    def check_order(self, cfg):
        price = self._reference_price('BUY')
        quantity = self._size(price, cfg)
        self.client.futures_create_test_order(symbol=SYMBOL, side='BUY', type='MARKET',
                                              quantity=quantity, recvWindow=RECV_WINDOW_MS)
        LOG.info('USD-M testnet order validation accepted symbol=%s quantity=%s', SYMBOL, quantity)

    def _reconcile_entry(self, state, active, now_ms):
        try:
            order = self.client.futures_get_order(symbol=SYMBOL, origClientOrderId=active['id'])
        except BinanceAPIException as exc:
            if exc.code != -2013:
                raise
            if now_ms > active['submitted_at'] + ENTRY_WINDOW_MS and not self._position():
                state['active'] = None
                self._save(state)
            return
        if order['status'] not in {'FILLED', 'EXPIRED', 'EXPIRED_IN_MATCH', 'CANCELED', 'REJECTED'}:
            return
        self._record_entry_result(state, active, order)

    def _record_entry_result(self, state, active, order):
        quantity = Decimal(order['executedQty'])
        if quantity > 0:
            active['filled_quantity'] = str(quantity)
            active['opened_at'] = int(order['updateTime'])
            LOG.info('testnet entry owner=%s id=%s filled=%s', active['owner'], active['id'], quantity)
        else:
            state['active'] = None
        self._save(state)

    def _manage_position(self, state, active, now_ms):
        position = self._position()
        if position == 0:
            state['active'] = None
            self._save(state)
            return
        direction = 1 if active['side'] == 'BUY' else -1
        if not 0 < position * direction <= Decimal(active['filled_quantity']):
            raise ValueError('BTCUSDT position differs from strategy fill; execution halted')
        if not active.get('exit_reason'):
            mark = Decimal(self.client.futures_mark_price(symbol=SYMBOL)['markPrice'])
            if not mark.is_finite() or mark <= 0:
                raise ValueError('invalid BTCUSDT mark price')
            if (mark - Decimal(active['stop'])) * direction <= 0:
                active['exit_reason'] = 'stop'
            elif (mark - Decimal(active['target'])) * direction >= 0:
                active['exit_reason'] = 'target'
            elif now_ms >= active['opened_at'] + active['max_bars'] * active.get('bar_ms', BAR_MS):
                active['exit_reason'] = 'timeout'
            else:
                return
            self._save(state)
        active['exit_attempt'] = active.get('exit_attempt', 0) + 1
        self._save(state)
        self.client.futures_create_order(symbol=SYMBOL, side='SELL' if direction > 0 else 'BUY',
                                         type='MARKET', quantity=format(abs(position), 'f'),
                                         reduceOnly='true', newOrderRespType='RESULT',
                                         newClientOrderId=f"{active['id']}-x{active['exit_attempt']}",
                                         recvWindow=RECV_WINDOW_MS)
        LOG.info('testnet exit owner=%s id=%s reason=%s', active['owner'], active['id'], active['exit_reason'])

    def _entry(self, state, strategy, cfg, bar, signal, now_ms, bar_ms):
        closed_at = bar + bar_ms
        if not closed_at <= now_ms < closed_at + ENTRY_WINDOW_MS:
            return
        order_signal = signal['signal']
        if order_signal not in ('BUY_SIGNAL', 'SELL_SIGNAL') or bar <= state['bars'].get(strategy, -1):
            return
        if self._position() or self.client.futures_get_open_orders(symbol=SYMBOL):
            LOG.warning('skipping entry: existing BTCUSDT position or open order')
            return
        side = 'BUY' if order_signal == 'BUY_SIGNAL' else 'SELL'
        price = self._reference_price(side)
        validate_entry = range_entry if strategy == 'btc_range' else cost_adjusted_entry
        if validate_entry(signal, float(price), cfg) is None:
            LOG.info('testnet entry skipped by cost-adjusted reward/risk check')
            return
        quantity = self._size(price, cfg)
        active = {
            'id': f'lh-{STRATEGY_PREFIX[strategy]}-{bar}',
            'owner': strategy, 'side': side, 'submitted_at': now_ms,
            'stop': str(signal['stop_reference']), 'target': str(signal['target_reference']),
            'max_bars': signal['max_bars'], 'bar_ms': bar_ms,
        }
        state['active'] = active
        state['bars'][strategy] = bar
        self._save(state)
        order = self.client.futures_create_order(symbol=SYMBOL, side=side, type='MARKET',
                                                quantity=quantity, newClientOrderId=active['id'],
                                                newOrderRespType='RESULT', recvWindow=RECV_WINDOW_MS)
        if order['status'] == 'FILLED':
            self._record_entry_result(state, active, order)

    def tick(self, strategy, cfg, now_ms, *, bar=None, signal=None, bar_ms=BAR_MS):
        # SQLite supplies a process-wide lock. The separate intent file survives
        # a crash or ambiguous exchange response before the lock is released.
        lock_path = self.state_path.with_suffix('.lock.sqlite3')
        with closing(sqlite3.connect(lock_path, timeout=0.2)) as lock:
            try:
                lock.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                return
            if self.state_path.exists():
                state = json.loads(self.state_path.read_text(encoding='utf-8'))
            else:
                state = {'account': self.fingerprint, 'active': None, 'bars': {}}
            if state['account'] != self.fingerprint:
                raise ValueError('USD-M execution state belongs to different testnet credentials')
            active = state['active']
            if active is not None:
                if 'filled_quantity' in active:
                    self._manage_position(state, active, now_ms)
                else:
                    self._reconcile_entry(state, active, now_ms)
            elif signal is not None:
                self._entry(state, strategy, cfg, bar, signal, now_ms, bar_ms)
