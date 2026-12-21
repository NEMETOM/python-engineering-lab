"""The published OpenAPI contract of the compliance API.

conftest.py checks every response in this suite against app.openapi(); these
tests pin what the document itself must say, and what the response models
enforce at runtime.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.exceptions import ResponseValidationError
from fastapi.testclient import TestClient

from compliance_service.api.main import app
from compliance_service.api.routes.injector import get_producer
from compliance_service.repository.audit_repository import AuditRepository
from compliance_service.repository.violation_repository import ViolationRepository
from shared.testing.openapi_contract import untyped_json_responses

SPEC = app.openapi()
SCHEMAS = SPEC["components"]["schemas"]

_REPO = "compliance_service.api.routes.violations.ViolationRepository"


def _documented_fields(schema_name: str) -> set[str]:
    schema = SCHEMAS[schema_name]
    assert schema["additionalProperties"] is False, f"{schema_name} is open"
    return set(schema["properties"])


def _statuses(path: str, method: str) -> set[str]:
    return set(SPEC["paths"][path][method]["responses"])


def test_every_json_success_response_has_a_schema():
    assert untyped_json_responses(SPEC) == []


# The documented fields are derived from what the repositories really return
# (their private _to_dict on a stand-in row), so a field added there without
# updating the contract fails here, not in a client.
_ROW_VALUES = {
    "id": 1,
    "event_type": "e",
    "client_id": None,
    "entity_id": None,
    "entity_type": None,
    "action": "a",
    "payload": {},
    "checksum": None,
    "recorded_at": None,
    "prev_checksum": None,
    "hash_alg": None,
    "source_topic": None,
    "source_partition": None,
    "source_offset": None,
    "rule_name": "r",
    "rule_category": "c",
    "symbol": None,
    "order_id": None,
    "severity": "HIGH",
    "description": "d",
    "status": "OPEN",
    "risk_contribution": None,
    "detected_at": None,
    "reviewed_at": None,
    "reviewed_by": None,
    "risk_score": 0.0,
    "violation_count": 0,
    "last_violation_at": None,
    "is_high_risk": False,
    "updated_at": None,
}


@pytest.mark.parametrize(
    "schema_name, to_dict",
    [
        ("AuditEntryResponse", AuditRepository()._to_dict),
        ("ViolationResponse", ViolationRepository()._to_dict),
        ("RiskScoreResponse", ViolationRepository()._risk_to_dict),
    ],
)
def test_the_documented_fields_are_exactly_what_the_repository_returns(
    schema_name, to_dict
):
    returned = to_dict(SimpleNamespace(**_ROW_VALUES))

    assert _documented_fields(schema_name) == set(returned)


def test_the_audit_entry_documents_the_hash_chain():
    # The response model predated the hash chain and would have dropped it.
    assert {"prev_checksum", "hash_alg", "source_offset"} <= _documented_fields(
        "AuditEntryResponse"
    )


@pytest.mark.parametrize(
    "path, method, statuses",
    [
        ("/health", "get", {"200"}),
        ("/violations", "get", {"200", "422"}),
        ("/violations/{violation_id}", "get", {"200", "404", "422"}),
        ("/violations/{violation_id}/status", "patch", {"200", "404", "422"}),
        ("/risk", "get", {"200", "422"}),
        ("/risk/{client_id}", "get", {"200", "404", "422"}),
        ("/audit", "get", {"200", "422"}),
        ("/api/compliance/toggle", "post", {"200", "404", "422"}),
        ("/api/orders/inject", "post", {"200", "400", "422"}),
    ],
)
def test_every_status_the_api_returns_is_documented(path, method, statuses):
    assert _statuses(path, method) == statuses


@pytest.mark.parametrize("name", ["Severity", "ViolationStatus"])
def test_filter_values_are_documented_as_enums(name):
    assert SCHEMAS[name]["enum"]


def test_a_lowercase_filter_is_accepted_and_normalised():
    with patch(_REPO) as repo_cls:
        repo_cls.return_value.list_violations.return_value = []
        response = TestClient(app).get("/violations?severity=high&status=open")

    assert response.status_code == 200
    kwargs = repo_cls.return_value.list_violations.call_args.kwargs
    assert (kwargs["severity"], kwargs["status"]) == ("HIGH", "OPEN")


@pytest.mark.parametrize(
    "query, loc",
    [
        ("severity=EXTREME", ["query", "severity"]),
        ("status=PENDING", ["query", "status"]),
    ],
)
def test_an_unknown_filter_value_is_the_standard_422(query, loc):
    response = TestClient(app).get(f"/violations?{query}")

    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert (error["loc"], error["type"]) == (loc, "enum")


def test_an_unknown_review_status_is_the_standard_422():
    response = TestClient(app).patch(
        "/violations/any-id/status", json={"status": "PENDING"}
    )

    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", "status"]


def test_a_review_status_is_returned_uppercased():
    with patch(_REPO) as repo_cls:
        repo_cls.return_value.update_status.return_value = True
        response = TestClient(app).patch(
            "/violations/V1/status", json={"status": "reviewed"}
        )

    assert response.json() == {"id": "V1", "status": "REVIEWED"}
    assert repo_cls.return_value.update_status.call_args.args[1] == "REVIEWED"


def test_an_undocumented_field_is_not_returned():
    # The closed schema is enforced: raw_event (the full order) is stored with
    # each violation but is not part of the API.
    leaked = {
        "id": "00000000-0000-0000-0000-000000000001",
        "rule_name": "TradeSizeRule",
        "rule_category": "compliance",
        "client_id": "C1",
        "symbol": "AAPL",
        "order_id": None,
        "severity": "HIGH",
        "description": "too big",
        "status": "OPEN",
        "risk_contribution": 20.0,
        "detected_at": None,
        "reviewed_at": None,
        "reviewed_by": None,
        "raw_event": {"quantity": 10**9},
    }
    with (
        patch(_REPO) as repo_cls,
        pytest.raises(ResponseValidationError, match="raw_event"),
    ):
        repo_cls.return_value.list_violations.return_value = [leaked]
        TestClient(app).get("/violations")


def test_an_injection_reports_published_and_rejected_lines_by_shape():
    app.dependency_overrides[get_producer] = lambda: MagicMock()
    try:
        response = TestClient(app).post(
            "/api/orders/inject",
            data={
                "raw_text": "35=D|49=C1|55=EURUSD|54=1|44=1.1|38=100|\n"
                "35=D|49=C1|55=EURUSD|54=1|44=inf|38=100|"
            },
        )
    finally:
        app.dependency_overrides.clear()

    body = response.json()
    published, rejected = body["results"]
    assert (body["published"], body["errors"]) == (1, 1)
    assert set(published) == {"raw_line", "status", "parsed", "event"}
    assert rejected["status"] == "error"
    assert "non-finite" in rejected["error"]
