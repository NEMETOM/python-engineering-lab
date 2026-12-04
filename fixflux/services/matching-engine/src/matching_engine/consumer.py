import time

from prometheus_client import start_http_server

from matching_engine.engine import MatchingEngine
from matching_engine.infrastructure.kafka_client import create_consumer
from matching_engine.models import Order
from matching_engine.producer import Producer
from matching_engine.utils.logger import configure_logging, get_logger
from shared.observability.metrics import (
    kafka_messages_consumed,
    order_matching_latency,
    orders_in_book,
    trades_executed,
)
from shared.observability.tracing import extract_ctx, init_tracer

configure_logging()

logger = get_logger(__name__)

_METRICS_PORT = 8003
_tracer = init_tracer("matching-engine")


def _parse_order(event) -> Order | None:
    """Build an Order from a risk_approved_orders message, or None if it is
    malformed. One bad message must not kill run(): the order book lives only
    in memory, so a crash loses every resting order."""
    # TypeError also covers a non-object value (null, a list): it can't be
    # indexed by "quantity".
    try:
        qty = int(event["quantity"])
        return Order(
            order_id=event["order_id"],
            side=event["side"],
            price=float(event["price"]),
            quantity=qty,
            symbol=event.get("symbol", ""),
            client_id=event.get("client_id", "UNKNOWN"),
            order_qty=qty,
            approved_at=event.get("approved_at", ""),
        )
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(f"skipping malformed order message {event}: {exc!r}")
        return None


def run():
    start_http_server(_METRICS_PORT)
    logger.info(f"metrics server started on :{_METRICS_PORT}")
    consumer = create_consumer("risk_approved_orders", "matching-engine")
    engine = MatchingEngine()
    producer = Producer()
    for msg in consumer:
        kafka_messages_consumed.labels(
            topic="risk_approved_orders", service="matching-engine"
        ).inc()
        event = msg.value
        order = _parse_order(event)
        if order is None:
            continue
        ctx = extract_ctx(event)
        with _tracer.start_as_current_span(
            "matching-engine.process", context=ctx
        ) as span:
            span.set_attribute("order.id", str(order.order_id))
            span.set_attribute("order.symbol", order.symbol)
            logger.debug(f"received order {event}")
            t0 = time.perf_counter()
            trades = engine.process(order)
            order_matching_latency.observe(time.perf_counter() - t0)
            book = engine.books[order.symbol]
            orders_in_book.labels(side="buy", symbol=order.symbol).set(len(book.buys))
            orders_in_book.labels(side="sell", symbol=order.symbol).set(len(book.sells))
            if trades:
                for trade in trades:
                    logger.info(f"trade executed {trade}")
                    trades_executed.labels(symbol=trade.symbol).inc()
                    producer.send_trade(trade)
                    producer.send_exec_reports(trade)
                producer.send_book(order.symbol, book)


if __name__ == "__main__":
    run()
