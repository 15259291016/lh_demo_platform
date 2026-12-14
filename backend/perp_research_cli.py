"""BN-PERP-01 CLI: frozen data -> exploration -> holdout research -> report.

Offline only. Never connects to an exchange account or places orders.
"""
from __future__ import annotations

import argparse
import csv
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
from perp_research_data import BAR_MS, freeze, load_csv, utc_ms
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


def window_of_exit(exit_ms: int, windows_conf) -> str:
    """R2: attribute a trade to exactly one window by its actual exit event time.

    Windows are half-open [start, end): an exit exactly on an internal boundary
    belongs to the FOLLOWING window. The end-of-study forced close (exit at the
    last window end, or beyond it) has a single owner: the last window. This
    keeps window sums, per-trade labels and the total ledger on one convention.
    """
    labels = [f'{start_s}~{end_s}' for start_s, end_s in windows_conf]
    for (start_s, end_s), label in zip(windows_conf, labels):
        if utc_ms(start_s) <= exit_ms < utc_ms(end_s):
            return label
    if exit_ms >= utc_ms(windows_conf[-1][1]):
        return labels[-1]
    return 'OUTSIDE'


def window_results(trades, equity, windows_conf):
    """R2: window net, cross-window positions and per-trade labels all keyed on exit_event_ms.

    A trade is counted in exactly one window (the window of its exit event) and a
    cross-window position is counted once, in the window it exits in, so window
    nets plus per-window trades reconcile to the scenario total exactly once.
    """
    labels = [f'{a}~{b}' for a, b in windows_conf]
    rows = []
    for idx, (start_s, end_s) in enumerate(windows_conf):
        start, end = utc_ms(start_s), utc_ms(end_s)
        label = labels[idx]
        group = [t for t in trades if window_of_exit(int(t['exit_event_ms']), windows_conf) == label]
        crossing = [t['strategy'] for t in trades
                    if int(t['fill_ms']) < start <= int(t['exit_event_ms'])
                    and window_of_exit(int(t['exit_event_ms']), windows_conf) == label]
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
            'base_drawdown_pct': item['drawdown_pct'], 'stress_drawdown_pct': stress['max_drawdown_pct'],
            'drop_best_net': base['net_pnl_drop_best'],
            'evidence': base['evidence'],
            'ranking_eligible': base['trades'] > 0,
            'passed': (base['trades'] > 0 and base['trades'] >= gate['min_trades']
                       and positive_windows >= gate['min_positive_windows']
                       and base['net_pnl'] > 0 and stress['net_pnl'] > 0
                       and item['drawdown_pct'] <= gate['max_drawdown_pct']
                       and base['net_pnl_drop_best'] > 0),
        }
    return out


def rank_by_net(items: dict[str, dict]) -> dict:
    """F11: zero-trade strategies are '证据不足' and never take a performance rank."""
    eligible = {name: v for name, v in items.items() if v.get('trades', 0) > 0}
    insufficient = sorted(name for name, v in items.items() if v.get('trades', 0) == 0)
    buckets = defaultdict(list)
    for name, value in eligible.items():
        buckets[round(value['net_pnl'], 12)].append(name)
    tiers = sorted(buckets, reverse=True)
    return {
        'ranking': [name for tier in tiers for name in sorted(buckets[tier])],
        'ties': {f'net_pnl={tier:.6f}': sorted(buckets[tier]) for tier in tiers if len(buckets[tier]) > 1},
        'insufficient': insufficient,
        'insufficient_label': '证据不足',
    }


def window_label(ms: int, windows_conf) -> str:
    for start_s, end_s in windows_conf:
        if utc_ms(start_s) <= ms < utc_ms(end_s):
            return f'{start_s}~{end_s}'
    return 'OUTSIDE'


def attribution_rows(trades: list[dict], windows_conf) -> list[dict]:
    """BN-PERP-02 复提: group keys are (strategy, scenario, dimension, group).

    Cost scenarios are strictly isolated. A group's scenario is the scenario of
    every trade inside it, never the first trade's label from a mixed bucket.
    """
    dims = [
        ('regime', 'regime'), ('direction', 'direction'), ('reason', 'reason'), ('window', 'window'),
        ('regime_direction_reason', None),
    ]
    rows = []
    for strategy in ('fast_attack', 'lowfreq_trend', 'bollinger'):
        for scenario in ('base', 'stress'):
            subset = [t for t in trades if t['strategy'] == strategy and t['scenario'] == scenario]
            for dim, key in dims:
                groups = defaultdict(list)
                for trade in subset:
                    if key:
                        name = str(trade.get(key, 'UNKNOWN'))
                    else:
                        name = f"{trade.get('regime')}/{trade.get('direction')}/{trade.get('reason')}"
                    groups[name].append(trade)
                for name, group in sorted(groups.items()):
                    m = metrics(group, [])
                    rows.append({
                        'strategy': strategy, 'scenario': scenario, 'dimension': dim, 'group': name,
                        'trades': m['trades'], 'gross_pnl': m['gross_pnl'], 'fee': m['fees'],
                        'execution': m['execution_cost'], 'funding': m['funding'], 'net_pnl': m['net_pnl'],
                        'expectancy': m['expectancy'], 'win_rate': m['win_rate'], 'evidence': m['evidence'],
                    })
    return rows



