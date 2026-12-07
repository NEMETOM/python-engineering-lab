"""HTTP contract tests for reporting-api (GET /health, GET /post-trade).

Positive: what a well-formed request gets back (status, content type, body,
which arguments reach the feed). Negative: what is rejected, with which status,
and that a rejected request never reaches the database.

The database boundary is the injected PostTradeFeed, replaced through
app.dependency_overrides; everything above it (validation, serialisation,
error mapping) runs for real.
"""

import csv
import io
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError

from reporting_service import config
from reporting_service.api import main
from reporting_service.feed import FEED_COLUMNS

UNAVAILABLE = {"detail": "post-trade feed temporarily unavailable"}


def _trade(**overrides) -> dict:
    trade = {
        "trade_id": "T1",
        "symbol": "AAPL",
        "asset_class": "equity",
        "price": 175.0,
        "price_currency": "USD",
        "quantity": 100,
        "trading_timestamp": datetime(2026, 11, 22, 11, 59, 59, tzinfo=UTC),
        "reporting_timestamp": datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC),
    }
    trade.update(overrides)
    return trade


@pytest.fixture
def feed():
    fake = MagicMock()
    fake.fetch.return_value = [_trade()]
    main.app.dependency_overrides[main._feed] = lambda: fake
    yield fake
    main.app.dependency_overrides.clear()


@pytest.fixture
def client():
    # Server errors come back as a 500 response instead of being re-raised, so
    # tests see what an HTTP client would see.
    return TestClient(main.app, raise_server_exceptions=False)


def _csv_rows(response) -> list[dict]:
    return list(csv.DictReader(io.StringIO(response.text)))


# --------------------------------------------------------------------- positive


class TestHealthPositive:
    def test_health_is_200_json_without_touching_the_feed(self, client, feed):
        response = client.get("/health")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.json() == {"status": "ok"}
        feed.fetch.assert_not_called()


class TestPostTradeJsonPositive:
    def test_explicit_json_format_returns_the_full_envelope(self, client, feed):
        response = client.get("/post-trade?format=json")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        body = response.json()
        assert set(body) == {"count", "next_since", "trades"}
        assert body["trades"] == [
            {
                "trade_id": "T1",
                "symbol": "AAPL",
                "asset_class": "equity",
                "price": 175.0,
                "price_currency": "USD",
                "quantity": 100,
                "trading_timestamp": "2026-11-22T11:59:59Z",
                "reporting_timestamp": "2026-11-22T12:00:00Z",
            }
        ]

    def test_next_since_is_the_last_rows_reporting_timestamp(self, client, feed):
        feed.fetch.return_value = [
            _trade(trade_id="T1"),
            _trade(
                trade_id="T2",
                reporting_timestamp=datetime(2026, 11, 22, 12, 0, 5, tzinfo=UTC),
            ),
        ]

        body = client.get("/post-trade").json()

        assert body["count"] == 2
        assert [t["trade_id"] for t in body["trades"]] == ["T1", "T2"]
        assert body["next_since"] == "2026-11-22T12:00:05Z"

    def test_a_non_utc_timestamp_from_the_database_is_returned_in_utc(
        self, client, feed
    ):
        cet = timezone(timedelta(hours=1))
        feed.fetch.return_value = [
            _trade(reporting_timestamp=datetime(2026, 11, 22, 13, 0, tzinfo=cet))
        ]

        body = client.get("/post-trade").json()

        assert body["trades"][0]["reporting_timestamp"] == "2026-11-22T12:00:00Z"
        assert body["next_since"] == "2026-11-22T12:00:00Z"

    def test_empty_page_returns_the_callers_cursor_normalised_to_utc(
        self, client, feed
    ):
        # %2B is "+": a literal "+" in a URL is decoded as a space.
        feed.fetch.return_value = []

        body = client.get("/post-trade?since=2026-11-22T10:00:00%2B01:00").json()

        assert body == {"count": 0, "next_since": "2026-11-22T09:00:00Z", "trades": []}

    def test_empty_page_without_since_has_no_cursor(self, client, feed):
        feed.fetch.return_value = []

        assert client.get("/post-trade").json() == {
            "count": 0,
            "next_since": None,
            "trades": [],
        }

    def test_missing_trading_timestamp_is_null(self, client, feed):
        feed.fetch.return_value = [_trade(trading_timestamp=None)]

        trade = client.get("/post-trade").json()["trades"][0]

        assert trade["trading_timestamp"] is None


class TestPostTradeParametersPositive:
    def test_all_filters_reach_the_feed_together(self, client, feed):
        response = client.get(
            "/post-trade?symbol=msft&since=2026-11-22T10:00:00Z&limit=25"
        )

        assert response.status_code == 200
        feed.fetch.assert_called_once_with(
            "MSFT", datetime(2026, 11, 22, 10, 0, tzinfo=UTC), 25
        )

    @pytest.mark.parametrize("limit", [1, config.FEED_MAX_LIMIT])
    def test_limit_boundaries_are_accepted(self, client, feed, limit):
        assert client.get(f"/post-trade?limit={limit}").status_code == 200
        assert feed.fetch.call_args.args[2] == limit

    @pytest.mark.parametrize(
        "symbol, passed",
        [
            ("BRK.B", "BRK.B"),
            ("eur-usd", "EUR-USD"),
            ("es_f", "ES_F"),
            ("A", "A"),
            ("A" * 16, "A" * 16),
        ],
    )
    def test_every_allowed_symbol_character_and_length(
        self, client, feed, symbol, passed
    ):
        assert client.get(f"/post-trade?symbol={symbol}").status_code == 200
        assert feed.fetch.call_args.args[0] == passed

    def test_unknown_query_parameters_are_ignored(self, client, feed):
        assert client.get("/post-trade?page=2&foo=bar").status_code == 200
        feed.fetch.assert_called_once_with(None, None, config.FEED_DEFAULT_LIMIT)


