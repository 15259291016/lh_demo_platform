"""Compare BTC perpetual variants using a USDT-denominated simulated account."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from time import time

from binance.client import Client

from btc_perpetual_backtest import BAR_MS, replay
from btc_perpetual_backtest_cli import day, generate_signals, load_history
from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
from strategy_management.binance_btc_range_config import BinanceBtcRangeConfig

VARIANTS = {
    'strict': ('breakout', '#147e84', '新突破'),
    'relaxed': ('none', '#bb4859', '放宽新突破'),
    'kdj': ('kdj', '#6845b0', 'KDJ 确认'),
}


def plot(results, start, end, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    font = Path('C:/Windows/Fonts/msyh.ttc')
    if font.exists():
        font_manager.fontManager.addfont(str(font))
        plt.rcParams['font.family'] = 'Microsoft YaHei'
    fig, axes = plt.subplots(2, 2, figsize=(12, 7), sharex=True, sharey='row',
                             layout='constrained', facecolor='#f3f6fa')
    balance = results['1x']['strict']['initial_balance_usdt']
    fig.suptitle(f'BTCUSDT 永续合约 · {balance:g} USDT 初始资金回测', fontsize=19, weight='bold')

    def utc(stamp):
        return datetime.fromtimestamp(stamp / 1000, timezone.utc)

    for column, (leverage, variants) in enumerate(results.items()):
        equity_axis, drawdown_axis = axes[:, column]
        equity_axis.set_title(f'{leverage[:-1]} 倍杠杆', loc='left', weight='bold')
        equity_axis.axhline(balance, color='#8491a3', lw=1, ls='--')
        for name, (_, color, label) in VARIANTS.items():
            report = variants[name]
            trades = report['trades']
            times = [utc(start)] + [utc(t['closed_bar'] + BAR_MS) for t in trades] + [utc(end)]
            equity = [balance] + [t['equity_after'] for t in trades] + [report['final_balance_usdt']]
            peak = balance
            drawdown = []
            for value in equity:
                peak = max(peak, value)
                drawdown.append(100 * (value / peak - 1))
            equity_axis.step(times, equity, where='post', lw=2, color=color,
                             label=f"{label} · {report['trade_count']} 笔 · {equity[-1]:.2f} U")
            drawdown_axis.step(times, drawdown, where='post', lw=1.8, color=color)
        equity_axis.legend(loc='best', frameon=False)
        for axis in axes[:, column]:
            axis.set_facecolor('white')
            axis.spines[['top', 'right']].set_visible(False)
            axis.grid(axis='y', alpha=.18)
            axis.set_xlim(utc(start), utc(end))
            axis.xaxis.set_major_locator(mdates.WeekdayLocator(interval=2, tz=timezone.utc))
            axis.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d', tz=timezone.utc))
    axes[0, 0].set_ylabel('平仓后余额（USDT）')
    axes[1, 0].set_ylabel('已平仓回撤（%）')
    fig.supxlabel('UTC 日期 · 单边手续费 0.05% · 单边滑点 0.02%')
    fig.savefig(output, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', default='2026-10-13')
    parser.add_argument('--end', default='2026-12-08', help='exclusive UTC date')
    parser.add_argument('--initial-balance', type=float, default=500)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--summary', type=Path, required=True)
    args = parser.parse_args()
    start, end = day(args.start), day(args.end)
    if not start < end <= int(time() * 1000) or end - start > 90 * 86_400_000:
        parser.error('choose a completed UTC date range of at most 90 days')
    fast = BinanceBtcPerpetualConfig(mode='mainnet')
    costs = BinanceBtcRangeConfig(mode='mainnet')
    client = Client(api_key=None, api_secret=None, ping=False, requests_params={'timeout': 10})
    history, funding = load_history(client, start, end, fast)
    candles = [row for row in history['5m'] if start <= row['open_time'] < end]
    variants = {name: generate_signals(history, start, end, fast, costs, optimized=True,
                                       entry_confirmation=confirmation)
                for name, (confirmation, _, _) in VARIANTS.items()}
    results = {f'{leverage}x': {name: replay(candles, signals, funding, costs,
                                             strategy='btc_perpetual', initial_balance=args.initial_balance,
                                             leverage=leverage)
                                for name, signals in variants.items()}
               for leverage in (1, 3)}
    for reports in results.values():
        for name, report in reports.items():
            trades = report['trades']
            report['signals'] = sum(s['strategy'] == 'btc_perpetual' for s in variants[name].values())
            report['entry_bar_stops'] = sum(t['reason'] == 'stop' and t['closed_bar'] == t['opened_at']
                                            for t in trades)
    summary = {'start_utc': args.start, 'end_utc_exclusive': args.end,
               'fee_rate': costs.fee_rate, 'slippage_rate': costs.slippage_rate,
               'candles': len(candles), 'funding_events': len(funding), 'results': results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    plot(results, start, end, args.output)
    args.summary.write_text(json.dumps(summary, indent=2), encoding='utf-8')
    for leverage, reports in results.items():
        for name, report in reports.items():
            metrics = {key: value for key, value in report.items() if key != 'trades'}
            print(leverage, name, json.dumps(metrics))


if __name__ == '__main__':
    main()