def scenario_reconciliation(attribution: list[dict], all_trades: list[dict], summary: dict) -> dict:
    """复提第 1 项: per (strategy, scenario, dimension) group sums must return to the scenario total ledger."""
    fields = ('trades', 'gross_pnl', 'fee', 'execution', 'funding', 'net_pnl')
    trade_field = {'trades': None, 'gross_pnl': 'gross_pnl', 'fee': 'fee',
                   'execution': 'execution_cost', 'funding': 'funding', 'net_pnl': 'net_pnl'}
    checks, mismatches = [], []
    for strategy, scenario in ((s, c) for s in ('fast_attack', 'lowfreq_trend', 'bollinger')
                               for c in ('base', 'stress')):
        ledger_trades = [t for t in all_trades if t['strategy'] == strategy and t['scenario'] == scenario]
        total = {}
        for f in fields:
            src = trade_field[f]
            total[f] = len(ledger_trades) if src is None else sum(t[src] for t in ledger_trades)
        for dim in ('regime', 'direction', 'reason', 'window', 'regime_direction_reason'):
            group_rows = [r for r in attribution if r['strategy'] == strategy and r['scenario'] == scenario
                          and r['dimension'] == dim]
            summed = {f: sum(float(r[f]) for r in group_rows) for f in fields}
            diff = {f: summed[f] - total[f] for f in fields}
            ok = all(abs(diff[f]) < 1e-8 for f in fields)
            entry = {'strategy': strategy, 'scenario': scenario, 'dimension': dim,
                     'groups': len(group_rows), 'total': total, 'group_sum': summed, 'diff': diff, 'ok': ok}
            checks.append(entry)
            if not ok:
                mismatches.append(f'{strategy}/{scenario}/{dim}')
    return {'rule': '每维按 (策略, 场景) 分组求和 = 该场景逐笔总账；场景严格隔离',
            'fields': list(fields), 'checks': checks, 'all_ok': not mismatches, 'mismatches': mismatches}


def window_boundary_checks(config: dict) -> dict:
    """复提第 2 项: synthetic bimonthly boundary = timeout = funding settlement, plus terminal flatten."""
    base, candle = utc_ms('2026-06-01'), BAR_MS
    candles = [{'open_time': base + i * candle, 'open': 100.0, 'high': 100.5,
                'low': 99.5, 'close': 100.0, 'volume': 1.0} for i in range(12)]
    marks = [{'open_time': c['open_time'], 'close': 100.0} for c in candles]
    windows = config['holdout_windows']
    boundary = utc_ms(windows[1][0])  # 2026-08-01, an internal bimonthly boundary
    # Shift a synthetic session so a timeout exit lands exactly on that boundary.
    synthetic_base = boundary - 2 * candle
    shift = synthetic_base - base
    shifted = [{**c, 'open_time': c['open_time'] + shift} for c in candles]
    shifted_marks = [{'open_time': m['open_time'] + shift, 'close': m['close']} for m in marks]
    # Signal on candle 0 fills at candle 1 open (= synthetic_base + candle).
    # max_bars=1: that bar's close boundary = synthetic_base + 2*candle = boundary,
    # so the timeout exit event lands exactly on the internal bimonthly boundary.
    signals = {synthetic_base: {'strategy': 'boundary_test', 'signal': 'BUY_SIGNAL',
                                'reference': 100.0, 'stop_reference': 80.0, 'target_reference': 120.0,
                                'max_bars': 1}}
    funding = [{'time': boundary, 'rate': 0.0001, 'mark_price': 100.0}]
    result = replay(shifted, shifted_marks, funding, signals, cost=BASE_COST, rules=BASE_RULES,
                    initial_balance=500, start=synthetic_base, end=synthetic_base + 6 * candle)
    trade = result['trades'][0]
    boundary_label = f'{windows[1][0]}~{windows[1][1]}'
    exit_label = window_of_exit(trade['exit_event_ms'], windows)
    wr = window_results([{**trade, 'strategy': 'boundary_test'}], [], windows)
    # Which window owns this trade under the exit_event convention?
    owner = [w for w in wr if w['trades'] == 1]
    total_window_trades = sum(w['trades'] for w in wr)
    return {
        'boundary_utc': iso_ms(boundary), 'timeout_exit_event_utc': trade['exit_event_utc'],
        'exit_time_basis': trade['exit_time_basis'], 'reason': trade['reason'],
        'close_ms_utc': trade['close_time_utc'],
        'funding_settled_at_boundary': any(int(e['time']) == boundary for e in trade['funding_events']),
        'expected_funding': -0.0001 * 100.0 * trade['quantity'], 'funding': trade['funding'],
        'window_by_close_ms': window_label(int(trade['close_ms']), windows),
        'window_by_exit_event_ms': exit_label, 'expected_window': boundary_label,
        'window_owner': owner[0]['window'] if owner else None, 'window_trades_total': total_window_trades,
        'pass': (trade['reason'] == 'timeout' and trade['exit_event_ms'] == boundary
                 and exit_label == boundary_label
                 and any(int(e['time']) == boundary for e in trade['funding_events'])
                 and abs(trade['funding'] + 0.0001 * 100.0 * trade['quantity']) < 1e-9
                 and total_window_trades == 1 and bool(owner)),
        'note': '退出事件恰落在内部双月边界时归属其后的窗口（按 exit_event_ms 半开区间 [start,end)）；'
                '同刻先结资金费再成交；该笔只在唯一窗口计一次。',
    }


