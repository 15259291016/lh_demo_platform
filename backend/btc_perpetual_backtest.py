"""Offline BTCUSDT futures portfolio replay. No account or exchange order calls."""
from dataclasses import dataclass
from math import isfinite

from btc_perpetual_regime import range_entry

BAR_MS = 300_000


def cost_adjusted_entry(signal, next_open, cfg):
    """Compare net profit at target against total loss at stop under replay costs."""
    side = 1 if signal['signal'] == 'BUY_SIGNAL' else -1
    entry = next_open * (1 + side * cfg.slippage_rate)
    target = signal['target_reference'] * (1 - side * cfg.slippage_rate)
    stop = signal['stop_reference'] * (1 - side * cfg.slippage_rate)
    reward = side * (target - entry) - cfg.fee_rate * (entry + target)
    risk = -side * (stop - entry) + cfg.fee_rate * (entry + stop)
    if reward <= 0 or risk <= 0 or reward < signal['min_reward_risk'] * risk:
        return None
    return entry


@dataclass
class PaperPosition:
    strategy: str
    direction: int
    entry: float
    stop: float
    target: float
    opened_at: int
    max_bars: int
    quantity: float
    funding: float = 0.0


def replay(candles, signals, funding_rates, cfg, *, strategy=None,
           initial_balance=None, leverage=1):
    """Replay one position at a time, with fixed BTC or account-based sizing.

    Signals are indexed by their closed M5 candle open time. Market entries
    use the following candle open. Stop-first ordering is used when both
    boundaries are reached intrabar. Funding uses historical funding marks.
    With a starting balance, size from realized equity and reserve estimated
    round-trip fees at entry. Exchange margin tiers and liquidation are outside
    this replay model.
    """
    if not isfinite(leverage) or leverage < 1:
        raise ValueError('leverage must be finite and at least 1')
    if initial_balance is None:
        if leverage != 1:
            raise ValueError('leverage requires an initial balance')
    elif not isfinite(initial_balance) or initial_balance <= 0:
        raise ValueError('initial balance must be finite and positive')
    if any(b['open_time'] - a['open_time'] != BAR_MS for a, b in zip(candles, candles[1:])):
        raise ValueError('replay requires contiguous M5 candles')
    equity = peak = initial_balance if initial_balance is not None else 0.0
    drawdown = drawdown_pct = 0.0
    position = None
    trades = []
    funding = sorted(funding_rates, key=lambda row: row['time'])
    funding_idx = 0
    rejected_entries = 0
    blocked_signals = 0
    for i, candle in enumerate(candles):
        stamp = candle['open_time']
        if i:
            candidate = signals.get(candles[i - 1]['open_time'])
            if candidate and (strategy is None or candidate['strategy'] == strategy):
                if position is not None:
                    blocked_signals += 1
                else:
                    direction = 1 if candidate['signal'] == 'BUY_SIGNAL' else -1
                    target = candidate.get('target_reference', candidate.get('tp1_reference'))
                    stop = candidate['stop_reference']
                    entry = candle['open'] * (1 + direction * cfg.slippage_rate)
                    if candidate['strategy'] == 'btc_range':
                        entry = range_entry(candidate, candle['open'], cfg)
                    elif 'min_reward_risk' in candidate:
                        entry = cost_adjusted_entry(candidate, candle['open'], cfg)
                    if (entry is not None and direction * (entry - stop) > 0
                            and direction * (target - entry) > 0
                            and (initial_balance is None or equity > 0)):
                        quantity = 1.0
                        if initial_balance is not None:
                            cost_per_btc = entry * (1 / leverage + 2 * cfg.fee_rate)
                            quantity = equity / cost_per_btc
                        position = PaperPosition(candidate['strategy'], direction, entry, stop, target, stamp,
                                                 candidate.get('max_bars', 6), quantity)
                    else:
                        rejected_entries += 1

        # Advance the funding cursor even when there is no open position.
        # A fill at exactly the funding timestamp is treated as after funding.
        while funding_idx < len(funding) and funding[funding_idx]['time'] <= stamp:
            row = funding[funding_idx]
            if position and position.opened_at < row['time']:
                position.funding -= position.direction * row['rate'] * row['mark_price'] * position.quantity
            funding_idx += 1
        if position is None:
            continue
        side = position.direction
        stop_hit = candle['low'] <= position.stop if side > 0 else candle['high'] >= position.stop
        target_hit = candle['high'] >= position.target if side > 0 else candle['low'] <= position.target
        reason, price = None, None
        if stop_hit:
            reason = 'stop'
            price = min(candle['open'], position.stop) if side > 0 else max(candle['open'], position.stop)
        elif target_hit:
            reason, price = 'target', position.target
        elif stamp + BAR_MS >= position.opened_at + position.max_bars * BAR_MS:
            reason, price = 'timeout', candle['close']
        elif i == len(candles) - 1:
            reason, price = 'end_of_sample', candle['close']
        if reason is None:
            continue
        exit_price = price * (1 - side * cfg.slippage_rate)
        quantity = position.quantity
        fees = cfg.fee_rate * (position.entry + exit_price) * quantity
        raw_entry = position.entry / (1 + side * cfg.slippage_rate)
        slippage = cfg.slippage_rate * (raw_entry + price) * quantity
        pnl = side * (exit_price - position.entry) * quantity - fees + position.funding
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
        if initial_balance is not None:
            drawdown_pct = max(drawdown_pct, 100 * (peak - equity) / peak)
        trades.append({'strategy': position.strategy, 'opened_at': position.opened_at,
                       'closed_bar': stamp, 'direction': side, 'entry': position.entry,
                       'exit': exit_price, 'reason': reason, 'fees': fees,
                       'funding': position.funding, 'pnl': pnl, 'slippage': slippage,
                       'quantity_btc': quantity, 'entry_notional': position.entry * quantity,
                       'equity_after': equity})
        position = None
    report = {'trades': trades, 'trade_count': len(trades),
              'wins': sum(trade['pnl'] > 0 for trade in trades),
              'rejected_entries': rejected_entries, 'blocked_signals': blocked_signals}
    if initial_balance is None:
        return {**report, 'net_pnl_per_btc': equity, 'max_drawdown_per_btc': drawdown}
    pnl = equity - initial_balance
    return {**report, 'initial_balance_usdt': initial_balance, 'leverage': leverage,
            'final_balance_usdt': equity, 'net_pnl_usdt': pnl,
            'return_pct': 100 * pnl / initial_balance, 'max_drawdown_usdt': drawdown,
            'max_drawdown_pct': drawdown_pct, 'fees_usdt': sum(t['fees'] for t in trades),
            'slippage_usdt': sum(t['slippage'] for t in trades),
            'funding_usdt': sum(t['funding'] for t in trades)}
