from unittest.mock import MagicMock, patch

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from kafka.errors import KafkaTimeoutError

# What kafka-python 3.0.12 (the repo pin) actually raises when no broker is
# reachable, after ~30s. 2.x raised NoBrokersAvailable, which 3.x removed.
_UNREACHABLE_BROKER = KafkaTimeoutError("Unable to bootstrap from redpanda:9092")


@pytest.fixture
def client():
    # Patched for the whole fixture lifetime, not just during import: the
    # lifespan (which constructs a real MarketDataConsumer -> real Kafka
    # connection attempt) only actually runs once `with test_client:` enters,
    # which must happen while this patch is still active.
    with patch("market_data_api.api.main.MarketDataConsumer") as mock_consumer_cls:
        mock_consumer_cls.return_value = MagicMock()
        from market_data_api.api.main import app, manager

        test_client = TestClient(app)
        with test_client:
            yield test_client, manager


class TestHealth:
    def test_health_returns_ok(self, client):
        test_client, _ = client
        resp = test_client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "service": "market-data-api"}


class TestStartup:
    def test_app_does_not_start_when_kafka_is_unreachable(self):
        # The lifespan builds the consumer; if that fails the app must not
        # come up and report itself healthy with no market data behind it.
        from market_data_api.api.main import app

        with (
            patch(
                "market_data_api.api.main.MarketDataConsumer",
                side_effect=_UNREACHABLE_BROKER,
            ),
            pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"),
            TestClient(app),
        ):
            pass


class TestWebSocketConnection:
    def test_unknown_websocket_path_is_refused(self, client):
        test_client, manager = client

        with (
            pytest.raises(WebSocketDisconnect),
            test_client.websocket_connect("/ws/not-market-data"),
        ):
            pass

        assert len(manager._connections) == 0

    def test_connecting_registers_with_the_connection_manager(self, client):
        test_client, manager = client
        with test_client.websocket_connect("/ws/market-data"):
            assert len(manager._connections) == 1

    def test_disconnecting_removes_it_from_the_connection_manager(self, client):
        test_client, manager = client
        with test_client.websocket_connect("/ws/market-data"):
            pass
        assert len(manager._connections) == 0

    def test_two_clients_are_both_tracked(self, client):
        test_client, manager = client
        with (
            test_client.websocket_connect("/ws/market-data"),
            test_client.websocket_connect("/ws/market-data"),
        ):
            assert len(manager._connections) == 2