class TestPostTradeCsvPositive:
    def test_csv_renders_timestamps_in_utc_and_nulls_as_empty(self, client, feed):
        feed.fetch.return_value = [_trade(trading_timestamp=None)]

        response = client.get("/post-trade?format=csv")

        assert response.status_code == 200
        assert response.headers["content-type"] == "text/csv; charset=utf-8"
        row = _csv_rows(response)[0]
        assert row["trading_timestamp"] == ""
        assert row["reporting_timestamp"] == "2026-11-22T12:00:00Z"

    def test_csv_keeps_row_order_and_count(self, client, feed):
        feed.fetch.return_value = [_trade(trade_id=f"T{i}") for i in range(3)]

        rows = _csv_rows(client.get("/post-trade?format=csv"))

        assert [r["trade_id"] for r in rows] == ["T0", "T1", "T2"]
        assert all(tuple(r) == FEED_COLUMNS for r in rows)


# --------------------------------------------------------------------- negative


class TestRoutingNegative:
    @pytest.mark.parametrize("path", ["/", "/post-trades", "/post-trade/T1", "/trades"])
    def test_unknown_path_is_404(self, client, feed, path):
        response = client.get(path)

        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}
        feed.fetch.assert_not_called()

    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
    @pytest.mark.parametrize("path", ["/post-trade", "/health"])
    def test_write_methods_are_405(self, client, feed, method, path):
        # The feed is read-only: no verb may reach it.
        response = client.request(method.upper(), path)

        assert response.status_code == 405
        feed.fetch.assert_not_called()


class TestPostTradeValidationNegative:
    @pytest.mark.parametrize(
        "query, param",
        [
            ("symbol=", "symbol"),  # empty
            ("symbol=%C3%84APL", "symbol"),  # non-ASCII
            ("symbol=AA%2FPL", "symbol"),  # slash
            ("symbol=AA%25PL", "symbol"),  # SQL LIKE wildcard
            ("limit=-1", "limit"),
            ("limit=1.5", "limit"),
            ("limit=abc", "limit"),
            ("limit=", "limit"),
            ("format=JSON", "format"),  # case-sensitive
            ("format=", "format"),
            ("since=2026-13-01T00:00:00Z", "since"),  # month 13
            ("since=2026-11-22T10:00:00%2001:00", "since"),  # "+" lost in the URL
            ("since=", "since"),
        ],
    )
    def test_invalid_parameter_is_a_422_naming_that_parameter(
        self, client, feed, query, param
    ):
        response = client.get(f"/post-trade?{query}")

        assert response.status_code == 422
        errors = response.json()["detail"]
        assert [e["loc"] for e in errors] == [["query", param]]
        feed.fetch.assert_not_called()

    def test_every_invalid_parameter_is_reported_at_once(self, client, feed):
        response = client.get("/post-trade?symbol=&limit=0&format=xml")

        assert response.status_code == 422
        locs = sorted(e["loc"][1] for e in response.json()["detail"])
        assert locs == ["format", "limit", "symbol"]
        feed.fetch.assert_not_called()

    def test_limit_above_the_maximum_names_the_maximum(self, client, feed):
        response = client.get(f"/post-trade?limit={config.FEED_MAX_LIMIT + 1}")

        assert response.status_code == 422
        assert response.json()["detail"][0]["ctx"] == {"le": config.FEED_MAX_LIMIT}


class TestPostTradeUnavailableNegative:
    @pytest.mark.parametrize(
        "error",
        [
            OperationalError("SELECT", {}, Exception("connection refused")),
            # What a lost GRANT on the public view looks like.
            ProgrammingError("SELECT", {}, Exception("permission denied")),
            DBAPIError("SELECT", {}, Exception("statement timeout")),
        ],
        ids=["connection", "permission", "timeout"],
    )
    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_database_errors_are_a_generic_503_in_every_format(
        self, client, feed, error, fmt
    ):
        feed.fetch.side_effect = error

        response = client.get(f"/post-trade?format={fmt}")

        assert response.status_code == 503
        assert response.json() == UNAVAILABLE

    def test_unconfigured_feed_is_a_generic_503(self, client):
        main.get_feed.cache_clear()
        try:
            original = config.FEED_DATABASE_URL
            config.FEED_DATABASE_URL = None
            response = client.get("/post-trade")
        finally:
            config.FEED_DATABASE_URL = original
            main.get_feed.cache_clear()

        assert response.status_code == 503
        assert response.json() == UNAVAILABLE
        assert "PUBLIC_FEED_DATABASE_URL" not in response.text

    def test_a_code_bug_is_a_500_not_a_503(self, client, feed):
        # 503 tells clients to retry; a bug would then be retried forever.
        feed.fetch.side_effect = KeyError("reporting_timestamp")

        assert client.get("/post-trade").status_code == 500


class TestKnownBugs:
    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG: a non-finite price in the view makes JSON serialisation fail "
            "(500) while CSV serves 'inf'. Every page containing the row fails, "
            "so a polling client can never move its cursor past it."
        ),
    )
    @pytest.mark.parametrize("price", [float("inf"), float("nan")])
    def test_a_non_finite_price_does_not_break_the_json_feed(self, client, feed, price):
        feed.fetch.return_value = [_trade(price=price), _trade(trade_id="T2")]

        assert client.get("/post-trade").status_code == 200
