import pytest
from pydantic import ValidationError

from market_data_api.schemas import MarketDataEvent


def _make_event(**overrides):
    fields = {
        "symbol": "AAPL",
        "best_bid": 175.0,
        "best_ask": 175.5,
        "mid_price": 175.25,
        "last_trade_price": 175.0,
        "timestamp": "2026-01-01T00:00:00Z",
    }
    fields.update(overrides)
    return fields


def _failed_fields(exc_info) -> list[tuple]:
    return [error["loc"] for error in exc_info.value.errors()]


class TestRequiredFields:
    @pytest.mark.parametrize(
        "field",
        [
            "symbol",
            "best_bid",
            "best_ask",
            "mid_price",
            "last_trade_price",
            "timestamp",
        ],
    )
    def test_missing_field_is_rejected(self, field):
        fields = _make_event()
        del fields[field]

        with pytest.raises(ValidationError) as exc_info:
            MarketDataEvent(**fields)

        assert _failed_fields(exc_info) == [(field,)]

    @pytest.mark.parametrize(
        "field", ["best_bid", "best_ask", "mid_price", "last_trade_price"]
    )
    def test_null_price_is_accepted_for_a_one_sided_book(self, field):
        # Nullable is not the same as optional: market-data-service sends
        # null for an empty side, but must still send the key (see above).
        event = MarketDataEvent(**_make_event(**{field: None}))

        assert getattr(event, field) is None


class TestInvalidValues:
    @pytest.mark.parametrize(
        "field, bad_value",
        [
            ("best_bid", "abc"),
            ("best_ask", "n/a"),
            ("last_trade_price", [175.0]),
            ("timestamp", "yesterday"),
            ("symbol", 123),
        ],
    )
    def test_wrongly_typed_value_is_rejected(self, field, bad_value):
        with pytest.raises(ValidationError) as exc_info:
            MarketDataEvent(**_make_event(**{field: bad_value}))

        assert _failed_fields(exc_info) == [(field,)]

    def test_every_bad_field_is_reported_not_just_the_first(self):
        with pytest.raises(ValidationError) as exc_info:
            MarketDataEvent(**_make_event(best_bid="abc", timestamp="yesterday"))

        assert sorted(_failed_fields(exc_info)) == [("best_bid",), ("timestamp",)]
