from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from kafka.errors import KafkaTimeoutError
from sqlalchemy.exc import IntegrityError, OperationalError

import trade_store.consumer  # noqa: F401  # ensure module is in sys.modules before @patch decorators fire


def _msg_value(**overrides):
    defaults = {
        "trade_id": "T001",
        "symbol": "AAPL",
        "buy_order_id": "B001",
        "sell_order_id": "S001",
        "price": 150.0,
        "quantity": 10,
        "timestamp": datetime.now(tz=UTC).isoformat(),
    }
    return {**defaults, **overrides}


def _make_msg(**overrides):
    msg = MagicMock()
    msg.value = _msg_value(**overrides)
    return msg


class TestConsumerSubscription:
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_subscribes_to_trades_topic_with_correct_group(
        self, mock_create, _mock_repo
    ):
        mock_create.return_value = iter([])
        from trade_store.consumer import run

        run()
        mock_create.assert_called_once_with("trades", "trade-store")


class TestConsumerProcessing:
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_valid_message_is_saved(self, mock_create, mock_repo_cls):
        mock_repo = MagicMock()
        mock_repo_cls.return_value = mock_repo
        mock_create.return_value = iter([_make_msg()])
        from trade_store.consumer import run

        run()
        mock_repo.save.assert_called_once()

    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_multiple_messages_each_saved(self, mock_create, mock_repo_cls):
        mock_repo = MagicMock()
        mock_repo_cls.return_value = mock_repo
        mock_create.return_value = iter([_make_msg() for _ in range(3)])
        from trade_store.consumer import run

        run()
        assert mock_repo.save.call_count == 3

    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_no_messages_does_not_save(self, mock_create, mock_repo_cls):
        mock_repo = MagicMock()
        mock_repo_cls.return_value = mock_repo
        mock_create.return_value = iter([])
        from trade_store.consumer import run

        run()
        mock_repo.save.assert_not_called()


class TestConsumerErrorHandling:
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_bad_data_does_not_crash(self, mock_create, mock_repo_cls):
        mock_repo = MagicMock()
        mock_repo_cls.return_value = mock_repo
        bad_msg = MagicMock()
        bad_msg.value = {"not": "a trade"}
        mock_create.return_value = iter([bad_msg])
        from trade_store.consumer import run

        run()  # must not raise

    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_repo_failure_does_not_crash(self, mock_create, mock_repo_cls):
        mock_repo = MagicMock()
        mock_repo.save.side_effect = Exception("DB down")
        mock_repo_cls.return_value = mock_repo
        mock_create.return_value = iter([_make_msg()])
        from trade_store.consumer import run

        run()  # must not raise

    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_bad_message_does_not_block_next(self, mock_create, mock_repo_cls):
        mock_repo = MagicMock()
        mock_repo_cls.return_value = mock_repo
        bad_msg = MagicMock()
        bad_msg.value = {"garbage": True}
        good_msg = _make_msg()
        mock_create.return_value = iter([bad_msg, good_msg])
        from trade_store.consumer import run

        run()
        mock_repo.save.assert_called_once()


class TestConsumerMetrics:
    @patch("trade_store.consumer.trades_stored")
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_successful_save_increments_counter_with_symbol(
        self, mock_create, _mock_repo_cls, mock_counter
    ):
        mock_create.return_value = iter([_make_msg(symbol="EURUSD")])
        from trade_store.consumer import run

        run()
        mock_counter.labels.assert_called_once_with(symbol="EURUSD")
        mock_counter.labels.return_value.inc.assert_called_once()

    @patch("trade_store.consumer.trades_stored")
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_repo_failure_does_not_increment_counter(
        self, mock_create, mock_repo_cls, mock_counter
    ):
        mock_repo = MagicMock()
        mock_repo.save.side_effect = Exception("DB down")
        mock_repo_cls.return_value = mock_repo
        mock_create.return_value = iter([_make_msg()])
        from trade_store.consumer import run

        run()
        mock_counter.labels.return_value.inc.assert_not_called()

    @patch("trade_store.consumer.trades_stored")
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_each_message_increments_counter_once(
        self, mock_create, _mock_repo_cls, mock_counter
    ):
        mock_create.return_value = iter([_make_msg() for _ in range(3)])
        from trade_store.consumer import run

        run()
        assert mock_counter.labels.return_value.inc.call_count == 3