def terminal_close_ownership(config: dict) -> dict:
    """全期末强制平仓的唯一归属: end_of_window 归属最后一个双月窗口，仅计一次。"""
    windows = config['holdout_windows']
    last = windows[-1]
    end = utc_ms(last[1])
    label = f'{last[0]}~{last[1]}'
    # Synthetic session ending exactly at the final window boundary; no stop or
    # target is touched, so the open position is flattened as end_of_window.
    candle = BAR_MS
    session_start = end - 4 * candle
    candles = [{'open_time': session_start + i * candle, 'open': 100.0, 'high': 100.5,
                'low': 99.5, 'close': 100.0, 'volume': 1.0} for i in range(5)]
    marks = [{'open_time': c['open_time'], 'close': 100.0} for c in candles]
    signals = {session_start: {'strategy': 'terminal_test', 'signal': 'BUY_SIGNAL',
                               'reference': 100.0, 'stop_reference': 80.0, 'target_reference': 120.0,
                               'max_bars': 100}}
    result = replay(candles, marks, [], signals, cost=BASE_COST, rules=BASE_RULES,
                    initial_balance=500, start=session_start, end=end)
    trade = result['trades'][0]
    rows = window_results([trade], [], windows)
    owner = [w for w in rows if w['trades'] == 1]
    total = sum(w['trades'] for w in rows)
    return {'terminal_exit_utc': trade['exit_event_utc'], 'exit_event_ms': trade['exit_event_ms'],
            'reason': trade['reason'], 'expected_window': label,
            'window_by_close_ms': window_label(int(trade['close_ms']), windows),
            'window_by_exit_event_ms': window_of_exit(trade['exit_event_ms'], windows),
            'window_owner': owner[0]['window'] if owner else None, 'window_trades_total': total,
            'pass': (trade['reason'] == 'end_of_window' and trade['exit_event_ms'] == end
                     and bool(owner) and owner[0]['window'] == [last[0], last[1]] and total == 1),
            'note': '全期末强平的 exit_event_ms 落在最后窗口右边界，半开区间 [start,end) 会判 OUTSIDE，'
                    '故显式定义归属最后一个窗口，保证每笔只计一次、窗口汇总与总账对平。'}


