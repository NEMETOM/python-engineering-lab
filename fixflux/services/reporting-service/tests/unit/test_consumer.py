from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from kafka.errors import KafkaTimeoutError
from sqlalchemy.exc import IntegrityError, OperationalError

from reporting_service import consumer
from reporting_service.consumer import handle, save_with_retry
from reporting_service.enricher import ReportEnricher

NOW = datetime(2026, 10, 25, 12, 0, 0, tzinfo=UTC)


def _make_payload(**overrides):
    defaults = {
        "trade_id": "T1",
        "symbol": "EURUSD",
        "buy_order_id": "B1",
        "sell_order_id": "S1",
        "price": 1.085,
        "quantity": 1000,
        "buy_client_id": "B",
        "sell_client_id": "S",
        "timestamp": "2026-10-25T11:59:59+00:00",
    }
    return {**defaults, **overrides}


def _make_enricher():
    data = {
        "instruments": {
            "EURUSD": {"mifid_in_scope": False, "currency": "USD"},
        }
    }
    return ReportEnricher(data, clock=lambda: NOW)


def _db_down():
    return OperationalError("INSERT", {}, Exception("connection refused"))


class TestHandle:
    def test_valid_trade_is_enriched_and_saved(self):
        repo = MagicMock()
        repo.save.return_value = True
        handle(_make_payload(), _make_enricher(), repo)
        report = repo.save.call_args.args[0]
        assert report.trade_id == "T1"
        assert report.status == "NOT_REPORTABLE"
        assert report.publication_latency_ms == 1000

    def test_outcome_counter_uses_status_or_duplicate(self):
        repo = MagicMock()
        with patch.object(consumer, "regulatory_reports") as counter:
            repo.save.return_value = True
            handle(_make_payload(), _make_enricher(), repo)
            repo.save.return_value = False
            handle(_make_payload(), _make_enricher(), repo)
        labels = [c.kwargs["status"] for c in counter.labels.call_args_list]
        assert labels == ["NOT_REPORTABLE", "DUPLICATE"]

    def test_latency_observed_only_for_newly_inserted_reports(self):
        repo = MagicMock()
        with patch.object(consumer, "regulatory_report_latency_seconds") as hist:
            repo.save.return_value = False
            handle(_make_payload(), _make_enricher(), repo)
            hist.observe.assert_not_called()
            repo.save.return_value = True
            handle(_make_payload(), _make_enricher(), repo)
            hist.observe.assert_called_once_with(1.0)

    def test_malformed_payload_is_logged_and_skipped(self):
        repo = MagicMock()
        payload = _make_payload()
        del payload["price"]
        handle(payload, _make_enricher(), repo)  # must not raise
        repo.save.assert_not_called()

    def test_non_connection_db_error_is_skipped_not_retried(self):
        repo = MagicMock()
        repo.save.side_effect = ValueError("bad data")
        sleep = MagicMock()
        handle(_make_payload(), _make_enricher(), repo, sleep=sleep)
        repo.save.assert_called_once()
        sleep.assert_not_called()


class TestSaveWithRetry:
    def test_retries_until_database_comes_back(self):
        repo = MagicMock()
        repo.save.side_effect = [_db_down(), _db_down(), True]
        sleep = MagicMock()
        assert save_with_retry(repo, MagicMock(), sleep=sleep) is True
        assert [c.args[0] for c in sleep.call_args_list] == [1.0, 2.0]

    def test_backoff_is_capped(self):
        repo = MagicMock()
        repo.save.side_effect = [_db_down()] * 6 + [True]
        sleep = MagicMock()
        save_with_retry(repo, MagicMock(), sleep=sleep, max_backoff=5)
        assert [c.args[0] for c in sleep.call_args_list] == [1, 2, 4, 5, 5, 5]


