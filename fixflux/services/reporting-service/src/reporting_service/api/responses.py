"""Response models for reporting-api: the published contract of the RTS 1 feed.

FastAPI validates and serializes every JSON response through these, and they
are what /openapi.json documents. extra="forbid" makes the schema closed
(additionalProperties: false): a field outside FEED_COLUMNS, such as a
restricted LEI or client ID, fails validation (500) instead of being published.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class HealthResponse(BaseModel):
    status: Literal["ok"]


class ErrorDetail(BaseModel):
    detail: str


class PublicTrade(BaseModel):
    """One published trade: the columns in feed.FEED_COLUMNS, nothing else."""

    model_config = ConfigDict(extra="forbid")

    trade_id: str
    symbol: str
    # Nullable where the column is: one legacy row must not fail a whole page.
    asset_class: str | None
    # allow_inf_nan=False: an inf price fails (500) instead of being
    # published as null; see TestKnownBugs in tests/unit/test_api_endpoints.py.
    price: float = Field(allow_inf_nan=False)
    price_currency: str | None
    quantity: int
    trading_timestamp: datetime | None
    reporting_timestamp: datetime


class PostTradePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=0)
    # Pass as `since` to get the next page; null on an empty first page.
    next_since: datetime | None
    trades: list[PublicTrade]
