# SentinelStack Monitoring & Prometheus Metrics

SentinelStack exposes Prometheus metrics at `GET /metrics` (scraped every 5s in local Compose via [`infra/prometheus.yml`](../infra/prometheus.yml)).

## Cardinality Rules
- All `path` labels use **normalized FastAPI route templates** (e.g. `/auth/login`, `/admin/users/{user_id}`) or `unmatched` for 404/unrouted requests.
- Raw URLs, client IPs, user IDs, tokens, and request IDs are **never** used as Prometheus labels.

## Metric Reference

| Metric Name | Type | Labels | Meaning |
| :--- | :--- | :--- | :--- |
| `http_requests_total` | Counter | `method`, `path`, `status_code` | Total HTTP requests processed, labeled by actual response status (`200`, `429`, `500`, `503`, etc.). |
| `http_request_duration_seconds` | Histogram | `method`, `path` | End-to-end gateway request latency in seconds (`0.01` to `10.0` buckets). |
| `rate_limit_hits_total` | Counter | `path` | Total `429` rate-limit rejections (both Redis-backed and emergency fallback). |
| `rate_limit_redis_failures_total` | Counter | *(none)* | Total Redis/network errors encountered by the rate limiter. |
| `rate_limit_fallback_total` | Counter | `mode`, `outcome` | Requests handled under Redis failure policy (`mode` ∈ `fallback`, `fail_open`, `fail_closed`; `outcome` ∈ `allowed`, `rejected`). |
| `redis_circuit_breaker_state` | Gauge | *(none)* | Current process-local Redis circuit breaker state (`0` = closed, `1` = open). |
| `redis_circuit_breaker_transitions_total` | Counter | `to_state` | Circuit breaker state transitions (`open`, `closed`). |
| `log_queue_size` | Gauge | *(none)* | Current number of request logs queued in memory awaiting DB flush. |
| `log_queue_dropped_total` | Counter | *(none)* | Request logs dropped because the bounded queue (`maxsize=10000`) was full. |
| `log_flush_failures_total` | Counter | *(none)* | Failed background batch inserts into `request_logs`. |
| `aggregation_failures_total` | Counter | *(none)* | Failed background metric aggregation runs. |
| `worker_running` | Gauge | `worker` | Background worker health (`worker` ∈ `log`, `aggregation`; `1` = running, `0` = stopped). |
| `system_unhandled_errors_total` | Counter | `path`, `error_type` | Unhandled exceptions reaching middleware error handling (`500`). |
| `gateway_proxy_requests_total` | Counter | `route_id`, `upstream_id`, `method`, `status_class` | Total proxied requests by route, upstream, method, and status class (`2xx`, `4xx`, `5xx`). |
| `gateway_proxy_request_duration_seconds` | Histogram | `route_id`, `upstream_id`, `method` | Upstream proxy request latency in seconds. |
| `gateway_upstream_errors_total` | Counter | `route_id`, `upstream_id`, `error_type` | Upstream proxy failures (`timeout`, `connect_error`, `request_error`, `stream_error`). |
| `gateway_upstream_timeouts_total` | Counter | `route_id`, `upstream_id` | Upstream proxy timeouts (`504`). |
| `gateway_active_proxy_requests` | Gauge | `route_id`, `upstream_id` | Current in-flight upstream proxy requests. |

## Dashboard Interpretation
- **Traffic & Error Rate:** Use `rate(http_requests_total[1m])` grouped by `status_code` (`5xx` vs `429` vs `2xx`).
- **Redis Degradation:** Watch `redis_circuit_breaker_state == 1` alongside `rate(rate_limit_fallback_total[1m])` to distinguish normal `429` traffic from degraded fallback/fail-closed behavior.
- **Worker & Queue Health:** `worker_running == 0` indicates a stopped worker; rising `log_queue_dropped_total` or `log_flush_failures_total` indicates database write backpressure.

## Known Limitations
- Metrics are **process-local** per Uvicorn worker; multi-worker deployments require Prometheus scraping per instance or multiprocess mode.
- `redis_circuit_breaker_state` and `FALLBACK_RATES` reflect per-worker state, not global cluster state.
