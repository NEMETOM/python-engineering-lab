"""Response models for the health, admin and injector endpoints.

Closed (extra="forbid") like the violation/risk/audit models in
schemas/violation.py, so the OpenAPI document states exactly what is returned.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str


class ErrorDetail(BaseModel):
    detail: str


class RuleToggled(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    enabled: bool


class ParsedOrder(BaseModel):
    """fix_parser.parse_new_order_single's result."""

    model_config = ConfigDict(extra="forbid")

    msg_type: Literal["D"]
    client_order_id: str | None
    client_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    price: float = Field(allow_inf_nan=False)
    quantity: int
    raw_tags: dict[str, str]


class PublishedOrderEvent(BaseModel):
    """The raw_orders message as published (fix_parser.to_raw_order_event)."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    side: Literal["BUY", "SELL"]
    price: float = Field(allow_inf_nan=False)
    quantity: int
    timestamp: datetime
    client_id: str


class PublishedLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_line: str
    status: Literal["published"]
    parsed: ParsedOrder
    event: PublishedOrderEvent


class RejectedLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_line: str
    status: Literal["error"]
    error: str


class InjectResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str
    total: int = Field(ge=0)
    published: int = Field(ge=0)
    errors: int = Field(ge=0)
    results: list[
        Annotated[PublishedLine | RejectedLine, Field(discriminator="status")]
    ]
