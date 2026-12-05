import json
from datetime import UTC, datetime

from kafka import KafkaConsumer
from prometheus_client import start_http_server
from pydantic import ValidationError

from risk_service import config
from risk_service.checker import RiskChecker
from risk_service.models import RejectedOrderEvent, TradeEvent, ValidatedOrder
from risk_service.position_store import PositionStore
from risk_service.producer import RiskProducer
from risk_service.utils.logger import configure_logging, get_logger
from shared.observability.tracing import extract_ctx, init_tracer
from shared.schemas.execution_report_event import ExecutionReportEvent

configure_logging()
logger = get_logger(__name__)

_METRICS_PORT = 8004
_tracer = init_tracer("risk-service")


def _build_checker() -> RiskChecker:
    return RiskChecker(
        notional_limit=config.NOTIONAL_LIMIT,
        fat_finger_pct=config.FAT_FINGER_PCT,
        gross_position_limit=config.GROSS_POSITION_LIMIT,
        net_position_limit=config.NET_POSITION_LIMIT,
        max_open_orders=config.MAX_OPEN_ORDERS,
    )


def handle_trade(value: dict, store: PositionStore, last_prices: dict) -> None:
    try:
        trade = TradeEvent(**value)
        last_prices[trade.symbol] = trade.price
        store.fill_order(trade.buy_order_id, trade.quantity)
        store.fill_order(trade.sell_order_id, trade.quantity)
        logger.debug(
            f"trade {trade.trade_id} filled orders "
            f"{trade.buy_order_id}/{trade.sell_order_id}"
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"could not process trade: {e}")


def handle_order(
    value: dict,
    checker: RiskChecker,
    store: PositionStore,
    last_prices: dict,
    producer: RiskProducer,
) -> None:
    try:
        order = ValidatedOrder(**value)
        decision = checker.check_all(order, store, last_prices)
        notional = float(order.price) * int(order.quantity)
        last_price = last_prices.get(order.symbol, 0.0)
        if decision.approved:
            # consumed by matching-engine to compute New->Fill exec-report latency
            value["approved_at"] = datetime.now(UTC).isoformat()
            producer.approve(value)
            # Only after approve() succeeded: recording first left a phantom
            # open order behind when the publish failed - never sent to the
            # matching engine, so never filled, holding one of the client's
            # max_open_orders slots for good.
            store.record_open_order(
                order.order_id,
                order.client_id,
                order.symbol,
                order.side,
                order.quantity,
            )
            logger.info(
                f"pre_trade_decision | order={order.order_id} client={order.client_id}"
                f" symbol={order.symbol} side={order.side} qty={order.quantity}"
                f" price={order.price} notional={notional:.2f} last_price={last_price}"
                f" decision=APPROVED"
            )
            try:
                producer.send_exec_report(
                    ExecutionReportEvent(
                        order_id=order.order_id,
                        cl_ord_id=order.order_id,
                        client_id=order.client_id,
                        exec_type="0",
                        ord_status="0",
                        symbol=order.symbol,
                        side=order.side,
                        price=float(order.price),
                        order_qty=int(order.quantity),
                        leaves_qty=int(order.quantity),
                        cum_qty=0,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    f"failed to emit exec report (New) for order {order.order_id}: {exc}"
                )
        else:
            rejection = RejectedOrderEvent(
                order_id=order.order_id,
                client_id=order.client_id,
                symbol=order.symbol,
                side=order.side,
                price=order.price,
                quantity=order.quantity,
                reason=decision.reason or "",
                timestamp=datetime.now(UTC),
            )
            producer.reject(rejection.model_dump(mode="json"))
            logger.warning(
                f"pre_trade_decision | order={order.order_id} client={order.client_id}"
                f" symbol={order.symbol} side={order.side} qty={order.quantity}"
                f" price={order.price} notional={notional:.2f} last_price={last_price}"
                f" decision=REJECTED reason={decision.reason!r}"
            )
            try:
                producer.send_exec_report(
                    ExecutionReportEvent(
                        order_id=order.order_id,
                        cl_ord_id=order.order_id,
                        client_id=order.client_id,
                        exec_type="8",
                        ord_status="8",
                        symbol=order.symbol,
                        side=order.side,
                        price=float(order.price),
                        order_qty=int(order.quantity),
                        leaves_qty=0,
                        cum_qty=0,
                        reason=decision.reason,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    f"failed to emit exec report (Rejected) for order {order.order_id}: {exc}"
                )
    # Only a malformed order is contained here. Broker failures from
    # approve()/reject() propagate: swallowing them (as a broad `except
    # Exception` once did) silently dropped orders with no decision sent.
    except ValidationError as e:
        logger.error(f"error processing order: {e}")


def run() -> None:
    start_http_server(_METRICS_PORT)
    logger.info(f"metrics server started on :{_METRICS_PORT}")
    consumer = KafkaConsumer(
        config.INPUT_TOPIC,
        config.TRADES_TOPIC,
        bootstrap_servers=config.KAFKA_BROKER,
        group_id=config.GROUP_ID,
        auto_offset_reset="earliest",
        enable_auto_commit=True,
        value_deserializer=lambda v: json.loads(v.decode("utf-8")),
    )
    checker = _build_checker()
    store = PositionStore()
    last_prices: dict = {}
    producer = RiskProducer()

    logger.info("risk-service started")

    for msg in consumer:
        # Valid JSON that isn't an object (null, a list) used to raise
        # AttributeError in extract_ctx and stop the service.
        if not isinstance(msg.value, dict):
            logger.warning(f"skipping non-object message on {msg.topic}")
            continue
        ctx = extract_ctx(msg.value)
        span_name = f"risk-service.{msg.topic}"
        with _tracer.start_as_current_span(span_name, context=ctx) as span:
            span.set_attribute("kafka.topic", msg.topic)
            if msg.topic == config.TRADES_TOPIC:
                handle_trade(msg.value, store, last_prices)
            else:
                span.set_attribute("order.id", str(msg.value.get("order_id", "")))
                span.set_attribute("order.symbol", str(msg.value.get("symbol", "")))
                handle_order(msg.value, checker, store, last_prices, producer)


if __name__ == "__main__":  # pragma: no cover
    run()
