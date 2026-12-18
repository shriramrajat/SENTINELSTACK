# SentinelStack Gateway Reverse Proxy & Upstream Resilience (Phases 2–3)

SentinelStack routes incoming HTTP traffic through the gateway pipeline (identity resolution, JWT decoding, rate limiting, logging, and Prometheus metrics) and proxies matched requests across multi-instance upstream pools.

## Request Lifecycle
1. `RequestContextMiddleware` assigns `X-Request-ID`, resolves the trusted `client_ip`, optimistically decodes any Bearer JWT, and enforces Redis/fallback rate limits.
2. FastAPI matches built-in endpoints (`/health`, `/metrics`, `/auth/*`, `/stats/*`, `/ai/*`, `/admin/*`, `/dashboard`) first.
3. Remaining paths reach the catch-all proxy router (`sentinelstack/proxy/router.py`), which:
   - Resolves the route in `RouteRegistry` (`404` unknown, `405` method mismatch, `503` disabled).
   - Enforces `require_auth` (`401` if unauthenticated).
   - Selects an eligible instance from `UpstreamPool` (excluding disabled, unhealthy, and open-circuit instances; `503` if none available).
   - Streams the request and response via `ProxyService` using the lifespan-managed `httpx.AsyncClient`, performing safe failover on eligible connection failures.
4. `RequestContextMiddleware` records `http_requests_total`, `http_request_duration_seconds`, and enqueues `RequestLog`.

## Configuring Multi-Instance Upstreams & Routes
Upstreams and routes are configured via operator-controlled JSON environment variables (`PROXY_UPSTREAMS` and `PROXY_ROUTES`), validated eagerly at startup.

### Multi-instance example
```bash
PROXY_UPSTREAMS='[
  {
    "id": "users",
    "load_balancing": "weighted_round_robin",
    "instances": [
      {"id": "users-1", "base_url": "http://users-1:8000", "weight": 3},
      {"id": "users-2", "base_url": "http://users-2:8000", "weight": 1}
    ],
    "health_check": {
      "enabled": true,
      "path": "/health",
      "interval_seconds": 10.0,
      "timeout_seconds": 2.0,
      "unhealthy_threshold": 3,
      "healthy_threshold": 2
    },
    "circuit_breaker": {
      "failure_threshold": 5,
      "recovery_timeout_seconds": 30.0,
      "half_open_max_probes": 1
    }
  }
]'

PROXY_ROUTES='[
  {
    "id": "users-api",
    "path_prefix": "/api/users",
    "upstream_id": "users",
    "rewrite_prefix": "/users",
    "methods": ["GET", "POST", "PUT", "DELETE"],
    "max_retries": 1,
    "require_auth": false
  }
]'
```

Single-instance upstreams (`{"id": "users", "base_url": "http://users:8000"}`) remain supported for backward compatibility.

## Load Balancing
- **`round_robin`** (default): Rotates evenly across enabled, healthy, circuit-eligible instances.
- **`weighted_round_robin`**: Smooth Weighted Round Robin (`weight` 1–1000) interleaving traffic proportionally without memory expansion.

## Health Checks & Per-Instance Circuit Breakers
- **Active Health Monitor (`UpstreamHealthMonitor`):** Runs as a lifespan-managed async task with bounded concurrency (`10` concurrent probes). Probes enabled instances (even when their traffic circuit breaker is `OPEN`) and transitions `healthy` state after `unhealthy_threshold` failures / `healthy_threshold` successes.
- **Per-Instance Circuit Breakers (`InstanceCircuitBreaker`):** Independent `CLOSED` → `OPEN` → `HALF_OPEN` state machines per instance. Trips on transport errors, timeouts, and `502`/`503`/`504` upstream responses; probes up to `half_open_max_probes` after `recovery_timeout_seconds`.

## Safe Retry & Failover Rules
- Only methods in `route.retry_methods` (default: `GET`, `HEAD`, `PUT`, `DELETE`, `OPTIONS`; **never `POST` or `PATCH` by default**) are eligible when `max_retries > 0`.
- **Non-replayable bodies are never retried:** Chunked (`Transfer-Encoding: chunked`) or bodies > `1 MiB` stream directly with 0 retries.
- Only **connection establishment failures** (`ConnectError`, `ConnectTimeout`, `PoolTimeout`) trigger failover by default; `ReadTimeout`/`WriteTimeout` are not retried unless `retry_on_timeout=true`, and upstream HTTP `4xx`/`5xx` responses are never retried.
- Failed instances are excluded from subsequent attempts within the same request.

## Operational Limitations
- Load-balancer cursors, health state, and per-instance circuit breakers are **process-local** per Uvicorn worker (no cross-worker Redis state sharing).

## Local Testing & Benchmarks
```bash
pytest tests/unit/test_proxy.py tests/unit/test_upstream_resilience.py -v
pytest tests/integration/test_proxy_integration.py tests/integration/test_multi_upstream_integration.py tests/integration/test_phase4_stress.py -v
python benchmarks/run_proxy_benchmark.py --users 40 --spawn-rate 20 --warmup 3s --run-time 15s
```
See [docs/performance.md](performance.md) for Phase 4 connection-pool defaults (`PROXY_MAX_CONNECTIONS=100`, `PROXY_MAX_KEEPALIVE_CONNECTIONS=20`), pure ASGI middleware details, and benchmark results.
