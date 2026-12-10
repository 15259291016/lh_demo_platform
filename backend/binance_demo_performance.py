"""Read-only performance report for the two BTCUSDT Binance Demo strategies."""
import json
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from binance_usdm_testnet import STRATEGY_PREFIX, SYMBOL, TestnetExecution

DAY_MS = 86_400_000
PAGE_SIZE = 1000
ENTRY_ID = re.compile(r'lh-(' + '|'.join(STRATEGY_PREFIX.values()) + r')-\d+')
EXIT_LOG = re.compile(r'testnet exit owner=(\w+) id=(lh-[\w-]+) reason=(stop|target|timeout)$')
IDS = {prefix: strategy for strategy, prefix in STRATEGY_PREFIX.items()}


def history(fetch, start, end):
    """Read all rows in a closed interval, splitting windows when Binance caps the result."""
    rows = fetch(symbol=SYMBOL, startTime=start, endTime=end, limit=PAGE_SIZE)
    if len(rows) < PAGE_SIZE:
        return rows
    if start == end:
        raise RuntimeError('Binance returned a saturated history window')
    middle = (start + end) // 2
    return history(fetch, start, middle) + history(fetch, middle + 1, end)


def exits_from_logs(root):
    exits = defaultdict(list)
    for path in (root / 'logs' / 'binance').glob('btc_*.log'):
        if path.stem not in STRATEGY_PREFIX:
            continue
        with path.open(encoding='utf-8', errors='replace') as handle:
            for line in handle:
                match = EXIT_LOG.search(line.rstrip())
                if match and match[1] in STRATEGY_PREFIX:
                    try:
                        stamp = datetime.strptime(line[:23], '%Y-%m-%d %H:%M:%S,%f')
                    except ValueError:
                        continue
                    exits[match[2]].append((int(stamp.timestamp() * 1000), match[3]))
    return exits


def fill_totals(fills):
    qty = sum((Decimal(fill['qty']) for fill in fills), Decimal(0))
    quote = sum((Decimal(fill['qty']) * Decimal(fill['price']) for fill in fills), Decimal(0))
    fees = defaultdict(Decimal)
    for fill in fills:
        fees[fill['commissionAsset']] += Decimal(fill['commission'])
    return qty, quote / qty if qty else None, fees


