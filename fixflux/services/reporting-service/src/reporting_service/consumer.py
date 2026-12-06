import time
from collections.abc import Callable

from prometheus_client import start_http_server
from sqlalchemy.exc import OperationalError

from reporting_service import config
from reporting_service.enricher import ReportEnricher
from reporting_service.infrastructure.kafka_client import create_consumer
from reporting_service.migrations import widen_integer_columns
from reporting_service.public_view import (
    FEED_READER_ROLE,
    READER_ROLE,
    VIEW_NAME,
    ensure_public_view,
)
from reporting_service.repository import ReportRepository
from reporting_service.restricted_view import (
    REGULATOR_ROLE,
    RESTRICTED_VIEW_NAME,
    ensure_restricted_view,
)
from reporting_service.schemas import RegulatoryTradeReport, TradeEvent
from reporting_service.utils.logger import configure_logging, get_logger
from shared.infrastructure.db import Base, engine
from shared.observability.metrics import (
    regulatory_report_latency_seconds,
    regulatory_reports,
)
from shared.observability.tracing import extract_ctx, init_tracer

configure_logging()
logger = get_logger(__name__)

_tracer = init_tracer("reporting-service")


def save_with_retry(
    repo: ReportRepository,
    report: RegulatoryTradeReport,
    sleep: Callable[[float], None] = time.sleep,
    max_backoff: float = config.DB_RETRY_MAX_BACKOFF_SECONDS,
) -> bool:
    """Retry connection-level DB failures until the report is stored. Only
    OperationalError is retried; anything else is a data problem that retrying
    can't fix and is left to the caller."""
    backoff = 1.0
    while True:
        try:
            return repo.save(report)
        except OperationalError as exc:
            logger.warning(
                f"database unavailable, retrying trade {report.trade_id} "
                f"in {backoff:.0f}s: {exc}"
            )
            sleep(backoff)
            backoff = min(backoff * 2, max_backoff)


def handle(
    value: dict,
    enricher: ReportEnricher,
    repo: ReportRepository,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    # Valid JSON that isn't an object (null, a list) used to raise
    # AttributeError in extract_ctx and stop the service.
    if not isinstance(value, dict):
        logger.error(f"failed to report trade {value!r} reason=not a JSON object")
        regulatory_reports.labels(status="FAILED").inc()
        return
    ctx = extract_ctx(value)
    with _tracer.start_as_current_span(
        "reporting-service.process", context=ctx
    ) as span:
        try:
            trade = TradeEvent(**value)
            span.set_attribute("trade.id", trade.trade_id)
            report = enricher.enrich(trade)
            inserted = save_with_retry(repo, report, sleep=sleep)
        except Exception as e:  # noqa: BLE001
            span.record_exception(e)
            logger.error(f"failed to report trade {value} reason={e}")
            # No report was stored for this trade. Counted so the
            # RegulatoryReportFailed alert fires instead of the loss living
            # only in a log line.
            regulatory_reports.labels(status="FAILED").inc()
            return

        outcome = report.status if inserted else "DUPLICATE"
        span.set_attribute("regulatory.status", outcome)
        regulatory_reports.labels(status=outcome).inc()
        if inserted and report.publication_latency_ms is not None:
            regulatory_report_latency_seconds.observe(
                report.publication_latency_ms / 1000
            )
        logger.info(
            f"regulatory_report | trade={report.trade_id} symbol={report.symbol} "
            f"status={outcome} latency_ms={report.publication_latency_ms} "
            f"deadline_breached={report.deadline_breached} "
            f"reason={report.status_reason!r}"
        )


OUTCOMES = ("REPORTABLE", "NOT_REPORTABLE", "INCOMPLETE", "DUPLICATE", "FAILED")


def run() -> None:
    # Export every outcome at 0 from startup. A labelled series that first
    # appears already at 1 is invisible to increase(), so the dashboard would
    # miss the first report of each outcome after every restart.
    for outcome in OUTCOMES:
        regulatory_reports.labels(status=outcome)
    start_http_server(config.METRICS_PORT)
    logger.info(f"metrics server started on :{config.METRICS_PORT}")
    Base.metadata.create_all(bind=engine)
    # Before the views: widening a column drops them, and the two calls below
    # recreate them with their grants.
    if widened := widen_integer_columns(engine):
        logger.warning(f"regulatory_reports columns widened to BIGINT: {widened}")
    readers = {
        READER_ROLE: config.GRAFANA_READER_PASSWORD,
        FEED_READER_ROLE: config.FEED_READER_PASSWORD,
    }
    ready = ensure_public_view(engine, readers)
    for role in readers:
        if role in ready:
            logger.info(f"{role} role ready, SELECT on {VIEW_NAME} only")
        else:
            logger.warning(
                f"no password set for {role}: {VIEW_NAME} created, "
                f"{role} role not created or updated"
            )
    if ensure_restricted_view(engine, config.REGULATOR_READER_PASSWORD):
        logger.info(
            f"{REGULATOR_ROLE} role ready, SELECT on {RESTRICTED_VIEW_NAME} only"
        )
    else:
        logger.warning(
            f"no password set for {REGULATOR_ROLE}: {RESTRICTED_VIEW_NAME} "
            f"created, {REGULATOR_ROLE} role not created or updated"
        )
    enricher = ReportEnricher(config.load_reference_data())
    repo = ReportRepository()
    consumer = create_consumer(config.INPUT_TOPIC, config.GROUP_ID)
    logger.info("reporting-service started")
    for msg in consumer:
        handle(msg.value, enricher, repo)


if __name__ == "__main__":  # pragma: no cover
    run()
