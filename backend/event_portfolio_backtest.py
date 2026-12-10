"""Chronological 500 USDT event-contract replay using the current rolling model and risk engine."""
import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import numpy as np
from binance.client import Client

from event_contracts import EventContracts
from event_research import Candle, HORIZON, LOOKBACK, MINUTE_MS, samples, fit_logistic, predict
from event_risk import EventRisk, EventRiskConfig
from event_strategy import decision, features

SYMBOLS = ('BTCUSDT', 'ETHUSDT')
TRAIN_BARS = 999
THRESHOLD = 0.60
DAY_MS = 86_400_000
ROOT = Path(__file__).resolve().parents[1]


def date_ms(value):
    return int(datetime.strptime(value, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)


def download(symbol, start, end, directory):
    path = directory / f'{symbol}-{start}-{end}.npz'
    if path.is_file():
        data = dict(np.load(path, allow_pickle=False))
    else:
        client = Client(api_key=None, api_secret=None, ping=False, requests_params={'timeout': 12})
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        client.session.mount('https://', HTTPAdapter(max_retries=Retry(
            total=4, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods={'GET'},
        )))
        cursor = start
        rows = []
        try:
            while cursor < end:
                batch = client.futures_klines(symbol=symbol, interval='1m', startTime=cursor, endTime=end-1, limit=1000)
                if not batch:
                    raise RuntimeError(f'{symbol} missing history at {cursor}')
                for row in batch:
                    if int(row[0]) != cursor or int(row[6]) != cursor + MINUTE_MS - 1:
                        raise RuntimeError(f'{symbol} noncontiguous history at {cursor}')
                    rows.append((int(row[0]), row[1], row[4], row[5]))
                    cursor += MINUTE_MS
                if len(rows) % 10000 == 0:
                    print(f'{symbol} downloaded {len(rows):,} candles', flush=True)
        finally:
            client.close_connection()
        if cursor != end:
            raise RuntimeError(f'{symbol} unexpected final timestamp')
        data = dict(timestamps=np.array([r[0] for r in rows], dtype=np.int64),
                    opens=np.array([r[1] for r in rows], dtype=str),
                    closes=np.array([r[2] for r in rows], dtype=float),
                    volumes=np.array([r[3] for r in rows], dtype=float))
        np.savez_compressed(path, **data)
    assert np.array_equal(data['timestamps'], np.arange(start, end, MINUTE_MS, dtype=np.int64))
    print(f'{symbol} checked {len(data["timestamps"]):,} complete 1-minute candles', flush=True)
    return data


class RollingSignals:
    def __init__(self, data):
        self.rows = [Candle(int(t), c, v) for t, c, v in zip(data['timestamps'], data['closes'], data['volumes'])]
        self.x, self.y, timestamps = samples(self.rows)
        expected = data['timestamps'][LOOKBACK:len(self.rows)-HORIZON] + MINUTE_MS
        if not np.array_equal(timestamps, expected):
            raise ValueError('history contains dropped training samples')
        self.probabilities = {}

    def probability(self, index):
        if index not in self.probabilities:
            # Current minute opens at index. Fit only on 999 already-closed bars.
            # The final training label's ten-minute outcome is observable at this minute.
            left = index - TRAIN_BARS
            right = index - HORIZON - LOOKBACK
            current = index - 1 - LOOKBACK
            model = fit_logistic(self.x[left:right], self.y[left:right])
            probability = float(predict(model, self.x[current:current+1])[0])
            self.probabilities[index] = probability
        return self.probabilities[index]

    def verify(self, indexes):
        for index in indexes:
            original = decision(self.rows[index-TRAIN_BARS:index], THRESHOLD,
                                self.rows[index].open_time)['up_probability_uncalibrated']
            if abs(self.probability(index)-original) > 1e-10:
                raise AssertionError('rolling optimization differs from current decision()')


class HistoricalContracts(EventContracts):
    def __init__(self, root, source, data_start):
        self.source = source
        self.data_start = data_start
        self.now = data_start
        super().__init__(root)

    def market_price(self, symbol, stamp):
        index, remainder = divmod(stamp-self.data_start, MINUTE_MS)
        if remainder or not 0 <= index < len(self.source[symbol]['opens']):
            raise ValueError('historical timestamp not in range')
        return str(self.source[symbol]['opens'][index])

    def quote(self, symbol):
        return {'symbol': symbol, 'price': self.market_price(symbol, self.now), 'time': self.now}

    def _client(self):
        return self

    def futures_aggregate_trades(self, *, symbol, startTime, limit):
        return [{'p': self.market_price(symbol, startTime), 'T': startTime}]


def summarize(trades, initial, pauses, resumes, skipped, start, end, computed):
    ordered = sorted(trades, key=lambda row: (row['settlement_at'], row['id']))
    equity = peak = initial
    max_drawdown = Decimal(0)
    max_drawdown_pct = Decimal(0)
    equity_curve = [{'time': start, 'balance': float(equity)}]
    for row in ordered:
        equity += Decimal(row['profit'])
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak-equity)
        if peak:
            max_drawdown_pct = max(max_drawdown_pct, 100*(peak-equity)/peak)
        equity_curve.append({'time': row['settlement_at'], 'balance': float(equity)})
    equity_curve.append({'time': end, 'balance': float(equity)})
    def stats(rows):
        counts = Counter(row['status'] for row in rows)
        won, lost, tied = counts['win'], counts['loss'], counts['tie']
        return {'orders': len(rows), 'wins': won, 'losses': lost, 'ties': tied,
                'win_rate_decisive_pct': 100*won/(won+lost) if won+lost else None,
                'profit_usdt': float(sum((Decimal(r['profit']) for r in rows), Decimal(0)))}
    return {**stats(trades), 'final_balance_usdt': float(equity),
            'return_pct': float(100*(equity-initial)/initial),
            'max_drawdown_usdt': float(max_drawdown),
            'max_drawdown_pct': float(max_drawdown_pct),
            'symbols': {s: stats([r for r in trades if r['symbol']==s]) for s in SYMBOLS},
            'directions': {d: stats([r for r in trades if r['direction']==d]) for d in ('UP','DOWN')},
            'paused': pauses, 'simulated_manual_resumes': resumes, 'skips': dict(skipped),
            'eligible_model_evaluations': computed, 'equity': equity_curve, 'trades': ordered}