def build_report(orders, fills, positions, active, exit_logs, start):
    orders = sorted(orders, key=lambda order: (int(order['time']), int(order['orderId'])))
    fills_by_order = defaultdict(list)
    for fill in fills:
        fills_by_order[int(fill['orderId'])].append(fill)
    entries = [o for o in orders if ENTRY_ID.fullmatch(o['clientOrderId'])]
    reductions = [o for o in orders if o['reduceOnly'] and Decimal(o['executedQty']) > 0]
    reductions_by_entry = defaultdict(list)
    for order in reductions:
        entry_id, marker, suffix = order['clientOrderId'].rpartition('-x')
        if marker and suffix.isdigit() and ENTRY_ID.fullmatch(entry_id):
            reductions_by_entry[entry_id].append(order)

    trades = []
    used_orders = set()
    owned_position = None
    for i, entry in enumerate(entries):
        entry_id = entry['clientOrderId']
        start_ms = int(entry['time'])
        next_ms = int(entries[i + 1]['time']) if i + 1 < len(entries) else float('inf')
        entry_fills = fills_by_order[int(entry['orderId'])]
        size, entry_price, fees = fill_totals(entry_fills)
        logs = exit_logs.get(entry_id, [])
        exits = [
            order for order in reductions_by_entry[entry_id]
            if order['side'] != entry['side'] and start_ms <= int(order['time']) < next_ms
        ]
        if not exits and size and logs:
            legacy = [
                order for order in reductions
                if '-x' not in order['clientOrderId'] and order['orderId'] not in used_orders
                and start_ms <= int(order['time']) < next_ms and order['side'] != entry['side']
                and Decimal(order['executedQty']) == size
                and any(abs(int(order['updateTime']) - stamp) <= 15_000 for stamp, _ in logs)
            ]
            if len(legacy) == 1:
                exits = legacy
                used_orders.add(legacy[0]['orderId'])
        exit_fills = [fill for order in exits for fill in fills_by_order[int(order['orderId'])]]
        closed_qty, exit_price, exit_fees = fill_totals(exit_fills)
        for asset, fee in exit_fees.items():
            fees[asset] += fee

        strategy = IDS[ENTRY_ID.fullmatch(entry_id)[1]]
        position = positions.get('BOTH')
        has_position = bool(
            active and active.get('id') == entry_id and active.get('owner') == strategy and position
            and Decimal(position['positionAmt']) * (1 if entry['side'] == 'BUY' else -1) == size - closed_qty
            and size > closed_qty
        )
        reconciled = size == Decimal(entry['executedQty']) and closed_qty == sum(
            (Decimal(order['executedQty']) for order in exits), Decimal(0)
        )
        if has_position:
            owned_position = {'strategy': strategy, 'side': entry['side'],
                              'quantity': abs(Decimal(position['positionAmt'])),
                              'entry_price': Decimal(position['entryPrice']),
                              'mark_price': Decimal(position['markPrice']),
                              'unrealized_pnl': Decimal(position['unRealizedProfit'])}
        if not reconciled or closed_qty > size:
            state = 'unmatched'
        elif size and closed_qty == size:
            state = 'closed'
        elif has_position:
            state = 'open'
        elif size:
            state = 'unmatched'
        else:
            state = 'unfilled'
        pnl = sum((Decimal(fill['realizedPnl']) for fill in exit_fills), Decimal(0))
        if start_ms >= start or state == 'open' or any(int(fill['time']) >= start for fill in exit_fills):
            trades.append({
                'id': entry_id, 'strategy': strategy, 'side': entry['side'],
                'opened_at': min((int(fill['time']) for fill in entry_fills), default=start_ms),
                'last_exit_at': max((int(fill['time']) for fill in exit_fills), default=None),
                'state': state, 'order_status': entry['status'], 'quantity': size,
                'entry_price': entry_price, 'exit_price': exit_price,
                'exit_reason': logs[-1][1] if logs and state == 'closed' else None,
                'realized_pnl': pnl if state == 'closed' else None,
                'commission_usdt': fees.get('USDT', Decimal(0)),
                'net_pnl': pnl - fees.get('USDT', Decimal(0)) if state == 'closed'
                           and not any(asset != 'USDT' and fee for asset, fee in fees.items()) else None,
            })
    summaries = {}
    for strategy in STRATEGY_PREFIX:
        rows = [row for row in trades if row['strategy'] == strategy]
        closed = [row for row in rows if row['state'] == 'closed']
        totals = [row['net_pnl'] for row in closed]
        summaries[strategy] = {
            'entries': len(rows), 'closed': len(closed),
            'unmatched': sum(row['state'] == 'unmatched' for row in rows),
            'wins': sum(value is not None and value > 0 for value in totals)
                    if all(value is not None for value in totals) else None,
            'commission_usdt': sum((row['commission_usdt'] for row in closed), Decimal(0)),
            'net_pnl': sum(totals, Decimal(0)) if all(value is not None for value in totals) else None,
        }
    return {'strategies': summaries, 'trades': trades[::-1], 'position': owned_position,
            'unattributed_position': bool(positions and not owned_position)}


def demo_performance(root, days, *, include_account=False):
    root = Path(root)
    settings = json.loads((root / 'setting.json').read_text(encoding='utf-8-sig'))
    client, fingerprint = TestnetExecution.demo_client(settings)
    try:
        end = int(client.futures_time()['serverTime'])
        start = end - days * DAY_MS
        # Include entries opened before the report window, within one day of its boundary.
        ranges = [(start - DAY_MS, start - 1), (start, end)]
        orders = [row for left, right in ranges for row in history(client.futures_get_all_orders, left, right)]
        fills = [row for left, right in ranges for row in history(client.futures_account_trades, left, right)]
        positions = {row['positionSide']: row for row in client.futures_position_information(symbol=SYMBOL)
                     if Decimal(row['positionAmt'])}
        if include_account:
            assets = client.futures_account()['assets']
    finally:
        client.close_connection()
    try:
        state = json.loads((root / 'runtime' / 'binance_usdm_testnet.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        state = {}
    active = state.get('active') if state.get('account') == fingerprint else None
    report = {'start': start, 'as_of': end, **build_report(orders, fills, positions, active, exits_from_logs(root), start)}
    if include_account:
        report['account_assets'] = sorted([
            {'asset': row['asset'], 'wallet_balance': row['walletBalance'],
             'margin_balance': row['marginBalance'], 'available_balance': row['availableBalance']}
            for row in assets
            if row['asset'] == 'USDT' or any(Decimal(row[field]) for field in
                                             ('walletBalance', 'marginBalance', 'availableBalance'))
        ], key=lambda row: (row['asset'] != 'USDT', row['asset']))
    return report
