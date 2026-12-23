"""Strict schema for the Binance BTC fast-attack strategy."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .binance_usdm_execution_config import BinanceUsdMExecutionConfig


class BinanceBtcFastAttackConfig(BinanceUsdMExecutionConfig):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(default="BTCUSDT", min_length=3, max_length=20, pattern=r"^[A-Z0-9]+$")
    mode: Literal["testnet", "mainnet"] = "testnet"
    poll_seconds: int = Field(default=30, ge=5, le=300)
    bars: int = Field(default=200, ge=80, le=1000)
    ema_fast: int = Field(default=8, ge=2, le=50)
    ema_slow: int = Field(default=21, ge=3, le=100)
    htf_ema: int = Field(default=50, ge=10, le=200)
    rsi_period: int = Field(default=14, ge=5, le=50)
    rsi_ob: float = Field(default=80.0, ge=55, le=95)
    rsi_os: float = Field(default=20.0, ge=5, le=45)
    atr_period: int = Field(default=14, ge=5, le=50)
    breakout_bars: int = Field(default=10, ge=3, le=40)
    sl_atr_mult: float = Field(default=0.8, gt=0, le=5)
    tp1_atr_mult: float = Field(default=0.8, gt=0, le=5)
    tp2_atr_mult: float = Field(default=1.6, gt=0, le=8)
    tp3_atr_mult: float = Field(default=2.8, gt=0, le=12)
    enable_range_filter: bool = True
    range_trend_threshold: float = Field(default=0.7, gt=0, le=5)
    range_width_atr_mult: float = Field(default=2.2, gt=0, le=10)
    minimum_reward_risk: float = Field(default=1.2, gt=0, le=5)
    max_hold_bars: int = Field(default=12, ge=1, le=48)

    @model_validator(mode="after")
    def validate_periods(self):
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be less than ema_slow")
        if self.breakout_bars * 2 + 2 > self.bars:
            raise ValueError("bars must cover both breakout windows")
        if not self.tp1_atr_mult <= self.tp2_atr_mult <= self.tp3_atr_mult:
            raise ValueError("take-profit multipliers must be ascending")
        return self
