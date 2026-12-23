"""Validated, project-local configuration for offline Gold Trend Pullback research."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "config.json"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DataConfig(StrictModel):
    timezone: str = "UTC"
    timestamp_column: str = "timestamp"
    required_columns: list[str] = ["timestamp", "open", "high", "low", "close"]
    volume_column: str = "volume"
    duplicate_timestamps: Literal["keep_last", "keep_first"] = "keep_last"
    missing_ohlc: Literal["drop"] = "drop"
    reject_negative_prices: bool = True
    source_timeframe: Literal["M1", "M5", "M15"] = "M1"
    trend_timeframe: str = "15min"
    entry_timeframe: str = "5min"
    resample_label: Literal["left", "right"] = "left"
    resample_closed: Literal["left", "right"] = "left"


class IndicatorConfig(StrictModel):
    ema_fast_period: int = Field(default=20, ge=2)
    ema_slow_period: int = Field(default=60, ge=3)
    ema_slope_lookback: int = Field(default=3, ge=1)
    rsi_period: int = Field(default=14, ge=2)
    atr_period: int = Field(default=14, ge=2)

    @model_validator(mode="after")
    def validate_ema_order(self):
        if self.ema_fast_period >= self.ema_slow_period:
            raise ValueError("ema_fast_period must be less than ema_slow_period")
        return self


class RegimeConfig(StrictModel):
    consolidation_ema_distance_atr: float = Field(default=0.15, gt=0)
    consolidation_slope_atr: float = Field(default=0.05, gt=0)
    minimum_history_bars: int = Field(default=60, ge=1)


class SignalConfig(StrictModel):
    pullback_distance_atr: float = Field(default=0.35, gt=0)
    swing_lookback: int = Field(default=10, ge=2)
    support_resistance_lookback: int = Field(default=20, ge=2)
    enabled_confirmations: list[Literal[
        "bullish_engulfing", "long_lower_wick", "reclaim_ema20", "break_confirmation_high",
        "bearish_engulfing", "long_upper_wick", "lose_ema20", "break_confirmation_low",
    ]] = ["bullish_engulfing", "long_lower_wick", "reclaim_ema20", "break_confirmation_high"]
    wick_body_ratio: float = Field(default=2.0, gt=0)
    rsi_filter: Literal["turn_or_cross_50", "turn", "cross_50", "disabled"] = "turn_or_cross_50"
    allow_long: bool = True
    allow_short: bool = True
    execution: Literal["next_bar_open"] = "next_bar_open"


class ExitConfig(StrictModel):
    atr_stop_multiplier: float = Field(default=1.5, gt=0)
    stop_buffer_atr: float = Field(default=0.2, ge=0)
    maximum_stop_atr: float = Field(default=4.0, gt=0)
    first_target_r: float = Field(default=1.5, gt=0)
    second_target_r: float = Field(default=2.0, gt=0)
    move_to_breakeven_at_r: float = Field(default=1.0, gt=0)
    first_target_close_fraction: float = Field(default=0.5, gt=0, le=1)
    trailing_atr_multiplier: float = Field(default=1.5, gt=0)
    exit_on_reverse_regime: bool = True
    same_bar_stop_first: bool = True

    @model_validator(mode="after")
    def validate_targets(self):
        if self.first_target_r >= self.second_target_r:
            raise ValueError("first_target_r must be less than second_target_r")
        return self


class InstrumentConfig(StrictModel):
    symbol: str = "XAUUSD"
    contract_multiplier: float = Field(default=100.0, gt=0)
    minimum_volume: float = Field(default=0.01, gt=0)
    volume_step: float = Field(default=0.01, gt=0)
    point_size: float = Field(default=0.01, gt=0)
    point_value_account_currency: float = Field(default=1.0, gt=0)
    account_currency: str = "USD"
    account_currency_per_quote_currency: float = Field(default=1.0, gt=0)


class CostConfig(StrictModel):
    spread_points: float = Field(default=0.0, ge=0)
    commission_per_lot_per_side: float = Field(default=0.0, ge=0)
    slippage_points: float = Field(default=0.0, ge=0)
    overnight_fee_per_lot_per_day: float = Field(default=0.0, ge=0)
    charge_overnight_fee: bool = False


class RiskConfig(StrictModel):
    initial_capital: float = Field(default=10000.0, gt=0)
    risk_per_trade: float = Field(default=0.005, gt=0, le=1)
    max_open_positions: int = Field(default=1, ge=1)
    max_daily_loss: float = Field(default=0.02, gt=0, le=1)
    max_consecutive_losses: int = Field(default=3, ge=1)


class BacktestConfig(StrictModel):
    start_date: str | None = None
    end_date: str | None = None
    warmup_bars: int = Field(default=100, ge=1)
    parameter_sets: list[dict[str, object]] = []


class OutputConfig(StrictModel):
    report_path: str = "analysis/gold_trend_pullback_report.json"
    trades_path: str = "analysis/gold_trend_pullback_trades.csv"
    chart_path: str = "analysis/gold_trend_pullback.html"
    show_plot: bool = False


class GoldTrendPullbackConfig(StrictModel):
    strategy_name: Literal["Gold Trend Pullback Strategy"] = "Gold Trend Pullback Strategy"
    mode: Literal["offline_backtest"] = "offline_backtest"
    data: DataConfig = Field(default_factory=DataConfig)
    indicators: IndicatorConfig = Field(default_factory=IndicatorConfig)
    regime: RegimeConfig = Field(default_factory=RegimeConfig)
    signals: SignalConfig = Field(default_factory=SignalConfig)
    exits: ExitConfig = Field(default_factory=ExitConfig)
    instrument: InstrumentConfig = Field(default_factory=InstrumentConfig)
    costs: CostConfig = Field(default_factory=CostConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    backtest: BacktestConfig = Field(default_factory=BacktestConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> GoldTrendPullbackConfig:
    """Load and validate a project JSON config without connecting to any account."""
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as config_file:
        raw = json.load(config_file)
    return GoldTrendPullbackConfig.model_validate(raw)
