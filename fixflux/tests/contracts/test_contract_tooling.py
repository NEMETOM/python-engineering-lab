"""The checks themselves: each must catch what it exists to catch."""

from datetime import datetime
from typing import Literal

import pytest
from pydantic import BaseModel, Field

from contract_check import check_message
from contract_registry import Consumer
from schema_snapshot import classify, normalize

# --------------------------------------------------------------- normalize


class _Trade(BaseModel):
    """Docs are not contract."""

    symbol: str
    price: float = Field(gt=0, allow_inf_nan=False)
    side: Literal["BUY", "SELL"] = "BUY"


def test_normalize_keeps_constraints_json_schema_does_not_express():
    fields = normalize(_Trade)["fields"]

    assert fields["price"]["x-allow-inf-nan"] is False
    assert fields["price"]["exclusiveMinimum"] == 0
    assert fields["side"]["enum"] == ["BUY", "SELL"]


def test_normalize_ignores_titles_and_docstrings():
    class Reworded(BaseModel):
        """Completely different docs."""

        symbol: str = Field(title="Ticker", description="anything")
        price: float = Field(gt=0, allow_inf_nan=False)
        side: Literal["BUY", "SELL"] = "BUY"

    assert normalize(Reworded) == normalize(_Trade)


def test_normalize_refuses_nested_models_it_cannot_snapshot_faithfully():
    class Outer(BaseModel):
        trade: _Trade

    with pytest.raises(ValueError, match="nests other models"):
        normalize(Outer)


# --------------------------------------------------------------- classify


def _labels(old, new):
    return [label for label, _ in classify(normalize(old), normalize(new))]


class _Base(BaseModel):
    symbol: str
    price: float


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"symbol": (str, ...)}, ["BREAKING"]),  # price removed
        (
            {"symbol": (str, ...), "price": (float, ...), "qty": (int, ...)},
            ["BREAKING"],
        ),
        (
            {"symbol": (str, ...), "price": (float, ...), "qty": (int | None, None)},
            ["COMPATIBLE"],
        ),
        # Optional now, but the new default silently fills a missing price.
        ({"symbol": (str, ...), "price": (float, 0.0)}, ["COMPATIBLE", "REVIEW"]),
        ({"symbol": (str, ...), "price": (str, ...)}, ["BREAKING"]),  # type
        ({"symbol": (str, ...), "price": (float, Field(gt=0))}, ["REVIEW"]),
        ({"symbol": (str, ...), "price": (float, ...)}, []),
    ],
    ids=[
        "field-removed",
        "required-added",
        "optional-added",
        "made-optional",
        "type-changed",
        "constraint-added",
        "unchanged",
    ],
)
def test_classify_labels_each_kind_of_change(fields, expected):
    from pydantic import create_model

    assert _labels(_Base, create_model("_Base", **fields)) == expected


def test_classify_flags_a_newly_required_field_as_breaking():
    class Optional_(BaseModel):
        symbol: str
        price: float | None = None

    class Required(BaseModel):
        symbol: str
        price: float | None

    assert "BREAKING" in _labels(Optional_, Required)


# --------------------------------------------------------------- check_message


class _Consumed(BaseModel):
    symbol: str
    quantity: int
    client_id: str = "UNKNOWN"
    timestamp: datetime


_CONSUMER = Consumer("test", model=f"{__name__}:_Consumed")
_GOOD = {
    "symbol": "AAPL",
    "quantity": 10,
    "client_id": "C1",
    "timestamp": "2026-12-17T10:00:00+00:00",
}


def test_a_complete_matching_payload_has_no_problems():
    assert check_message(_CONSUMER, {**_GOOD, "traceparent": "extra is fine"}) == []


def test_a_field_filled_by_a_default_is_a_problem():
    # The silent failure: no error, but every order is attributed to UNKNOWN.
    payload = {k: v for k, v in _GOOD.items() if k != "client_id"}

    assert check_message(_CONSUMER, payload) == [
        "missing key 'client_id' (consumer would use a default or None)"
    ]


def test_a_rejected_payload_is_a_problem():
    problems = check_message(_CONSUMER, {**_GOOD, "quantity": "ten"})

    assert len(problems) == 1
    assert problems[0].startswith("_Consumed rejects it")


def test_a_lax_coercion_is_a_problem():
    # "10" is accepted and becomes 10: producer and consumer disagree on type.
    problems = check_message(_CONSUMER, {**_GOOD, "quantity": "10"})

    assert problems == ["'quantity' changes when parsed: sent '10', consumer sees 10"]


class _Priced(BaseModel):
    price: float


def test_a_whole_number_float_sent_as_int_is_not_a_problem():
    consumer = Consumer("test", model=f"{__name__}:_Priced")

    assert check_message(consumer, {"price": 100}) == []


def test_a_dict_reader_missing_a_key_is_a_problem():
    reader = Consumer("reader", reads=("symbol", "price"))

    assert check_message(reader, {"symbol": "AAPL"}) == [
        "missing key 'price' (consumer would use a default or None)"
    ]


def test_a_failing_parse_function_is_a_problem():
    def parse(payload):
        raise KeyError("best_bid")

    problems = check_message(Consumer("reader", parse=parse), {})

    assert problems == ["parse function fails: KeyError('best_bid')"]
