"""The REST contract tooling itself: openapi_snapshot.classify_openapi and
shared.testing.openapi_contract must catch what they exist to catch."""

import pytest
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel
from shared.testing.openapi_contract import (
    ResponseContractError,
    check_response,
    find_operation,
    untyped_json_responses,
    validate_responses_against_openapi,
)

from openapi_snapshot import classify_openapi, normalize_openapi

# --------------------------------------------------------------- classify


class Trade(BaseModel):
    trade_id: str
    price: float


class TradeWithQty(Trade):
    quantity: int


class TradeNullablePrice(BaseModel):
    trade_id: str
    price: float | None


class TradeIdOnly(BaseModel):
    trade_id: str


def _api(model=Trade, *, extra_op=False, required_param=False, csv=False):
    app = FastAPI()
    responses = {200: {"content": {"text/csv": {}}}} if csv else {}

    if required_param:

        @app.get("/trades", response_model=list[model], responses=responses)
        def trades(symbol: str = Query(...)):
            return []

    else:

        @app.get("/trades", response_model=list[model], responses=responses)
        def trades():
            return []

    if extra_op:

        @app.get("/health")
        def health() -> dict:
            return {}

    return normalize_openapi(app.openapi())


def _labels(old, new):
    return sorted({label for label, _ in classify_openapi(old, new)})


@pytest.mark.parametrize(
    "old, new, expected",
    [
        (_api(), _api(), []),
        (_api(TradeWithQty), _api(), ["BREAKING"]),  # response field removed
        (_api(), _api(TradeWithQty), ["COMPATIBLE"]),  # response field added
        (_api(), _api(TradeNullablePrice), ["BREAKING"]),  # may now be null
        (_api(extra_op=True), _api(), ["BREAKING"]),  # operation removed
        (_api(), _api(extra_op=True), ["COMPATIBLE"]),  # operation added
        (_api(), _api(required_param=True), ["BREAKING", "REVIEW"]),  # +422
        (_api(csv=True), _api(), ["BREAKING"]),  # content type removed
    ],
    ids=[
        "unchanged",
        "field-removed",
        "field-added",
        "became-nullable",
        "operation-removed",
        "operation-added",
        "required-param-added",
        "content-type-removed",
    ],
)
def test_classify_openapi_labels_each_kind_of_change(old, new, expected):
    assert _labels(old, new) == expected


def test_classify_names_the_removed_field():
    changes = classify_openapi(_api(TradeWithQty), _api())

    assert (
        "BREAKING",
        "GET /trades 200 application/json[].quantity: field removed",
    ) in changes


def test_documentation_changes_are_not_contract_changes():
    app = FastAPI(title="Renamed", description="New docs")

    @app.get("/trades", response_model=list[Trade], summary="Reworded")
    def trades():
        return []

    assert normalize_openapi(app.openapi()) == _api()


# --------------------------------------------------------------- check_response


def _app():
    app = FastAPI()

    @app.get(
        "/trades/{trade_id}",
        response_model=Trade,
        responses={404: {"model": TradeIdOnly}},
    )
    def get_trade(trade_id: str):
        if trade_id == "missing":
            raise HTTPException(404, "trade not found")  # body is {"detail": ...}
        if trade_id == "teapot":
            return JSONResponse({"detail": "short and stout"}, status_code=418)
        if trade_id == "text":
            return PlainTextResponse("T1,1.0")
        return {"trade_id": trade_id, "price": 1.0}

    @app.get("/trades/latest", response_model=Trade)
    def latest():
        return {"trade_id": "L", "price": 2.0}

    @app.get("/untyped")
    def untyped():
        return {}

    return app


SPEC = _app().openapi()


def test_a_conforming_response_has_no_problems():
    body = b'{"trade_id": "T1", "price": 1.0}'

    assert (
        check_response(SPEC, "GET", "/trades/T1", 200, "application/json", body) == []
    )


def test_a_body_that_breaks_the_schema_is_reported():
    problems = check_response(
        SPEC, "GET", "/trades/T1", 200, "application/json", b'{"trade_id": "T1"}'
    )

    assert problems == [
        "GET /trades/{trade_id} -> 200: $: 'price' is a required property"
    ]


def test_an_undocumented_status_is_reported():
    problems = check_response(SPEC, "GET", "/trades/T1", 418, "application/json", b"{}")

    assert problems[0].startswith(
        "GET /trades/{trade_id} -> 418: status not documented"
    )


def test_an_undocumented_content_type_is_reported():
    problems = check_response(SPEC, "GET", "/trades/T1", 200, "text/plain", b"T1")

    assert "content type 'text/plain' not documented" in problems[0]


def test_unknown_paths_and_500s_are_not_contracts():
    assert check_response(SPEC, "GET", "/metrics", 200, "text/plain", b"x") == []
    assert check_response(SPEC, "GET", "/trades/T1", 500, "text/plain", b"boom") == []


def test_a_literal_path_wins_over_a_template():
    template, _ = find_operation(SPEC, "GET", "/trades/latest")

    assert template == "/trades/latest"


def test_an_untyped_json_response_is_listed():
    assert untyped_json_responses(SPEC) == ["GET /untyped -> 200"]


# --------------------------------------------------------------- hook


def test_the_hook_fails_a_test_on_a_mismatching_response():
    client = TestClient(_app())

    with validate_responses_against_openapi():
        assert client.get("/trades/T1").status_code == 200
        # The documented 404 model is TradeIdOnly; HTTPException sends detail.
        with pytest.raises(ResponseContractError, match="'trade_id' is a required"):
            client.get("/trades/missing")
        with pytest.raises(ResponseContractError, match="status not documented"):
            client.get("/trades/teapot")
        with pytest.raises(ResponseContractError, match="not documented"):
            client.get("/trades/text")


def test_the_hook_is_removed_afterwards():
    with validate_responses_against_openapi():
        pass

    assert TestClient(_app()).get("/trades/teapot").status_code == 418
