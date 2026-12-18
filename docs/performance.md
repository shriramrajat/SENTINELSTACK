# SentinelStack Phase 4 Performance & Hardening Guide

## Environment & Methodology
- **Host:** Windows 11 (`10.0.22000`), 8 logical CPUs, 7.7 GiB RAM, Python 3.13.5
- **Gateway:** Single Uvicorn worker (`uvicorn sentinelstack.gateway.main:app --host 127.0.0.1 --port <gw_port> --log-level warning --no-access-log`)
- **Upstreams:** 2 local ASGI Uvicorn servers (`benchmarks/mock_upstream.py`) in `round_robin` mode with active health checks (`interval_seconds=5.0`).
- **Workload (`benchmarks/locust_proxy.py`):**
  - `GET /api/v1/fast` (weight 5, ~100 B JSON)
  - `POST /api/v1/items` (weight 2, 1 KiB JSON body)
  - `GET /api/v1/users/{id}/profile` (weight 2, ~16 KiB JSON + 404 mix)
  - `GET /api/v2/large` (weight 1, 256 KiB streamed response)
  - `GET /api/v1/error` (weight 1, upstream `500` pass-through)
- **Isolation note:** Benchmark runner sets `REDIS_URL=redis://127.0.0.1:6399/0` with `RATE_LIMIT_FAILURE_MODE=fail_open` and `REDIS_CIRCUIT_BREAKER_SECONDS=300` so tests measure the reverse-proxy & middleware path rather than anonymous IP `429` limits. PostgreSQL was not running locally during these runs.

## Reproduction Commands
```bash
# 1. End-to-end Locust proxy benchmark (2 upstreams + gateway + 3s warm-up + 15s load)
python benchmarks/run_proxy_benchmark.py --users 40 --spawn-rate 20 --warmup 3s --run-time 15s

# 2. Phase 4 stress and failure integration tests
pytest tests/integration/test_phase4_stress.py -v
```

## Measured Before-and-After Results

### 1. In-Process ASGI Gateway Hot Path (300 sequential `GET /api/v1/fast` requests)
Isolates middleware, route resolution, header sanitization, timeout handling, and HTTPX pooling from Locust/gevent overhead:

| Metric | Baseline | Optimized | Change |
|---|---:|---:|---:|
| Total time (300 reqs) | 5.425 s | 2.172 s | -60.0% |
| Throughput (RPS) | 55.3 RPS | 138.1 RPS | +149.7% |
| Per-request latency | 18.1 ms | 7.2 ms | -60.2% |

### 2. End-to-End Locust HTTP Benchmark (40 concurrent users, 15s, 2 Uvicorn upstreams)
| Metric | Baseline | Optimized | Change |
|---|---:|---:|---:|
| Throughput (RPS) | 77.65 | 53.09 | -31.6% (env-bound; see below) |
| p50 latency | 390 ms | 520 ms | +33.3% |
| p95 latency | 1200 ms | 1800 ms | +50.0% |
| p99 latency | 1600 ms | 2600 ms | +62.5% |
| Error rate | 0.00% | 0.00% | 0.00% |
| Peak CPU usage | 101.6% | 100.6% | -1.0 pp |
| Peak RSS memory | 119.1 MB | 101.6 MB | -14.7% |

> **Comparability & Root-Cause Note:** The baseline Locust run (`77.65 RPS`) executed while local PostgreSQL (`127.0.0.1:5434`) was unavailable, whereas the later Locust runs (`53.09 RPS` with `200/100` pool, `65.28 RPS` with `100/20` pool) executed after local PostgreSQL was running on the same host—where `LogService._flush_batch` was measured at `303.6 ms` per 100-row SQL `INSERT` batch on the shared event loop alongside 4 competing Python processes. Therefore, the end-to-end Locust comparison is **inconclusive** for throughput due to changed database availability and single-host CPU saturation (`~101%` single-core peak), while the isolated in-process ASGI benchmark confirms a `+149.7%` hot-path throughput gain (`55.3 -> 138.1 RPS`) and end-to-end Uvicorn peak RSS dropped by `14.7%` (`119.1 -> 101.6 MB`).

## Implemented Optimizations
1. **Pure ASGI `RequestContextMiddleware` (`sentinelstack/gateway/middleware.py`):** Replaced Starlette `BaseHTTPMiddleware` (which spawned an `anyio` task group and two memory streams per request) with a pure ASGI middleware wrapper preserving `X-Request-ID`, `X-RateLimit-Fallback`, streaming backpressure, Prometheus metrics, and `RequestLog` enqueuing.
2. **HTTPX Connection Pool Defaults (`sentinelstack/config.py`):** Kept bounded defaults `PROXY_MAX_CONNECTIONS=100` and `PROXY_MAX_KEEPALIVE_CONNECTIONS=20` (both env-configurable). Controlled A/B testing at 40 concurrent users showed `100/20` outperformed `200/100` (`65.28 RPS` / `1,400 ms` p95 vs `53.09 RPS` / `1,800 ms` p95) while conserving file descriptors on single-worker deployments.
3. **Header Sanitization & Netloc Caching (`sentinelstack/proxy/headers.py`):** Consolidated `build_upstream_headers` and `filter_upstream_response_headers` from 3–4 passes to a single primary pass and cached `urlsplit(upstream_base_url).netloc`.
4. **Precomputed Route Pattern Keys & Cached Timeouts (`sentinelstack/proxy/config.py`, `sentinelstack/proxy/service.py`):** Precomputed normalized route pattern keys in `RouteRegistry.__init__` and cached `httpx.Timeout` instances via `@lru_cache`.
5. **Graceful `ClientDisconnect` Handling (`sentinelstack/proxy/service.py`):** Caught `starlette.requests.ClientDisconnect` during request body streaming to release `HALF_OPEN` probes, decrement `gateway_active_proxy_requests`, and return `499` instead of raising an unhandled `500` ASGI error.

## Operational & Resource Recommendations
- Run with **PostgreSQL and Redis available** so `LogService` batch flushes do not incur connection-refusal stalls.
- Scale horizontally with multiple Uvicorn workers (`--workers 4`) on Linux/Docker in production to utilize multiple CPU cores.
- Tune `PROXY_MAX_CONNECTIONS` (`100` default) and `PROXY_MAX_KEEPALIVE_CONNECTIONS` (`20` default) per worker based on upstream capacity and OS file-descriptor limits; larger keep-alive pools increase idle socket overhead without improving single-worker throughput.
