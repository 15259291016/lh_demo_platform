"""导出三个策略的成交明细 CSV，并计算曲线指标数据（供 HTML 报告用）。

数据来源：analysis/trades_raw.json（来自 /api/exness/stats/trades，最近90天）。
口径：
  - 一笔 = 一个 position_id（多分腿合并），net = profit+commission+swap+fee
  - 净值曲线按"平仓时间"排序逐笔累加 net（未平仓单不计入曲线）
  - 胜率只统计已平仓且 net != 0 的笔
"""
import csv
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(r"E:/code/python/lh_demo_platform/analysis")
RAW = json.loads((ROOT / "trades_raw.json").read_text(encoding="utf-8"))
TRADES = RAW["trades"]

STRATEGIES = {
    "gold_trade": "黄金快攻",
    "gold_box_hedge": "箱体对冲",
    "gold_donchian": "唐奇安突破",
}
CSV_FIELDS = [
    ("position_id", "仓位ID"), ("strategy", "策略"), ("symbol", "品种"),
    ("side", "方向"), ("volume", "手数"), ("open_time", "开仓时间"),
    ("open_price", "开仓价"), ("close_time", "平仓时间"), ("close_price", "平仓价"),
    ("profit", "毛利"), ("commission", "手续费"), ("swap", "隔夜利息"),
    ("fee", "其他费"), ("net", "净盈亏"), ("closed", "已平仓"), ("comment", "备注"),
]


def export_csv(name: str, label: str, rows: list[dict]) -> str:
    path = ROOT / f"{name}.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([cn for _, cn in CSV_FIELDS])
        for t in rows:
            w.writerow([t.get(k, "") for k, _ in CSV_FIELDS])
    print(f"CSV {label}: {path.name} ({len(rows)} 笔)")
    return str(path)


def analyze(name: str, rows: list[dict]) -> dict:
    closed = [t for t in rows if t["closed"]]
    wins = [t for t in closed if t["net"] > 0]
    losses = [t for t in closed if t["net"] < 0]
    flat = [t for t in closed if t["net"] == 0]
    gross_profit = round(sum(t["net"] for t in wins), 2)
    gross_loss = round(abs(sum(t["net"] for t in losses)), 2)

    # 净值曲线 + 回撤（按平仓时间升序，逐笔累加）
    seq = sorted(closed, key=lambda t: t["close_time"] or "")
    equity = 0.0
    peak = 0.0
    curve = []
    max_dd = 0.0
    for t in seq:
        equity = round(equity + t["net"], 2)
        peak = max(peak, equity)
        dd = round(peak - equity, 2)
        max_dd = max(max_dd, dd)
        curve.append({
            "t": (t["close_time"] or t["open_time"])[5:16],  # MM-DD HH:MM
            "full": t["close_time"] or t["open_time"],
            "eq": equity,
            "dd": dd,
            "net": t["net"],
        })

    # 连胜/连亏
    max_win_streak = cur_win = 0
    max_loss_streak = cur_loss = 0
    for t in seq:
        if t["net"] > 0:
            cur_win += 1; cur_loss = 0
            max_win_streak = max(max_win_streak, cur_win)
        elif t["net"] < 0:
            cur_loss += 1; cur_win = 0
            max_loss_streak = max(max_loss_streak, cur_loss)

    n = len(closed)
    win_rate = round(len(wins) / n * 100, 1) if n else 0.0
    avg_win = round(gross_profit / len(wins), 2) if wins else 0.0
    avg_loss = round(gross_loss / len(losses), 2) if losses else 0.0
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)
    net_total = round(sum(t["net"] for t in closed), 2)
    expectancy = round(win_rate / 100 * avg_win - (1 - win_rate / 100) * avg_loss, 2)

    return {
        "name": name,
        "label": STRATEGIES[name],
        "count": len(rows),
        "closed": n,
        "open": len(rows) - n,
        "wins": len(wins), "losses": len(losses), "flat": len(flat),
        "win_rate": win_rate,
        "net": net_total,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": pf,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "payoff": round(avg_win / avg_loss, 2) if avg_loss else 0.0,
        "expectancy": expectancy,
        "max_dd": round(max_dd, 2),
        "max_win_streak": max_win_streak,
        "max_loss_streak": max_loss_streak,
        "curve": curve,
    }


def main():
    out = {"generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "strategies": []}
    for name, label in STRATEGIES.items():
        rows = [t for t in TRADES if t["strategy"] == name]
        export_csv(name, label, rows)
        out["strategies"].append(analyze(name, rows))
    (ROOT / "analysis_data.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n=== 指标汇总 ===")
    for s in out["strategies"]:
        print(f"{s['label']}: 净利{s['net']} 胜率{s['win_rate']}% PF{s['profit_factor']} "
              f"均值盈亏{s['avg_win']}/{s['avg_loss']} 最大回撤{s['max_dd']} "
              f"连胜{s['max_win_streak']}连亏{s['max_loss_streak']} 曲线点{len(s['curve'])}")


if __name__ == "__main__":
    main()
