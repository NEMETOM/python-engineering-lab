"""Response models for market-data-api's HTTP routes.

Only /health is HTTP. The /ws/market-data stream sends
MarketDataEvent.model_dump(mode="json"), whose schema is snapshotted by the
Kafka contract tests (fixflux/tests/contracts); OpenAPI can't describe it.
"""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
