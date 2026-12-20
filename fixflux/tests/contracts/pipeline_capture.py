"""Run every real Kafka producer once and capture what it publishes.

Only the broker is faked: KafkaProducer is replaced by a recorder that applies
the producer's real value_serializer (as the wire would) and decodes it as the
consumers' json deserializer does. Each stage is fed with the previous stage's
captured output, the way the topics chain in production:

  FIX file -> fix-filedrop-client -> raw_orders -> order-service
    -> validated_orders -> risk-service -> risk_approved_orders / rejected
    -> matching-engine -> trades, execution_reports, order_book_updates
    -> market-data-service -> market_data

compliance-api's injector and fix-replay also publish to raw_orders; their
messages are captured and checked but not fed further.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

Captured = dict[tuple[str, str], list[dict[str, Any]]]

BUY = "8=FIX.4.2|35=D|49=CT_BUYER|55=AAPL|54=1|40=2|44=100.5|38=10|"
SELL = "8=FIX.4.2|35=D|49=CT_SELLER|55=AAPL|54=2|40=2|44=100.5|38=10|"
# Notional 2,000,000 breaches risk-service's default 1,000,000 cap: rejected.
TOO_BIG = "8=FIX.4.2|35=D|49=CT_BIG|55=MSFT|54=1|40=2|44=200000|38=10|"


class _Recorder:
    def __init__(self) -> None:
        self.producer = "?"
        self.captured: Captured = defaultdict(list)

    def record(self, topic: str, wire: bytes) -> None:
        self.captured[(topic, self.producer)].append(json.loads(wire))


_RECORDER = _Recorder()


class RecordingKafkaProducer:
    """Stands in for kafka.KafkaProducer inside shared.create_producer()."""

    def __init__(self, **config: Any) -> None:
        self._serialize = config.get("value_serializer") or (lambda v: v)

    def send(self, topic: str, value: Any = None, **_: Any) -> None:
        _RECORDER.record(topic, self._serialize(value))

    def flush(self, *_: Any, **__: Any) -> None:
        pass

    def close(self, *_: Any, **__: Any) -> None:
        pass


@dataclass
class _Message:
    topic: str
    value: dict
    partition: int = 0
    offset: int = 0


def _messages(topic: str, payloads: list[dict]) -> list[_Message]:
    # A fresh decoded copy per message, as a real consumer would get.
    return [
        _Message(topic, json.loads(json.dumps(p)), offset=i)
        for i, p in enumerate(payloads)
    ]


def _payloads(captured: Captured, topic: str) -> list[dict]:
    return [p for (t, _), ps in captured.items() if t == topic for p in ps]


def _stage_filedrop(workdir: Path) -> None:
    import processor  # clients/fix-filedrop-client, on sys.path via conftest

    drop = workdir / "orders.fix"
    # Logon and heartbeat first, as a real session file starts.
    lines = ("8=FIX.4.2|35=A|49=CT|", "8=FIX.4.2|35=0|", BUY, SELL, TOO_BIG)
    drop.write_text("\n".join(lines))
    with (
        patch.object(processor, "PROCESSED_DIR", workdir),
        patch.object(processor, "REJECTED_DIR", workdir),
    ):
        processor.FileProcessor().process(drop)


def _stage_injector() -> None:
    from compliance_service.fix_parser import (
        parse_new_order_single,
        to_raw_order_event,
    )
    from compliance_service.injector_producer import InjectorProducer

    # What POST /api/orders/inject does per line.
    InjectorProducer().send(to_raw_order_event(parse_new_order_single(BUY)))


def _stage_fix_replay() -> None:
    from fix_replay.parser import ReplayOrder
    from fix_replay.replayer import Replayer
    from shared.infrastructure.kafka_client import create_producer

    order = ReplayOrder("ct.fix:1", "C1", "AAPL", "BUY", 100.5, 10)
    Replayer(create_producer(), client_prefix="CT-", rate=0).send([order])


def _stage_order_service(raw: list[dict]) -> None:
    from order_service import consumer

    with patch.object(
        consumer, "create_consumer", return_value=_messages("raw_orders", raw)
    ):
        consumer.run()


def _stage_risk_service(validated: list[dict]) -> None:
    from risk_service.consumer import _build_checker, handle_order
    from risk_service.position_store import PositionStore
    from risk_service.producer import RiskProducer

    checker, store, last_prices = _build_checker(), PositionStore(), {}
    producer = RiskProducer()
    for msg in _messages("validated_orders", validated):
        handle_order(msg.value, checker, store, last_prices, producer)


def _stage_matching_engine(approved: list[dict]) -> None:
    from matching_engine import consumer

    with (
        patch.object(consumer, "start_http_server"),
        patch.object(
            consumer,
            "create_consumer",
            return_value=_messages("risk_approved_orders", approved),
        ),
    ):
        consumer.run()


def _stage_market_data(books: list[dict], trades: list[dict]) -> None:
    from market_data_service.market_cache import MarketCache
    from market_data_service.publisher import MarketPublisher

    cache = MarketCache()
    for msg in _messages("order_book_updates", books):
        cache.update_order_book(msg.value)
    for msg in _messages("trades", trades):
        cache.update_trade(msg.value)
    MarketPublisher(cache).publish()


def capture_all(workdir: Path) -> Captured:
    """Run every producer once; returns payloads keyed by (topic, producer)."""
    _RECORDER.captured = defaultdict(list)

    def stage(producer: str, run, *args) -> None:
        _RECORDER.producer = producer
        run(*args)

    with patch(
        "shared.infrastructure.kafka_client.KafkaProducer", RecordingKafkaProducer
    ):
        stage("fix-filedrop-client", _stage_filedrop, workdir)
        filedrop_orders = list(
            _RECORDER.captured[("raw_orders", "fix-filedrop-client")]
        )
        stage("compliance-api injector", _stage_injector)
        stage("fix-replay", _stage_fix_replay)
        stage("order-service", _stage_order_service, filedrop_orders)
        stage(
            "risk-service",
            _stage_risk_service,
            _payloads(_RECORDER.captured, "validated_orders"),
        )
        stage(
            "matching-engine",
            _stage_matching_engine,
            _payloads(_RECORDER.captured, "risk_approved_orders"),
        )
        stage(
            "market-data-service",
            _stage_market_data,
            _payloads(_RECORDER.captured, "order_book_updates"),
            _payloads(_RECORDER.captured, "trades"),
        )
    return dict(_RECORDER.captured)
