# SentinelStack Phase 10 — Grafana Cloud Integration & Observability

## 1. Final Observability Architecture

Because **Render Free** does not support persistent sidecars or background collector processes, SentinelStack supports two zero-cost Grafana Cloud ingestion paths using the Phase 9 Bearer-protected `/metrics` endpoint:

1. **Primary (Agentless, Recommended for Render Free): Grafana Cloud Hosted "Metrics Endpoint" Integration**
   - Grafana Cloud scrapes `https://sentinelstack-gateway.onrender.com/metrics` over HTTPS with Bearer Token authentication (`METRICS_AUTH_TOKEN`), requiring zero extra hosting or sidecars.
2. **Alternative (Local/Docker Push): Grafana Alloy (`infra/grafana/alloy/config.alloy`)**
   - Scrapes `/metrics` with `prometheus.scrape` (`bearer_token` via `METRICS_AUTH_TOKEN`) and pushes via `prometheus.remote_write` (`basic_auth` with Grafana Cloud Instance ID + API Token).

```mermaid
flowchart LR
    GW["SentinelStack Gateway (Render Free)\nGET /metrics (Bearer METRICS_AUTH_TOKEN)"]
    GC["Grafana Cloud Hosted Scraper\n(Metrics Endpoint Integration)"]
    AL["Optional Local/External Grafana Alloy\n(config.alloy remote_write)"]
    PROM["Grafana Cloud Prometheus (Mimir)\n10k active series / 14d retention"]
    DASH["SentinelStack Overview Dashboard\n& Unified Alert Rules"]

    GC -->|"HTTPS Scrape + Bearer Token"| GW
    AL -->|"HTTPS Scrape + Bearer Token"| GW
    AL -->|"remote_write + Basic Auth"| PROM
    GC --> PROM
    PROM --> DASH
```

## 2. Grafana Cloud Account Setup
1. Create a free Grafana Cloud stack (no credit card required; 10,000 active series/month, 14-day retention).
2. In your Grafana Cloud stack, open **Connections → Add new connection → Metrics Endpoint** (or **Grafana Cloud Portal → Prometheus** for `remote_write` credentials if using Alloy).

## 3. Prometheus Ingestion / Scraping Method
- **Hosted Scraping (Render Free):**
  - Target URL: `https://sentinelstack-gateway.onrender.com/metrics`
  - Authentication: **Bearer Token** matching `METRICS_AUTH_TOKEN` configured in Render.
  - Recommended Scrape Interval: `60s` (or `5m` to minimize traffic during idle periods).
- **Grafana Alloy (`infra/grafana/alloy/config.alloy`):**
  - Uses `sys.env("METRICS_AUTH_TOKEN")`, `sys.env("GRAFANA_CLOUD_PROMETHEUS_PUSH_URL")`, `sys.env("GRAFANA_CLOUD_PROMETHEUS_USER")`, and `sys.env("GRAFANA_CLOUD_API_TOKEN")`.

## 4. Required Environment Variables
- **Render (`sentinelstack-gateway`):**
  - `METRICS_AUTH_TOKEN=<strong-random-bearer-token>` (enables Bearer protection on `GET /metrics`).
- **Grafana Alloy (only if running Alloy):**
  - `SENTINELSTACK_METRICS_TARGET=sentinelstack-gateway.onrender.com`
  - `SENTINELSTACK_METRICS_SCHEME=https`
  - `METRICS_AUTH_TOKEN=<same-bearer-token>`
  - `GRAFANA_CLOUD_PROMETHEUS_PUSH_URL=https://prometheus-prod-<region>.grafana.net/api/prom/push`
  - `GRAFANA_CLOUD_PROMETHEUS_USER=<grafana-cloud-instance-id>`
  - `GRAFANA_CLOUD_API_TOKEN=<grafana-cloud-metrics-write-token>`

## 5. Credential Configuration
- Never commit `METRICS_AUTH_TOKEN` or Grafana Cloud API tokens to Git.
- Generate `METRICS_AUTH_TOKEN` locally (`openssl rand -hex 32`), add it in **Render Dashboard → `sentinelstack-gateway` → Environment**, and paste the same token into Grafana Cloud's **Metrics Endpoint** Bearer Token field.

## 6. Dashboard Import
1. In Grafana Cloud, go to **Dashboards → New → Import**.
2. Upload [`infra/grafana/dashboards/sentinelstack-overview.json`](../infra/grafana/dashboards/sentinelstack-overview.json).
3. Select your Grafana Cloud **Prometheus** data source (`DS_PROMETHEUS`) and click **Import**.

*(Provisioning config is also provided at [`infra/grafana/provisioning/dashboards/dashboards.yml`](../infra/grafana/provisioning/dashboards/dashboards.yml) for local/Docker Grafana.)*

