from pydantic import ValidationError as SchemaError

from order_service.infrastructure.kafka_client import create_consumer
from order_service.producer import Producer
from order_service.schemas import RawOrderEvent
from order_service.transformer import OrderTransformer
from order_service.utils.logger import configure_logging, get_logger
from order_service.validator import OrderValidator
from shared.exceptions import ValidationError
from shared.observability.metrics import orders_processed
from shared.observability.tracing import extract_ctx, init_tracer

configure_logging()

logger = get_logger(__name__)

_tracer = init_tracer("order-service")


def run():

    consumer = create_consumer("raw_orders", "order-service")

    validator = OrderValidator()

    transformer = OrderTransformer()

    producer = Producer()

    for msg in consumer:

        value = msg.value

        # Valid JSON that isn't an object (null, a list, a string) used to
        # raise AttributeError on .get() below and stop order intake.
        if not isinstance(value, dict):
            logger.error(f"invalid order {value!r} reason=not a JSON object")
            orders_processed.labels(status="rejected").inc()
            continue

        ctx = extract_ctx(value)

        with _tracer.start_as_current_span(
            "order-service.process", context=ctx
        ) as span:

            span.set_attribute("order.id", str(value.get("order_id", "")))
            span.set_attribute("order.symbol", str(value.get("symbol", "")))

            # Only bad ORDERS are rejections. A broker failure in
            # producer.send() must propagate: catching it here (as a broad
            # `except Exception` once did) logged valid orders as invalid,
            # counted them as rejected and silently dropped them.
            try:

                raw_event = RawOrderEvent(**value)

                validator.validate(raw_event)

                validated = transformer.transform(raw_event)

            except (SchemaError, ValidationError) as e:

                span.record_exception(e)
                logger.error(f"invalid order {value} reason={e}")
                orders_processed.labels(status="rejected").inc()
                continue

            logger.info(f"validated order {validated}")

            producer.send(validated)

            orders_processed.labels(status="approved").inc()


if __name__ == "__main__":

    run()