def replay(data, signals, start, end, initial, cfg, daily_resume):
    data_start = int(data[SYMBOLS[0]]['timestamps'][0])
    initial_index = (start-data_start)//MINUTE_MS
    last_index = (end-data_start)//MINUTE_MS
    pending, pauses, resumes, skipped = {}, [], [], Counter()
    computed = 0
    with TemporaryDirectory(prefix='event-backtest-') as scratch:
        contracts = HistoricalContracts(scratch, data, data_start)
        risk = EventRisk(contracts)
        risk.configure(cfg.model_dump())
        with contracts._db() as db:
            db.execute('UPDATE paper_account SET initial_balance=? WHERE id=1', (str(initial),))
        paused = None
        last_day = None
        with patch('event_contracts.time.time', side_effect=lambda: contracts.now/1000):
            for index in range(initial_index, last_index):
                stamp = data_start + index*MINUTE_MS
                contracts.now = stamp
                if pending and min(pending.values()) <= stamp:
                    errors = contracts.settle_due()
                    if errors:
                        raise RuntimeError(f'unexpected settlement failures: {errors}')
                    pending = {symbol: due for symbol, due in pending.items() if due > stamp}
                day = stamp // DAY_MS
                if daily_resume and last_day is not None and last_day != day and paused:
                    risk.resume()
                    resumes.append({'time': stamp, 'previous_reason': paused})
                    paused = None
                if day != last_day:
                    print(f'{"daily-resume" if daily_resume else "strict"} {datetime.fromtimestamp(stamp/1000,timezone.utc):%Y-%m-%d} paused={paused or "no"}', flush=True)
                last_day = day
                if paused or stamp + HORIZON*MINUTE_MS >= end:
                    continue
                for symbol in SYMBOLS:
                    if symbol in pending:
                        continue
                    probability = signals[symbol].probability(index)
                    computed += 1
                    if probability >= THRESHOLD:
                        direction = 'UP'
                    elif probability <= 1-THRESHOLD:
                        direction = 'DOWN'
                    else:
                        continue
                    outcome = risk.open_signal(symbol, direction, stamp-MINUTE_MS)
                    if outcome['status'] == 'opened':
                        pending[symbol] = stamp + HORIZON*MINUTE_MS
                    elif outcome['status'] == 'paused':
                        paused = outcome['reason']
                        pauses.append({'time': stamp, 'reason': paused})
                        break
                    else:
                        skipped[outcome['reason']] += 1
        with contracts._db() as db:
            trades = [dict(row) for row in db.execute('SELECT * FROM contracts ORDER BY id')]
        assert all(row['status']!='open' for row in trades)
        output = summarize(trades, initial, pauses, resumes, skipped, start, end, computed)
        assert Decimal(str(output['final_balance_usdt'])) == contracts.account()['available_balance']
    return output


