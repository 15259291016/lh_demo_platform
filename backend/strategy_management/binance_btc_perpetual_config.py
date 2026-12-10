"""Configuration for the BTCUSDT perpetual fast-attack research strategy."""
from typing import Literal

from pydantic import Field

from .binance_btc_fast_attack_config import BinanceBtcFastAttackConfig
from .binance_usdm_execution_config import BinanceUsdMExecutionConfig


class BinanceBtcPerpetualConfig(BinanceBtcFastAttackConfig, BinanceUsdMExecutionConfig):
    symbol: Literal["BTCUSDT"] = "BTCUSDT"
    entry_confirmation: Literal["kdj", "breakout"] = "kdj"
    minimum_reward_risk: float = Field(default=1.2, gt=0, le=5)
    max_hold_bars: int = Field(default=12, ge=1, le=48)
