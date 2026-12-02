import asyncio
from unittest.mock import MagicMock, patch

import pytest
from kafka.errors import KafkaTimeoutError

from market_data_api.consumer import MarketDataConsumer

# What kafka-python 3.0.12 (the repo pin) actually raises when no broker is
# reachable, after ~30s. 2.x raised NoBrokersAvailable, which 3.x removed.
_UNREACHABLE_BROKER = KafkaTimeoutError("Unable to bootstrap from redpanda:9092")


def _msg(value):
    m = MagicMock()
    m.value = value
    return m


_VALID_EVENT = {
    "symbol": "AAPL",
    "best_bid": 175.0,
    "best_ask": 175.5,
    "mid_price": 175.25,
    "last_trade_price": 175.0,
    "timestamp": "2026-01-01T00:00:00Z",
}


class TestConstruction:
    @patch("market_data_api.consumer.create_consumer")
    def test_consumes_market_data_topic_with_its_own_group(self, mock_create):
        loop = asyncio.new_event_loop()
        MarketDataConsumer(MagicMock(), loop)
        mock_create.assert_called_once_with("market_data", "market-data-api")
        loop.close()

    @patch("market_data_api.consumer.create_consumer")
    def test_unreachable_broker_fails_construction(self, mock_create):
        # Fail fast at startup: an API that comes up without its consumer
        # would accept WebSocket clients and never send them anything.
        mock_create.side_effect = _UNREACHABLE_BROKER

        with pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"):
            MarketDataConsumer(MagicMock(), MagicMock())


class TestRun:
    @patch("market_data_api.consumer.asyncio.run_coroutine_threadsafe")
    @patch("market_data_api.consumer.create_consumer")
    def test_valid_message_is_broadcast(self, mock_create, mock_run_threadsafe):
        mock_create.return_value = [_msg(_VALID_EVENT)]
        manager = MagicMock()
        loop = MagicMock()
        consumer = MarketDataConsumer(manager, loop)

        consumer._run()

        mock_run_threadsafe.assert_called_once()
        args, _ = mock_run_threadsafe.call_args
        assert args[1] is loop

    @patch("market_data_api.consumer.asyncio.run_coroutine_threadsafe")
    @patch("market_data_api.consumer.create_consumer")
    def test_broadcast_payload_matches_the_event(
        self, mock_create, mock_run_threadsafe
    ):
        mock_create.return_value = [_msg(_VALID_EVENT)]
        manager = MagicMock()
        consumer = MarketDataConsumer(manager, MagicMock())

        consumer._run()

        manager.broadcast.assert_called_once()
        payload = manager.broadcast.call_args[0][0]
        assert payload["symbol"] == "AAPL"
        assert payload["best_bid"] == 175.0

    @patch("market_data_api.consumer.asyncio.run_coroutine_threadsafe")
    @patch("market_data_api.consumer.create_consumer")
    def test_malformed_message_is_skipped_not_raised(
        self, mock_create, mock_run_threadsafe
    ):
        mock_create.return_value = [_msg({"symbol": "AAPL"})]  # missing required fields
        manager = MagicMock()
        consumer = MarketDataConsumer(manager, MagicMock())

        consumer._run()  # must not raise

        manager.broadcast.assert_not_called()
        mock_run_threadsafe.assert_not_called()

    @patch("market_data_api.consumer.create_consumer")
    def test_one_bad_message_does_not_block_the_next_good_one(self, mock_create):
        mock_create.return_value = [
            _msg({"symbol": "AAPL"}),  # malformed
            _msg(_VALID_EVENT),
        ]
        manager = MagicMock()
        with patch("market_data_api.consumer.asyncio.run_coroutine_threadsafe"):
            consumer = MarketDataConsumer(manager, MagicMock())
            consumer._run()

        manager.broadcast.assert_called_once()

    # Known bug: MarketDataEvent(**value) raises TypeError, not
    # ValidationError, for a value that is valid JSON but not an object, and
    # _run only catches ValidationError. The daemon consumer thread then dies
    # silently: no more market data, while /health still says ok.
    # strict=True: once _run is fixed this XPASSes and fails the run, so the
    # marker gets removed instead of hiding a passing test.
    @pytest.mark.xfail(
        strict=True,
        raises=TypeError,
        reason="_run only catches ValidationError; non-object values kill the thread",
    )
    @pytest.mark.parametrize("value", [None, ["AAPL"], "AAPL", 42])
    @patch("market_data_api.consumer.asyncio.run_coroutine_threadsafe")
    @patch("market_data_api.consumer.create_consumer")
    def test_non_object_message_is_skipped_not_fatal(
        self, mock_create, mock_run_threadsafe, value
    ):
        mock_create.return_value = [_msg(value), _msg(_VALID_EVENT)]
        manager = MagicMock()
        consumer = MarketDataConsumer(manager, MagicMock())

        consumer._run()

        manager.broadcast.assert_called_once()


class TestStartStop:
    @patch("market_data_api.consumer.create_consumer")
    def test_stop_closes_consumer_and_joins_thread(self, mock_create):
        mock_consumer = MagicMock()
        mock_consumer.__iter__.return_value = iter([])  # thread exits immediately
        mock_create.return_value = mock_consumer
        consumer = MarketDataConsumer(MagicMock(), MagicMock())

        consumer.start()
        consumer.stop()

        mock_consumer.close.assert_called_once()
        assert consumer._thread is not None
        assert not consumer._thread.is_alive()
