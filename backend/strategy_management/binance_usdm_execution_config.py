"""Common execution settings for the BTCUSDT perpetual strategies."""
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator


class BinanceUsdMExecutionConfig(BaseModel):
    execute_testnet: bool = False
    testnet_order_notional_cap_usdt: Decimal = Field(default=Decimal('250'), gt=0)
    fee_rate: float = Field(default=0.0005, ge=0, le=0.01)
    slippage_rate: float = Field(default=0.0002, ge=0, le=0.01)

    @model_validator(mode='after')
    def restrict_execution_to_testnet(self):
        if self.execute_testnet and self.mode != 'testnet':
            raise ValueError('order execution is only available on the USD-M testnet')
        return self
