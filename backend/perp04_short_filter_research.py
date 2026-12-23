"""BN-PERP-04 research runner: G0 baseline vs G1 short-filter vs G2 attribution.

Offline only. Reuses the frozen BN-PERP-01/02 engine (signals, replay, costs,
metrics) unchanged; the only new logic is the isolated G1 short-side filter.
No running strategy, config or exchange client is touched.

This stage produces ENGINEERING + ALREADY-SEEN HISTORY DIAGNOSTICS only.
Strategy benefit is NOT claimed; R08 stays NOT_RUN until three brand-new
bimonthly windows are collected after the thresholds are locked.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

import perp04_short_filter as filt  # noqa: E402
from btc_perpetual_regime import market_regime  # noqa: E402
from perp_research_data import load_csv, utc_ms  # noqa: E402
from perp_research_engine import (BASE_COST, BASE_RULES, STRESS_COST, by_group,  # noqa: E402
                                  high_volatility_labels, iso_ms, metrics,
                                  precompute_regimes, replay, signals_fast, write_csv)

DEFAULT_CONFIG = ROOT / 'docs/perp_research/perp04_short_filter_config.json'
DEFAULT_DATA = ROOT / 'docs/perp_research/data'
DEFAULT_OUT = ROOT / 'docs/perp_research/output_perp04'
FONTS = Path('C:/Windows/Fonts/msyh.ttc')
if FONTS.exists():
    font_manager.fontManager.addfont(str(FONTS))
    plt.rcParams['font.family'] = 'Microsoft YaHei'
plt.rcParams.update({'axes.unicode_minus': False, 'figure.facecolor': '#f6f8fb'})

G1_META_FIELDS = ('g1_label', 'g1_reason', 'g1_decision_ms', 'g1_h1_bar_open_ms',
                  'g1_h1_bar_close_ms', 'g1_m15_bar_open_ms', 'g1_m15_bar_close_ms',
                  'g1_ema20_h1', 'g1_ema50_h1', 'g1_atr14_m15', 'g1_adx14_m15',
                  'g1_bear_spread_atr')


def now_utc() -> str:
    """Deterministic run stamp from config, so clean reruns are byte-identical.

    Set by run() from config['deterministic_generated_at_utc']; the fallback is
    only used if a caller invokes helpers without going through run().
    """
    return _RUN_STAMP or datetime.now(timezone.utc).isoformat()


_RUN_STAMP: str | None = None


def load_config(path: Path = DEFAULT_CONFIG) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def fast_cfg(config: dict):
    sys.path.insert(0, str(ROOT / 'strategies/binance'))
    from strategy_management.binance_btc_perpetual_config import BinanceBtcPerpetualConfig
    return BinanceBtcPerpetualConfig.model_validate(config['strategies']['fast_attack'])


def load_market(data_dir: Path):
    return (load_csv(data_dir / 'candles_5m.csv'), load_csv(data_dir / 'mark_5m.csv'),
            load_csv(data_dir / 'funding.csv'), load_csv(data_dir / 'candles_15m.csv'),
            load_csv(data_dir / 'candles_1h.csv'))


def cost_for(config: dict, name: str):
    raw = config['costs'][name]
    from perp_research_engine import CostConfig
    return CostConfig(**raw)


def rules_for(config: dict):
    from perp_research_engine import RuleConfig
    return RuleConfig(**config['rules'])


def window_label(ms: int, windows: list[list[str]]) -> str:
    for start_s, end_s in windows:
        if utc_ms(start_s) <= ms < utc_ms(end_s):
            return f'{start_s}~{end_s}'
    return 'OUTSIDE'


def build_signals(candles, m15, h1, config, start, end):
    """G0 raw fast-attack signals with per-stage rejection counts."""
    counter = Counter()
    regimes = precompute_regimes(m15)
    signals = signals_fast(candles, m15, h1, start, end, fast_cfg(config),
                           regime_for_count=regimes, counts=counter)
    return signals, dict(counter)


def attach_meta(trades: list[dict], signals: dict, group: str, scenario: str,
                windows: list[list[str]]) -> list[dict]:
    out = []
    for trade in trades:
        sig = signals.get(trade['signal_ms'], {})
        row = {**trade, 'group': group, 'scenario': scenario,
               'window': window_label(int(trade['exit_event_ms']), windows)}
        for key in G1_META_FIELDS:
            row[key] = sig.get(key)
        row['identity_error'] = (trade['gross_pnl'] - trade['fee'] - trade['execution_cost']
                                 + trade['funding'] - trade['net_pnl'])
        out.append(row)
    return out


def scenario_replay(candles, marks, funding, signals, config, scenario, start, end, volatility):
    result = replay(candles, marks, funding, signals, cost=cost_for(config, scenario),
                    rules=rules_for(config), initial_balance=config['initial_balance'],
                    start=start, end=end, volatility=volatility)
    return result


def summarize(result: dict, config: dict, windows: list[list[str]], drop_best: int) -> dict:
    m = metrics(result['trades'], result['equity'], drop_best=drop_best)
    wrows = []
    labels = [f'{a}~{b}' for a, b in windows]
    for idx, (start_s, end_s) in enumerate(windows):
        start, end = utc_ms(start_s), utc_ms(end_s)
        label = labels[idx]
        group = [t for t in result['trades'] if window_label(int(t['exit_event_ms']), windows) == label]
        within = [row for row in result['equity'] if row['time_ms'] < end]
        wrows.append({'window': [start_s, end_s], **metrics(group, within)})
    return {'trades': m['trades'], 'net_pnl': m['net_pnl'], 'gross_pnl': m['gross_pnl'],
            'fee': m['fees'], 'execution': m['execution_cost'], 'funding': m['funding'],
            'win_rate': m['win_rate'], 'expectancy': m['expectancy'],
            'profit_factor': m.get('profit_factor'), 'max_drawdown_usdt': m['max_drawdown_usdt'],
            'max_drawdown_pct': m['max_drawdown_pct'], 'drop_best_net': m['net_pnl_drop_best'],
            'evidence': m['evidence'], 'rejections': result['rejections'],
            'windows': wrows, 'final_equity': result['final_equity']}


def g2_attribution(g0_trades: list[dict]) -> dict:
    """Direction and exit-reason breakdown of G0; no fills are changed."""
    rows = []
    by_dir = defaultdict(list)
    for trade in g0_trades:
        by_dir[trade['direction']].append(trade)
    for direction in ('LONG', 'SHORT'):
        subset = by_dir.get(direction, [])
        block = {'direction': direction, 'trades': len(subset),
                 'net_pnl': sum(t['net_pnl'] for t in subset),
                 'gross_pnl': sum(t['gross_pnl'] for t in subset),
                 'fee': sum(t['fee'] for t in subset),
                 'execution': sum(t['execution_cost'] for t in subset),
                 'funding': sum(t['funding'] for t in subset),
                 'by_reason': {}}
        for reason in ('stop', 'target', 'timeout', 'end_of_window'):
            part = [t for t in subset if t['reason'] == reason]
            block['by_reason'][reason] = {
                'trades': len(part), 'net_pnl': sum(t['net_pnl'] for t in part),
                'evidence': '充分' if len(part) >= 30 else '证据不足'}
        block['evidence'] = '充分' if len(subset) >= 30 else '证据不足'
        rows.append(block)
    return {'groups': rows, 'note': 'G2 only labels G0 trades by direction/exit-reason; it does not change any fill.'}


def counterfactual(g0_all: list[dict], filter_log: list[dict]) -> dict:
    """Reconnect G1-filtered SHORT signal ids to their realised G0 fills.

    Already-seen history diagnostic only. NOT a strategy effect proof.
    """
    filtered_ids = {int(row['signal_id']) for row in filter_log if row['label'] != 'PASS'}
    g0_by_signal = {int(t['signal_ms']): t for t in g0_all if t['direction'] == 'SHORT'}
    hits = []
    for sid in sorted(filtered_ids):
        trade = g0_by_signal.get(sid)
        if trade:
            hits.append({'signal_id': sid, 'signal_utc': iso_ms(sid),
                         'would_fill_in_g0': True, 'reason_in_g0': trade['reason'],
                         'net_pnl': trade['net_pnl'], 'gross_pnl': trade['gross_pnl'],
                         'classification': 'filtered_loss' if trade['net_pnl'] < 0 else 'missed_win'})
        else:
            hits.append({'signal_id': sid, 'signal_utc': iso_ms(sid),
                         'would_fill_in_g0': False, 'reason_in_g0': None,
                         'net_pnl': None, 'gross_pnl': None,
                         'classification': 'no_g0_fill'})
    filled = [h for h in hits if h['would_fill_in_g0']]
    losses = [h for h in filled if h['classification'] == 'filtered_loss']
    wins = [h for h in filled if h['classification'] == 'missed_win']
    stops = [h for h in filled if h['reason_in_g0'] == 'stop']
    return {
        'rule': '按 signal_id 回连 G0 已实现成交；只作已见历史诊断，不构成效果证明',
        'filtered_short_signals': len(filtered_ids),
        'g0_filled_matches': len(filled),
        'no_g0_fill': sum(1 for h in hits if h['classification'] == 'no_g0_fill'),
        'originally_profitable_count': len(wins),
        'originally_profitable_net': sum(h['net_pnl'] for h in wins),
        'originally_losing_count': len(losses),
        'originally_losing_net': sum(h['net_pnl'] for h in losses),
        'stop_loss_count': len(stops),
        'stop_loss_net': sum(h['net_pnl'] for h in stops),
        'rows': hits,
        'evidence': '充分' if len(filled) >= 30 else '证据不足',
    }


def funnel(signal_counts: dict, filter_log: list[dict], g0_trades: list[dict],
           g1_trades: list[dict], signals_g0: dict) -> dict:
    raw_short = sum(1 for s in signals_g0.values() if s['signal'] == 'SELL_SIGNAL')
    raw_long = sum(1 for s in signals_g0.values() if s['signal'] == 'BUY_SIGNAL')
    pass_n = sum(1 for r in filter_log if r['label'] == 'PASS')
    reject_n = sum(1 for r in filter_log if r['label'] == 'REJECT')
    unknown_n = sum(1 for r in filter_log if r['label'] == 'UNKNOWN')
    return {
        'signal_stage_counts': signal_counts,
        'raw_short_candidates': raw_short, 'raw_long_candidates': raw_long,
        'g1_short_pass': pass_n, 'g1_short_reject': reject_n, 'g1_short_unknown': unknown_n,
        'g1_reject_reasons': dict(Counter(r['reason'] for r in filter_log if r['label'] != 'PASS')),
        'g0_filled': len(g0_trades), 'g1_filled': len(g1_trades),
        'long_invariance': {'g0_long_signals': raw_long,
                            'g1_long_signals': sum(1 for s in signals_g0.values() if s['signal'] == 'BUY_SIGNAL'),
                            'note': 'G1 never modifies LONG signals'},
        'note': 'Ordered first-blocking counts from signals_fast; G1 counts are per SHORT candidate.',
    }


def cost_sensitivity(summary: dict) -> dict:
    """Cost multiplier interval at which net PnL crosses zero. No cost reduction assumed as proof."""
    out = {}
    for group in ('G0', 'G1'):
        for scenario in ('base', 'stress'):
            m = summary[group][scenario]
            variable = m['fee'] + m['execution']
            net = m['net_pnl']
            if variable == 0:
                out[f'{group}/{scenario}'] = {'breakeven_multiplier': None,
                                              'note': 'no variable cost to scale'}
                continue
            # net(c) = gross + funding - c*variable ; net=0 -> c = (gross+funding)/variable
            breakeven = (m['gross_pnl'] + m['funding']) / variable
            out[f'{group}/{scenario}'] = {
                'current_multiplier': 1.0, 'breakeven_multiplier': round(breakeven, 6),
                'current_net': net, 'variable_cost': variable,
                'note': 'scales fee+execution together; sensitivity only, not a realised cost reduction',
            }
    return out


def plot_equity(equity_by_group: dict, path: Path) -> None:
    fig, axes = plt.subplots(2, 1, figsize=(12, 8), sharex=True, layout='constrained')
    colors = {'G0': '#b4474f', 'G1': '#2878a8'}
    for name, rows in equity_by_group.items():
        times = [datetime.fromtimestamp(r['time_ms'] / 1000, timezone.utc) for r in rows]
        axes[0].plot(times, [r['mark_equity'] for r in rows], label=name, color=colors.get(name), lw=1.2)
        axes[1].plot(times, [r['drawdown'] for r in rows], label=name, color=colors.get(name), lw=1.0)
    axes[0].set_title('BN-PERP-04 已见历史 G0/G1 标记权益（基础成本）')
    axes[0].set_ylabel('USDT')
    axes[0].axhline(500, color='#7c8794', lw=.8, ls='--')
    axes[0].legend(frameon=False, loc='upper left')
    axes[1].set_title('回撤（USDT）')
    axes[1].set_ylabel('USDT')
    for ax in axes:
        ax.grid(alpha=.18)
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m', tz=timezone.utc))
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
    fig.savefig(path, dpi=160)
    plt.close(fig)


TRADE_FIELDS = ['group', 'scenario', 'window', 'direction', 'signal', 'reason',
                'signal_ms', 'signal_time_utc', 'fill_ms', 'fill_time_utc',
                'exit_event_ms', 'exit_event_utc', 'exit_time_basis',
                'g1_label', 'g1_reason', 'g1_decision_ms', 'g1_h1_bar_open_ms',
                'g1_h1_bar_close_ms', 'g1_m15_bar_open_ms', 'g1_m15_bar_close_ms',
                'g1_ema20_h1', 'g1_ema50_h1', 'g1_atr14_m15', 'g1_adx14_m15',
                'g1_bear_spread_atr', 'quantity', 'reference_price', 'entry_fill_reference',
                'exit_fill_reference', 'gross_pnl', 'entry_fee', 'exit_fee', 'fee',
                'execution_cost', 'funding', 'net_pnl', 'equity_after', 'identity_error']


def run(config: dict, market, out_dir: Path) -> dict:
    global _RUN_STAMP
    _RUN_STAMP = config.get('deterministic_generated_at_utc') or datetime.now(timezone.utc).isoformat()
    candles, marks, funding, m15, h1 = market
    start = utc_ms(config['diagnostic_window'][0])
    end = utc_ms(config['diagnostic_window'][1])
    windows = config['diagnostic_windows']
    drop_best = config['demo_gate']['drop_best']

    signals_g0, signal_counts = build_signals(candles, m15, h1, config, start, end)
    th = config['g1_rule']['thresholds']
    pe = config['g1_rule']['periods']
    signals_g1, filter_log, filter_counts = filt.apply_g1(
        signals_g0, h1, m15, thresholds=th, periods=pe)

    volatility = high_volatility_labels(m15)
    summary: dict[str, dict] = {}
    all_trades: list[dict] = []
    equity_by_group: dict[str, list[dict]] = {}
    g0_trades_base: list[dict] = []
    for group, sigs in (('G0', signals_g0), ('G1', signals_g1)):
        summary[group] = {}
        for scenario in ('base', 'stress'):
            result = scenario_replay(candles, marks, funding, sigs, config, scenario,
                                     start, end, volatility)
            trades = attach_meta(result['trades'], sigs, group, scenario, windows)
            all_trades.extend(trades)
            summary[group][scenario] = summarize(result, config, windows, drop_best)
            if group == 'G0' and scenario == 'base':
                g0_trades_base = trades
            if group != 'G0' and scenario == 'base':
                equity_by_group[group] = result['equity']
        equity_by_group.setdefault('G0', summary_group_equity(candles, marks, funding,
                                   signals_g0, config, start, end, volatility))

    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / 'trades_g0_g1.csv', TRADE_FIELDS, all_trades)

    filter_fields = ['signal_id', 'direction', 'label', 'reason', 'decision_ms',
                     'h1_bar_open_ms', 'h1_bar_close_ms', 'm15_bar_open_ms', 'm15_bar_close_ms',
                     'ema20_h1', 'ema50_h1', 'atr14_m15', 'adx14_m15', 'bear_spread_atr',
                     'h1_bars_used', 'm15_bars_used']
    write_csv(out_dir / 'filter_log.csv', filter_fields, filter_log)

    fn = funnel(signal_counts, filter_log, g0_trades_base,
                [t for t in all_trades if t['group'] == 'G1' and t['scenario'] == 'base'],
                signals_g0)
    fn['by_reason'] = filter_counts
    cf = counterfactual([t for t in all_trades if t['group'] == 'G0' and t['scenario'] == 'base'],
                        filter_log)
    g2 = g2_attribution(g0_trades_base)

    max_err = max((abs(t['identity_error']) for t in all_trades), default=0.0)
    path_recon = {}
    for scenario in ('base', 'stress'):
        g0_set = [t for t in all_trades if t['group'] == 'G0' and t['scenario'] == scenario]
        g1_set = [t for t in all_trades if t['group'] == 'G1' and t['scenario'] == scenario]
        g0_ids = {int(t['signal_ms']) for t in g0_set}
        g1_ids = {int(t['signal_ms']) for t in g1_set}
        removed = [t for t in g0_set if int(t['signal_ms']) not in g1_ids]
        added = [t for t in g1_set if int(t['signal_ms']) not in g0_ids]
        removed_net = sum(t['net_pnl'] for t in removed)
        added_net = sum(t['net_pnl'] for t in added)
        path_delta = sum(t['net_pnl'] for t in g1_set) - sum(t['net_pnl'] for t in g0_set)
        expected_delta = added_net - removed_net
        path_recon[scenario] = {
            'g0_trades': len(g0_set), 'g1_trades': len(g1_set),
            'removed_signal_ids': sorted(int(t['signal_ms']) for t in removed),
            'removed_net': removed_net, 'added_signal_ids': sorted(int(t['signal_ms']) for t in added),
            'added_net': added_net, 'path_delta': path_delta, 'expected_delta': expected_delta,
            'abs_error': abs(path_delta - expected_delta),
            'pass': abs(path_delta - expected_delta) < 0.01,
            'note': 'G1 path delta must equal (newly filled nets) - (G0 nets of filtered signals removed). '
                    'A nonzero added set means removing a short freed a position slot for a later signal.',
        }
    recon = {
        'generated_at_utc': now_utc(),
        'trade_count': len(all_trades),
        'max_cost_identity_error': max_err,
        'cost_identity_pass': max_err < 0.01,
        'long_invariance_pass': fn['long_invariance']['g0_long_signals'] == fn['long_invariance']['g1_long_signals'],
        'g0_g1_trades': {'G0': fn['g0_filled'], 'G1': fn['g1_filled']},
        'path_reconciliation': path_recon,
        'all_pass': (max_err < 0.01
                     and fn['long_invariance']['g0_long_signals'] == fn['long_invariance']['g1_long_signals']
                     and all(v['pass'] for v in path_recon.values())),
        'note': 'net = gross - fee - execution + funding, per trade, recomputed from ledger.',
    }
    sens = cost_sensitivity(summary)

    plot_equity(equity_by_group, out_dir / 'equity_drawdown.png')

    payload = {
        'generated_at_utc': now_utc(),
        'task': 'BN-PERP-04 快攻空头止损过滤研究',
        'stage': 'engineering + already-seen history diagnostic (NOT strategy validation)',
        'r08': 'NOT_RUN',
        'config': config,
        'diagnostic_window': config['diagnostic_window'],
        'diagnostic_windows': windows,
        'g1_rule': config['g1_rule'],
        'signal_counts': signal_counts,
        'filter_funnel': fn,
        'counterfactual': cf,
        'g2_attribution': g2,
        'summary': summary,
        'cost_sensitivity': sens,
        'reconciliation': recon,
        'equity_curve': 'equity_drawdown.png',
        'decision': {
            'strategy_benefit_claimed': False,
            'demo_gate': 'NOT_EVALUATED',
            'reason': '工程验收+已见历史阶段；阈值锁定后需三个全新双月窗口，窗口未开始前不评价收益',
        },
        'engine_reuse': 'perp_research_engine.signals_fast/replay/metrics unchanged; only perp04_short_filter is new',
        'fixed_cost_note': config['g1_rule'].get('cost_note', ''),
    }
    (out_dir / 'summary.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'filter_funnel.json').write_text(
        json.dumps(fn, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'counterfactual.json').write_text(
        json.dumps(cf, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (out_dir / 'RECONCILIATION.json').write_text(
        json.dumps(recon, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    write_report(payload, out_dir / 'report.md')
    return payload


def summary_group_equity(candles, marks, funding, signals, config, start, end, volatility):
    result = scenario_replay(candles, marks, funding, signals, config, 'base', start, end, volatility)
    return result['equity']


def write_report(payload: dict, path: Path) -> None:
    s = payload['summary']
    fn = payload['filter_funnel']
    cf = payload['counterfactual']
    lines = ['# BN-PERP-04 快攻空头止损过滤 — 工程验收与已见历史诊断', '',
             f"生成时间（UTC）：{payload['generated_at_utc']}", '',
             '> 本轮仅为工程验收 + 已见历史诊断，**不构成策略效果证明**。'
             '阈值锁定并开始采集三个全新双月窗口后，才能评价收益；R08 保持 `NOT_RUN`。', '',
             '## 结论速览', '',
             '| 组 | 场景 | 笔数 | 净收益 USDT | 胜率 | 单笔期望 | 最大回撤% | 去最佳两笔 |',
             '| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |']
    for group in ('G0', 'G1'):
        for scenario in ('base', 'stress'):
            m = s[group][scenario]
            lines.append(f"| {group} | {scenario} | {m['trades']} | {m['net_pnl']:.2f} | "
                         f"{(m['win_rate'] or 0):.1f}% | {(m['expectancy'] or 0):.2f} | "
                         f"{m['max_drawdown_pct']:.2f}% | {m['drop_best_net']:.2f} |")
    lines += ['', '## 过滤漏斗', '',
              f"- 原始空头候选：{fn['raw_short_candidates']}；多头：{fn['raw_long_candidates']}（G1 不变）",
              f"- G1 空头通过：{fn['g1_short_pass']}；拒绝：{fn['g1_short_reject']}；UNKNOWN：{fn['g1_short_unknown']}",
              f"- 拒绝原因：{fn['g1_reject_reasons']}",
              f"- G0 成交：{fn['g0_filled']}；G1 成交：{fn['g1_filled']}", '',
              '## 反事实（已见历史，不作效果证明）', '',
              f"- 被过滤空头信号：{cf['filtered_short_signals']}；其中在 G0 成交：{cf['g0_filled_matches']}",
              f"- 原本盈利：{cf['originally_profitable_count']} 笔 / {cf['originally_profitable_net']:.2f} USDT（错过盈利）",
              f"- 原本亏损：{cf['originally_losing_count']} 笔 / {cf['originally_losing_net']:.2f} USDT（过滤亏损）",
              f"- 其中止损：{cf['stop_loss_count']} 笔 / {cf['stop_loss_net']:.2f} USDT；证据：{cf['evidence']}", '',
              '## 分组归因（G2，不改变成交）', '']
    for row in payload['g2_attribution']['groups']:
        lines.append(f"- {row['direction']}：{row['trades']} 笔，净 {row['net_pnl']:.2f} USDT"
                     f"（证据：{row['evidence']}）")
        for reason, part in row['by_reason'].items():
            if part['trades']:
                lines.append(f"    - {reason}：{part['trades']} 笔，净 {part['net_pnl']:.2f} USDT")
    lines += ['', '## 口径', '',
              '- G0 使用归档快攻原始信号；G1 仅对 SELL 候选附加过滤，多头完全沿用；'
              '成本、仓位、止盈止损、时间退出与撮合均不变。',
              '- 指标只用决策时点已完整收盘的 H1/M15 bar；'
              'bear_spread_atr = (EMA50_H1 - EMA20_H1) / ATR14_M15，'
              '要求 `>= 0.25` 且 `ADX14_M15 >= 25`；UNKNOWN 不通过。',
              '- 成本为显式研究假设，非实时账户费率或在线交易所规则。',
              '- 净盈亏恒等式逐笔重算，误差上限见 RECONCILIATION.json。', '',
              '风险提示：历史回测不代表未来收益，不构成投资建议。']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    run_cmd = sub.add_parser('run')
    run_cmd.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    run_cmd.add_argument('--data-dir', type=Path, default=DEFAULT_DATA)
    run_cmd.add_argument('--out-dir', type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    config = load_config(args.config)
    market = load_market(args.data_dir)
    payload = run(config, market, args.out_dir)
    print(json.dumps({
        'stage': payload['stage'], 'r08': payload['r08'],
        'G0_base': {k: payload['summary']['G0']['base'][k] for k in ('trades', 'net_pnl')},
        'G1_base': {k: payload['summary']['G1']['base'][k] for k in ('trades', 'net_pnl')},
        'reconciliation': payload['reconciliation'],
        'counterfactual': {k: payload['counterfactual'][k] for k in
                           ('filtered_short_signals', 'originally_losing_count',
                            'originally_profitable_count')},
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
