from typing import Literal

from pydantic import BaseModel, Field


class ExnessTradeRequest(BaseModel):
    symbol: str = Field(default="EURUSDm")
    side: Literal["BUY", "SELL"]
    lot: float = Field(default=0.01, gt=0)
    dry_run: bool = Field(default=True)


class ExnessTradeResponse(BaseModel):
    status: str
    symbol: str
    side: str
    lot: float
    price: float
    sl: float | None = None
    tp: float | None = None
    retcode: int | None = None
    order: int | None = None
    comment: str | None = None

