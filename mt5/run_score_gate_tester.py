"""Drive the original Score Gate Python strategy from a local MT5 tester EA."""
import argparse
import importlib.util
import json
import sys
import time
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as Row

import MetaTrader5 as constants
import numpy as np


class TestFinished(BaseException):
    pass


class Tester:
    def __init__(self, directory, channel, symbol):
        self.directory, self.channel, self.symbol = directory, channel, symbol
        self.sequence = self.request_id = 0

    def path(self, suffix):
        return self.directory / f"{self.channel}.{suffix}"

    def wait(self, suffix, accept, timeout=120):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.path("finished").exists():
                raise TestFinished
            try:
                data = self.path(suffix).read_text(encoding="utf-8")
            except (FileNotFoundError, PermissionError):
                pass
            else:
                if accept(data):
                    return data
            time.sleep(.002)
        raise TimeoutError(f"No MT5 tester {suffix}")

    def tick(self):
        seq, millis, bid, ask = self.wait("tick", lambda s: int(s.split("\t")[0]) > self.sequence).split("\t")
        self.sequence, self.timestamp = int(seq), int(millis) / 1000
        self.quote = Row(bid=float(bid), ask=float(ask), time=int(self.timestamp))
        self.cache = {}

    def request(self, command, *args, response=True):
        self.request_id += 1
        identifier = str(self.request_id)
        tmp = self.path("request.tmp")
        tmp.write_text("\t".join(map(str, (identifier, command, *args))), encoding="utf-8")
        tmp.replace(self.path("request"))
        if response:
            return self.wait("response", lambda s: s.startswith(identifier + "\n")).split("\n", 1)[1]

    def cached(self, command, *args):
        key = (command, *args)
        if key not in self.cache:
            self.cache[key] = self.request(command, *args)
        return self.cache[key]

    def __getattr__(self, name):
        if name.isupper():
            return getattr(constants, name)
        raise AttributeError(name)

    def sleep(self, seconds):
        self.request("sleep", max(1, round(seconds * 1000)), response=False)
        self.tick()

    def last_error(self):
        return (0, "MT5 strategy tester")

    def account_info(self):
        balance, equity, margin = map(float, self.cached("account").split("\t"))
        return Row(balance=balance, equity=equity, margin=margin, login=0, server="Native tester")

    def symbol_info(self, symbol):
        keys = "point digits trade_tick_size trade_tick_value volume_min volume_max volume_step trade_contract_size".split()
        values = list(map(float, self.cached("symbol").split("\t")))
        values[1] = int(values[1])
        return Row(**dict(zip(keys, values)))

    def symbol_info_tick(self, symbol):
        return self.quote

    def copy_rates_from_pos(self, symbol, timeframe, offset, count):
        data = self.cached("rates", timeframe, offset, count)
        if data == "ERR":
            return None
        fields = "time open high low close tick_volume spread real_volume".split()
        types = (int, float, float, float, float, int, int, int)
        rows = [tuple(t(v) for t, v in zip(types, row.split("\t"))) for row in data.splitlines()]
        return np.array(rows, dtype=list(zip(fields, types)))

    def positions_get(self, *, symbol=None, ticket=None):
        rows = []
        for line in self.cached("positions").splitlines():
            fields = line.split("\t")
            n, kind = map(int, fields[:2])
            if ticket is not None and n != ticket:
                continue
            volume, price, profit, sl, tp = map(float, fields[2:7])
            rows.append(Row(ticket=n, type=kind, volume=volume, price_open=price, profit=profit,
                            sl=sl, tp=tp, time=int(fields[7]), magic=int(fields[8]), symbol=self.symbol))
        return tuple(rows)

    def history_deals_get(self, start, end):
        def epoch(value):
            if isinstance(value, datetime):
                # MQL5 server time is a calendar clock represented as Unix seconds.
                return int(value.replace(tzinfo=timezone.utc).timestamp())
            return int(value + datetime.fromtimestamp(value).astimezone().utcoffset().total_seconds())
        source = self.cached("history", epoch(start), epoch(end))
        if source == "ERR":
            return None
        names = "ticket order position_id time type entry magic volume price profit commission swap fee".split()
        types = [int] * 7 + [float] * 6
        return tuple(Row(**dict(zip(names, (t(x) for t, x in zip(types, row.split("\t"))))))
                     for row in source.splitlines())

    def order_send(self, request):
        keys = "action position type volume price sl tp deviation magic comment".split()
        values = [request.get(k, 0) for k in keys]
        values[-1] = str(request.get("comment", "ScoreGate")).replace("\t", " ").replace("\n", " ")
        code, order, price, comment = self.request("order", *values).split("\t", 3)
        self.cache.clear()
        return Row(retcode=int(code), order=int(order), price=float(price), comment=comment)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--common", type=Path, required=True)
    parser.add_argument("--channel", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    args.out.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("score_gate_native", root / "strategies/gold_trade/gold_score_gate.py")
    strategy = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = strategy
    spec.loader.exec_module(strategy)
    *_, cfg = strategy.load_config(root / "setting.json")
    tester = Tester(args.common, args.channel, cfg.symbol)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime.fromtimestamp(tester.timestamp, timezone.utc)
            return value.replace(tzinfo=None) if tz is None else value.astimezone(tz)
    class Calendar(date):
        @classmethod
        def today(cls):
            return Clock.now().date()
    def abort_strategy():
        raise SystemExit("Strategy failed") from sys.exception()
    strategy.mt5 = tester
    strategy.datetime = strategy.daily_risk.datetime = Clock
    strategy.date = Calendar
    strategy.time = Row(time=lambda: tester.timestamp, sleep=tester.sleep)
    strategy.traceback = Row(print_exc=abort_strategy)
    strategy._MOMENTUM_PATH = args.out / "momentum.json"
    strategy._SCORES_PATH = args.out / "scores.jsonl"
    strategy.daily_risk.STATE_PATH = str(args.out / "risk-state.json")
    strategy.daily_risk.START_BALANCE_PATH = str(args.out / "start-balance.json")
    strategy.daily_risk.RUNTIME_DIR = str(args.out)
    strategy._RECOVERY = None
    cfg.dry_run = False
    try:
        tester.tick()
        strategy.STAT = strategy.TradeStat()
        strategy.STAT.today_date = Calendar.today()
        strategy.daily_risk.capture_start_balance(tester.account_info())
        with (args.out / "strategy.log").open("w", encoding="utf-8", buffering=1) as log, redirect_stdout(log):
            strategy.run_loop(cfg)
    except TestFinished:
        cycles, profit, trades, drawdown, failed = tester.path("finished").read_text().split("\t")
        if int(failed) or not int(cycles):
            raise SystemExit("Tester did not complete the strategy")
        result = dict(cycles=int(cycles), initial_usd=500, net_profit_usd=float(profit),
                      trades=int(trades), equity_drawdown_usd=float(drawdown))
        (args.out / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    main()
