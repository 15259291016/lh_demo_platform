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

The Exness catalog contains the six existing gold/BTC MT5 process definitions. The Binance catalog includes `demo_sma_crossover` and `btc_fast_attack`. The latter ports the Gold fast-attack M5 RSI/EMA/breakout and ATR reference-level logic to Binance public BTCUSDT candles with M15/H1 trend context. It is paper-signal-only (`action=NO_ORDER`); it has no order calls. Existing `btc_trade` and `btc_scalp` scripts depend on MetaTrader5 and remain registered as Exness strategies.