class TestRun:
    @pytest.fixture(autouse=True)
    def restricted_view(self):
        # run() also sets up the regulator's restricted view and migrates the
        # table; keep both off the DB.
        with (
            patch.object(consumer, "widen_integer_columns", return_value=[]),
            patch.object(consumer, "ensure_restricted_view", return_value=False) as m,
        ):
            yield m

    def test_restricted_view_is_ensured_with_the_regulator_password(
        self, restricted_view
    ):
        with (
            patch.object(consumer, "start_http_server"),
            patch.object(consumer, "create_consumer", return_value=[]),
            patch.object(consumer, "ReportRepository"),
            patch.object(consumer, "ensure_public_view", return_value=[]),
            patch.object(consumer.config, "REGULATOR_READER_PASSWORD", "r-pw"),
        ):
            consumer.run()
        restricted_view.assert_called_once()
        assert restricted_view.call_args.args[1] == "r-pw"

    @pytest.mark.parametrize(
        "role_ready, level, text",
        [
            (True, "info", "grafana_regulator role ready"),
            (False, "warning", "no password set for grafana_regulator"),
        ],
    )
    def test_startup_log_says_whether_the_regulator_role_exists(
        self, restricted_view, role_ready, level, text
    ):
        # Operators confirm the regulator dashboard's DB access from this line.
        restricted_view.return_value = role_ready
        with (
            patch.object(consumer, "start_http_server"),
            patch.object(consumer, "create_consumer", return_value=[]),
            patch.object(consumer, "ReportRepository"),
            patch.object(consumer, "ensure_public_view", return_value=[]),
            patch.object(consumer, "logger") as logger,
        ):
            consumer.run()
        logged = [c.args[0] for c in getattr(logger, level).call_args_list]
        assert any(text in line for line in logged), logged

    def test_wires_consumer_to_handler(self):
        msg = MagicMock(value=_make_payload())
        with (
            patch.object(consumer, "start_http_server") as metrics,
            patch.object(consumer, "create_consumer", return_value=[msg]) as create,
            patch.object(consumer, "ReportRepository") as repo_cls,
            patch.object(consumer, "handle") as handler,
            patch.object(
                consumer, "ensure_public_view", return_value=["grafana_reader"]
            ),
        ):
            consumer.run()
        metrics.assert_called_once_with(8012)
        create.assert_called_once_with("trades", "reporting-service")
        handler.assert_called_once()
        assert handler.call_args.args[0] == msg.value
        assert handler.call_args.args[2] is repo_cls.return_value

    def test_every_outcome_series_exists_at_zero_before_the_first_report(self):
        # increase() can't see a series that first appears already at 1, so the
        # Grafana dashboard would miss the first report of each outcome.
        from prometheus_client import REGISTRY

        with (
            patch.object(consumer, "start_http_server"),
            patch.object(consumer, "create_consumer", return_value=[]),
            patch.object(consumer, "ReportRepository"),
            patch.object(consumer, "ensure_public_view", return_value=[]),
        ):
            consumer.run()
        for outcome in consumer.OUTCOMES:
            value = REGISTRY.get_sample_value(
                "regulatory_reports_total", {"status": outcome}
            )
            assert value is not None, f"{outcome} series not exported"

    def test_public_view_is_ensured_with_each_configured_reader_password(self):
        with (
            patch.object(consumer, "start_http_server"),
            patch.object(consumer, "create_consumer", return_value=[]),
            patch.object(consumer, "ReportRepository"),
            patch.object(consumer.config, "GRAFANA_READER_PASSWORD", "g-pw"),
            patch.object(consumer.config, "FEED_READER_PASSWORD", "f-pw"),
            patch.object(consumer, "ensure_public_view", return_value=[]) as ensure,
        ):
            consumer.run()
        assert ensure.call_args.args[1] == {
            "grafana_reader": "g-pw",
            "public_feed_reader": "f-pw",
        }


class TestHandleFailures:
    # Regression: extract_ctx(value) ran before any guard, so valid JSON
    # that isn't an object raised AttributeError out of run() and stopped
    # regulatory reporting for every later trade.
    @pytest.mark.parametrize(
        "value", [None, ["T1"], "T1"], ids=["null", "list", "string"]
    )
    def test_non_object_message_is_skipped_not_fatal(self, value):
        repo = MagicMock()

        handle(value, _make_enricher(), repo)  # must not raise

        repo.save.assert_not_called()

    @pytest.mark.parametrize(
        "price", [float("inf"), float("nan"), 0.0], ids=["inf", "nan", "zero"]
    )
    def test_non_finite_or_zero_price_is_never_stored(self, price):
        # An inf price stored as REPORTABLE broke the public feed's JSON (500).
        repo = MagicMock()

        handle(_make_payload(price=price), _make_enricher(), repo)

        repo.save.assert_not_called()

    def test_invalid_reference_data_still_stores_an_incomplete_report(self):
        # End to end through handle(): the record is written, not dropped.
        enricher = ReportEnricher(
            {
                "participants": {"B": {"lei": "BADLEI", "trading_capacity": "DEAL"}},
                "instruments": {
                    "EURUSD": {
                        "mifid_in_scope": True,
                        "currency": "USD",
                        "cfi_code": "IFXXXP",
                    }
                },
            },
            clock=lambda: NOW,
        )
        repo = MagicMock()
        repo.save.return_value = True

        handle(_make_payload(), enricher, repo)

        report = repo.save.call_args[0][0]
        assert report.status == "INCOMPLETE"
        assert "invalid LEI for buyer B: 'BADLEI'" in report.status_reason


class TestSaveWithRetryFailures:
    @pytest.mark.parametrize(
        "error",
        [
            IntegrityError("INSERT", {}, Exception("null value in column")),
            ValueError("bad data"),
        ],
        ids=["integrity", "value"],
    )
    def test_non_connection_error_propagates_without_retry(self, error):
        # Retrying can't fix a data problem; it must reach the caller at once,
        # not loop forever behind a "database unavailable" warning.
        repo = MagicMock()
        repo.save.side_effect = error
        sleep = MagicMock()

        with pytest.raises(type(error)):
            save_with_retry(repo, MagicMock(), sleep=sleep)

        repo.save.assert_called_once()
        sleep.assert_not_called()

    def test_connection_error_is_retried_not_raised(self):
        repo = MagicMock()
        repo.save.side_effect = [_db_down(), True]

        assert save_with_retry(repo, MagicMock(), sleep=MagicMock()) is True


