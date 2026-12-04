from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from kafka.errors import KafkaTimeoutError

import order_service.consumer  # noqa: F401  # ensure module is in sys.modules before @patch decorators fire


def _raw_msg_value(**overrides):
    defaults = {
        "symbol": "AAPL",
        "side": "BUY",
        "price": 100.0,
        "quantity": 10,
        "timestamp": datetime.now(tz=UTC).isoformat(),
    }
    return {**defaults, **overrides}


class TestConsumerRun:
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_subscribes_to_raw_orders_topic(self, mock_create_consumer, _mock_producer):
        mock_create_consumer.return_value = iter([])
        from order_service.consumer import run

        run()
        mock_create_consumer.assert_called_once_with("raw_orders", "order-service")

    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_no_messages_no_production(self, mock_create_consumer, mock_producer_cls):
        mock_create_consumer.return_value = iter([])
        mock_producer = MagicMock()
        mock_producer_cls.return_value = mock_producer
        from order_service.consumer import run

        run()
        mock_producer.send.assert_not_called()

    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_valid_message_produces_validated_order(
        self, mock_create_consumer, mock_producer_cls
    ):
        msg = MagicMock()
        msg.value = _raw_msg_value()
        mock_create_consumer.return_value = iter([msg])
        mock_producer = MagicMock()
        mock_producer_cls.return_value = mock_producer
        from order_service.consumer import run

        run()
        mock_producer.send.assert_called_once()

    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_invalid_price_logs_error_not_raises(
        self, mock_create_consumer, mock_producer_cls
    ):
        msg = MagicMock()
        msg.value = _raw_msg_value(price=-1.0)
        mock_create_consumer.return_value = iter([msg])
        mock_producer = MagicMock()
        mock_producer_cls.return_value = mock_producer
        from order_service.consumer import run

        run()
        mock_producer.send.assert_not_called()

    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_multiple_valid_messages_each_produces(
        self, mock_create_consumer, mock_producer_cls
    ):
        msgs = [MagicMock(value=_raw_msg_value()) for _ in range(3)]
        mock_create_consumer.return_value = iter(msgs)
        mock_producer = MagicMock()
        mock_producer_cls.return_value = mock_producer
        from order_service.consumer import run

        run()
        assert mock_producer.send.call_count == 3


class TestConsumerMetrics:
    @patch("order_service.consumer.orders_processed")
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_valid_message_increments_approved(
        self, mock_create_consumer, _mock_producer_cls, mock_counter
    ):
        msg = MagicMock()
        msg.value = _raw_msg_value()
        mock_create_consumer.return_value = iter([msg])
        from order_service.consumer import run

        run()
        mock_counter.labels.assert_called_once_with(status="approved")
        mock_counter.labels.return_value.inc.assert_called_once()

    @patch("order_service.consumer.orders_processed")
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_invalid_message_increments_rejected(
        self, mock_create_consumer, _mock_producer_cls, mock_counter
    ):
        msg = MagicMock()
        msg.value = _raw_msg_value(price=-1.0)
        mock_create_consumer.return_value = iter([msg])
        from order_service.consumer import run

        run()
        mock_counter.labels.assert_called_once_with(status="rejected")
        mock_counter.labels.return_value.inc.assert_called_once()

    @patch("order_service.consumer.orders_processed")
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_multiple_valid_messages_each_increment_approved(
        self, mock_create_consumer, _mock_producer_cls, mock_counter
    ):
        msgs = [MagicMock(value=_raw_msg_value()) for _ in range(3)]
        mock_create_consumer.return_value = iter(msgs)
        from order_service.consumer import run

        run()
        assert mock_counter.labels.return_value.inc.call_count == 3


def _msg(value):
    m = MagicMock()
    m.value = value
    return m


class TestConsumerFailures:
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_unreachable_broker_fails_startup(
        self, mock_create_consumer, mock_producer_cls
    ):
        # Fail fast: an order-service that starts without raw_orders would
        # look alive while every order went nowhere.
        mock_create_consumer.side_effect = KafkaTimeoutError(
            "Unable to bootstrap from redpanda:9092"
        )
        from order_service.consumer import run

        with pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"):
            run()

        mock_producer_cls.assert_not_called()

    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_producer_construction_failure_fails_startup(
        self, mock_create_consumer, mock_producer_cls
    ):
        mock_create_consumer.return_value = iter([_msg(_raw_msg_value())])
        mock_producer_cls.side_effect = KafkaTimeoutError(
            "Unable to bootstrap from redpanda:9092"
        )
        from order_service.consumer import run

        with pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"):
            run()

    @pytest.mark.parametrize(
        "bad_fields",
        [
            {"quantity": 1.5},
            {"timestamp": "yesterday"},
            {"side": "buy"},
            {"symbol": None},
        ],
        ids=["fractional-qty", "bad-timestamp", "lowercase-side", "null-symbol"],
    )
    @patch("order_service.consumer.orders_processed")
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_schema_error_is_rejected_and_next_order_still_processed(
        self, mock_create_consumer, mock_producer_cls, mock_metric, bad_fields
    ):
        # Pydantic errors (not just OrderValidator's) must be contained per
        # message: counted as rejected, never raised out of the loop.
        mock_create_consumer.return_value = iter(
            [_msg(_raw_msg_value(**bad_fields)), _msg(_raw_msg_value())]
        )
        from order_service.consumer import run

        run()

        mock_producer_cls.return_value.send.assert_called_once()
        statuses = [c.kwargs["status"] for c in mock_metric.labels.call_args_list]
        assert statuses == ["rejected", "approved"]

    # Regression: msg.value.get(...) ran before the try block, so a message
    # that is valid JSON but not an object raised AttributeError out of run()
    # and stopped order intake entirely.
    @pytest.mark.parametrize(
        "bad_value", [None, ["AAPL"], "AAPL"], ids=["null", "list", "string"]
    )
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_non_object_message_is_skipped_not_fatal(
        self, mock_create_consumer, mock_producer_cls, bad_value
    ):
        mock_create_consumer.return_value = iter(
            [_msg(bad_value), _msg(_raw_msg_value())]
        )
        from order_service.consumer import run

        run()

        mock_producer_cls.return_value.send.assert_called_once()

    # Regression: a broad `except Exception` caught broker failures in
    # producer.send(), so a VALID order was logged as invalid, counted as
    # rejected and silently dropped; an outage looked like bad client orders.
    @patch("order_service.consumer.orders_processed")
    @patch("order_service.consumer.Producer")
    @patch("order_service.consumer.create_consumer")
    def test_broker_failure_is_raised_not_counted_as_rejected(
        self, mock_create_consumer, mock_producer_cls, mock_metric
    ):
        mock_create_consumer.return_value = iter([_msg(_raw_msg_value())])
        mock_producer_cls.return_value.send.side_effect = KafkaTimeoutError(
            "Failed to update metadata after 60.0 secs"
        )
        from order_service.consumer import run

        with pytest.raises(KafkaTimeoutError, match="Failed to update metadata"):
            run()

        mock_metric.labels.assert_not_called()
