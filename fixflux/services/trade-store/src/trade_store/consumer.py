import time
from collections.abc import Callable

from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from shared.observability.metrics import trades_stored
from shared.observability.tracing import extract_ctx, init_tracer
from trade_store.infrastructure.kafka_client import create_consumer
from trade_store.repository import TradeRepository
from trade_store.schemas import TradeEvent
from trade_store.utils.logger import configure_logging, get_logger

configure_logging()

logger = get_logger(__name__)

_tracer = init_tracer("trade-store")


_MAX_BACKOFF_SECONDS = 30.0


def save_with_retry(
    repo: TradeRepository,
    event: TradeEvent,
    sleep: Callable[[float], None] = time.sleep,
    max_backoff: float = _MAX_BACKOFF_SECONDS,
) -> bool:
    """Retry connection-level DB failures until the trade is stored.

    The consumer auto-commits offsets, so a trade skipped while Postgres is
    down is never read again: it used to be lost with one error log. A
    lagging consumer is visible (KafkaConsumerLagHigh); a lost trade is not.
    Only OperationalError is retried; anything else is a data problem.
    """
    backoff = 1.0
    while True:
        try:
            return repo.save(event)
        except OperationalError as exc:
            logger.warning(
                f"database unavailable, retrying trade {event.trade_id} "
                f"in {backoff:.0f}s: {exc}"
            )
            sleep(backoff)
            backoff = min(backoff * 2, max_backoff)


def run():

    consumer = create_consumer("trades", "trade-store")

    repo = TradeRepository()

    for msg in consumer:

        value = msg.value

        # Valid JSON that isn't an object (null, a list) used to raise
        # AttributeError in extract_ctx and stop the consumer.
        if not isinstance(value, dict):
            logger.error(f"failed to store trade {value!r} reason=not a JSON object")
            continue

        ctx = extract_ctx(value)

        with _tracer.start_as_current_span("trade-store.persist", context=ctx) as span:

            try:

                event = TradeEvent(**value)

            except ValidationError as e:

                span.record_exception(e)
                logger.error(f"failed to store trade {value} reason={e}")
                continue

            span.set_attribute("trade.id", str(event.trade_id))

            logger.info(f"storing trade {event.trade_id}")

            try:

                # time.sleep looked up per call, so tests can patch it.
                inserted = save_with_retry(repo, event, sleep=time.sleep)

            except Exception as e:  # noqa: BLE001

                # Not a connection problem (those are retried above): a data
                # error retrying can't fix. Logged and skipped.
                span.record_exception(e)
                logger.error(f"failed to store trade {value} reason={e}")
                continue

            if inserted:

                trades_stored.labels(symbol=event.symbol).inc()

            else:

                logger.info(
                    f"trade {event.trade_id} already stored, redelivery ignored"
                )


if __name__ == "__main__":  # pragma: no cover

    run()
