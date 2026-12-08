from prometheus_client import Counter, Gauge, Histogram

# FIX Gateway
fix_messages_received = Counter(
    "fix_messages_received_total",
    "FIX messages received by the gateway",
    ["msg_type"],
)
fix_messages_parse_errors = Counter(
    "fix_messages_parse_errors_total",
    "FIX messages with unrecognized or missing message type",
)
fix_sessions_active = Gauge(
    "fix_sessions_active",
    "Currently active FIX sessions",
)
fix_reconnect_attempts = Counter(
    "fix_reconnect_attempts_total",
    "FIX client reconnection attempts (logon from existing session)",
)

# Matching Engine
trades_executed = Counter(
    "trades_executed_total",
    "Trades executed by the matching engine",
    ["symbol"],
)
order_matching_latency = Histogram(
    "order_matching_latency_seconds",
    "Time to process an order through the matching engine",
    buckets=[0.00005, 0.0001, 0.0005, 0.001, 0.005, 0.01, 0.05, 0.1],
)
orders_in_book = Gauge(
    "orders_in_book",
    "Orders currently resting in the order book",
    ["side", "symbol"],
)

# Order Processing
orders_processed = Counter(
    "orders_processed_total",
    "Orders processed by the order service",
    ["status"],  # approved, rejected
)

# Execution Reports
exec_reports_emitted = Counter(
    "exec_reports_emitted_total",
    "FIX Execution Reports (35=8) published to Kafka",
    ["exec_type", "service"],
)
new_to_fill_latency_seconds = Histogram(
    "new_to_fill_latency_seconds",
    "Wall-clock time between risk-service's New ack (ExecType=0) and the matching-engine Fill (ExecType=F) for the same order",
    ["side"],
    buckets=[0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10, 30, 60],
)

# Compliance Service
violations_detected = Counter(
    "violations_detected_total",
    "Compliance rule violations detected",
    ["rule", "severity"],
)
# Every failed attempt to write a compliance_audit_trail row (a retried DB
# outage counts once per attempt). Unlabelled so it is exported at 0 from
# startup and increase() sees the first failure.
audit_write_failures = Counter(
    "audit_write_failures_total",
    "Failed attempts to write a compliance audit trail record",
)

# Kafka
kafka_messages_consumed = Counter(
    "kafka_messages_consumed_total",
    "Kafka messages consumed",
    ["topic", "service"],
)
kafka_messages_produced = Counter(
    "kafka_messages_produced_total",
    "Kafka messages produced",
    ["topic", "service"],
)

# Trade Store
trades_stored = Counter(
    "trades_stored_total",
    "Trades persisted to storage",
    ["symbol"],
)
api_requests = Counter(
    "api_requests_total",
    "HTTP requests to the trade store API",
    ["endpoint", "method", "status_code"],
)
api_request_latency = Histogram(
    "api_request_latency_seconds",
    "HTTP API request latency",
    ["endpoint"],
    # 0.2 (200ms) added deliberately: it's the trade-store latency SLO threshold
    # (see SLO.md) and SLI burn-rate math needs a real bucket boundary at the
    # threshold, not a histogram_quantile() interpolation across a bucket gap.
    buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.25, 0.5, 1.0],
)

# Reporting Service
regulatory_reports = Counter(
    "regulatory_reports_total",
    "Post-trade regulatory reports by outcome",
    ["status"],  # REPORTABLE, NOT_REPORTABLE, INCOMPLETE, DUPLICATE
)
regulatory_report_latency_seconds = Histogram(
    "regulatory_report_latency_seconds",
    "Trade execution to regulatory report creation",
    # 60 is a real bucket boundary on purpose: RTS 1 Art. 14(1)(a) requires
    # publication within one minute, so breaches must be countable exactly.
    buckets=[0.01, 0.05, 0.1, 0.5, 1, 5, 10, 30, 60, 120],
)
