from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from kafka.errors import KafkaTimeoutError

from risk_service.checker import RiskChecker
from risk_service.consumer import _build_checker, handle_order, handle_trade, run
from risk_service.position_store import PositionStore


def _checker(**overrides):
    defaults = {
        "notional_limit": 1_000_000.0,
        "fat_finger_pct": 10.0,
        "gross_position_limit": 10_000,
        "net_position_limit": 5_000,
        "max_open_orders": 10,
    }
    defaults.update(overrides)
    return RiskChecker(**defaults)


def _order_dict(**overrides):
    defaults = {
        "order_id": "O1",
        "symbol": "AAPL",
        "side": "BUY",
        "price": 100.0,
        "quantity": 10,
        "timestamp": datetime.now(UTC).isoformat(),
        "client_id": "C1",
    }
    defaults.update(overrides)
    return defaults


def _trade_dict(**overrides):
    defaults = {
        "trade_id": "T1",
        "symbol": "AAPL",
        "buy_order_id": "O-BUY",
        "sell_order_id": "O-SELL",
        "price": 100.0,
        "quantity": 50,
    }
    defaults.update(overrides)
    return defaults


class TestHandleOrder:
    def setup_method(self):
        self.store = PositionStore()
        self.last_prices = {}
        self.producer = MagicMock()

    def test_passing_order_calls_approve(self):
        handle_order(
            _order_dict(), _checker(), self.store, self.last_prices, self.producer
        )
        self.producer.approve.assert_called_once()

    def test_passing_order_does_not_call_reject(self):
        handle_order(
            _order_dict(), _checker(), self.store, self.last_prices, self.producer
        )
        self.producer.reject.assert_not_called()

    def test_passing_order_forwards_original_dict(self):
        value = _order_dict()
        handle_order(value, _checker(), self.store, self.last_prices, self.producer)
        self.producer.approve.assert_called_once_with(value)

    def test_rejected_order_calls_reject(self):
        handle_order(
            _order_dict(price=9_999_999.0, quantity=9_999_999),
            _checker(notional_limit=1.0),
            self.store,
            self.last_prices,
            self.producer,
        )
        self.producer.reject.assert_called_once()

    def test_rejected_order_does_not_call_approve(self):
        handle_order(
            _order_dict(price=9_999_999.0, quantity=9_999_999),
            _checker(notional_limit=1.0),
            self.store,
            self.last_prices,
            self.producer,
        )
        self.producer.approve.assert_not_called()

    def test_approved_order_stamps_approved_at(self):
        value = _order_dict()
        handle_order(value, _checker(), self.store, self.last_prices, self.producer)
        sent_value = self.producer.approve.call_args[0][0]
        assert "approved_at" in sent_value

    def test_rejected_order_does_not_stamp_approved_at(self):
        value = _order_dict(price=9_999_999.0, quantity=9_999_999)
        handle_order(
            value,
            _checker(notional_limit=1.0),
            self.store,
            self.last_prices,
            self.producer,
        )
        assert "approved_at" not in value

    def test_approved_order_is_recorded_in_store(self):
        handle_order(
            _order_dict(order_id="O1"),
            _checker(),
            self.store,
            self.last_prices,
            self.producer,
        )
        assert self.store.get_open_order_count("C1") == 1

    def test_rejected_order_is_not_recorded_in_store(self):
        handle_order(
            _order_dict(price=9_999.0, quantity=9_999),
            _checker(notional_limit=1.0),
            self.store,
            self.last_prices,
            self.producer,
        )
        assert self.store.get_open_order_count("C1") == 0

    def test_malformed_dict_does_not_raise(self):
        handle_order(
            {"not": "a valid order"},
            _checker(),
            self.store,
            self.last_prices,
            self.producer,
        )

    def test_malformed_dict_does_not_produce(self):
        handle_order(
            {"bad": "data"}, _checker(), self.store, self.last_prices, self.producer
        )
        self.producer.approve.assert_not_called()
        self.producer.reject.assert_not_called()


