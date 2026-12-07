from datetime import datetime

from pydantic import BaseModel, Field


class TradeEvent(BaseModel):

    trade_id: str
    symbol: str
    buy_order_id: str
    sell_order_id: str
    # A trade always has a real, positive price and quantity. Unconstrained, an
    # inf price was stored and made trade-store's GET /trades fail (500).
    price: float = Field(gt=0, allow_inf_nan=False)
    # le: the largest value trade-store's BIGINT quantity column can hold.
    quantity: int = Field(gt=0, le=2**63 - 1)
    timestamp: datetime = Field(default_factory=datetime.utcnow)
