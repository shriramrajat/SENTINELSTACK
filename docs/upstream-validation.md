# SentinelStack Phase 8 — Controlled Upstream & Live Proxy Validation

## 1. Controlled Test Upstream (`test_upstream/app.py`)
A minimal, stateless FastAPI service with zero database, Redis, or admin endpoints:
- `GET /health` → `{"status": "healthy", "instance_id": "<INSTANCE_ID>"}`
- `GET /identity` → `{"service": "sentinelstack-test-upstream", "instance_id": "<INSTANCE_ID>"}`
- `GET /echo`, `POST /echo` → echoes method, path, query params, JSON/text body, and sanitized headers (redacting `Authorization`, `Cookie`, `Set-Cookie`, `X-Api-Key`, and any `*secret*`/`*token*`/`*password*` headers)
- `GET /slow?delay_ms=1000` → deterministic async delay (`0..30000` ms) for timeout testing
- `GET /status/{code}` → returns HTTP `code` (`100..599`) for pass-through and circuit-breaker testing

## 2. Render Blueprint Deployment (`render.yaml`)
`render.yaml` defines two independent free-tier upstream web services using the same codebase:
- `sentinelstack-upstream-1` (`plan: free`, `INSTANCE_ID=upstream-1`, `healthCheckPath: /health`)
- `sentinelstack-upstream-2` (`plan: free`, `INSTANCE_ID=upstream-2`, `healthCheckPath: /health`)

After deploying them on Render, copy their HTTPS URLs into `sentinelstack-gateway`'s Render environment variables.

## 3. Exact `PROXY_UPSTREAMS` and `PROXY_ROUTES` Configuration
Set these in **Render Dashboard → `sentinelstack-gateway` → Environment** (replace the two `https://...onrender.com` URLs with your actual deployed upstream URLs):

```json
PROXY_UPSTREAMS=[
  {
    "id": "controlled-upstream",
    "load_balancing": "round_robin",
    "forward_auth_headers": false,
    "instances": [
      {"id": "upstream-1", "base_url": "https://<your-upstream-1>.onrender.com", "weight": 1, "enabled": true},
      {"id": "upstream-2", "base_url": "https://<your-upstream-2>.onrender.com", "weight": 1, "enabled": true}
    ],
    "health_check": {
      "enabled": true,
      "path": "/health",
      "interval_seconds": 30.0,
      "timeout_seconds": 5.0,
      "unhealthy_threshold": 3,
      "healthy_threshold": 2
    },
    "circuit_breaker": {
      "failure_threshold": 5,
      "recovery_timeout_seconds": 30.0,
      "half_open_max_probes": 1
    }
  }
]
```

```json
PROXY_ROUTES=[
  {
    "id": "proxy-test-route",
    "path_prefix": "/proxy-test",
    "upstream_id": "controlled-upstream",
    "rewrite_prefix": "/",
    "methods": ["GET", "POST"],
    "timeout_seconds": 10.0,
    "enabled": true,
    "require_auth": false,
    "max_retries": 1,
    "retry_methods": ["GET"],
    "retry_on_timeout": false
  }
]
```

## 4. Render Free Cold-Start Caveats
- Render Free services sleep after 15 minutes of inactivity and take **30–50s** to wake.
- When an upstream is asleep, `health_check.timeout_seconds: 5.0` will mark it `unhealthy` after `unhealthy_threshold: 3` failed probes until a request or subsequent probe wakes it and `healthy_threshold: 2` consecutive `200` `/health` responses restore it.
- Do **not** add artificial keep-alive pingers to circumvent free-tier sleep policies.

## 5. Live Validation Checklist
1. `GET https://<gateway>/proxy-test/identity` (send twice) → alternates `upstream-1` and `upstream-2` (`round_robin`).
2. `POST https://<gateway>/proxy-test/echo?demo=1` with JSON body + `Authorization: Bearer test` → `200`, echoes body/query, omits `Authorization` (`forward_auth_headers: false` + upstream redaction).
3. `GET https://<gateway>/proxy-test/status/418` → `418`.
4. `GET https://<gateway>/proxy-test/slow?delay_ms=15000` (with `timeout_seconds: 10.0`) → `504`.
5. `GET https://<gateway>/metrics` → `gateway_proxy_requests_total` and `gateway_load_balancer_selections_total` increment.
6. **Vercel Console:** Overview shows `2/2` Upstream Instances; Upstreams, Load Balancing, Circuit Breakers, Request Logs, and Traffic Analytics reflect live proxied traffic.