def bollinger_funnel(signal_counts: dict, rejections: dict, trades: list[dict], variant: dict,
                     kdj: dict | None = None) -> dict:
    """Ordered first-blocking-reason funnel for the frozen Bollinger variant."""
    steps = [
        ('regime_filter', signal_counts.get('regime_filter', 0), 'RANGE 过滤（未进入布林带/RSI 检查）'),
        ('no_band_reentry', signal_counts.get('no_band_reentry', 0), '布林带与 RSI 未触发'),
        ('insufficient_kdj_history', signal_counts.get('insufficient_kdj_history', 0), 'KDJ 历史不足'),
        ('kdj_reject_direct', signal_counts.get('kdj_reject_direct', 0), 'KDJ 当根未交叉，直接拒绝'),
        ('position_occupied', rejections.get('position_occupied', 0), '已有持仓占用，候选未使用'),
        ('range_risk_reward_gate', rejections.get('range_risk_reward_gate', 0), '扣费后盈亏比门槛拒绝'),
        ('invalid_target_stop', rejections.get('invalid_target_stop', 0), '止损/止盈相对成交价无效'),
        ('sizing_reject', sum(rejections.get(k, 0) for k in
                              ('below_min_quantity', 'below_min_notional', 'invalid_stop_distance')),
         '按止损风险取整后低于最小数量/名义金额'),
        ('filled', len(trades), '实际成交'),
    ]
    return {
        'variant': variant, 'kdj_applicable_in_frozen_variant': bool(variant.get('use_kdj')),
        'ordered_steps': [
            {'order': i + 1, 'stage': name, 'count': count, 'description': desc}
            for i, (name, count, desc) in enumerate(steps)
        ],
        'signals_generated': signal_counts.get('signal', 0),
        'rejections': dict(rejections),
        'kdj_reference': (None if kdj is None else {
            'direct_rejected_signals': kdj['direct_rejected_signals'],
            'with_kdj_trades': kdj['with_kdj']['trades'],
            'with_kdj_net_pnl': kdj['with_kdj']['net_pnl'],
            'without_kdj_trades': kdj['without_kdj']['trades'],
            'without_kdj_net_pnl': kdj['without_kdj']['net_pnl'],
            'note': 'KDJ path comparison is separate from the frozen noregime_nokdj funnel; 0 trades = 证据不足.',
        }),
        'note': 'Signal-stage counts come from signals_bollinger; replay-stage counts are first-blocking per candidate. A candidate is counted once at the earliest stage it fails.',
    }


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


F10_LEGACY_CASES = [
    ('lowfreq_trend', 'base', '2026-10-30T00:00:00Z'),
    ('lowfreq_trend', 'stress', '2026-10-30T00:00:00Z'),
    ('fast_attack', 'base', '2026-09-18T15:00:00Z'),
]