def plot(result, destination):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.dates import DateFormatter, DayLocator
    font = Path('C:/Windows/Fonts/msyh.ttc')
    if font.exists():
        font_manager.fontManager.addfont(str(font))
        plt.rcParams['font.family'] = font_manager.FontProperties(fname=str(font)).get_name()
    plt.rcParams['axes.unicode_minus'] = False
    fig, axes = plt.subplots(2, 1, figsize=(12, 7), sharex=True, layout='constrained')
    fig.suptitle('BTC / ETH 十分钟事件合约 · 500 USDT 回测', fontsize=18, fontweight='bold')
    for key, label, color in [('strict', '现有风控 · 无人工恢复', '#176a8a'), ('daily_resume', '假设每日恢复暂停', '#a86021')]:
        run = result['runs'][key]
        x = [datetime.fromtimestamp(p['time']/1000,timezone.utc) for p in run['equity']]
        y = np.array([p['balance'] for p in run['equity']])
        peak = np.maximum.accumulate(y)
        axes[0].step(x, y, where='post', lw=2, color=color, label=f'{label}（{run["orders"]} 笔 / {run["final_balance_usdt"]:.2f} U）')
        axes[1].step(x, (y/peak-1)*100, where='post', lw=1.8, color=color)
    axes[0].axhline(result['initial_balance_usdt'], color='#8b95a2', ls='--', lw=1)
    axes[0].set_ylabel('已结算余额（USDT）')
    axes[0].legend(loc='best', frameon=False)
    axes[1].set_ylabel('已结算回撤（%）')
    axes[1].set_xlabel('UTC 日期 · 1 分钟开盘价代理 · 固定 10 分钟结算')
    axes[1].xaxis.set_major_locator(DayLocator(interval=5, tz=timezone.utc))
    axes[1].xaxis.set_major_formatter(DateFormatter('%m-%d', tz=timezone.utc))
    for axis in axes:
        axis.grid(axis='y', alpha=.2)
        axis.spines[['top','right']].set_visible(False)
    fig.savefig(destination, dpi=170)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--initial-balance', type=Decimal, default=Decimal('500'))
    args = parser.parse_args()
    start, end = date_ms(args.start), date_ms(args.end)
    if not start < end or not args.initial_balance.is_finite() or args.initial_balance <= 0:
        parser.error('invalid date range or balance')
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='event-history-') as directory:
        t0 = perf_counter()
        with ThreadPoolExecutor(max_workers=2) as pool:
            data = dict(zip(SYMBOLS, pool.map(lambda s: download(s,start-TRAIN_BARS*MINUTE_MS,end,Path(directory)), SYMBOLS)))
        signals = {symbol: RollingSignals(data[symbol]) for symbol in SYMBOLS}
        for model in signals.values():
            model.verify([TRAIN_BARS, TRAIN_BARS+123, len(model.rows)-HORIZON-1])
        print('rolling decision parity verified',flush=True)
        cfg = EventRiskConfig()
        result = {'start_utc':args.start,'end_utc_exclusive':args.end,
                  'initial_balance_usdt':float(args.initial_balance),'data_source':'Binance public USD-M 1m candles',
                  'training_bars':TRAIN_BARS,'threshold':THRESHOLD,'risk':cfg.model_dump(mode='json'),
                  'assumptions':'Entry at next minute open; expiry at open exactly 10 minutes later. No latency or separate fees. No real event-contract prices. One shared account. First run never clears risk pauses; second assumes manual resume at UTC day boundary if paused.',
                  'runs':{}}
        for name, daily in [('strict',False),('daily_resume',True)]:
            result['runs'][name] = replay(data,signals,start,end,args.initial_balance,cfg,daily)
            summary = {k:v for k,v in result['runs'][name].items() if k not in ('trades','equity')}
            print(name,json.dumps(summary,ensure_ascii=False),flush=True)
            (args.output/'event-backtest-500U.json').write_text(json.dumps(result,ensure_ascii=False,indent=2), encoding='utf-8')
        plot(result,args.output/'event-backtest-500U.png')
        print(f'completed in {perf_counter()-t0:.1f}s',flush=True)


if __name__ == '__main__':
    main()
