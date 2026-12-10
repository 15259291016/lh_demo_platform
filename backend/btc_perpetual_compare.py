"""Generate reproducible baseline/optimized BTC perpetual research charts."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager
from binance.client import Client

from btc_perpetual_backtest import BAR_MS, replay
from btc_perpetual_backtest_cli import day, generate_signals, load_history
from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
from strategy_management.binance_btc_range_config import BinanceBtcRangeConfig


def compare(client, start, end, fast_cfg, costs):
    history, funding = load_history(client, start, end, fast_cfg)
    candles = [row for row in history['5m'] if start <= row['open_time'] < end]
    result = {}
    for version in ('baseline', 'optimized'):
        signals = generate_signals(history, start, end, fast_cfg, costs, optimized=version == 'optimized')
        result[version] = {}
        for name in ('btc_perpetual', 'btc_range', 'combined'):
            report = replay(candles, signals, funding, costs, strategy=None if name == 'combined' else name)
            trades = report['trades']
            report['signals'] = sum(name == 'combined' or s['strategy'] == name for s in signals.values())
            report['fees'] = sum(t['fees'] for t in trades)
            report['funding'] = sum(t['funding'] for t in trades)
            report['wins_pct'] = 100 * report['wins'] / len(trades) if trades else None
            report['average_trade'] = report['net_pnl_per_btc'] / len(trades) if trades else None
            result[version][name] = report
    return result


def plot(results, output):
    font_path = Path('C:/Windows/Fonts/msyh.ttc')
    if font_path.exists():
        font_manager.fontManager.addfont(str(font_path))
        plt.rcParams['font.family'] = 'Microsoft YaHei'
    plt.rcParams.update({'axes.unicode_minus': False, 'font.size': 11,
                         'axes.spines.top': False, 'axes.spines.right': False})
    fig, axes = plt.subplots(3, len(results), figsize=(15, 10), squeeze=False,
                             layout='constrained', facecolor='#f3f6fa',
                             gridspec_kw={'height_ratios': [2, 1.25, 1.2]})
    fig.suptitle('BTCUSDT 永续合约策略 · 优化前后历史回测', fontsize=20, fontweight='bold')
    palette = {'baseline': '#be4c59', 'optimized': '#177f82'}
    labels = {'baseline': '原策略', 'optimized': '优化策略'}
    for col, (label, start, end, results_by_version) in enumerate(results):
        equity_ax, dd_ax, fee_ax = axes[:, col]
        for version in palette:
            report = results_by_version[version]['combined']
            times = [datetime.fromtimestamp(start / 1000, timezone.utc)]
            pnl, drawdown = [0.0], [0.0]
            for trade in report['trades']:
                times.append(datetime.fromtimestamp((trade['closed_bar'] + BAR_MS) / 1000, timezone.utc))
                pnl.append(pnl[-1] + trade['pnl'])
                drawdown.append(pnl[-1] - max(pnl))
            times.append(datetime.fromtimestamp(end / 1000, timezone.utc))
            pnl.append(pnl[-1])
            drawdown.append(drawdown[-1])
            equity_ax.step(times, pnl, where='post', lw=2, color=palette[version],
                           label=f"{labels[version]}  {pnl[-1]:+,.0f}")
            dd_ax.step(times, drawdown, where='post', lw=1.7, color=palette[version])
        equity_ax.set_title(label, loc='left', fontsize=13, fontweight='bold')
        equity_ax.legend(loc='best', frameon=False)
        equity_ax.set_ylabel('累计净盈亏 (USDT / BTC)')
        dd_ax.set_ylabel('已平仓回撤 (USDT / BTC)')
        for ax in (equity_ax, dd_ax):
            ax.set_facecolor('white')
            ax.axhline(0, color='#9da9b5', linewidth=.8)
            ax.grid(axis='y', alpha=.18)
            ax.xaxis.set_major_locator(mdates.DayLocator(interval=3))
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d', tz=timezone.utc))
        versions = ['baseline', 'optimized']
        fast = [results_by_version[v]['combined'] for v in versions]
        bars = fee_ax.bar([labels[v] for v in versions], [r['fees'] for r in fast],
                          color=[palette[v] for v in versions], width=.5)
        fee_ax.set_title('手续费与交易次数', loc='left', fontweight='bold')
        fee_ax.set_ylabel('手续费 (USDT / BTC)')
        fee_ax.set_ylim(0, max([r['fees'] for r in fast] + [1]) * 1.25)
        for bar, report in zip(bars, fast):
            fee_ax.annotate(f"{report['fees']:,.0f} / {report['trade_count']} 笔",
                            (bar.get_x() + bar.get_width()/2, bar.get_height()), xytext=(0, 5),
                            textcoords='offset points', ha='center')
        fee_ax.grid(axis='y', alpha=.18)
        fee_ax.set_facecolor('white')
    fig.supxlabel('UTC 日期 · 单边手续费 0.05%，单边滑点 0.02% · 每笔 1 BTC 敞口 · 历史模拟', fontsize=10)
    fig.savefig(output, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--summary', type=Path, required=True)
    args = parser.parse_args()
    costs = BinanceBtcRangeConfig(mode='mainnet')
    fast_cfg = BinanceBtcPerpetualConfig(mode='mainnet')
    client = Client(api_key=None, api_secret=None, ping=False, requests_params={'timeout': 10})
    periods = [('原分析区间：11/24–12/07', '2026-11-24', '2026-12-08'),
               ('额外历史区间：11/10–11/23', '2026-11-10', '2026-11-24')]
    results = [(label, day(a), day(b), compare(client, day(a), day(b), fast_cfg, costs))
               for label, a, b in periods]
    summary = {label: {version: {name: {k: v for k, v in report.items() if k != 'trades'}
                                for name, report in strategies.items()}
                       for version, strategies in values.items()}
               for label, _, _, values in results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    plot(results, args.output)
    args.summary.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