def write_cross_checks(payload: dict, all_trades: list[dict], cost_rows: list[dict], out_dir: Path) -> dict:
    """Archived-vs-new evidence. Never rewrites the archived BN-PERP-01 files."""
    archive = ROOT / 'docs/perp_research'
    with (archive / 'output' / 'trades.csv').open(encoding='utf-8', newline='') as handle:
        old_trades = list(csv.DictReader(handle))
    old_summary = json.loads((archive / 'output' / 'summary.json').read_text(encoding='utf-8'))
    old_regression = json.loads((archive / 'F06_F09_REGRESSION.json').read_text(encoding='utf-8'))
    with (ROOT / 'docs/perp_research/data/funding.csv').open(encoding='utf-8', newline='') as handle:
        funding_rows = list(csv.DictReader(handle))
    fund_at = {int(row['time']): row for row in funding_rows}

    def find(rows, key):
        strategy, scenario, fill = key
        return next((r for r in rows if r['strategy'] == strategy and r['scenario'] == scenario
                     and r['fill_time_utc'] == fill), None)

    def as_events(value):
        if isinstance(value, str):
            return json.loads(value) if value else []
        return list(value or [])

    f10_cases = []
    for key in F10_LEGACY_CASES:
        old, new = find(old_trades, key), find(all_trades, key)
        if old is None or new is None:
            f10_cases.append({'strategy': key[0], 'scenario': key[1], 'fill_utc': key[2],
                              'status': 'TRAIN_NOT_FOUND', 'old_found': old is not None,
                              'new_found': new is not None})
            continue
        boundary = int(new['close_bar_end_ms'])
        event = fund_at.get(boundary)
        signed = -1 if new['direction'] == 'LONG' else 1
        expected = signed * float(event['rate']) * float(event['mark_price']) * float(new['quantity'])
        events = as_events(new['funding_events'])
        present = any(int(e['time']) == boundary for e in events)
        old_events = as_events(old.get('funding_events'))
        f10_cases.append({
            'strategy': key[0], 'scenario': key[1], 'fill_utc': key[2],
            'exit_event_utc': new['exit_event_utc'], 'exit_time_basis': new['exit_time_basis'],
            'reason': new['reason'], 'settlement_utc': iso_ms(boundary),
            'rate': float(event['rate']), 'mark_price': float(event['mark_price']),
            'old_quantity': float(old['quantity']), 'new_quantity': float(new['quantity']),
            'old_funding': float(old['funding']), 'new_funding': float(new['funding']),
            'expected_added_funding': expected,
            'old_event_present': any(int(e['time']) == boundary for e in old_events),
            'new_event_present': present,
            'old_net_pnl': float(old['net_pnl']), 'new_net_pnl': float(new['net_pnl']),
            'delta_net_pnl': float(new['net_pnl']) - float(old['net_pnl']),
            'status': 'FIXED' if present and not any(int(e['time']) == boundary for e in old_events) else 'REVIEW',
        })

    stress_keys = ('lowfreq_trend/stress', 'bollinger/stress', 'fast_attack/stress')
    drawdown_correction = {}
    for key in stress_keys:
        name = key.split('/')[0]
        drawdown_correction[key] = {
            'archived_evidence_value': old_regression['F09']['equity_checks'][key]['summary_max_drawdown'],
            'series_recomputed_value': old_regression['F09']['equity_checks'][key]['series_max_drawdown'],
            'new_stress_summary_usdt': payload['summary'][name]['stress']['max_drawdown_usdt'],
            'source': f"new summary.json summary.{name}.stress.max_drawdown_usdt",
        }

    identity = {'trades_checked': len(all_trades), 'max_abs_error': 0.0, 'by_scenario': {}}
    for trade in all_trades:
        err = abs(trade['gross_pnl'] - trade['fee'] - trade['execution_cost']
                  + trade['funding'] - trade['net_pnl'])
        identity['max_abs_error'] = max(identity['max_abs_error'], err)
        group = f"{trade['strategy']}/{trade['scenario']}"
        slot = identity['by_scenario'].setdefault(group, {'trades': 0, 'max_abs_error': 0.0,
                                                          'gross_pnl': 0.0, 'fee': 0.0,
                                                          'execution': 0.0, 'funding': 0.0, 'net_pnl': 0.0})
        slot['trades'] += 1
        slot['max_abs_error'] = max(slot['max_abs_error'], err)
        for field, target in (('gross_pnl', 'gross_pnl'), ('fee', 'fee'), ('execution_cost', 'execution'),
                              ('funding', 'funding'), ('net_pnl', 'net_pnl')):
            slot[target] += trade[field]

    result_diff = {}
    for name, item in payload['summary'].items():
        old = old_summary['summary'][name]
        result_diff[name] = {
            'base_trades': [old['base']['trades'], item['base']['trades']],
            'stress_trades': [old['stress']['trades'], item['stress']['trades']],
            'base_net_pnl': [old['base']['net_pnl'], item['base']['net_pnl']],
            'stress_net_pnl': [old['stress']['net_pnl'], item['stress']['net_pnl']],
            'base_max_drawdown_pct': [old['drawdown_pct'], item['drawdown_pct']],
            'stress_max_drawdown_usdt': [old['stress']['max_drawdown_usdt'], item['stress']['max_drawdown_usdt']],
            'demo_gate': [old_summary['gates'][name]['passed'], payload['gates'][name]['passed']],
        }

    evidence = {
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'baseline_archive_commit': '11f5eac',
        'archived_files_untouched': ['output/trades.csv', 'output/summary.json', 'F06_F09_REGRESSION.json'],
        'F10': {'rule': 'funding settles before same-timestamp trade; timeout/window-end exits use close boundary',
                'legacy_records': f10_cases},
        'F11': {'rule': 'alternate rules replayed under base and stress; zero trades = 证据不足; ties explicit',
                'stress_drawdown_correction': drawdown_correction,
                'archived_evidence_kept': 'docs/perp_research/F06_F09_REGRESSION.json'},
        'attribution_identity': identity,
        'result_diff': result_diff,
    }
    (out_dir / 'BN_PERP_02_EVIDENCE.json').write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'result_diff.json').write_text(
        json.dumps(result_diff, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return evidence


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
                all_trades.append({**trade, 'strategy': name, 'scenario': scenario,
                                   'window': window_of_exit(trade['exit_event_ms'], config['holdout_windows'])})
            for row in result['equity']:
                all_equity.append({'strategy': name, 'scenario': scenario, **row})
            cost_rows.append({'strategy': name, 'scenario': scenario,
                              'fee': sum(t['fee'] for t in result['trades']),
                              'execution': sum(t['execution_cost'] for t in result['trades']),
                              'gap_excess': sum(t.get('gap_excess', 0.0) for t in result['trades']),
                              'funding': sum(t['funding'] for t in result['trades'])})
    gates = gate_check(summary, config['demo_gate'])
    kdj = kdj_compare(candles, marks, funding, m15, config, hold_start, end, volatility, variant)

    # F11: the alternate rule set is actually replayed under BOTH cost scenarios.
    alt_metrics = {}
    for name, signal_map in strategies.items():
        alt_base = run_replay(candles, marks, funding, signal_map, config, hold_start, end, 'base',
                              alternate=True, volatility=volatility)
        alt_stress = run_replay(candles, marks, funding, signal_map, config, hold_start, end, 'stress',
                                alternate=True, volatility=volatility)
        ab = metrics(alt_base['trades'], alt_base['equity'], drop_best=config['demo_gate']['drop_best'])
        ast = metrics(alt_stress['trades'], alt_stress['equity'])
        alt_metrics[name] = {
            'base': ab, 'stress': ast,
            'windows': window_results(alt_base['trades'], alt_base['equity'], config['holdout_windows']),
            'rejections': dict(alt_base['rejections']),
        }
    alt_for_gate = {name: {'base': item['base'], 'stress': item['stress'], 'windows': item['windows'],
                           'drawdown_pct': item['base']['max_drawdown_pct']}
                    for name, item in alt_metrics.items()}
    alt_gates = gate_check(alt_for_gate, config['demo_gate'])
    base_rank = rank_by_net({n: summary[n]['base'] for n in summary})
    alt_rank = rank_by_net({n: alt_metrics[n]['base'] for n in alt_metrics})

    def scenario_metrics(item, scenario):
        m = item[scenario]
        return {'trades': m['trades'], 'net_pnl': m['net_pnl'],
                'max_drawdown_usdt': m['max_drawdown_usdt'], 'max_drawdown_pct': m['max_drawdown_pct'],
                'evidence': m['evidence'], 'fees': m['fees'], 'execution': m['execution_cost'],
                'funding': m['funding'], 'gross_pnl': m['gross_pnl']}

    sensitivity = {
        'alternate_rules': rules_from(config, True).as_dict(),
        'cost_scenarios': {'base': cfg_from(config, 'base').as_dict(),
                           'stress': cfg_from(config, 'stress').as_dict()},
        'base_ranking': base_rank, 'alternate_ranking': alt_rank,
        'ranking_changed': base_rank['ranking'] != alt_rank['ranking'],
        'base_gates': gates, 'alternate_gates': alt_gates,
        'scenarios': {n: {'base': scenario_metrics(item, 'base'), 'stress': scenario_metrics(item, 'stress')}
                      for n, item in alt_metrics.items()},
        'windows': {n: item['windows'] for n, item in alt_metrics.items()},
        'rejections': {n: item['rejections'] for n, item in alt_metrics.items()},
        'note': 'F11: both scenarios are replayed independently; zero-trade rows are 证据不足 and excluded from ranking; exact ties are listed explicitly.',
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / 'trades.csv',
              ['strategy', 'scenario', 'direction', 'regime', 'volatility_label', 'volatility_label_ms',
               'volatility_label_utc', 'signal_time_utc', 'signal_ms', 'fill_time_utc', 'fill_ms',
               'close_time_utc', 'close_ms', 'close_bar_end_utc', 'close_bar_end_ms', 'exit_event_utc',
               'exit_event_ms', 'exit_time_basis', 'window', 'reason', 'quantity',
               'reference_price', 'entry_fill_reference',
               'entry_price', 'exit_reference', 'exit_fill_reference', 'exit_price', 'stop_price',
               'target_price', 'gross_pnl', 'entry_fee', 'exit_fee', 'fee', 'execution_cost', 'gap_excess',
               'funding', 'net_pnl', 'equity_after', 'signal', 'max_bars', 'funding_events'],
              all_trades)
    cost_detail = []
    for trade in all_trades:
        error = (trade['gross_pnl'] - trade['fee'] - trade['execution_cost']
                 + trade['funding'] - trade['net_pnl'])
        cost_detail.append({**trade, 'identity_error': error})
    write_csv(out_dir / 'cost_detail.csv',
              ['strategy', 'scenario', 'window', 'direction', 'fill_time_utc', 'close_time_utc',
               'exit_event_utc', 'exit_time_basis', 'reason', 'quantity', 'entry_fill_reference',
               'exit_reference', 'gross_pnl', 'entry_fee', 'exit_fee', 'fee', 'execution_cost',
               'gap_excess', 'funding', 'net_pnl', 'identity_error'], cost_detail)
    write_csv(out_dir / 'equity.csv',
              ['strategy', 'scenario', 'time_utc', 'time_ms', 'realized_equity', 'mark_price',
               'unrealized', 'mark_equity', 'drawdown'], all_equity)
    attribution = attribution_rows(all_trades, config['holdout_windows'])
    write_csv(out_dir / 'attribution_groups.csv',
              ['strategy', 'scenario', 'dimension', 'group', 'trades', 'gross_pnl', 'fee', 'execution',
               'funding', 'net_pnl', 'expectancy', 'win_rate', 'evidence'], attribution)
    recon = scenario_reconciliation(attribution, all_trades, summary)
    boundary = window_boundary_checks(config)
    terminal = terminal_close_ownership(config)
    (out_dir / 'RECONCILIATION.json').write_text(
        json.dumps({'generated_at_utc': datetime.now(timezone.utc).isoformat(),
                    'scenario_reconciliation': recon,
                    'window_boundary_check': boundary,
                    'terminal_close_ownership': terminal,
                    'recheck': 'BN-PERP-02 independent acceptance items 1 (per-scenario groups) and 2 (window exit attribution)',
                    'all_pass': recon['all_ok'] and boundary['pass'] and terminal['pass']},
                   ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    funnel = bollinger_funnel(signal_counts.get('bollinger', {}), summary['bollinger']['rejections'],
                              [t for t in all_trades if t['strategy'] == 'bollinger' and t['scenario'] == 'base'],
                              variant, kdj=kdj)
    (out_dir / 'bollinger_funnel.json').write_text(
        json.dumps(funnel, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    plot_curves(equity_by_strategy, out_dir / 'equity_drawdown.png')
    plot_costs(cost_rows, out_dir / 'cost_breakdown.png')
    payload = {'generated_at_utc': datetime.now(timezone.utc).isoformat(), 'config': config,
               'holdout': config['holdout_windows'], 'selected_variant': variant,
               'summary': summary, 'gates': gates, 'kdj_compare': kdj, 'rule_sensitivity': sensitivity,
               'attribution_groups': len(attribution), 'bollinger_funnel': funnel,
               'rework': 'BN-PERP-01 F01-F09 retained; BN-PERP-02 F10 funding-before-trade at same timestamp with close-boundary exits, F11 dual-scenario alternate rules with 证据不足 and tie handling, raw-reference P&L ledger and loss attribution',
               'volatility_method': 'M15 ATR14 / close, 90th percentile of prior 30 complete UTC days',
               'volatility_label_time': 'most recently closed M15 bar at simulated entry fill (next M5 open)',
               'h1_trend_lookback': 'only H1 bars closed at or before the M15 confirmation timestamp',
               'lowfreq_max_hold_hours': config['strategies']['lowfreq_trend']['max_hold_hours'],
               'exit_time_convention': 'timeout and end_of_window use the M5 close boundary; opening gaps and intraday stop/target fills are stamped at the M5 bar open',
               'pnl_identity': 'net_pnl = gross_pnl(raw reference prices) - fee - execution_cost + funding'}
    evidence = write_cross_checks(payload, all_trades, cost_rows, out_dir)
    evidence['scenario_reconciliation'] = recon
    evidence['window_boundary_check'] = boundary
    boundary['terminal_close_ownership'] = terminal
    (out_dir / 'BN_PERP_02_EVIDENCE.json').write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    payload['cross_checks'] = {'f10_cases': len(evidence['F10']['legacy_records']),
                               'identity_max_error': evidence['attribution_identity']['max_abs_error'],
                               'scenario_reconciliation_all_ok': recon['all_ok'],
                               'window_boundary_pass': boundary['pass'],
                               'terminal_close_pass': terminal['pass'],
                               'files': ['BN_PERP_02_EVIDENCE.json', 'result_diff.json',
                                         'scenario_reconciliation.json', 'window_boundary_check.json']}
    (out_dir / 'scenario_reconciliation.json').write_text(
        json.dumps(recon, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'window_boundary_check.json').write_text(
        json.dumps({'window_boundary': boundary, 'terminal_close': terminal},
                   ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'summary.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    write_report(payload, out_dir / 'report.md')
    return payload


def _fmt(value, suffix='', digits=2):
    return '' if value is None else f'{value:.{digits}f}{suffix}'


def write_report(payload: dict, path: Path) -> None:
    lines = ['# BN-PERP-02 BTCUSDT 永续策略回测修正与亏损归因报告', '',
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
    rs = payload['rule_sensitivity']
    lines += ['', '## 规则敏感性（F11 双情景）', '',
              f"基准排名：{' > '.join(rs['base_ranking']['ranking']) or '无'}；证据不足：{', '.join(rs['base_ranking']['insufficient']) or '无'}。",
              f"替代规则排名：{' > '.join(rs['alternate_ranking']['ranking']) or '无'}；证据不足：{', '.join(rs['alternate_ranking']['insufficient']) or '无'}。",
              f"并列：{rs['alternate_ranking']['ties'] or '无'}。",
              '| 策略 | 基础笔数 | 基础净收益 | 基础回撤% | 压力笔数 | 压力净收益 | 压力回撤 USDT | 证据 | Demo |',
              '| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |']
    for name, item in rs['scenarios'].items():
        b, s = item['base'], item['stress']
        gate = rs['alternate_gates'][name]
        lines.append(f"| {name} | {b['trades']} | {b['net_pnl']:.2f} | {b['max_drawdown_pct']:.2f}% | "
                     f"{s['trades']} | {s['net_pnl']:.2f} | {s['max_drawdown_usdt']:.2f} | "
                     f"{b['evidence']} | {'通过' if gate['passed'] else '未通过'} |")
    lines += ['', '替代规则拒单计数（基础情景）：' + ', '.join(
        f'{name}: {rejects}' for name, rejects in rs['rejections'].items()) + '。',
              '口径：替代规则独立回放基础与压力；零成交标「证据不足」且不参与绩效排序；同值显式列为并列。', '',
              '## 分行情', '']
    for name, item in payload['summary'].items():
        lines += [f"### {name}", '', '| 标签 | 笔数 | 净收益 | 胜率 | 单笔期望 |', '| --- | ---: | ---: | ---: | ---: |']
        for label, value in item['regime'].items():
            lines.append(f"| {label} | {value['trades']} | {value['net_pnl']:.2f} | "
                         f"{_fmt(value['win_rate'], '%', 1)} | {_fmt(value['expectancy'])} |")
        lines.append('')
    lines += ['## 主要亏损原因与不确定性', '',
              '- F01/F10：BN-PERP-02 归因账以未加滑点的模拟参考价计算 `gross_pnl`，满足 `净盈亏 = 毛盈亏 - 手续费 - 执行损耗 + 带符号资金费`。仓位按止损成交价加双边手续费计算，向下取整后校验 1 倍敞口与最小交易规则。',
              '- F02：资金费代理价取结算时刻已收盘的最近 M5 标记价，首条用同源 2025-04 预热月包补齐，`anchor_lag_ms >= 0` 见 `manifest.json`。',
              '- F03：低频趋势只在 M15 收盘确认突破、下一根 M5 开盘成交；快攻恢复 TREND 状态过滤；快攻与布林带均执行本轮统一成本下的扣费后盈亏比门槛。信号/过滤/成交/退出计数见 `summary.json.signal_counts` 与 `rejections`。',
              '- F04：KDJ 仅当根交叉；`variant_selection.json` 从当轮输出目录冻结并显式传入，不读默认目录旧选型。',
              '- F05：回撤率逐点以当时权益峰值为分母；`trades.csv` 含基础与压力两种情景逐笔，`equity.csv` 含窗口期末权益。',
              '- F06：低频趋势在 M15 收盘确认时只用已收盘 H1。原 01:45 UTC 空单使用的 01:00–02:00 H1 当时尚未收盘，按收盘 H1 回算方向为 0，信号被移除；整点按同一口径纳入刚好收盘的 H1。',
              '- F07：低频趋势最长持仓改为 Spec 的 24 小时（288 根 M5 实际时长），不再用 48 根回放 M5 的 4 小时；超时按实际持仓时间判定，`trades.csv.reason=timeout` 与 `max_bars` 可对账。',
              '- F08：波动标签取入场时最近已收盘的 M15，`trades.csv` 的 `volatility_label_ms` 给出所用 K 线开盘时间；入场后该 M15 的后续变化不改变已发生标签，分行情指标据此重算。',
              '- F09：执行损耗按真实模拟成交参考价（入场下一根 M5 开盘、出场原始参考价）归因；持仓权益从含滑点入场成交价出发，计入已发生入场手续费与资金费并预估退出手续费，滑点不重复扣除。逐笔颜色见 `entry_fill_reference`、`exit_fill_reference`、`entry_fee`、`exit_fee`，回撤由 `equity.csv` 权益序列重算。',
              '- F10：同一时刻先结资金费再成交；已有仓位在同刻超时退出时先记该笔资金费再平仓，同刻新仓不参与当次结算。超时与窗口末用 M5 收盘边界，跳空用开盘时点，盘中触发沿用原撮合假设并以 M5 开盘为事件时点（见 `exit_time_basis` 与 `exit_event_utc`）。窗口末只归属一次，不跨窗重复。',
              '- F11：替代规则按基础与压力双情景独立回放；零成交标「证据不足」且不参与绩效排序，完全同值列为并列，给出数量步长/最小数量/最小名义金额拒单计数。压力回撤取压力汇总自身数值；历史 `F06_F09_REGRESSION.json` 保留归档，更正值与复算来源见 `BN_PERP_02_EVIDENCE.json`。',
              '- 复提第 1 项：分组归因按 (策略, 场景, 维度, 组名) 隔离汇总，场景严格分离；每维按场景求和回到该场景逐笔总账，对账见 `scenario_reconciliation.json` 与 `BN_PERP_02_EVIDENCE.json.scenario_reconciliation`。',
              '- 复提第 2 项：逐笔窗口、窗口收益与跨窗持仓统一按 `exit_event_ms` 归属；内部双月边界恰逢超时退出时归其后窗口并同刻先结资金费，全期末强平唯一归属最后窗口，每笔只计一次；合成用例见 `window_boundary_check.json`。',
              '- 规则来自显式研究假设；若替换合理规则改变排名或门槛，见 `summary.json` 的 `rule_sensitivity`，相关结论标待复核。',
              '- 与上一候选差异：F10 修复三条同刻漏计资金费记录并按参考价重列毛盈亏/执行损耗；F11 把替代规则从占位零成交改为真实双情景回放。策略参数、冻结数据、500 USDT 与成本配置均未改变。',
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
