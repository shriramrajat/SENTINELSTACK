from prometheus_client import Counter, Gauge, Histogram, REGISTRY


def _get_or_create_counter(name: str, documentation: str, labelnames=()):
    existing = REGISTRY._names_to_collectors.get(name)
    if existing is not None:
        return existing
    return Counter(name, documentation, labelnames)


def _get_or_create_histogram(name: str, documentation: str, labelnames=(), buckets=()):
    existing = REGISTRY._names_to_collectors.get(name)
    if existing is not None:
        return existing
    kwargs = {"buckets": buckets} if buckets else {}
    return Histogram(name, documentation, labelnames, **kwargs)


def _get_or_create_gauge(name: str, documentation: str, labelnames=()):
    existing = REGISTRY._names_to_collectors.get(name)
    if existing is not None:
        return existing
    return Gauge(name, documentation, labelnames)


# ---------------------------------------------------------
# HTTP RED METRICS (Rate, Errors, Duration)
# ---------------------------------------------------------

# Labels use normalized route templates (never raw URLs or IDs).
HTTP_REQUESTS_TOTAL = _get_or_create_counter(
    "http_requests_total",
    "Total count of HTTP requests",
    ["method", "path", "status_code"],
)

HTTP_REQUEST_DURATION_SECONDS = _get_or_create_histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

# ---------------------------------------------------------
# BUSINESS & INFRASTRUCTURE METRICS
# ---------------------------------------------------------

RATE_LIMIT_HITS = _get_or_create_counter(
    "rate_limit_hits_total",
    "Total number of rate limit rejections",
    ["path"],
)

LOG_QUEUE_SIZE = _get_or_create_gauge(
    "log_queue_size",
    "Current number of logs waiting to be written to DB",
)

LOG_QUEUE_DROPPED_TOTAL = _get_or_create_counter(
    "log_queue_dropped_total",
    "Total number of request logs dropped because the queue was full",
)

LOG_FLUSH_FAILURES_TOTAL = _get_or_create_counter(
    "log_flush_failures_total",
    "Total number of failed background log batch DB flushes",
)

AGGREGATION_FAILURES_TOTAL = _get_or_create_counter(
    "aggregation_failures_total",
    "Total number of failed background metric aggregation runs",
)

WORKER_RUNNING = _get_or_create_gauge(
    "worker_running",
    "Whether a background worker is currently running (1=running, 0=stopped)",
    ["worker"],
)

SYSTEM_ERRORS = _get_or_create_counter(
    "system_unhandled_errors_total",
    "Total unhandled exceptions caught by middleware",
    ["path", "error_type"],
)

RATE_LIMIT_REDIS_FAILURES_TOTAL = _get_or_create_counter(
    "rate_limit_redis_failures_total",
    "Total Redis rate-limit errors triggering failure policy",
)

RATE_LIMIT_FALLBACK_TOTAL = _get_or_create_counter(
    "rate_limit_fallback_total",
    "Total requests handled by Redis rate-limit failure policy",
    ["mode", "outcome"],
)

REDIS_CIRCUIT_BREAKER_STATE = _get_or_create_gauge(
    "redis_circuit_breaker_state",
    "Current Redis rate-limit circuit breaker state (0=closed, 1=open)",
)

REDIS_CIRCUIT_BREAKER_TRANSITIONS_TOTAL = _get_or_create_counter(
    "redis_circuit_breaker_transitions_total",
    "Total Redis circuit breaker state transitions",
    ["to_state"],
)

# ---------------------------------------------------------
# GATEWAY REVERSE PROXY METRICS (Bounded Cardinality)
# ---------------------------------------------------------

GATEWAY_PROXY_REQUESTS_TOTAL = _get_or_create_counter(
    "gateway_proxy_requests_total",
    "Total upstream proxy requests by route, upstream, method, and status class",
    ["route_id", "upstream_id", "method", "status_class"],
)

GATEWAY_PROXY_REQUEST_DURATION_SECONDS = _get_or_create_histogram(
    "gateway_proxy_request_duration_seconds",
    "Upstream proxy request duration in seconds",
    ["route_id", "upstream_id", "method"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)

GATEWAY_UPSTREAM_ERRORS_TOTAL = _get_or_create_counter(
    "gateway_upstream_errors_total",
    "Total upstream proxy failures by route, upstream, and bounded failure category",
    ["route_id", "upstream_id", "error_type"],
)

GATEWAY_UPSTREAM_TIMEOUTS_TOTAL = _get_or_create_counter(
    "gateway_upstream_timeouts_total",
    "Total upstream proxy timeouts by route and upstream",
    ["route_id", "upstream_id"],
)

GATEWAY_ACTIVE_PROXY_REQUESTS = _get_or_create_gauge(
    "gateway_active_proxy_requests",
    "Current number of in-flight upstream proxy requests",
    ["route_id", "upstream_id"],
)