class TestRunStartupFailures:
    @pytest.fixture(autouse=True)
    def no_metrics_server(self):
        with (
            patch.object(consumer, "start_http_server"),
            patch.object(consumer, "widen_integer_columns", return_value=[]),
        ):
            yield

    def test_failed_migration_fails_fast(self):
        with (
            patch.object(consumer, "widen_integer_columns", side_effect=_db_down()),
            patch.object(consumer, "ensure_public_view") as ensure,
            patch.object(consumer, "create_consumer") as create_consumer,
            pytest.raises(OperationalError, match="connection refused"),
        ):
            consumer.run()

        ensure.assert_not_called()
        create_consumer.assert_not_called()

    def test_migration_runs_after_create_all_and_before_the_views(self):
        # Widening drops the views; they must be recreated afterwards.
        calls = MagicMock()
        with (
            patch.object(consumer.Base.metadata, "create_all", calls.create_all),
            patch.object(consumer, "widen_integer_columns", calls.widen),
            patch.object(consumer, "ensure_public_view", calls.public),
            patch.object(consumer, "ensure_restricted_view", calls.restricted),
            patch.object(consumer, "ReportRepository"),
            patch.object(consumer, "create_consumer", return_value=[]),
        ):
            calls.widen.return_value = ["quantity"]
            calls.public.return_value = []
            calls.restricted.return_value = False
            consumer.run()

        assert [c[0] for c in calls.mock_calls] == [
            "create_all",
            "widen",
            "public",
            "restricted",
        ]

    def test_database_down_at_startup_fails_fast(self):
        # Views and reader roles can't be set up: refuse to start rather than
        # consume trades that can't be stored.
        with (
            patch.object(consumer, "ensure_public_view", side_effect=_db_down()),
            patch.object(consumer, "create_consumer") as create_consumer,
            pytest.raises(OperationalError, match="connection refused"),
        ):
            consumer.run()

        create_consumer.assert_not_called()

    def test_missing_reference_data_fails_fast(self):
        with (
            patch.object(consumer, "ensure_public_view", return_value=[]),
            patch.object(consumer, "ensure_restricted_view", return_value=False),
            patch.object(
                consumer.config,
                "load_reference_data",
                side_effect=FileNotFoundError("reference_data.yaml"),
            ),
            patch.object(consumer, "create_consumer") as create_consumer,
            pytest.raises(FileNotFoundError, match="reference_data.yaml"),
        ):
            consumer.run()

        create_consumer.assert_not_called()

    def test_unreachable_broker_fails_startup(self):
        with (
            patch.object(consumer, "ensure_public_view", return_value=[]),
            patch.object(consumer, "ensure_restricted_view", return_value=False),
            patch.object(consumer, "ReportRepository"),
            patch.object(
                consumer,
                "create_consumer",
                side_effect=KafkaTimeoutError("Unable to bootstrap from redpanda:9092"),
            ),
            pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"),
        ):
            consumer.run()


def _failed_count():
    from prometheus_client import REGISTRY

    return (
        REGISTRY.get_sample_value("regulatory_reports_total", {"status": "FAILED"})
        or 0.0
    )


class TestFailedOutcome:
    # A trade with no stored report used to leave only a log line. It is now
    # counted, so the RegulatoryReportFailed alert can fire.
    @pytest.mark.parametrize(
        "value",
        [None, _make_payload(price=float("inf")), _make_payload(trade_id=None)],
        ids=["non-object", "inf-price", "null-trade-id"],
    )
    def test_dropped_trade_is_counted_as_failed(self, value):
        before = _failed_count()

        handle(value, _make_enricher(), MagicMock())

        assert _failed_count() == before + 1

    def test_unrecoverable_db_error_is_counted_as_failed(self):
        repo = MagicMock()
        repo.save.side_effect = IntegrityError("INSERT", {}, Exception("numeric"))
        before = _failed_count()

        handle(_make_payload(), _make_enricher(), repo, sleep=MagicMock())

        assert _failed_count() == before + 1

    def test_stored_report_is_not_counted_as_failed(self):
        repo = MagicMock()
        repo.save.return_value = True
        before = _failed_count()

        handle(_make_payload(), _make_enricher(), repo)

        assert _failed_count() == before


def test_failed_is_exported_at_zero_from_startup():
    # RegulatoryReportFailed uses increase(); a series that first appears
    # already at 1 is invisible to it, so the first loss would never alert.
    assert "FAILED" in consumer.OUTCOMES
