from datetime import datetime

from pydantic import BaseModel, Field


class TradeEvent(BaseModel):
    """Inbound `trades` payload from matching-engine."""

    trade_id: str
    symbol: str
    buy_order_id: str
    sell_order_id: str
    # allow_inf_nan=False: gt=0 alone lets inf through, and an inf price
    # stored as REPORTABLE made the public feed's JSON response fail (500)
    # for every page that included it.
    price: float = Field(gt=0, allow_inf_nan=False)
    # le: the largest value the BIGINT quantity column can store.
    quantity: int = Field(gt=0, le=2**63 - 1)
    buy_client_id: str = "UNKNOWN"
    sell_client_id: str = "UNKNOWN"
    # Execution time. Absent from trades produced before matching-engine
    # started sending it; such trades are reported INCOMPLETE.
    timestamp: datetime | None = None