class TestHandleTrade:
    def setup_method(self):
        self.store = PositionStore()
        self.last_prices = {}

    def test_trade_updates_last_price(self):
        handle_trade(
            _trade_dict(symbol="AAPL", price=175.5), self.store, self.last_prices
        )
        assert self.last_prices["AAPL"] == 175.5

    def test_trade_overwrites_stale_last_price(self):
        self.last_prices["AAPL"] = 100.0
        handle_trade(
            _trade_dict(symbol="AAPL", price=200.0), self.store, self.last_prices
        )
        assert self.last_prices["AAPL"] == 200.0

    def test_trade_fills_buy_order(self):
        self.store.record_open_order("O-BUY", "C1", "AAPL", "BUY", 50)
        handle_trade(
            _trade_dict(buy_order_id="O-BUY", sell_order_id="O-SELL"),
            self.store,
            self.last_prices,
        )
        assert self.store.get_open_order_count("C1") == 0

    def test_trade_fills_sell_order(self):
        self.store.record_open_order("O-SELL", "C2", "AAPL", "SELL", 50)
        handle_trade(
            _trade_dict(buy_order_id="O-BUY", sell_order_id="O-SELL"),
            self.store,
            self.last_prices,
        )
        assert self.store.get_open_order_count("C2") == 0

    def test_trade_updates_net_position(self):
        self.store.record_open_order("O-BUY", "C1", "AAPL", "BUY", 50)
        handle_trade(_trade_dict(buy_order_id="O-BUY"), self.store, self.last_prices)
        assert self.store.get_net_position("C1", "AAPL") == 50

    def test_malformed_trade_does_not_raise(self):
        handle_trade({"not": "a valid trade"}, self.store, self.last_prices)

    def test_malformed_trade_does_not_corrupt_last_prices(self):
        self.last_prices["AAPL"] = 100.0
        handle_trade({"garbage": True}, self.store, self.last_prices)
        assert self.last_prices["AAPL"] == 100.0


class TestBuildChecker:
    def test_returns_risk_checker_instance(self):
        checker = _build_checker()
        assert isinstance(checker, RiskChecker)

    def test_uses_config_defaults(self):
        from risk_service import config

        checker = _build_checker()
        assert checker.notional_limit == config.NOTIONAL_LIMIT
        assert checker.fat_finger_pct == config.FAT_FINGER_PCT
        assert checker.max_open_orders == config.MAX_OPEN_ORDERS


def _make_order_msg():
    msg = MagicMock()
    msg.topic = "validated_orders"
    msg.value = {
        "order_id": "O1",
        "symbol": "AAPL",
        "side": "BUY",
        "price": 100.0,
        "quantity": 10,
        "timestamp": datetime.now(UTC).isoformat(),
        "client_id": "CLIENT-A",
    }
    return msg


def _make_trade_msg():
    msg = MagicMock()
    msg.topic = "trades"
    msg.value = {
        "trade_id": "T1",
        "symbol": "AAPL",
        "buy_order_id": "O-BUY",
        "sell_order_id": "O-SELL",
        "price": 100.0,
        "quantity": 10,
    }
    return msg


class TestRun:
    def test_run_processes_order_message(self):
        with (
            patch("risk_service.consumer.start_http_server"),
            patch(
                "risk_service.consumer.KafkaConsumer", return_value=[_make_order_msg()]
            ),
            patch("risk_service.consumer.RiskProducer") as mock_producer_cls,
        ):
            mock_producer_cls.return_value = MagicMock()
            run()

    def test_run_processes_trade_message(self):
        with (
            patch("risk_service.consumer.start_http_server"),
            patch(
                "risk_service.consumer.KafkaConsumer", return_value=[_make_trade_msg()]
            ),
            patch("risk_service.consumer.RiskProducer") as mock_producer_cls,
        ):
            mock_producer_cls.return_value = MagicMock()
            run()

    def test_run_calls_handle_order_for_order_topic(self):
        with (
            patch("risk_service.consumer.start_http_server"),
            patch(
                "risk_service.consumer.KafkaConsumer", return_value=[_make_order_msg()]
            ),
            patch("risk_service.consumer.RiskProducer") as mock_producer_cls,
        ):
            mock_producer = MagicMock()
            mock_producer_cls.return_value = mock_producer
            run()
            mock_producer.approve.assert_called_once()

    def test_run_calls_handle_trade_for_trades_topic(self):
        with (
            patch("risk_service.consumer.start_http_server"),
            patch(
                "risk_service.consumer.KafkaConsumer", return_value=[_make_trade_msg()]
            ),
            patch("risk_service.consumer.RiskProducer") as mock_producer_cls,
        ):
            mock_producer_cls.return_value = MagicMock()
            with patch("risk_service.consumer.handle_trade") as mock_handle_trade:
                run()
                mock_handle_trade.assert_called_once()


_BROKER_DOWN = KafkaTimeoutError("Failed to update metadata after 60.0 secs")


def _msg(topic, value):
    m = MagicMock()
    m.topic = topic
    m.value = value
    return m


