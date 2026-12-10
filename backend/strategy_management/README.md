# Strategy registration

Strategies are registered in trusted backend code, not by accepting script paths from the UI/API. A registry entry belongs to exactly one platform and is validated during backend startup.

## Add a Binance strategy

1. Create an entrypoint beneath `strategies/binance/<strategy_id>/`; it must accept the process manager's `--setting <project-root>/setting.json` argument.
2. Implement a Pydantic config model with `extra = "forbid"` for all user-tunable parameters. Keep API credentials out of that model and out of logs.
3. Add a `StrategySpec` in `build_binance_registry()` in `registries.py`, setting `platform="binance"`, the entrypoint, working directory, engine, metadata and config model.
4. Restart the backend. `GET /api/binance/strategies` exposes its metadata/schema; the existing Binance start/stop/log endpoints act only on IDs in that registry.
5. Add unit tests for config boundaries and lifecycle behavior. Use testnet/dry-run settings for the first validation run.

The same process applies to `build_exness_registry()`, but its entries stay under the Exness/MT5 boundary. Each platform has its own manager, PID file, log namespace and auth guard. Registry IDs are local to a platform; API IDs are qualified as `binance.<id>` or `exness.<id>`.

## Binance SMA demo configuration

`setting.json` may include this optional section (the same defaults apply when omitted):

```json
"BINANCE_DEMO": {
  "symbol": "BTCUSDT",
  "interval": "1m",
  "fast_period": 5,
  "slow_period": 20,
  "poll_seconds": 30
}
```

Run the offline signal check from the project root without network access:

```powershell
python strategies/binance/demo_sma_crossover/main.py --setting setting.json --self-test
```

The strategy loop only calls the public K-line endpoint and logs `BUY_SIGNAL` / `SELL_SIGNAL` / `HOLD` with `action=NO_ORDER`; it has no order-submission path.

## Binance BTC fast-attack config

Optional `setting.json` section; defaults mirror the BTC-adapted fast-attack parameters:

```json
"BINANCE_BTC_FAST_ATTACK": {
  "symbol": "BTCUSDT",
  "mode": "testnet",
  "poll_seconds": 30,
  "bars": 200,
  "ema_fast": 8,
  "ema_slow": 21,
  "htf_ema": 50,
  "rsi_period": 14,
  "rsi_ob": 80,
  "rsi_os": 20,
  "atr_period": 14,
  "breakout_bars": 10,
  "sl_atr_mult": 0.8,
  "tp1_atr_mult": 0.8,
  "tp2_atr_mult": 1.6,
  "tp3_atr_mult": 2.8,
  "enable_range_filter": true,
  "range_trend_threshold": 0.7,
  "range_width_atr_mult": 2.2
}
```

The strategy only reads public `5m`, `15m` and `1h` klines, discards unfinished bars, and records reference SL/TP levels in logs. No Binance credentials are loaded and no order endpoint is called.

## Current catalog

### BTC perpetual strategy pair

The separately registered `btc_perpetual` and `btc_range` processes share
the latest 80 completed USD-M M15 candles for regime classification:
RANGE requires ADX(14) < 20 and EMA(50) four-bar change / ATR(14) < 0.5;
TREND requires ADX >= 25 and the ratio >= 0.5. Other observations are UNKNOWN.
Fast attack emits signals only in TREND and requires agreement of M15/H1
directions. Its default `entry_confirmation` is M5 KDJ (9,3,3), using a
directional K/D cross within three closed bars and same-direction J movement.
Set `entry_confirmation` to `breakout` in `BINANCE_BTC_PERPETUAL` for
the previous fresh-close-breakout rule. Bollinger/RSI reentry emits signals
only in RANGE.
Both processes default to signal-only and can execute BTCUSDT market orders
on Binance Demo Trading through `https://demo-fapi.binance.com/fapi`.
Create the key in Demo Trading API Management and configure its key and secret in
`BINANCE_FUTURES_TESTNET` or supply `BINANCE_FUTURES_TESTNET_API_KEY` and
`BINANCE_FUTURES_TESTNET_SECRET_KEY` in the environment. Use a dedicated
one-way testnet account for the pair, since both strategies share one
BTCUSDT position. Enable `execute_testnet` with `mode` set to `testnet` in
`BINANCE_BTC_PERPETUAL` or `BINANCE_BTC_RANGE`. The
`testnet_order_notional_cap_usdt` defaults to 250 USDT and sizes each request
from the quoted price and exchange quantity filters. Market fills can differ
from the quote.

Both entrypoints accept `--check-testnet`. This checks signed account access
and sends an order-validation request that does not enter the matching engine.

```powershell
python strategies/binance/btc_perpetual/main.py --setting setting.json --check-testnet
python strategies/binance/btc_range/main.py --setting setting.json --check-testnet
```

The pair checks the cost-adjusted reward-to-risk ratio at entry and uses
reduce-only market orders to close on mark-price stop/target or a holding
timeout. These exits require a running testnet execution process and exchange
connectivity. Check or close any open BTCUSDT position before stopping the last
execution process. Keep the local state in
`runtime/binance_usdm_testnet.json` so a restarted process can reconcile
pending orders and continue monitoring the shared position.

Run an offline chronological portfolio replay using public mainnet USD-M
history, for example:

```text
python backend/btc_perpetual_backtest_cli.py --start 2026-11-24 --end 2026-12-08
```

The report compares each strategy individually with a shared single-position
replay. Entry is at the next M5 open with adverse slippage. Both strategies
check a cost-adjusted reward/risk threshold (default 1.2). Fast attack
uses TP3 and a twelve-bar timeout by default; use `--baseline` to reproduce
the prior TP1, six-bar replay without the new fast-attack filters.
Stop-first intrabar ordering,
both-side fee/slippage and historical funding marks are included. P&L and
closed-trade drawdown are expressed per BTC of exposure, without leverage,
liquidation or intrabar equity modeling. Funding timestamps within five
seconds of a bar boundary are aligned to that boundary. Actual account fees,
fills and execution are not modeled. The combined replay enforces one BTC
position; the running observation processes have no shared execution service.

Use `python backend/btc_perpetual_compare.py --output path/to/chart.png --summary path/to/results.json`
to regenerate the comparison figure and metrics using the two 14-day
historical periods. The plotting command requires matplotlib. The additional
earlier period provides a separate historical comparison, not prospective
validation.

Use `python backend/btc_perpetual_account_report.py --output path/to/chart.png --summary path/to/results.json`
to compare KDJ, fresh breakout, and the relaxed entry rule at 1× and 3× with
500 USDT initial equity. Each variant keeps the same higher-timeframe
filters, TP3, and simulated entry costs.

The Exness catalog contains the registered gold MT5 strategies. The Binance catalog includes `demo_sma_crossover` and `btc_fast_attack`. The latter ports the Gold fast-attack M5 RSI/EMA/breakout and ATR reference-level logic to Binance public BTCUSDT candles with M15/H1 trend context. It is paper-signal-only (`action=NO_ORDER`); it has no order calls. The legacy MT5 BTC scripts remain on disk for reference but are not registered.
