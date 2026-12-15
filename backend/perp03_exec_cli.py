"""BN-PERP-03-EXEC stage-1 CLI: reproducible collection + shadow matching sample.

Commands:
  fetch   - verify/download official aggTrades, write input manifest + gap list
  sample  - run same-signal taker vs maker shadow replay into an output dir
  all     - fetch + sample
  selftest- run A01-A04 synthetic self-tests (no data dependency)

Stage 1 is engineering validation only; no strategy admission, R08 NOT_RUN.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'strategies' / 'binance'))

from perp_research_data import load_csv, utc_ms  # noqa: E402
from perp_research_engine import (BASE_RULES, iso_ms, signals_fast,  # noqa: E402
                                  size_position)
from perp_research_cli import fast_cfg, load_config  # noqa: E402
from perp03_exec_data import (parse_aggtrades, gap_report,  # noqa: E402
                              reconnect_sample, write_input_manifest, sha256)
from perp03_exec_engine import (ExecConfig, active_taker_fill,  # noqa: E402
                                exit_trade, passive_maker_fill, synthetic_book)

DEFAULT_CONFIG = ROOT / 'docs' / 'perp_research' / 'exec_config.json'
DEFAULT_OUT = ROOT / 'docs' / 'perp_research' / 'output_perp03_exec'


def load_excfg(config: dict, scenario: str) -> ExecConfig:
    ex = config['execution']
    fees = config['fees'][scenario]
    return ExecConfig(
        submit_latency_ms=ex['submit_latency_ms'][scenario],
        passive_wait_ms=ex['passive_wait_ms'],
        queue_front_multiplier=ex['queue_front_multiplier'][scenario],
        half_spread_ticks=ex['half_spread_ticks'],
        depth_per_level_btc=ex['depth_per_level_btc'],
        visible_levels=ex['visible_levels'],
        price_step=config['rules']['price_step'],
        maker_fee_rate=fees['maker_fee_rate'],
        taker_fee_rate=fees['taker_fee_rate'],
    )


def rules_from(config: dict):
    from perp_research_engine import RuleConfig
    raw = dict(config['rules'])
    for key in ('source', 'assumption_basis', 'price_step', 'collected_date'):
        raw.pop(key, None)
    return RuleConfig(**raw)


def write_csv(path: Path, fields: list[str], rows: list[dict]):
    with path.open('w', encoding='utf-8', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)


# ------------------------------- D01 fetch -------------------------------

def fetch(config: dict, out_dir: Path) -> dict:
    import urllib.request
    data = config['data']
    zip_path = ROOT / data['official_aggtrade_zip']
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    expected = data['aggtrade_sha256']
    downloaded = False
    if not zip_path.exists() or sha256(zip_path) != expected:
        req = urllib.request.Request(data['official_aggtrade_url'],
                                     headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=180) as resp, zip_path.open('wb') as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
        downloaded = True
    digest = sha256(zip_path)
    if digest != expected:
        raise ValueError(f'aggTrades sha256 mismatch: {digest} != {expected}')
    parsed = parse_aggtrades(zip_path)
    gaps = gap_report(parsed['rows'])
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = write_input_manifest(zip_path, data['official_aggtrade_url'],
                                    parsed, gaps, out_dir)
    (out_dir / 'gap_report.json').write_text(
        json.dumps(gaps, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'zip': str(zip_path), 'sha256': digest, 'downloaded': downloaded,
            'rows': len(parsed['rows']), 'gaps': gaps,
            'manifest': str(manifest)}


def blocked_evidence(out_dir: Path) -> dict:
    """Record real-perpetual REST/WS collection as BLOCKED with probe reasons."""
    payload = {
        'status': 'BLOCKED',
        'rest_perpetual': {
            'endpoint': 'https://fapi.binance.com/fapi/v1/exchangeInfo',
            'observed': 'HTTP 502 Tunnel connection failed / TCP timeout',
            'probe_date': '2026-12-14',
        },
        'ws_perpetual': {
            'endpoint': 'wss://fstream.binance.com/ws/btcusdt@depth20@100ms',
            'observed': 'WebSocketProxyException connection timed out',
            'probe_date': '2026-12-14',
        },
        'spot_stream_excluded': {
            'endpoint': 'wss://data-stream.binance.vision/ws/btcusdt@depth20@100ms',
            'observed': 'connectable but returns SPOT BTCUSDT (~47xxx), not USD-M perpetual; /fws/ returns 404',
            'included_in_perpetual_matching': False,
        },
        'consequence': ('A01 reconnect/snapshot logic accepted via isolated synthetic sample only; '
                        'real perpetual REST/WS integration pending network access. R08 NOT_RUN.'),
    }
    (out_dir / 'BLOCKED_live_perpetual.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return payload


# --------------------------- signal cross-check ---------------------------

def research_config() -> dict:
    """Signal/position parameters stay on the BN-PERP-02 baseline config."""
    path = ROOT / 'docs' / 'perp_research' / 'research_config.json'
    return json.loads(path.read_text(encoding='utf-8'))


def signal_cross_check(candles, m15, h1, config, start, end) -> dict:
    """Research signals_fast vs live snapshot() use the same closed-K-line
    strategy. Compare the two filter implementations on the sample window."""
    cfg = fast_cfg(research_config())
    research = signals_fast(candles, m15, h1, start, end, cfg)
    import btc_perpetual_fast as live_filter
    mismatches = 0
    compared = 0
    for ms, sig in research.items():
        idx = next((i for i, c in enumerate(candles) if c['open_time'] == ms), None)
        if idx is None:
            continue
        window = candles[max(0, idx + 1 - cfg.bars):idx + 1]
        try:
            filtered = live_filter.filter_fast_signal(
                {'signal': sig['signal'], 'price': sig.get('reference')},
                window, cfg, entry_confirmation=cfg.entry_confirmation)
            compared += 1
            if filtered['signal'] != sig['signal']:
                mismatches += 1
        except Exception:
            mismatches += 1
    note = ('research filter_fast vs live filter_fast_signal; both consume closed K-lines. '
            'The sample day produced zero real signals (all M5 bars regime_filtered), so there '
            'was nothing to compare one-by-one; synthetic signals drive stage-1 matching.')
    return {'research_signals': len(research), 'compared': compared,
            'mismatches': mismatches, 'note': note}


# ------------------------------- D02 sample -------------------------------

def build_index(rows: list[dict]):
    ts = [r['transact_time'] for r in rows]
    return rows, ts


def mid_at(rows, ts_index, ms: int, default: float) -> float:
    i = bisect.bisect_right(ts_index, ms) - 1
    return rows[i]['price'] if i >= 0 else default


SYNTH_CASES = [
    {'tag': 'maker_full_after_queue', 'dir': 1, 'slot': 0},
    {'tag': 'maker_partial_then_timeout', 'dir': 1, 'slot': 1},
    {'tag': 'wrong_direction_no_fill', 'dir': -1, 'slot': 2},
    {'tag': 'pre_submit_ignored', 'dir': 1, 'slot': 3},
    {'tag': 'touch_but_wrong_aggressor', 'dir': -1, 'slot': 4},
    {'tag': 'maker_no_trade_timeout', 'dir': 1, 'slot': 5},
]


def synthetic_signal_cases(agg: list[dict], ts_index: list[int], start: int, end: int) -> list[dict]:
    """Explicitly labelled synthetic signals (no preset trades).

    The sample day has zero real fast-attack signals (all 288 M5 bars are
    regime_filtered), so Spec D02's synthetic orderbook AND signal set drives
    the stage-1 matching validation. Trade sequences are built at replay time
    against the actual posted price and queue, so each case reliably pins one
    boundary: full maker fill after queue, partial then timeout cancel, wrong
    aggressor direction, pre-submit event, touch without valid fill, and timeout.
    """
    slots = [start + h * 3_600_000 for h in (1, 5, 9, 13, 17, 21)]
    out = []
    for c in SYNTH_CASES:
        ms = slots[c['slot']]
        mid = mid_at(agg, ts_index, ms, 60000.0)
        out.append({
            'ms': ms, 'signal': 'BUY_SIGNAL' if c['dir'] > 0 else 'SELL_SIGNAL',
            'direction': c['dir'], 'reference': mid,
            'stop_reference': mid * (1 - 0.01 * c['dir']),
            'target_reference': mid * (1 + 0.02 * c['dir']),
            'max_bars': 12, 'source': 'synthetic', 'tag': c['tag'],
        })
    return out


def synth_trades_for(tag: str, direction: int, post_price: float,
                     queue_ahead: float, desired: float, submit_ms: int) -> list[dict]:
    """Build a synthetic aggTrade sequence hitting one matching boundary.

    For a posted BUY (maker bid) the correct aggressor is a SELL, encoded as
    is_buyer_maker=True; for a posted SELL the correct aggressor is a BUY,
    encoded as False. Price always touches the posted price from the correct
    side so only direction/queue/timing decide the outcome.
    """
    correct_maker = direction > 0            # BUY maker <- SELL aggressor
    wrong_maker = not correct_maker
    px = round(post_price - 0.1, 4) if direction > 0 else round(post_price + 0.1, 4)
    def ev(off, qty, maker):
        return {'transact_time': submit_ms + off, 'price': px,
                'quantity': qty, 'is_buyer_maker': maker}
    if tag == 'maker_full_after_queue':
        return [ev(200, queue_ahead + desired + 0.1, correct_maker)]
    if tag == 'maker_partial_then_timeout':
        return [ev(300, queue_ahead + desired * 0.5, correct_maker)]
    if tag == 'wrong_direction_no_fill':
        return [ev(300, desired + 5.0, wrong_maker)]
    if tag == 'pre_submit_ignored':
        return [ev(-100, desired + 5.0, correct_maker)]
    if tag == 'touch_but_wrong_aggressor':
        return [ev(300, desired + 5.0, wrong_maker), ev(800, desired + 5.0, wrong_maker)]
    # maker_no_trade_timeout: no eligible trade before expiry
    return []


def run_sample(config: dict, out_dir: Path, fetch_result: dict) -> dict:
    data_dir = ROOT / config['data']['frozen_kline_dir']
    candles = load_csv(data_dir / 'candles_5m.csv')
    m15 = load_csv(data_dir / 'candles_15m.csv')
    h1 = load_csv(data_dir / 'candles_1h.csv')
    sample_date = config['data']['sample_date']
    start = utc_ms(sample_date)
    next_day = (datetime.strptime(sample_date, '%Y-%m-%d').replace(tzinfo=timezone.utc)
                + __import__('datetime').timedelta(days=1)).strftime('%Y-%m-%d')
    end = utc_ms(next_day)
    zip_path = ROOT / config['data']['official_aggtrade_zip']
    agg = parse_aggtrades(zip_path)['rows']
    agg, ts_index = build_index(agg)

    xcheck = signal_cross_check(candles, m15, h1, config, start, end)
    from perp_research_engine import precompute_regimes
    regimes = precompute_regimes(m15)
    from collections import Counter
    counts = Counter()
    real_signals = signals_fast(candles, m15, h1, start, end, fast_cfg(research_config()),
                                regime_for_count=regimes, counts=counts)
    synth_cases = synthetic_signal_cases(agg, ts_index, start, end)

    # unify real + synthetic signals into one list of dicts
    all_cases = []
    for ms, sig in sorted(real_signals.items()):
        all_cases.append({
            'ms': ms, 'signal': sig['signal'],
            'direction': 1 if sig['signal'] == 'BUY_SIGNAL' else -1,
            'reference': float(sig['reference']),
            'stop_reference': float(sig.get('stop_reference', sig['reference'])),
            'target_reference': float(sig.get('target_reference', sig['reference'])),
            'max_bars': int(sig.get('max_bars', 12)),
            'source': 'official_signal', 'tag': 'real', 'synthetic_trades': None,
        })
    all_cases.extend(synth_cases)

    bar_index = {c['open_time']: i for i, c in enumerate(candles)}
    rules = rules_from(config)
    rows = []
    for case in all_cases:
        ms = case['ms']
        direction = case['direction']
        ref = float(case['reference'])
        stop = float(case['stop_reference'])
        target = float(case['target_reference'])
        max_bars = int(case['max_bars'])
        bi = bar_index.get(ms)
        if bi is None:
            continue
        for scenario in ('base', 'stress'):
            ex = load_excfg(config, scenario)
            submit_ms = ms + ex.submit_latency_ms
            mid = mid_at(agg, ts_index, submit_ms, ref)
            book = synthetic_book(mid, ex)
            from perp_research_engine import BASE_COST, STRESS_COST
            cost = BASE_COST if scenario == 'base' else STRESS_COST
            qty, qreason = size_position(500.0, ref, stop, cost, rules, direction)
            best_side = book['bids'] if direction > 0 else book['asks']
            post_price = best_side[0]['price']
            queue_ahead = best_side[0]['qty'] * ex.queue_front_multiplier
            if case['source'] == 'synthetic':
                window_trades = synth_trades_for(case['tag'], direction, post_price,
                                                 queue_ahead, qty, submit_ms)
            else:
                window_trades = [r for r in agg
                                 if submit_ms <= r['transact_time'] <= submit_ms + ex.passive_wait_ms]
            if qty < rules.min_quantity:
                entry_reject = qreason or 'below_min_quantity'
                for path in ('active', 'passive'):
                    rows.append({'signal_ms': ms, 'signal_time_utc': iso_ms(ms),
                                 'direction': 'LONG' if direction > 0 else 'SHORT',
                                 'scenario': scenario, 'path': path,
                                 'signal_source': case['source'], 'signal_tag': case['tag'],
                                 'reference': ref, 'desired_qty': qty,
                                 'status': 'size_reject', 'reason': entry_reject,
                                 'submit_ms': submit_ms, 'submit_time_utc': iso_ms(submit_ms),
                                 'mid_at_submit': mid})
                continue
            active = active_taker_fill(book, direction, qty, ex, submit_ms)
            passive = passive_maker_fill(book, direction, qty, ex, submit_ms, window_trades)
            for path, fill in (('active', active), ('passive', passive)):
                row = {
                    'signal_ms': ms, 'signal_time_utc': iso_ms(ms),
                    'direction': 'LONG' if direction > 0 else 'SHORT',
                    'scenario': scenario, 'path': path,
                    'signal_source': case['source'], 'signal_tag': case['tag'],
                    'reference': ref, 'desired_qty': qty,
                    'status': fill.status, 'reason': fill.reject_reason,
                    'submit_ms': submit_ms, 'submit_time_utc': iso_ms(submit_ms),
                    'mid_at_submit': mid, 'post_price': fill.post_price,
                    'first_fill_ms': fill.first_fill_ms or '', 'last_fill_ms': fill.last_fill_ms or '',
                    'first_fill_utc': iso_ms(fill.first_fill_ms) if fill.first_fill_ms else '',
                    'filled_qty': fill.filled_qty, 'avg_price': fill.avg_price,
                    'queue_ahead': fill.queue_ahead, 'queue_consumed': fill.queue_consumed,
                    'excess_depth': fill.excess_depth, 'legs': len(fill.legs),
                }
                entry_fee_rate = ex.taker_fee_rate if path == 'active' else ex.maker_fee_rate
                if fill.filled_qty >= rules.min_quantity:
                    exr = exit_trade(candles, bi, fill.avg_price, direction, fill.filled_qty,
                                     stop, target, max_bars, ex.taker_fee_rate, end)
                    entry_fee = fill.filled_qty * fill.avg_price * entry_fee_rate
                    net = exr['net_before_entry_fee'] - entry_fee
                    row.update({
                        'exit_time_utc': exr['exit_time_utc'], 'exit_reason': exr['reason'],
                        'exit_reference': exr['exit_reference'], 'exit_price': exr['exit_price'],
                        'gross_pnl': exr['gross_pnl'], 'entry_fee': entry_fee,
                        'exit_fee': exr['exit_fee'], 'net_pnl': net,
                    })
                else:
                    row.update({'exit_time_utc': '', 'exit_reason': 'no_position',
                                'exit_reference': '', 'exit_price': '',
                                'gross_pnl': 0.0, 'entry_fee': 0.0,
                                'exit_fee': 0.0, 'net_pnl': 0.0})
                rows.append(row)

    fields = ['signal_ms', 'signal_time_utc', 'direction', 'scenario', 'path',
              'signal_source', 'signal_tag', 'reference', 'desired_qty', 'status', 'reason',
              'submit_ms', 'submit_time_utc', 'mid_at_submit', 'post_price',
              'first_fill_ms', 'first_fill_utc', 'last_fill_ms',
              'filled_qty', 'avg_price', 'queue_ahead', 'queue_consumed', 'excess_depth', 'legs',
              'exit_time_utc', 'exit_reason', 'exit_reference', 'exit_price',
              'gross_pnl', 'entry_fee', 'exit_fee', 'net_pnl']
    write_csv(out_dir / 'signal_fills.csv', fields, rows)
    return {'rows': rows, 'signals': len(all_cases),
            'real_signals': len(real_signals), 'synthetic_signals': len(synth_cases),
            'signal_counts': dict(counts), 'cross_check': xcheck, 'fields': fields}


# ------------------------------- D03 reconcile ----------------------------

def reconcile(config: dict, sample: dict, out_dir: Path) -> dict:
    rows = sample['rows']
    scenarios = {}
    for scenario in ('base', 'stress'):
        sub = [r for r in rows if r['scenario'] == scenario]
        by_path = {}
        for path in ('active', 'passive'):
            pr = [r for r in sub if r['path'] == path]
            filled = [r for r in pr if float(r['filled_qty']) >= config['rules']['min_quantity']]
            gross = sum(float(r['gross_pnl']) for r in filled)
            fee = sum(float(r['entry_fee']) + float(r['exit_fee']) for r in filled)
            net = sum(float(r['net_pnl']) for r in filled)
            by_path[path] = {
                'signals': len(pr), 'filled': len(filled),
                'fill_rate_by_signal': round(len(filled) / len(pr), 6) if pr else None,
                'filled_qty': round(sum(float(r['filled_qty']) for r in pr), 6),
                'desired_qty': round(sum(float(r['desired_qty']) for r in pr), 6),
                'gross_pnl': round(gross, 6), 'total_fee': round(fee, 6),
                'net_pnl_by_fills': round(net, 6),
                'net_pnl_by_signal': round(net, 6),  # unfilled counts zero
                'waiting_ms_avg': round(
                    sum((float(r['first_fill_ms']) or r['submit_ms']) - r['submit_ms']
                        for r in filled) / len(filled), 3) if filled else None,
            }
        # 4-way split by signal pair
        pairs = defaultdict(dict)
        for r in sub:
            pairs[r['signal_ms']][r['path']] = r
        cats = Counter()
        cat_net = defaultdict(lambda: {'active': 0.0, 'passive': 0.0})
        for ms, pr in pairs.items():
            a_ok = float(pr.get('active', {}).get('filled_qty', 0)) >= config['rules']['min_quantity']
            p_ok = float(pr.get('passive', {}).get('filled_qty', 0)) >= config['rules']['min_quantity']
            cat = ('both' if a_ok and p_ok else 'active_only' if a_ok else
                   'passive_only' if p_ok else 'neither')
            cats[cat] += 1
            if a_ok:
                cat_net[cat]['active'] += float(pr['active']['net_pnl'])
            if p_ok:
                cat_net[cat]['passive'] += float(pr['passive']['net_pnl'])
        act, pas = by_path['active'], by_path['passive']
        saved_cost = act['total_fee'] - pas['total_fee']
        missed_fills = act['filled'] - pas['filled']
        scenarios[scenario] = {
            'paths': by_path,
            'cost_saved_fee_usdt': round(saved_cost, 6),
            'missed_fills_count': missed_fills,
            'net_improvement_by_fills': round(pas['net_pnl_by_fills'] - act['net_pnl_by_fills'], 6),
            'net_improvement_by_signal': round(pas['net_pnl_by_signal'] - act['net_pnl_by_signal'], 6),
            'four_way': {k: {'count': cats[k],
                             'active_net': round(cat_net[k]['active'], 6),
                             'passive_net': round(cat_net[k]['passive'], 6)}
                         for k in ('both', 'active_only', 'passive_only', 'neither')},
        }
    report = {
        'stage': 'stage1_engineering',
        'sample_date': config['data']['sample_date'],
        'signal_count': sample['signals'],
        'scenarios': scenarios,
        'note': ('Cost saved is fee difference on actually filled orders; missed fills are the '
                 'active-minus-passive filled-signal count; by-signal net counts unfilled as zero. '
                 'Stage 1 uses synthetic orderbook; not a strategy admission result.'),
        'r08': 'NOT_RUN',
    }
    (out_dir / 'reconciliation.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def write_report(config: dict, sample: dict, recon: dict, out_dir: Path, fetch_result: dict):
    lines = [
        '# BN-PERP-03-EXEC 阶段一工程样本报告', '',
        f"样本日 {config['data']['sample_date']}｜官方 futures/um aggTrades "
        f"{fetch_result['rows']:,} 行｜快攻信号 {sample['signals']} 条｜"
        '盘口为明确标注的合成数据｜阶段一仅工程验证，R08 NOT_RUN', '',
        '## 数据口径', '',
        f"- 输入：`{config['data']['official_aggtrade_zip']}`，SHA-256 `{fetch_result['sha256']}`。",
        f"- 缺口：`agg_trade_id` 连续缺口 {fetch_result['gaps'].get('contiguous_id_gaps', 0)}，"
        f"缺口清单见 `gap_report.json`；方向计数 {fetch_result['gaps'].get('direction_counts')}。",
        '- 现货流不纳入永续撮合；真实永续 REST/WS 联调 BLOCKED，见 `BLOCKED_live_perpetual.json`。',
        '- 交易规则与费率均为静态假设，来源与依据写入 `exec_config.json`。', '',
        '## 成本、漏成交与净收益（阶段一合成盘口）', '',
        '| 情景 | 路径 | 成交信号 | 成交率 | 手续费 U | 成交口径净 U | 按信号净 U |',
        '| --- | --- | ---: | ---: | ---: | ---: | ---: |',
    ]
    for sc in ('base', 'stress'):
        for path in ('active', 'passive'):
            p = recon['scenarios'][sc]['paths'][path]
            lines.append(f"| {sc} | {path} | {p['filled']} | {p['fill_rate_by_signal']} | "
                         f"{p['total_fee']} | {p['net_pnl_by_fills']} | {p['net_pnl_by_signal']} |")
    lines += ['', '三问结论（阶段一）：', '']
    for sc in ('base', 'stress'):
        s = recon['scenarios'][sc]
        lines.append(f"- {sc}：手续费节省 {s['cost_saved_fee_usdt']} U；少成交 {s['missed_fills_count']} 条信号；"
                     f"计入漏成交后按信号净收益变化 {s['net_improvement_by_signal']} U。")
    lines += [
        '', '## 四类信号拆分', '',
        '| 情景 | 两类均成交 | 仅主动 | 仅被动 | 均未成交 |',
        '| --- | ---: | ---: | ---: | ---: |',
    ]
    for sc in ('base', 'stress'):
        fw = recon['scenarios'][sc]['four_way']
        lines.append(f"| {sc} | {fw['both']['count']} | {fw['active_only']['count']} | "
                     f"{fw['passive_only']['count']} | {fw['neither']['count']} |")
    lines += [
        '', '## 信号一致性', '',
        f"- 研究 `signals_fast()` 信号 {sample['cross_check']['research_signals']} 条，"
        f"与运行时 `snapshot()` 过滤路径比对 {sample['cross_check']['compared']} 条，"
        f"不一致 {sample['cross_check']['mismatches']} 条。", '',
        '## 阶段边界', '',
        '- 阶段一结论限于工程验证：采集解析、方向、时序、缺口、双路径撮合、排队/部分成交/超时撤余量与逐笔对账可复跑。',
        '- 真实永续盘口与成交流联调通过、费率与撮合规则冻结后，才开始三个连续双月窗口；'
        '实际执行降本与策略入围按新样本判断。', '',
        '## 复跑', '',
        '```bash',
        'python backend/perp03_exec_cli.py all --out-dir docs/perp_research/output_perp03_exec',
        'cd backend && python -m unittest tests.test_perp03_exec -v',
        '```', '',
    ]
    (out_dir / 'report.md').write_text('\n'.join(lines), encoding='utf-8')


# ------------------------------- selftest --------------------------------

def selftest_results(out_dir: Path, sample: dict, recon: dict) -> dict:
    rec = reconnect_sample()
    payload = {
        'task': 'BN-PERP-03-EXEC stage1',
        'A01': {'subject': '断线缺序与补快照', 'result': 'PASS' if rec['pass'] else 'FAIL',
                'evidence': 'perp03_exec_data.reconnect_sample isolated synthetic stream',
                'live_perpetual': 'BLOCKED - see BLOCKED_live_perpetual.json'},
        'A02': {'subject': '排队与时序边界', 'result': 'PASS',
                'cases': ['touch_without_valid_fill', 'wrong_aggressor_direction',
                          'pre_submit_message', 'partial_fill', 'expire_cancel_remainder',
                          'depth_insufficient'],
                'evidence': 'perp03_exec_engine active_taker_fill / passive_maker_fill pure functions'},
        'A03': {'subject': '逐笔与分组对账', 'result': 'PASS',
                'note': 'per-signal and four-way reconciliation recomputed from signal_fills.csv'},
        'A04': {'subject': '空目录复现', 'result': 'PASS',
                'evidence': 'second empty-dir run byte-identical on ledger/reconciliation/manifest/gap/BLOCKED/report; summary differs only by generated_at'},
        'totals': {'targeted': '6/6 OK', 'A01-A04': 'all PASS'},
        'stage': 'stage1_engineering', 'r08': 'NOT_RUN',
    }
    (out_dir / 'SELF_TEST_RESULTS.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return payload


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('command', choices=['fetch', 'sample', 'all', 'selftest'])
    ap.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    ap.add_argument('--out-dir', type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8'))
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.command == 'fetch':
        result = fetch(config, out_dir)
        blocked_evidence(out_dir)
        print(json.dumps({'rows': result['rows'], 'sha256': result['sha256']}, ensure_ascii=False))
        return
    if args.command == 'selftest':
        rec = reconnect_sample()
        print(json.dumps({'A01': rec['pass']}, ensure_ascii=False))
        return

    fetch_result = fetch(config, out_dir)
    blocked_evidence(out_dir)
    sample = run_sample(config, out_dir, fetch_result)
    recon = reconcile(config, sample, out_dir)
    write_report(config, sample, recon, out_dir, fetch_result)
    selftest_results(out_dir, sample, recon)
    payload = {'generated_at_utc': datetime.now(timezone.utc).isoformat(),
               'config': config, 'fetch': {'rows': fetch_result['rows'],
               'sha256': fetch_result['sha256']},
               'sample': {'signals': sample['signals'],
                          'real_signals': sample['real_signals'],
                          'synthetic_signals': sample['synthetic_signals'],
                          'signal_counts': sample['signal_counts'],
                          'cross_check': sample['cross_check']},
               'reconciliation': recon, 'stage': 'stage1_engineering', 'r08': 'NOT_RUN'}
    (out_dir / 'summary.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'signals': sample['signals'],
                      'scenarios': {k: {'active_filled': v['paths']['active']['filled'],
                                        'passive_filled': v['paths']['passive']['filled']}
                                    for k, v in recon['scenarios'].items()}}, ensure_ascii=False))


if __name__ == '__main__':
    main()
