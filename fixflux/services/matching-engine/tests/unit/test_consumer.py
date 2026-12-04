from unittest.mock import MagicMock, patch

import pytest
from kafka.errors import KafkaTimeoutError

# What kafka-python 3.0.12 (the repo pin) raises when no broker is reachable.
_UNREACHABLE_BROKER = KafkaTimeoutError("Unable to bootstrap from redpanda:9092")

_ORDER = {
    "order_id": "B1",
    "symbol": "AAPL",
    "side": "BUY",
    "price": 100.0,
    "quantity": 10,
    "timestamp": "2026-01-01T00:00:00",
}


def _msg(value):
    m = MagicMock()
    m.value = value
    return m


class TestConsumerRun:
    def test_subscribes_to_risk_approved_orders_topic(self):
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch("matching_engine.consumer.create_consumer") as mock_create,
            patch("matching_engine.consumer.Producer"),
        ):
            mock_create.return_value = []
            from matching_engine.consumer import run

            run()
            mock_create.assert_called_once_with(
                "risk_approved_orders", "matching-engine"
            )

    def test_no_orders_no_trades_sent(self):
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch("matching_engine.consumer.create_consumer") as mock_create,
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
        ):
            mock_create.return_value = []
            mock_producer = MagicMock()
            mock_producer_cls.return_value = mock_producer
            from matching_engine.consumer import run

            run()
            mock_producer.send_trade.assert_not_called()

    def test_single_unmatched_order_does_not_send_book_snapshot(self):
        msg = MagicMock()
        msg.value = {
            "order_id": "B1",
            "symbol": "AAPL",
            "side": "BUY",
            "price": 100.0,
            "quantity": 10,
            "timestamp": "2026-01-01T00:00:00",
        }
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch("matching_engine.consumer.create_consumer") as mock_create,
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
        ):
            mock_create.return_value = [msg]
            mock_producer = MagicMock()
            mock_producer_cls.return_value = mock_producer
            from matching_engine.consumer import run

            run()
            mock_producer.send_book.assert_not_called()

    def test_matching_orders_produce_trade(self):
        buy_msg = MagicMock()
        buy_msg.value = {
            "order_id": "B1",
            "symbol": "AAPL",
            "side": "BUY",
            "price": 100.0,
            "quantity": 10,
            "timestamp": "2026-01-01T00:00:00",
        }
        sell_msg = MagicMock()
        sell_msg.value = {
            "order_id": "S1",
            "symbol": "AAPL",
            "side": "SELL",
            "price": 100.0,
            "quantity": 10,
            "timestamp": "2026-01-01T00:00:00",
        }
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch("matching_engine.consumer.create_consumer") as mock_create,
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
        ):
            mock_create.return_value = [buy_msg, sell_msg]
            mock_producer = MagicMock()
            mock_producer_cls.return_value = mock_producer
            from matching_engine.consumer import run

            run()
            mock_producer.send_trade.assert_called_once()
            mock_producer.send_book.assert_called_once()

    def test_unmatched_orders_do_not_send_book_snapshot(self):
        messages = [MagicMock() for _ in range(3)]
        for i, m in enumerate(messages):
            m.value = {
                "order_id": f"B{i}",
                "symbol": "AAPL",
                "side": "BUY",
                "price": 100.0 + i,
                "quantity": 5,
                "timestamp": "2026-01-01T00:00:00",
            }
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch("matching_engine.consumer.create_consumer") as mock_create,
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
        ):
            mock_create.return_value = messages
            mock_producer = MagicMock()
            mock_producer_cls.return_value = mock_producer
            from matching_engine.consumer import run

            run()
            mock_producer.send_book.assert_not_called()


class TestConsumerFailures:
    def test_unreachable_broker_fails_startup_before_consuming(self):
        # Fail fast: a matching engine that starts without its input topic
        # would look alive while no order ever matched.
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch(
                "matching_engine.consumer.create_consumer",
                side_effect=_UNREACHABLE_BROKER,
            ),
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
            pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"),
        ):
            from matching_engine.consumer import run

            run()

        mock_producer_cls.assert_not_called()

    def test_failed_trade_publish_is_raised_not_dropped(self):
        # A trade that can't reach the trades topic must not vanish silently:
        # it is the input for compliance and MiFID II reporting. And no Fill
        # exec report may go out for a trade that was never recorded.
        sell = {**_ORDER, "order_id": "S1", "side": "SELL"}
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch(
                "matching_engine.consumer.create_consumer",
                return_value=[_msg(sell), _msg(_ORDER)],
            ),
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
        ):
            mock_producer = mock_producer_cls.return_value
            mock_producer.send_trade.side_effect = KafkaTimeoutError(
                "Failed to update metadata after 60.0 secs"
            )
            from matching_engine.consumer import run

            with pytest.raises(KafkaTimeoutError, match="Failed to update metadata"):
                run()

        mock_producer.send_exec_reports.assert_not_called()
        mock_producer.send_book.assert_not_called()

    # Regression: run() had no guard around message parsing, so one malformed
    # message on risk_approved_orders raised out of the loop and killed the
    # service, losing every resting order (the book is in memory only).
    @pytest.mark.parametrize(
        "bad_value",
        [
            {k: v for k, v in _ORDER.items() if k != "quantity"},
            {k: v for k, v in _ORDER.items() if k != "order_id"},
            {**_ORDER, "price": "abc"},
            {**_ORDER, "quantity": None},
            None,
            ["B1"],
        ],
        ids=[
            "no-quantity",
            "no-order-id",
            "non-numeric-price",
            "null-quantity",
            "null",
            "list",
        ],
    )
    def test_malformed_message_is_skipped_not_fatal(self, bad_value):
        sell = {**_ORDER, "order_id": "S1", "side": "SELL"}
        with (
            patch("matching_engine.consumer.start_http_server"),
            patch(
                "matching_engine.consumer.create_consumer",
                return_value=[_msg(sell), _msg(bad_value), _msg(_ORDER)],
            ),
            patch("matching_engine.consumer.Producer") as mock_producer_cls,
        ):
            from matching_engine.consumer import run

            run()

        # The good BUY after the bad message still matched the resting SELL.
        mock_producer_cls.return_value.send_trade.assert_called_once()
