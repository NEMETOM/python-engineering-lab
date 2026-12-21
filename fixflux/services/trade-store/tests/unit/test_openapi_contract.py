"""The published OpenAPI contract of the trade-store API.

conftest.py checks every response in this suite against app.openapi(); these
tests pin what the document itself must say, and what the response models
enforce at runtime.
"""

from unittest.mock import patch

import pytest
from fastapi.exceptions import ResponseValidationError
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from shared.testing.openapi_contract import untyped_json_responses
from trade_store.api import routes
from trade_store.api.main import app

SPEC = app.openapi()

TRADE = {
    "trade_id": "T1",
    "symbol": "AAPL",
    "price": 175.0,
    "quantity": 100,
    "timestamp": "2026-12-20T10:00:00",
}


def _responses(path: str) -> dict:
    return SPEC["paths"][path]["get"]["responses"]


def test_every_json_success_response_has_a_schema():
    assert untyped_json_responses(SPEC) == []


def test_the_documented_trade_is_exactly_what_the_repository_returns():
    trade = SPEC["components"]["schemas"]["TradeResponse"]

    assert set(trade["properties"]) == set(TRADE)
    assert trade["additionalProperties"] is False


@pytest.mark.parametrize(
    "path, statuses",
    [
        ("/trades", {"200", "422", "503"}),
        ("/trades/{trade_id}", {"200", "404", "422", "503"}),
        ("/health", {"200"}),
    ],
)
def test_every_status_the_api_returns_is_documented(path, statuses):
    assert set(_responses(path)) == statuses


def test_a_missing_trade_is_a_documented_404():
    with patch.object(routes.repo, "get_by_id", return_value=None):
        response = TestClient(app).get("/trades/NOPE")

    assert response.status_code == 404
    assert response.json() == {"detail": "trade not found"}


def test_a_database_outage_is_a_documented_503():
    error = OperationalError("SELECT", {}, Exception("down"))
    with patch.object(routes.repo, "get_all", side_effect=error):
        response = TestClient(app).get("/trades")

    assert response.status_code == 503
    assert response.json() == {"detail": "trade store temporarily unavailable"}


def test_an_undocumented_field_is_not_returned():
    # The closed schema is enforced, not just documented: a field the
    # repository starts returning must be added to the contract first.
    leaked = {**TRADE, "buy_order_id": "B1"}
    with (
        patch.object(routes.repo, "get_all", return_value=[leaked]),
        pytest.raises(ResponseValidationError, match="buy_order_id"),
    ):
        TestClient(app).get("/trades")
