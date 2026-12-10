# 10-minute event-contract research foundation

`event_research.py` converts chronological 1-minute Binance USD-M perpetual futures candles into features and labels: the label compares the close observed at decision time with the close ten minutes later. Gaps and invalid observations are excluded. Ties are retained for evaluation and position timing, but excluded from binary model fitting. The result is a **futures-price proxy**, not the event-contract index or its settlement rule.

`temporal_split` reserves separate chronological training, validation and test partitions and purges labels whose ten-minute horizon overlaps the next partition. Fit preprocessing and model only on training samples; select thresholds on validation only; evaluate the test partition once. `evaluate` reports per-signal results, without overlapping-position constraints, fees, slippage or calibration; it is not a trading backtest or an estimate of live profitability.

The separate `event_direction` process can create paper orders after explicit startup. It fits an uncalibrated rolling model to completed futures candles; its 0.60 threshold is provisional, not validated for profitability. Paper risk defaults are BTC/ETH 10 USDT per order, 30 USDT daily net loss (UTC) and three consecutive losses, with manual resume. Open stakes count against the daily loss budget; overdue unsettled strategy orders block new orders. Historical data collection, probability calibration, longer walk-forward evaluation, execution-price assumptions and settlement behavior must be assessed before relying on its results. Real trading is not implemented.

Run an offline diagnostic on a CSV with `open_time,close,volume` columns (UTC milliseconds): `python backend/event_research_cli.py --symbol BTCUSDT --csv path/to/candles.csv --threshold 0.60`. The threshold is a research input, not an approved live setting. Running multiple thresholds against the test partition invalidates its role as an untouched final test.

Download a contiguous closed-candle dataset with `python backend/event_history.py --symbol BTCUSDT --start 2026-11-01 --end 2026-11-08 --output runtime/btc_research.csv`. Dates are UTC, start inclusive and end exclusive; existing files are not overwritten. The CLI also provides a single-position, fixed-unit proxy backtest without fees or slippage. These are USD-M futures candles, not official event-contract settlement prices.

The backtest retains ties as zero-profit positions. Candle-close entry prices still assume zero execution latency. Do not use this diagnostic to enable trading.
