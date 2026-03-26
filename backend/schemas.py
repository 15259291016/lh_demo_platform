from pydantic import BaseModel, Field


class TradeRequest(BaseModel):
    symbol: str = Field(default="BTCUSDT")
    side: str = Field(pattern="^(BUY|SELL)$")
    quantity: float = Field(gt=0)


class TradeResponse(BaseModel):
    order_id: int | None = None
    status: str
    executed_qty: str | None = None
    quote_qty: str | None = None
    mode: str

