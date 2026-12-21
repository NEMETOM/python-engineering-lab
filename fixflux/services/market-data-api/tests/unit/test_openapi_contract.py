"""The published OpenAPI contract of market-data-api.

Only /health is in the document; the WebSocket stream's payload is
MarketDataEvent, covered by the Kafka contract snapshots instead.
"""

from market_data_api.api.main import app
from shared.testing.openapi_contract import untyped_json_responses

SPEC = app.openapi()


def test_every_json_success_response_has_a_schema():
    assert untyped_json_responses(SPEC) == []


def test_only_health_is_documented():
    assert set(SPEC["paths"]) == {"/health"}
    assert set(SPEC["paths"]["/health"]["get"]["responses"]) == {"200"}
