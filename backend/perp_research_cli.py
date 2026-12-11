"""BN-PERP-01 CLI: frozen data -> exploration -> holdout research -> report.

Offline only. Never connects to an exchange account or places orders.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager

from btc_perpetual_fast import kdj
from btc_perpetual_regime import range_signal
from perp_research_data import freeze, load_csv, utc_ms
from perp_research_engine import (BASE_COST, BASE_RULES, STRESS_COST, CostConfig, RuleConfig,
                                  by_group, high_volatility_labels, iso_ms, metrics, precompute_regimes,
                                  replay, signals_bollinger, signals_fast, signals_lowfreq, write_csv,
                                  filter_fast)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / 'docs/perp_research/data'
DEFAULT_RAW = ROOT / 'docs/perp_research/raw'
DEFAULT_CONFIG = ROOT / 'docs/perp_research/research_config.json'
DEFAULT_OUT = ROOT / 'docs/perp_research/output'
FONTS = Path('C:/Windows/Fonts/msyh.ttc')
if FONTS.exists():
    font_manager.fontManager.addfont(str(FONTS))
    plt.rcParams['font.family'] = 'Microsoft YaHei'
plt.rcParams.update({'axes.unicode_minus': False, 'figure.facecolor': '#f6f8fb'})


def load_config(path: Path = DEFAULT_CONFIG) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def load_market(data_dir: Path):
    candles = load_csv(data_dir / 'candles_5m.csv')
    marks = load_csv(data_dir / 'mark_5m.csv')
    funding = load_csv(data_dir / 'funding.csv')
    m15 = load_csv(data_dir / 'candles_15m.csv')
    h1 = load_csv(data_dir / 'candles_1h.csv')
    return candles, marks, funding, m15, h1


def cfg_from(config: dict, name: str):
    cfg = BASE_COST if name == 'base' else STRESS_COST
    return cfg


def rules_from(config: dict, alternate: bool = False) -> RuleConfig:
    raw = dict(config['rules'])
    if alternate:
        raw.update({'quantity_step': 0.01, 'min_quantity': 0.01, 'min_notional': 10.0,
                    'note': 'sensitivity: coarser step and higher notional'})
    return RuleConfig(**raw)


def fast_cfg(config: dict):
    sys.path.insert(0, str(ROOT / 'backend'))
    from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
    raw = dict(config['strategies']['fast_attack'])
    return BinanceBtcPerpetualConfig.model_validate(raw)


def select_variant(config: dict, out_dir: Path) -> dict:
    """F04: read the frozen selection from the active output directory only."""
    path = out_dir / 'variant_selection.json'
    if not path.exists():
        raise FileNotFoundError(f'variant selection must be frozen in the active output dir: {path}')
    selected = json.loads(path.read_text(encoding='utf-8'))['selected']
    return next(v for v in config['bollinger_variants'] if v['name'] == selected)


def build_signals(candles, m15, h1, config, start: int, end: int, variant: dict,
                  signal_counts: dict | None = None):
    """F04: never read the default directory; the variant is passed explicitly."""
    from collections import Counter
    out = {}
    counts = signal_counts if signal_counts is not None else {}
    regimes = precompute_regimes(m15)
    low = config['strategies']['lowfreq_trend']
    low_counts = Counter()
    out['lowfreq_trend'] = signals_lowfreq(candles, m15, h1, start, end, regime_for_count=regimes,
                                           counts=low_counts, **low)
    counts['lowfreq_trend'] = dict(low_counts)
    fast_counts = Counter()
    out['fast_attack'] = signals_fast(candles, m15, h1, start, end, fast_cfg(config),
                                      regime_for_count=regimes, counts=fast_counts)
    counts['fast_attack'] = dict(fast_counts)
    boll_counts = Counter()
    out['bollinger'] = signals_bollinger(candles, m15, start, end, use_regime=variant['use_regime'],
                                         use_kdj=variant['use_kdj'], cfg=fast_cfg(config),
                                         regime_for_count=regimes, counts=boll_counts)
    counts['bollinger'] = dict(boll_counts)
    return out


def run_replay(candles, marks, funding, signals, config, start, end, cost_name='base', alternate=False,
               volatility=None):
    return replay(candles, marks, funding, signals, cost=cfg_from(config, cost_name),
                  rules=rules_from(config, alternate), initial_balance=config['initial_balance'],
                  start=start, end=end, volatility=volatility)


def explore(config: dict, market, out_dir: Path) -> dict:
    from collections import Counter
    candles, marks, funding, m15, h1 = market
    regimes = precompute_regimes(m15)
    results = {}
    for variant in config['bollinger_variants']:
        windows = []
        for window in config['exploration_windows']:
            start, end = utc_ms(window['test'][0]), utc_ms(window['test'][1])
            counts = Counter()
            signals = signals_bollinger(candles, m15, start, end, use_regime=variant['use_regime'],
                                        use_kdj=variant['use_kdj'], cfg=fast_cfg(config),
                                        regime_for_count=regimes, counts=counts)
            result = run_replay(candles, marks, funding, signals, config, start, end)
            windows.append({'test_window': window['test'], **metrics(result['trades'], result['equity']),
                            'signal_counts': dict(counts), 'rejections': result['rejections']})
        aggregate = {
            'trades': sum(w['trades'] for w in windows),
            'net_pnl': sum(w['net_pnl'] for w in windows),
            'expectancy': (sum(w['net_pnl'] for w in windows) / sum(w['trades'] for w in windows)
                           if sum(w['trades'] for w in windows) else None),
            'max_drawdown_usdt': max(w['max_drawdown_usdt'] for w in windows),
        }
        results[variant['name']] = {'variant': variant, 'windows': windows, 'aggregate': aggregate}
    eligible = [(name, value) for name, value in results.items() if value['aggregate']['trades'] >= 10]
    pool = eligible or list(results.items())
    selected = sorted(pool, key=lambda item: (-(item[1]['aggregate']['expectancy'] or -1e18),
                                              -item[1]['aggregate']['net_pnl'],
                                              item[1]['aggregate']['max_drawdown_usdt']))[0][0]
    payload = {'generated_at_utc': datetime.now(timezone.utc).isoformat(),
               'selection_rule': config['selection_rule'], 'results': results, 'selected': selected,
               'note': 'Frozen before reading the holdout interval. Holdout results are not used for selection.'}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'variant_selection.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return payload


def window_results(trades, equity, windows_conf):
    rows = []
    for start_s, end_s in windows_conf:
        start, end = utc_ms(start_s), utc_ms(end_s)
        group = [t for t in trades if start <= t['close_ms'] < end]
        crossing = [t['strategy'] for t in trades if t['fill_ms'] < start <= t['close_ms']]
        within = [row for row in equity if row['time_ms'] < end]
        ending = within[-1]['mark_equity'] if within else None
        rows.append({'window': [start_s, end_s], **metrics(group, within),
                     'ending_mark_equity': ending, 'cross_window_positions': len(crossing),
                     'cross_window_strategies': crossing})
    return rows


def gate_check(summary: dict, gate: dict) -> dict:
    out = {}
    for name, item in summary.items():
        base = item['base']
        stress = item['stress']
        positive_windows = sum(1 for w in item['windows'] if (w['net_pnl'] or 0) > 0)
        out[name] = {
            'trades': base['trades'], 'positive_windows': positive_windows,
            'base_net': base['net_pnl'], 'stress_net': stress['net_pnl'],
            'base_drawdown_pct': item['drawdown_pct'], 'drop_best_net': base['net_pnl_drop_best'],
            'passed': (base['trades'] >= gate['min_trades'] and positive_windows >= gate['min_positive_windows']
                       and base['net_pnl'] > 0 and stress['net_pnl'] > 0
                       and item['drawdown_pct'] <= gate['max_drawdown_pct'] and base['net_pnl_drop_best'] > 0),
        }
    return out


def plot_curves(equity_by_strategy: dict, out_path: Path) -> None:
    fig, axes = plt.subplots(2, 1, figsize=(12, 8), sharex=True, layout='constrained')
    colors = {'lowfreq_trend': '#b4474f', 'bollinger': '#2878a8', 'fast_attack': '#4b8b5b'}
    for name, rows in equity_by_strategy.items():
        times = [datetime.fromtimestamp(r['time_ms'] / 1000, timezone.utc) for r in rows]
        axes[0].plot(times, [r['mark_equity'] for r in rows], label=name, color=colors.get(name), lw=1.2)
        axes[1].plot(times, [r['drawdown'] for r in rows], label=name, color=colors.get(name), lw=1.0)
    axes[0].set_title('BN-PERP-01 留出期 USDT 标记权益曲线（基础成本）')
    axes[0].set_ylabel('USDT')
    axes[0].axhline(500, color='#7c8794', lw=.8, ls='--')
    axes[0].legend(frameon=False, loc='upper left')
    axes[1].set_title('回撤（相对峰值，USDT）')
    axes[1].set_ylabel('USDT')
    for ax in axes:
        ax.grid(alpha=.18)
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m', tz=timezone.utc))
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
    fig.savefig(out_path, dpi=160)
    plt.close(fig)


def plot_costs(cost_rows: list[dict], out_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(9, 4.5), layout='constrained')
    labels = [f"{r['strategy']} · {r['scenario']}" for r in cost_rows]
    x = range(len(labels))
    ax.bar(x, [r['fee'] for r in cost_rows], label='手续费', color='#a44b55')
    ax.bar(x, [r['execution'] for r in cost_rows], bottom=[r['fee'] for r in cost_rows],
           label='执行损耗', color='#d39a4d')
    ax.bar(x, [r['funding'] for r in cost_rows],
           bottom=[r['fee'] + r['execution'] for r in cost_rows], label='资金费', color='#387ea3')
    ax.set_xticks(list(x), labels, rotation=20, ha='right')
    ax.axhline(0, color='#7c8794', lw=.8)
    ax.set_ylabel('USDT')
    ax.set_title('成本拆分（留出期）')
    ax.legend(frameon=False)
    ax.grid(axis='y', alpha=.18)
    fig.savefig(out_path, dpi=160)
    plt.close(fig)


def kdj_compare(candles, marks, funding, m15, config, start, end, volatility, variant: dict):
    """F04: signal-level direct rejects plus two complete capital paths."""
    from collections import Counter
    regimes = precompute_regimes(m15)
    runs, counts = {}, {}
    for label, use_kdj in (('with_kdj', True), ('without_kdj', False)):
        counter = Counter()
        signals = signals_bollinger(candles, m15, start, end, use_regime=variant['use_regime'],
                                    use_kdj=use_kdj, cfg=fast_cfg(config),
                                    regime_for_count=regimes, counts=counter)
        runs[label] = run_replay(candles, marks, funding, signals, config, start, end, volatility=volatility)
        counts[label] = dict(counter)
    filled = {(t['signal_ms'], t['direction']): t for t in runs['without_kdj']['trades']}
    accepted = {(t['signal_ms'], t['direction']) for t in runs['with_kdj']['trades']}
    filtered = []
    for key, trade in filled.items():
        if key not in accepted:
            filtered.append({'signal_ms': trade['signal_ms'], 'direction': trade['direction'],
                             'net_pnl': trade['net_pnl'],
                             'classification': 'filtered_loss' if trade['net_pnl'] < 0 else 'missed_win'})
    with_m = metrics(runs['with_kdj']['trades'], runs['with_kdj']['equity'])
    without_m = metrics(runs['without_kdj']['trades'], runs['without_kdj']['equity'])
    return {
        'variant': variant,
        'with_kdj': with_m, 'without_kdj': without_m,
        'signal_counts': counts,
        'direct_rejected_signals': counts['with_kdj'].get('kdj_reject_direct', 0),
        'path_difference': {
            'net_pnl_with': with_m['net_pnl'], 'net_pnl_without': without_m['net_pnl'],
            'net_pnl_delta': with_m['net_pnl'] - without_m['net_pnl'],
            'trades_with': with_m['trades'], 'trades_without': without_m['trades'],
        },
        'filtered_trades': filtered,
        'filtered_loss_count': sum(x['classification'] == 'filtered_loss' for x in filtered),
        'missed_win_count': sum(x['classification'] == 'missed_win' for x in filtered),
        'filtered_loss_usdt': sum(x['net_pnl'] for x in filtered if x['classification'] == 'filtered_loss'),
        'missed_win_usdt': sum(x['net_pnl'] for x in filtered if x['classification'] == 'missed_win'),
        'note': 'filtered_trades counts signal-level overlap only, not KDJ net contribution; use path_difference for two complete capital paths.',
    }


def research(config: dict, market, out_dir: Path, variant: dict | None = None) -> dict:
    candles, marks, funding, m15, h1 = market
    start, end = utc_ms(config['research_start']), utc_ms(config['research_end_exclusive'])
    hold_start = utc_ms(config['holdout_windows'][0][0])
    variant = variant or select_variant(config, out_dir)
    volatility = high_volatility_labels(m15)
    signal_counts = {}
    signals = build_signals(candles, m15, h1, config, hold_start, end, variant, signal_counts)
    strategies = {'lowfreq_trend': signals['lowfreq_trend'], 'bollinger': signals['bollinger'],
                  'fast_attack': signals['fast_attack']}
    all_trades, all_equity, summary, cost_rows = [], [], {}, []
    equity_by_strategy = {}
    for name, signal_map in strategies.items():
        base = run_replay(candles, marks, funding, signal_map, config, hold_start, end, 'base', volatility=volatility)
        stress = run_replay(candles, marks, funding, signal_map, config, hold_start, end, 'stress', volatility=volatility)
        b = metrics(base['trades'], base['equity'], drop_best=config['demo_gate']['drop_best'])
        s = metrics(stress['trades'], stress['equity'])
        windows = window_results(base['trades'], base['equity'], config['holdout_windows'])
        summary[name] = {'base': b, 'stress': s, 'windows': windows,
                         'regime': by_group(base['trades'], base['equity'], 'regime'),
                         'volatility': by_group(base['trades'], base['equity'], 'volatility_label'),
                         'signal_counts': signal_counts.get(name, {}),
                         'rejections': base['rejections'],
                         'drawdown_pct': base['max_drawdown_pct'],
                         'final_equity': base['final_equity']}
        equity_by_strategy[name] = base['equity']
        for scenario, result in (('base', base), ('stress', stress)):
            for trade in result['trades']:
                all_trades.append({**trade, 'strategy': name, 'scenario': scenario})
            for row in result['equity']:
                all_equity.append({'strategy': name, 'scenario': scenario, **row})
            cost_rows.append({'strategy': name, 'scenario': scenario,
                              'fee': sum(t['fee'] for t in result['trades']),
                              'execution': sum(t['execution_cost'] for t in result['trades']),
                              'gap_excess': sum(t.get('gap_excess', 0.0) for t in result['trades']),
                              'funding': sum(t['funding'] for t in result['trades'])})
    gates = gate_check(summary, config['demo_gate'])
    kdj = kdj_compare(candles, marks, funding, m15, config, hold_start, end, volatility, variant)

    alt_summary = {}
    for name, signal_map in strategies.items():
        alt = run_replay(candles, marks, funding, signal_map, config, hold_start, end, 'base', alternate=True,
                         volatility=volatility)
        alt_summary[name] = metrics(alt['trades'], alt['equity'])
    base_rank = sorted(summary, key=lambda n: summary[n]['base']['net_pnl'], reverse=True)
    alt_rank = sorted(alt_summary, key=lambda n: alt_summary[n]['net_pnl'], reverse=True)
    alt_trades = {name: value['trades'] for name, value in alt_summary.items()}
    sensitivity = {'alternate_rules': rules_from(config, True).as_dict(), 'base_ranking': base_rank,
                   'alternate_ranking': alt_rank, 'ranking_changed': base_rank != alt_rank,
                   'base_gates': gates, 'alternate_trades': alt_trades,
                   'alternate_net_pnl': {n: v['net_pnl'] for n, v in alt_summary.items()},
                   'note': 'If ranking or Demo gate changes under reasonable rules, related conclusions are marked pending review.'}
    alt_windows = {n: window_results([], [], config['holdout_windows']) for n in strategies}
    alt_for_gate = {n: {'base': alt_summary[n], 'stress': alt_summary[n],
                        'windows': alt_windows[n],
                        'drawdown_pct': alt_summary[n].get('max_drawdown_pct', 0.0)}
                    for n in strategies}
    sensitivity['alternate_gates'] = gate_check(alt_for_gate, config['demo_gate'])

    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / 'trades.csv',
              ['strategy', 'scenario', 'direction', 'regime', 'volatility_label', 'volatility_label_ms',
               'volatility_label_utc', 'signal_time_utc', 'signal_ms', 'fill_time_utc', 'fill_ms',
               'close_time_utc', 'close_ms', 'close_bar_end_utc', 'close_bar_end_ms', 'reason', 'quantity',
               'reference_price', 'entry_fill_reference',
               'entry_price', 'exit_reference', 'exit_fill_reference', 'exit_price', 'stop_price',
               'target_price', 'gross_pnl', 'entry_fee', 'exit_fee', 'fee', 'execution_cost', 'gap_excess',
               'funding', 'net_pnl', 'equity_after', 'signal', 'max_bars', 'funding_events'],
              all_trades)
    write_csv(out_dir / 'equity.csv',
              ['strategy', 'scenario', 'time_utc', 'time_ms', 'realized_equity', 'mark_price',
               'unrealized', 'mark_equity', 'drawdown'], all_equity)
    plot_curves(equity_by_strategy, out_dir / 'equity_drawdown.png')
    plot_costs(cost_rows, out_dir / 'cost_breakdown.png')
    payload = {'generated_at_utc': datetime.now(timezone.utc).isoformat(), 'config': config,
               'holdout': config['holdout_windows'], 'selected_variant': variant,
               'summary': summary, 'gates': gates, 'kdj_compare': kdj, 'rule_sensitivity': sensitivity,
               'rework': 'F01 cost/sizing, F02 funding anchor, F03 baselines, F04 KDJ current-bar cross and explicit selection, F05 drawdown and report evidence; F06 closed-H1 trend, F07 24h holding limit, F08 closed-M15 volatility label at entry, F09 filled-price equity and single-counted cost attribution',
               'volatility_method': 'M15 ATR14 / close, 90th percentile of prior 30 complete UTC days',
               'volatility_label_time': 'most recently closed M15 bar at simulated entry fill (next M5 open)',
               'h1_trend_lookback': 'only H1 bars closed at or before the M15 confirmation timestamp',
               'lowfreq_max_hold_hours': config['strategies']['lowfreq_trend']['max_hold_hours']}
    (out_dir / 'summary.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    write_report(payload, out_dir / 'report.md')
    return payload


def _fmt(value, suffix='', digits=2):
    return '' if value is None else f'{value:.{digits}f}{suffix}'


def write_report(payload: dict, path: Path) -> None:
    lines = ['# BN-PERP-01 BTCUSDT 永续策略对照报告', '',
             f"生成时间（UTC）：{payload['generated_at_utc']}", '',
             '口径：500 USDT、1 倍敞口上限、同一份冻结官方历史包；留出期 2026-06 至 2026-11；基础成本每边 5 bps + 2 bps，压力成本每边 7.5 bps + 4 bps。', '',
             '## 结论速览', '', '| 策略 | 基础净收益 | 压力净收益 | 最大回撤 | 笔数 | 去掉最佳两笔 | Demo 门槛 |',
             '| --- | ---: | ---: | ---: | ---: | ---: | --- |']
    for name, item in payload['summary'].items():
        gate = payload['gates'][name]
        lines.append(f"| {name} | {item['base']['net_pnl']:.2f} | {item['stress']['net_pnl']:.2f} | "
                     f"{item['drawdown_pct']:.2f}% | {item['base']['trades']} | "
                     f"{item['base']['net_pnl_drop_best']:.2f} | {'通过' if gate['passed'] else '未通过'} |")
    kdj = payload['kdj_compare']
    diff = kdj['path_difference']
    lines += ['', '## KDJ 确认对照', '',
              f"本轮变体：{kdj['variant']['name']}；KDJ 仅接受当根 K/D 交叉。",
              f"KDJ 直接拒绝信号：{kdj['direct_rejected_signals']} 笔（信号级，含前几根交叉但当根未交叉）。",
              f"信号重叠差集：过滤亏损单 {kdj['filtered_loss_count']} 笔 / {kdj['filtered_loss_usdt']:.2f} USDT，错过盈利单 {kdj['missed_win_count']} 笔 / {kdj['missed_win_usdt']:.2f} USDT；差集不是 KDJ 净贡献。", '',
              '| 完整资金路径 | 笔数 | 净收益 USDT |', '| --- | ---: | ---: |',
              f"| 开启 KDJ | {diff['trades_with']} | {diff['net_pnl_with']:.2f} |",
              f"| 关闭 KDJ | {diff['trades_without']} | {diff['net_pnl_without']:.2f} |",
              f"| 差异（开-关） | {diff['trades_with'] - diff['trades_without']} | {diff['net_pnl_delta']:.2f} |", '',
              '## 双月窗口', '',
              '| 策略 | 窗口 | 笔数 | 净收益 | 期末标记权益 | 跨窗持仓 |',
              '| --- | --- | ---: | ---: | ---: | ---: |']
    for name, item in payload['summary'].items():
        for w in item['windows']:
            lines.append(f"| {name} | {w['window'][0]} ~ {w['window'][1]} | {w['trades']} | "
                         f"{w['net_pnl']:.2f} | {_fmt(w.get('ending_mark_equity'))} | {w.get('cross_window_positions', 0)} |")
    lines += ['', '## 规则敏感性', '',
              f"基准排名：{' > '.join(payload['rule_sensitivity']['base_ranking'])}。",
              f"替代规则排名：{' > '.join(payload['rule_sensitivity']['alternate_ranking'])}。",
              '替代规则交易数：' + ', '.join(f"{k}={v}" for k, v in payload['rule_sensitivity']['alternate_trades'].items()) + '。',
              '替代规则 Demo 入围：' + ', '.join(f"{k}={'通过' if v['passed'] else '未通过'}" for k, v in payload['rule_sensitivity']['alternate_gates'].items()) + '。', '',
              '## 分行情', '']
    for name, item in payload['summary'].items():
        lines += [f"### {name}", '', '| 标签 | 笔数 | 净收益 | 胜率 | 单笔期望 |', '| --- | ---: | ---: | ---: | ---: |']
        for label, value in item['regime'].items():
            lines.append(f"| {label} | {value['trades']} | {value['net_pnl']:.2f} | "
                         f"{_fmt(value['win_rate'], '%', 1)} | {_fmt(value['expectancy'])} |")
        lines.append('')
    lines += ['## 主要亏损原因与不确定性', '',
              '- F01：成交价已含滑点，净盈亏 = 成交价差 - 手续费 + 净资金费；`execution_cost` 与 `gap_excess` 仅作归因，不重复扣减。仓位按止损成交价加双边手续费计算，向下取整后校验 1 倍敞口与最小交易规则。',
              '- F02：资金费代理价取结算时刻已收盘的最近 M5 标记价，首条用同源 2025-04 预热月包补齐，`anchor_lag_ms >= 0` 见 `manifest.json`。',
              '- F03：低频趋势只在 M15 收盘确认突破、下一根 M5 开盘成交；快攻恢复 TREND 状态过滤；快攻与布林带均执行本轮统一成本下的扣费后盈亏比门槛。信号/过滤/成交/退出计数见 `summary.json.signal_counts` 与 `rejections`。',
              '- F04：KDJ 仅当根交叉；`variant_selection.json` 从当轮输出目录冻结并显式传入，不读默认目录旧选型。',
              '- F05：回撤率逐点以当时权益峰值为分母；`trades.csv` 含基础与压力两种情景逐笔，`equity.csv` 含窗口期末权益。',
              '- F06：低频趋势在 M15 收盘确认时只用已收盘 H1。原 01:45 UTC 空单使用的 01:00–02:00 H1 当时尚未收盘，按收盘 H1 回算方向为 0，信号被移除；整点按同一口径纳入刚好收盘的 H1。',
              '- F07：低频趋势最长持仓改为 Spec 的 24 小时（288 根 M5 实际时长），不再用 48 根回放 M5 的 4 小时；超时按实际持仓时间判定，`trades.csv.reason=timeout` 与 `max_bars` 可对账。',
              '- F08：波动标签取入场时最近已收盘的 M15，`trades.csv` 的 `volatility_label_ms` 给出所用 K 线开盘时间；入场后该 M15 的后续变化不改变已发生标签，分行情指标据此重算。',
              '- F09：执行损耗按真实模拟成交参考价（入场下一根 M5 开盘、出场原始参考价）归因；持仓权益从含滑点入场成交价出发，计入已发生入场手续费与资金费并预估退出手续费，滑点不重复扣除。逐笔颜色见 `entry_fill_reference`、`exit_fill_reference`、`entry_fee`、`exit_fee`，回撤由 `equity.csv` 权益序列重算。',
              '- 规则来自显式研究假设；若替换合理规则改变排名或门槛，见 `summary.json` 的 `rule_sensitivity`，相关结论标待复核。',
              '- 与上一候选差异：旧版低频趋势在 M15 确认时纳入未收盘 H1、按 4 小时而非 24 小时超时、用入场时尚未收盘的 M15 波动标签、持仓权益重复扣减滑点且漏计已发生资金费、逐笔滑点用信号价代替真实成交参考价；本轮按 F06–F09 修正后整段重跑，收益与入围结论据实更新。',
              '', '风险提示：加密永续合约存在高波动、资金费反转和执行偏差风险；历史回测不代表未来收益，不构成投资建议。']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    fetch = sub.add_parser('fetch')
    fetch.add_argument('--raw-dir', type=Path, default=DEFAULT_RAW)
    fetch.add_argument('--data-dir', type=Path, default=DEFAULT_DATA)
    fetch.add_argument('--redownload', action='store_true')
    sub.add_parser('explore')
    research_cmd = sub.add_parser('research')
    research_cmd.add_argument('--out-dir', type=Path, default=DEFAULT_OUT)
    all_cmd = sub.add_parser('all')
    all_cmd.add_argument('--out-dir', type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    config = load_config()
    market = load_market(DEFAULT_DATA)
    out_dir = getattr(args, 'out_dir', DEFAULT_OUT)
    if args.command == 'fetch':
        manifest = freeze(raw_dir=args.raw_dir, out_dir=args.data_dir, redownload=args.redownload)
        print(json.dumps({'rows': manifest['rows'], 'gaps': manifest['gaps'],
                          'patches': manifest['daily_gap_patches']}, ensure_ascii=False, indent=2))
    elif args.command == 'explore':
        print(json.dumps(explore(config, market, out_dir)['selected'], ensure_ascii=False))
    elif args.command == 'research':
        payload = research(config, market, out_dir, variant=select_variant(config, out_dir))
        print(json.dumps(payload['gates'], ensure_ascii=False, indent=2))
    elif args.command == 'all':
        explore(config, market, out_dir)
        payload = research(config, market, out_dir, variant=select_variant(config, out_dir))
        print(json.dumps(payload['gates'], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