## 7. Dashboard Panel Explanations
- **A. Gateway Overview:** Total requests, 5m RPS, 5xx error rate `%`, active in-flight proxy requests, and request rate by status class (`2xx` / `4xx` / `5xx`).
- **B. Latency Monitoring:** Gateway `p50`/`p95`/`p99` latency via `http_request_duration_seconds_bucket`, plus upstream proxy `p95` by `route_id` via `gateway_proxy_request_duration_seconds_bucket`.
- **C. Upstream & Load Balancing:** `gateway_upstream_instance_health` (`1=Healthy`, `0=Unhealthy`), `gateway_load_balancer_selections_total` rate, and 5m upstream errors, timeouts, retries, and failovers.
- **D. Circuit Breakers:** `gateway_upstream_circuit_breaker_state` (`0=CLOSED`, `1=OPEN`, `2=HALF_OPEN`) and `gateway_upstream_circuit_breaker_transitions_total`.
- **E. Redis & Rate Limiting:** `redis_circuit_breaker_state`, `rate_limit_hits_total`, `rate_limit_redis_failures_total`, and `rate_limit_fallback_total`.
- **F. Background Workers & Queues:** `worker_running` (`log`, `aggregation`), `log_queue_size`, `log_queue_dropped_total`, `log_flush_failures_total`, and `aggregation_failures_total`.

*(Host CPU, RSS memory, and SQLAlchemy pool metrics are intentionally omitted because `sentinelstack/monitoring/metrics.py` does not emit them.)*

## 8. Alert Configuration
[`infra/grafana/alerts/sentinelstack-alerts.yml`](../infra/grafana/alerts/sentinelstack-alerts.yml) defines 6 alert rules using 5-minute `for:` windows to avoid Render Free cold-start noise:
1. `SentinelStackHigh5xxErrorRate` (`> 5%` with `> 0.05 req/s` traffic for `5m`)
2. `SentinelStackHighP95Latency` (`p95 > 2.0s` for `5m`)
3. `SentinelStackUpstreamInstanceUnhealthy` (`gateway_upstream_instance_health == 0` for `5m`)
4. `SentinelStackUpstreamCircuitBreakerOpen` (`gateway_upstream_circuit_breaker_state == 1` for `5m`)
5. `SentinelStackRedisCircuitBreakerOpen` (`redis_circuit_breaker_state == 1` for `5m`)
6. `SentinelStackLogQueueSaturationOrFlushFailure` (`log_queue_size > 8000` or `log_flush_failures_total` increase over `5m`)

Import or recreate these expressions in **Grafana Cloud → Alerting → Alert rules** and attach your preferred contact point in the Grafana UI.

## 9. Local Testing Instructions
1. Start SentinelStack locally (`uvicorn sentinelstack.gateway.main:app --port 8000`).
2. Run [`infra/docker-compose.yml`](../infra/docker-compose.yml) / local Prometheus (`infra/prometheus.yml`) or Grafana Alloy (`alloy run infra/grafana/alloy/config.alloy`) with env vars set.
3. Validate dashboard JSON and alert YAML locally via `pytest tests/unit/test_grafana_observability.py -v`.

## 10. Production Deployment Instructions
1. Set `METRICS_AUTH_TOKEN` in Render (`sentinelstack-gateway`).
2. Configure Grafana Cloud **Metrics Endpoint** scrape job pointing to `https://sentinelstack-gateway.onrender.com/metrics` with that Bearer token.
3. Import `sentinelstack-overview.json` into Grafana Cloud.

## 11. Troubleshooting
- **`401 Unauthorized` on `/metrics`:** Confirm `METRICS_AUTH_TOKEN` in Render matches the Bearer token in Grafana Cloud / Alloy.
- **No data during idle periods:** Render Free sleeps after 15m of inactivity unless scraped; hosted `60s` scrapes will wake/keep Render active while scraping is enabled.
- **`NaN` on 5xx error rate:** Normal when traffic is zero; dashboard uses `clamp_min(..., 1e-9)` so panels render `0%` instead of `NaN`.

## 12. Free-Tier Limitations
- **Grafana Cloud Free:** 10,000 active metric series/month, 14-day retention, hard cap with no overage billing.
- **Render Free:** No sidecar containers; cold starts (30–50s) if scraped infrequently, or active awake time if scraped every 60s.

## 13. Verification Status & Live Check
- **Implemented in repository:** Alloy config, Grafana dashboard JSON, provisioning YAML, alert rules YAML, and unit validation tests.
- **Verified in production:** Live Render `/metrics` exposition, Prometheus metric names/labels, and Neon/Upstash telemetry (Phase 8).
- **Not yet verified:** Live Grafana Cloud ingestion, dashboard rendering, and alert evaluation in your Grafana Cloud account (requires manual Grafana Cloud setup and `METRICS_AUTH_TOKEN` configuration).
- **How to verify once configured:** In Grafana Cloud **Explore**, run `sum(http_requests_total)` and `gateway_upstream_instance_health` and confirm live values appear.
