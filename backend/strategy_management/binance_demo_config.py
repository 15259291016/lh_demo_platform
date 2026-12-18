"""Strict configuration schema for the Binance SMA crossover strategy."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .binance_usdm_execution_config import BinanceUsdMExecutionConfig


class BinanceDemoConfig(BinanceUsdMExecutionConfig):
    model_config = ConfigDict(extra="forbid")
    interval: Literal["1m", "3m", "5m", "15m"] = "1m"
    fast_period: int = Field(default=5, ge=2, le=50)
    slow_period: int = Field(default=20, ge=3, le=200)
    poll_seconds: int = Field(default=30, ge=5, le=600)
    symbol: Literal["BTCUSDT"] = "BTCUSDT"
    mode: Literal["testnet", "mainnet"] = "testnet"
    stop_loss_pct: float = Field(default=0.004, gt=0, le=0.05)
    take_profit_pct: float = Field(default=0.006, gt=0, le=0.10)
    minimum_reward_risk: float = Field(default=1.2, gt=0, le=5)
    max_hold_bars: int = Field(default=60, ge=1, le=1440)

    @model_validator(mode="after")
    def fast_must_be_less_than_slow(self):
        if self.fast_period >= self.slow_period:
            raise ValueError("fast_period must be less than slow_period")
        if self.take_profit_pct <= self.stop_loss_pct:
            raise ValueError("take_profit_pct must exceed stop_loss_pct")
        return self
