"""Response models for the trade-store API: what /openapi.json documents and
what FastAPI validates every JSON response against.

extra="forbid" closes the schema (additionalProperties: false), so the
documented fields are exactly the returned ones (repository._to_dict).
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class HealthResponse(BaseModel):
    status: Literal["ok"]


class ErrorDetail(BaseModel):
    detail: str


class TradeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade_id: str
    symbol: str
    # allow_inf_nan=False: a stored inf price stays a 500, as before, instead
    # of being serialized as null.
    price: float = Field(allow_inf_nan=False)
    quantity: int
    # The column is nullable (no timezone: trades are stored in naive UTC).
    timestamp: datetime | None