def _db_down():
    return OperationalError("INSERT", {}, Exception("connection refused"))


def _msg(value):
    m = MagicMock()
    m.value = value
    return m


class TestConsumerFailures:
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_unreachable_broker_fails_startup(self, mock_create, mock_repo_cls):
        mock_create.side_effect = KafkaTimeoutError(
            "Unable to bootstrap from redpanda:9092"
        )
        from trade_store.consumer import run

        with pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"):
            run()

        mock_repo_cls.assert_not_called()

    # Regression: extract_ctx ran on any value, so valid JSON that isn't an
    # object raised AttributeError out of run() and stopped trade storage.
    @pytest.mark.parametrize(
        "value", [None, ["T1"], "T1"], ids=["null", "list", "string"]
    )
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_non_object_message_is_skipped_not_fatal(
        self, mock_create, mock_repo_cls, value
    ):
        mock_create.return_value = iter([_msg(value), _make_msg()])
        from trade_store.consumer import run

        run()

        mock_repo_cls.return_value.save.assert_called_once()

    @pytest.mark.parametrize(
        "bad_fields",
        [{"price": float("inf")}, {"price": 0.0}, {"quantity": -1}],
        ids=["inf-price", "zero-price", "negative-qty"],
    )
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_invalid_trade_is_never_stored(
        self, mock_create, mock_repo_cls, bad_fields
    ):
        # An inf price used to be stored and then broke GET /trades (500).
        mock_create.return_value = iter([_make_msg(**bad_fields)])
        from trade_store.consumer import run

        run()

        mock_repo_cls.return_value.save.assert_not_called()

    # Regression: with Postgres down the trade was logged and skipped, and the
    # auto-committed offset meant it was never read again - lost.
    @patch("trade_store.consumer.time.sleep")
    @patch("trade_store.consumer.trades_stored")
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_database_outage_is_retried_until_the_trade_is_stored(
        self, mock_create, mock_repo_cls, mock_metric, mock_sleep
    ):
        mock_create.return_value = iter([_make_msg()])
        mock_repo_cls.return_value.save.side_effect = [_db_down(), _db_down(), True]
        from trade_store.consumer import run

        run()

        assert mock_repo_cls.return_value.save.call_count == 3
        assert [c.args[0] for c in mock_sleep.call_args_list] == [1.0, 2.0]
        mock_metric.labels.return_value.inc.assert_called_once()

    @patch("trade_store.consumer.trades_stored")
    @patch("trade_store.consumer.TradeRepository")
    @patch("trade_store.consumer.create_consumer")
    def test_redelivered_trade_is_not_counted_again(
        self, mock_create, mock_repo_cls, mock_metric
    ):
        mock_create.return_value = iter([_make_msg()])
        mock_repo_cls.return_value.save.return_value = False  # already stored
        from trade_store.consumer import run

        run()

        mock_metric.labels.assert_not_called()


class TestSaveWithRetry:
    def test_backoff_doubles_and_is_capped(self):
        from trade_store.consumer import save_with_retry

        repo = MagicMock()
        repo.save.side_effect = [_db_down()] * 6 + [True]
        sleep = MagicMock()

        assert save_with_retry(repo, MagicMock(), sleep=sleep, max_backoff=5) is True
        assert [c.args[0] for c in sleep.call_args_list] == [1, 2, 4, 5, 5, 5]

    @pytest.mark.parametrize(
        "error",
        [IntegrityError("INSERT", {}, Exception("check")), ValueError("bad data")],
        ids=["integrity", "value"],
    )
    def test_non_connection_error_propagates_without_retry(self, error):
        # Retrying can't fix a data problem; it must not loop forever.
        from trade_store.consumer import save_with_retry

        repo = MagicMock()
        repo.save.side_effect = error
        sleep = MagicMock()

        with pytest.raises(type(error)):
            save_with_retry(repo, MagicMock(), sleep=sleep)

        repo.save.assert_called_once()
        sleep.assert_not_called()
