"""Settings for BTCUSDT perpetual range signals."""
from typing import Literal

from pydantic import ConfigDict, Field

from .binance_usdm_execution_config import BinanceUsdMExecutionConfig


class BinanceBtcRangeConfig(BinanceUsdMExecutionConfig):
    model_config = ConfigDict(extra='forbid')
    symbol: Literal['BTCUSDT'] = 'BTCUSDT'
    mode: Literal['testnet', 'mainnet'] = 'testnet'
    poll_seconds: int = Field(default=30, ge=5, le=300)
    bars: int = Field(default=200, ge=80, le=1000)
