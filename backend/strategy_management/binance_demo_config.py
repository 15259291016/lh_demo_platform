"""Strict configuration schema for the non-trading Binance demo strategy."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class BinanceDemoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(default="BTCUSDT", min_length=3, max_length=20, pattern=r"^[A-Z0-9]+$")
    interval: Literal["1m", "3m", "5m", "15m"] = "1m"
    fast_period: int = Field(default=5, ge=2, le=50)
    slow_period: int = Field(default=20, ge=3, le=200)
    poll_seconds: int = Field(default=30, ge=5, le=600)

    @model_validator(mode="after")
    def fast_must_be_less_than_slow(self):
        if self.fast_period >= self.slow_period:
            raise ValueError("fast_period must be less than slow_period")
        return self
