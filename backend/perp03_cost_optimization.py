"""BN-PERP-03: cost-aware fast-attack research.

Compare fast-attack filters on frozen historical data for offline diagnosis.
The previously evaluated windows cannot qualify a variant for Demo.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

import perp_research_cli as cli
from perp_research_engine import BAR_MS, high_volatility_labels, metrics, precompute_regimes, signals_fast

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "docs/perp_research/research_config.json"
DATA = ROOT / "docs/perp_research/data"
DEFAULT_OUT = ROOT / "docs/perp_research/output_perp03/quality"
SCENARIOS = ("base", "stress")
VARIANTS = ("baseline", "high_volatility", "normal_volatility", "target_covers_stress_cost_3x")

def _filter_signals(signals, labels, stress_round_trip_rate):
    filtered = {name: {} for name in VARIANTS}
    filtered["baseline"] = signals
    for stamp, signal in signals.items():
        last_closed_m15 = (stamp + BAR_MS) // 900_000 * 900_000 - 900_000
        label = labels.get(last_closed_m15)
        if label in ("HIGH", "NORMAL"):
            filtered[f"{label.lower()}_volatility"][stamp] = signal
        reference = signal["reference"]
        direction = 1 if signal["signal"] == "BUY_SIGNAL" else -1
        target = signal["target_reference"]
        distance = direction * (target - reference)
        stress_cost = (reference + target) / 2 * stress_round_trip_rate
        if distance >= 3 * stress_cost:
            filtered["target_covers_stress_cost_3x"][stamp] = signal
    return filtered


def _aggregate(rows):
    trades = sum(row["trades"] for row in rows)
    totals = {key: sum(row[key] for row in rows) for key in
              ("net_pnl", "gross_pnl", "fees", "execution_cost", "funding")}
    return {"trades": trades, **totals,
            "expectancy": totals["net_pnl"] / trades if trades else None,
            "evidence": "sufficient" if trades >= 30 else "insufficient"}


def _write_csv(path: Path, rows: list[dict]):
    fields = ["variant", "phase", "scenario", "signals", "trades", "gross_pnl", "fees",
              "execution_cost", "funding", "net_pnl", "expectancy",
              "max_drawdown_usdt", "max_drawdown_pct", "evidence"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _plot(results: dict, path: Path):
    fig, ax = plt.subplots(figsize=(10, 5), layout="constrained")
    for name, item in results.items():
        times = [row["time_ms"] / 86_400_000 for row in item["equity"]]
        ax.plot(times, [row["mark_equity"] for row in item["equity"]], label=name)
    ax.axhline(500, color="#88939d", lw=.8, ls="--")
    ax.set_title("BN-PERP-03 快攻信号过滤 · 已见历史标记权益")
    ax.xaxis_date()
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    ax.set_ylabel("USDT")
    ax.grid(alpha=.18)
    ax.legend(frameon=False)
    fig.savefig(path, dpi=160)
    plt.close(fig)


def run(out_dir: Path = DEFAULT_OUT):
    config = cli.load_config(CONFIG)
    candles, marks, funding, m15, h1 = cli.load_market(DATA)
    exploration = [window["test"] for window in config["exploration_windows"]]
    comparison = config["holdout_windows"]
    hold_start = cli.utc_ms(comparison[0][0])
    end = cli.utc_ms(comparison[-1][1])
    volatility = high_volatility_labels(m15)
    stress = cli.cfg_from(config, "stress")
    signals = signals_fast(candles, m15, h1, cli.utc_ms(exploration[0][0]), end,
                           cli.fast_cfg(config), regime_for_count=precompute_regimes(m15))
    variants = _filter_signals(signals, volatility["labels"],
                               2 * (stress.fee_rate + stress.execution_rate))
    gate_config = config["demo_gate"]
    rows = []
    history = {}
    plot_data = {}
    for name, signal_map in variants.items():
        phases = {"exploration": {}, "historical_comparison": {}}
        for scenario in SCENARIOS:
            exploration_metrics = []
            explored_signals = 0
            for left, right in exploration:
                start, stop = cli.utc_ms(left), cli.utc_ms(right)
                local = {t: signal for t, signal in signal_map.items() if start <= t < stop}
                explored_signals += len(local)
                result = cli.run_replay(candles, marks, funding, local, config, start, stop,
                                        cost_name=scenario, volatility=volatility)
                exploration_metrics.append(metrics(result["trades"], []))
            phases["exploration"][scenario] = {"signals": explored_signals, **_aggregate(exploration_metrics)}
            local = {t: signal for t, signal in signal_map.items() if hold_start <= t < end}
            result = cli.run_replay(candles, marks, funding, local, config, hold_start, end,
                                    cost_name=scenario, volatility=volatility)
            stats = metrics(result["trades"], result["equity"], drop_best=gate_config["drop_best"])
            phases["historical_comparison"][scenario] = {
                "signals": len(local), **stats,
                "windows": cli.window_results(result["trades"], result["equity"], comparison),
            }
            if scenario == "base":
                plot_data[name] = {"equity": result["equity"]}
        for phase, scenarios in phases.items():
            for scenario, stats in scenarios.items():
                rows.append({"variant": name, "phase": phase, "scenario": scenario, **stats})
        historical = phases["historical_comparison"]
        base = historical["base"]
        gate_input = {**historical, "windows": base["windows"], "drawdown_pct": base["max_drawdown_pct"]}
        phases["historical_gate"] = cli.gate_check({name: gate_input}, gate_config)[name]
        history[name] = phases
    base = history["baseline"]["historical_comparison"]["base"]
    cost_total = base["fees"] + base["execution_cost"]
    break_even_scale = (base["gross_pnl"] + base["funding"]) / cost_total if cost_total else None
    summary = {
        "task": "BN-PERP-03",
        "history": history,
        "gate_config": gate_config,
        "baseline_fixed_fill_break_even_cost_scale": break_even_scale,
        "fresh_out_of_sample": {
            "status": "NOT_RUN", "reason": "No candidate selected for prospective validation",
            "historical_data_end_exclusive_utc": comparison[-1][1],
        },
        "demo_eligible": False,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "variant_results.csv", rows)
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
    _plot(plot_data, out_dir / "equity.png")
    return summary


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    report = run(args.out_dir)
    print(json.dumps({name: item["historical_gate"] for name, item in report["history"].items()},
                     ensure_ascii=False, indent=2))
