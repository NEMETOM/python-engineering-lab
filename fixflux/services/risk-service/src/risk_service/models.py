from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ValidatedOrder(BaseModel):
    order_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    price: float
    quantity: int
    timestamp: datetime
    client_id: str = "UNKNOWN"


class TradeEvent(BaseModel):
    trade_id: str
    symbol: str
    buy_order_id: str
    sell_order_id: str
    # A NaN/inf trade price would land in last_prices and silently disable
    # the fat-finger check for that symbol; a quantity <= 0 would grow an
    # open order in PositionStore.fill_order instead of filling it.
    price: float = Field(gt=0, allow_inf_nan=False)
    quantity: int = Field(gt=0)


class RiskDecision(BaseModel):
    approved: bool
    reason: str | None = None


class RejectedOrderEvent(BaseModel):
    order_id: str
    client_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    price: float
    quantity: int
    reason: str
    timestamp: datetime
