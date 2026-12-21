"""Who publishes and who consumes each Kafka topic, and with what model.

Source of truth for both layers:
  - MESSAGE_MODELS: every Pydantic model that defines a Kafka message, each
    snapshotted by schema_snapshot.py (layer A).
  - PRODUCERS / CONSUMERS: which real code publishes and parses each topic;
    test_topic_contracts.py checks every captured payload against every
    consumer of its topic (layer B).
  - HTTP_APIS: the FastAPI apps whose OpenAPI documents openapi_snapshot.py
    snapshots (layer C).

Adding a topic, producer or consumer: register it here, capture its payloads
in pipeline_capture.py, then run `python schema_snapshot.py --update`. The
tests fail if something publishes on a topic that has no consumer entry.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


def _load(target: str) -> Any:
    module, _, attr = target.partition(":")
    return getattr(importlib.import_module(module), attr)


@dataclass(frozen=True)
class ModelSpec:
    target: str  # "package.module:ClassName"
    role: str  # what the model is used for, for the reader of a failure

    def load(self) -> type[BaseModel]:
        return _load(self.target)


# Layer A. Service-local copies are listed separately on purpose: each one is
# its own contract, and they drift independently of shared/schemas.
MESSAGE_MODELS: dict[str, ModelSpec] = {
    "shared.TradeEvent": ModelSpec(
        "shared.schemas.trade_event:TradeEvent", "trades: parsed by trade-store"
    ),
    "shared.ExecutionReportEvent": ModelSpec(
        "shared.schemas.execution_report_event:ExecutionReportEvent",
        "execution_reports: built by risk-service and matching-engine",
    ),
    "shared.OrderEvent": ModelSpec(
        "shared.schemas.order_event:OrderEvent", "shared contract, no runtime user"
    ),
    "shared.BookEvent": ModelSpec(
        "shared.schemas.book_event:BookEvent", "shared contract, no runtime user"
    ),
    "fix-replay.ReplayOrderEvent": ModelSpec(
        "fix_replay.schemas:ReplayOrderEvent", "raw_orders: built by fix-replay"
    ),
    "order-service.RawOrderEvent": ModelSpec(
        "order_service.schemas.raw_order_event:RawOrderEvent",
        "raw_orders: parsed by order-service",
    ),
    "order-service.ValidatedOrderEvent": ModelSpec(
        "order_service.schemas.validated_order_event:ValidatedOrderEvent",
        "validated_orders: built by order-service",
    ),
    "risk-service.ValidatedOrder": ModelSpec(
        "risk_service.models:ValidatedOrder", "validated_orders: parsed by risk-service"
    ),
    "risk-service.RejectedOrderEvent": ModelSpec(
        "risk_service.models:RejectedOrderEvent",
        "risk_rejected_orders: built by risk-service",
    ),
    "risk-service.TradeEvent": ModelSpec(
        "risk_service.models:TradeEvent", "trades: parsed by risk-service"
    ),
    "reporting-service.TradeEvent": ModelSpec(
        "reporting_service.schemas.trade_event:TradeEvent",
        "trades: parsed by reporting-service",
    ),
    "market-data-api.MarketDataEvent": ModelSpec(
        "market_data_api.schemas.market_data_event:MarketDataEvent",
        "market_data: parsed by market-data-api",
    ),
}


# --------------------------------------------------------------- layer B


@dataclass(frozen=True)
class Consumer:
    """How one consumer reads a topic.

    model: the Pydantic model it validates with; every field must be in the
        payload, so none is silently filled by a default.
    reads: for consumers that read a plain dict, the keys they use (a missing
        key turns into None, "" or "UNKNOWN" without an error).
    parse: the consumer's own parse function, run on every payload.
    """

    name: str
    model: str | None = None
    reads: tuple[str, ...] = ()
    parse: Callable[[dict], Any] | None = None

    def load_model(self) -> type[BaseModel] | None:
        return _load(self.model) if self.model else None

    def required_keys(self) -> tuple[str, ...]:
        model = self.load_model()
        if model is None:
            return self.reads
        return tuple(f.alias or n for n, f in model.model_fields.items())


def _matching_engine_parse(payload: dict) -> Any:
    from matching_engine.consumer import _parse_order

    order = _parse_order(payload)
    if order is None:
        raise ValueError("matching_engine.consumer._parse_order rejected it")
    return order


def _market_cache_trade(payload: dict) -> None:
    from market_data_service.market_cache import MarketCache

    MarketCache().update_trade(payload)


def _market_cache_book(payload: dict) -> None:
    from market_data_service.market_cache import MarketCache

    MarketCache().update_order_book(payload)


# compliance-service reads raw dicts with .get() (rules fall back to FIX tags),
# so it has no model; these are the keys its rules read.
_COMPLIANCE_READS = ("symbol", "client_id", "side", "price", "quantity")

CONSUMERS: dict[str, list[Consumer]] = {
    "raw_orders": [
        Consumer(
            "order-service", model="order_service.schemas.raw_order_event:RawOrderEvent"
        ),
        Consumer("compliance-service", reads=_COMPLIANCE_READS),
    ],
    "validated_orders": [
        Consumer("risk-service", model="risk_service.models:ValidatedOrder"),
        Consumer("compliance-service", reads=_COMPLIANCE_READS),
    ],
    "risk_approved_orders": [
        Consumer(
            "matching-engine",
            reads=(
                "order_id",
                "side",
                "price",
                "quantity",
                "symbol",
                "client_id",
                "approved_at",
            ),
            parse=_matching_engine_parse,
        ),
    ],
    # No service consumes these two; downstream readers (integration tests,
    # FIX clients) rely on the model the producer builds them from.
    "risk_rejected_orders": [
        Consumer("declared contract", model="risk_service.models:RejectedOrderEvent"),
    ],
    "execution_reports": [
        Consumer(
            "declared contract",
            model="shared.schemas.execution_report_event:ExecutionReportEvent",
        ),
    ],
    "trades": [
        Consumer("trade-store", model="shared.schemas.trade_event:TradeEvent"),
        Consumer(
            "reporting-service",
            model="reporting_service.schemas.trade_event:TradeEvent",
        ),
        Consumer("risk-service", model="risk_service.models:TradeEvent"),
        Consumer(
            "market-data-service", reads=("symbol", "price"), parse=_market_cache_trade
        ),
    ],
    "order_book_updates": [
        Consumer(
            "market-data-service",
            reads=("symbol", "best_bid", "best_ask"),
            parse=_market_cache_book,
        ),
    ],
    "market_data": [
        Consumer(
            "market-data-api",
            model="market_data_api.schemas.market_data_event:MarketDataEvent",
        ),
    ],
}

# --------------------------------------------------------------- layer C


@dataclass(frozen=True)
class HttpApi:
    """A REST API whose OpenAPI document is snapshotted (openapi_snapshot.py).

    stubs: "module:attr" targets replaced with a no-op while the app module is
    first imported, for apps that touch the database at import time.
    """

    target: str  # "package.module:app"
    stubs: tuple[str, ...] = ()

    def load(self) -> Any:
        from unittest.mock import MagicMock, patch

        patches = [patch(_stub_path(s), MagicMock(return_value=[])) for s in self.stubs]
        for p in patches:
            p.start()
        try:
            return _load(self.target)
        finally:
            for p in patches:
                p.stop()


def _stub_path(target: str) -> str:
    return target.replace(":", ".")


# Every FastAPI app FixFlux serves. Stubs keep import-time schema setup
# (create_all, migrations) away from a database.
HTTP_APIS: dict[str, HttpApi] = {
    "compliance-api": HttpApi(
        "compliance_service.api.main:app",
        stubs=(
            "compliance_service.infrastructure.db:Base.metadata.create_all",
            "compliance_service.migrations:run_migrations",
        ),
    ),
    # HTTP is only /health: its WebSocket stream sends MarketDataEvent, which
    # is snapshotted with the Kafka models above.
    "market-data-api": HttpApi("market_data_api.api.main:app"),
    "trade-store": HttpApi(
        "trade_store.api.main:app",
        stubs=(
            "shared.infrastructure.db:Base.metadata.create_all",
            "trade_store.migrations:run_migrations",
        ),
    ),
    "reporting-api": HttpApi("reporting_service.api.main:app"),
}


# Every (topic, producer) the pipeline capture must observe at least once.
PRODUCERS: dict[str, list[str]] = {
    "raw_orders": ["fix-filedrop-client", "compliance-api injector", "fix-replay"],
    "validated_orders": ["order-service"],
    "risk_approved_orders": ["risk-service"],
    "risk_rejected_orders": ["risk-service"],
    "execution_reports": ["risk-service", "matching-engine"],
    "trades": ["matching-engine"],
    "order_book_updates": ["matching-engine"],
    "market_data": ["market-data-service"],
}
