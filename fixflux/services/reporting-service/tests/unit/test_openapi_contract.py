"""The published OpenAPI contract of reporting-api.

conftest.py checks every response in this suite against app.openapi(); these
tests pin what the document itself must say, and what the response models
enforce at runtime.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.exceptions import ResponseValidationError
from fastapi.testclient import TestClient

from reporting_service.api import main
from reporting_service.feed import FEED_COLUMNS
from shared.testing.openapi_contract import untyped_json_responses

SPEC = main.app.openapi()


def _ok(path: str) -> dict:
    return SPEC["paths"][path]["get"]["responses"]["200"]


@pytest.fixture
def feed():
    fake = MagicMock()
    main.app.dependency_overrides[main._feed] = lambda: fake
    yield fake
    main.app.dependency_overrides.clear()


def _trade(**extra) -> dict:
    return {
        "trade_id": "T1",
        "symbol": "AAPL",
        "asset_class": "equity",
        "price": 175.0,
        "price_currency": "USD",
        "quantity": 100,
        "trading_timestamp": datetime(2026, 11, 22, 11, 59, 59, tzinfo=UTC),
        "reporting_timestamp": datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC),
        **extra,
    }


def test_every_json_success_response_has_a_schema():
    # FastAPI documents {} ("anything") for a route without a response model.
    assert untyped_json_responses(SPEC) == []


def test_the_documented_trade_has_exactly_the_feed_columns():
    trade = SPEC["components"]["schemas"]["PublicTrade"]

    assert tuple(trade["properties"]) == FEED_COLUMNS
    assert trade["additionalProperties"] is False


def test_the_feed_documents_both_formats_and_the_outage():
    responses = SPEC["paths"]["/post-trade"]["get"]["responses"]

    assert set(_ok("/post-trade")["content"]) == {"application/json", "text/csv"}
    assert responses["503"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorDetail"
    }


def test_since_is_documented_as_a_date_time():
    params = {p["name"]: p for p in SPEC["paths"]["/post-trade"]["get"]["parameters"]}

    assert {"type": "string", "format": "date-time"} in params["since"]["schema"][
        "anyOf"
    ]


def test_a_restricted_field_is_never_published(feed):
    # Defence in depth below the view's own column list: a counterparty LEI
    # reaching the handler fails the response model instead of going out.
    feed.fetch.return_value = [_trade(buyer_lei="5493001KJTIIGC8Y1R12")]

    with pytest.raises(ResponseValidationError, match="buyer_lei"):
        TestClient(main.app).get("/post-trade")


def test_csv_bypasses_the_json_model_but_keeps_the_feed_columns(feed):
    feed.fetch.return_value = [_trade()]

    response = TestClient(main.app).get("/post-trade?format=csv")

    assert response.status_code == 200
    assert response.text.splitlines()[0] == ",".join(FEED_COLUMNS)