class TestRunFailures:
    def test_unreachable_broker_fails_startup(self):
        # Fail fast: a risk-service without its input topics would look alive
        # while no order ever got a decision.
        with (
            patch("risk_service.consumer.start_http_server"),
            patch(
                "risk_service.consumer.KafkaConsumer",
                side_effect=KafkaTimeoutError("Unable to bootstrap from redpanda:9092"),
            ),
            patch("risk_service.consumer.RiskProducer") as mock_producer_cls,
            pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"),
        ):
            run()

        mock_producer_cls.assert_not_called()

    def test_producer_construction_failure_fails_startup(self):
        with (
            patch("risk_service.consumer.start_http_server"),
            patch("risk_service.consumer.KafkaConsumer", return_value=[]),
            patch(
                "risk_service.consumer.RiskProducer",
                side_effect=KafkaTimeoutError("Unable to bootstrap from redpanda:9092"),
            ),
            pytest.raises(KafkaTimeoutError, match="Unable to bootstrap"),
        ):
            run()

    # Regression: extract_ctx(msg.value) ran on any value, so valid JSON that
    # isn't an object raised AttributeError out of run() and stopped the
    # service (and with it every in-memory position and open order).
    @pytest.mark.parametrize("topic", ["validated_orders", "trades"])
    @pytest.mark.parametrize(
        "bad_value", [None, ["O1"], "O1"], ids=["null", "list", "string"]
    )
    def test_non_object_message_is_skipped_not_fatal(self, topic, bad_value):
        with (
            patch("risk_service.consumer.start_http_server"),
            patch(
                "risk_service.consumer.KafkaConsumer",
                return_value=[_msg(topic, bad_value), _make_order_msg()],
            ),
            patch("risk_service.consumer.RiskProducer") as mock_producer_cls,
        ):
            run()

        mock_producer_cls.return_value.approve.assert_called_once()


class TestHandleOrderFailures:
    # Regression: the open order was recorded before approve(), and a broad
    # `except Exception` swallowed the broker error. The order was silently
    # dropped AND left a phantom open order that was never sent to the
    # matching engine, so never filled: one of the client's max_open_orders
    # slots lost until restart.
    def test_failed_approve_propagates_and_records_no_open_order(self):
        producer = MagicMock()
        producer.approve.side_effect = _BROKER_DOWN
        store = PositionStore()

        with pytest.raises(KafkaTimeoutError, match="Failed to update metadata"):
            handle_order(_order_dict(), _checker(), store, {}, producer)

        assert store.get_open_order_count("C1") == 0
        producer.send_exec_report.assert_not_called()

    def test_failed_reject_propagates_and_sends_no_exec_report(self):
        # No Rejected exec report for a rejection that was never published.
        producer = MagicMock()
        producer.reject.side_effect = _BROKER_DOWN

        with pytest.raises(KafkaTimeoutError, match="Failed to update metadata"):
            handle_order(
                _order_dict(), _checker(notional_limit=1), PositionStore(), {}, producer
            )

        producer.send_exec_report.assert_not_called()

    @pytest.mark.parametrize(
        "bad_fields",
        [{"side": "buy"}, {"price": "abc"}, {"quantity": 1.5}, {"order_id": None}],
        ids=["lowercase-side", "non-numeric-price", "fractional-qty", "null-id"],
    )
    def test_malformed_order_is_contained_not_raised(self, bad_fields):
        # Schema errors stay per-message: no decision, no exception out.
        producer = MagicMock()

        handle_order(
            _order_dict(**bad_fields), _checker(), PositionStore(), {}, producer
        )

        producer.approve.assert_not_called()
        producer.reject.assert_not_called()

    # Regression: NaN compares False to every limit, so a NaN price passed
    # notional and fat-finger and was APPROVED. Risk controls must fail closed.
    @pytest.mark.parametrize(
        "bad_fields",
        [
            {"price": float("nan")},
            {"price": float("inf")},
            {"price": 0.0},
            {"quantity": 0},
            {"quantity": -5},
        ],
        ids=["nan-price", "inf-price", "zero-price", "zero-qty", "negative-qty"],
    )
    def test_non_positive_or_non_finite_values_are_rejected(self, bad_fields):
        producer = MagicMock()

        handle_order(
            _order_dict(**bad_fields),
            _checker(),
            PositionStore(),
            {"AAPL": 100.0},
            producer,
        )

        producer.approve.assert_not_called()
        producer.reject.assert_called_once()
        report = producer.send_exec_report.call_args[0][0]
        assert report.exec_type == "8"


class TestHandleTradeFailures:
    # Regression: TradeEvent accepted any price/quantity. A NaN price landed in
    # last_prices and disabled fat-finger for that symbol; a quantity <= 0
    # GREW the open order in fill_order instead of filling it.
    @pytest.mark.parametrize(
        "bad_fields",
        [
            {"price": float("nan")},
            {"price": float("inf")},
            {"price": 0.0},
            {"quantity": 0},
            {"quantity": -5},
        ],
        ids=["nan-price", "inf-price", "zero-price", "zero-qty", "negative-qty"],
    )
    def test_bad_trade_changes_nothing(self, bad_fields):
        store = PositionStore()
        store.record_open_order("O-BUY", "C1", "AAPL", "BUY", 10)
        last_prices: dict = {}

        handle_trade(_trade_dict(**bad_fields), store, last_prices)  # must not raise

        assert last_prices == {}
        assert store.get_net_position("C1", "AAPL") == 0
        assert store.get_open_order_count("C1") == 1
