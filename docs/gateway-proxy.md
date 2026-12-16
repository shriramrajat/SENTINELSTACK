# SentinelStack Gateway Reverse Proxy (Phase 2)

SentinelStack routes incoming HTTP traffic through the gateway pipeline (identity resolution, JWT decoding, rate limiting, logging, and Prometheus metrics) and proxies matched requests to configured upstream services.

## Request Lifecycle
1. `RequestContextMiddleware` assigns `X-Request-ID`, resolves the trusted `client_ip`, optimistically decodes any Bearer JWT, and enforces Redis/fallback rate limits.
2. FastAPI matches built-in endpoints (`/health`, `/metrics`, `/auth/*`, `/stats/*`, `/ai/*`, `/admin/*`, `/dashboard`) first.
3. Remaining paths reach the catch-all proxy router (`sentinelstack/proxy/router.py`), which:
   - Resolves the route in `RouteRegistry` (`404` unknown, `405` method mismatch, `503` disabled).
   - Enforces `require_auth` (`401` if unauthenticated).
   - Streams the request and response via `ProxyService` using the lifespan-managed `httpx.AsyncClient`.
4. `RequestContextMiddleware` records `http_requests_total`, `http_request_duration_seconds`, and enqueues `RequestLog`.

## Configuring Upstreams & Routes
Upstreams and routes are configured via operator-controlled JSON environment variables (`PROXY_UPSTREAMS` and `PROXY_ROUTES`), validated eagerly at startup:

```bash
PROXY_UPSTREAMS='[{"id":"users","base_url":"http://users-service:8000","timeout_seconds":10.0}]'
PROXY_ROUTES='[{"id":"users-api","path_prefix":"/api/users","upstream_id":"users","rewrite_prefix":"/users","methods":["GET","POST"],"require_auth":false}]'
```

### Trust Boundary & SSRF Protection
- `PROXY_UPSTREAMS` and `PROXY_ROUTES` are trusted operator configuration only; client input can never supply an upstream URL.
- Only `http` and `https` schemes are allowed; embedded credentials, query strings, fragments, and `..` path segments are rejected.
- `follow_redirects=False` prevents upstream 3xx responses from redirecting the gateway to unintended internal hosts.

## Header Forwarding Policy
- **Stripped on request & response:** RFC 9110 hop-by-hop headers (`Connection`, `Keep-Alive`, `Proxy-Authenticate`, `Proxy-Authorization`, `TE`, `Trailers`, `Transfer-Encoding`, `Upgrade`, `Proxy-Connection`) plus any headers named in `Connection`.
- **Stripped from client request:** Client-supplied `Forwarded`, `X-Forwarded-*`, `X-Real-IP`, `Fly-Client-IP`, and `Content-Length`.
- **Set by gateway:** `Host` (upstream netloc unless `preserve_host=true`), `X-Forwarded-For` (trusted `client_ip`), `X-Forwarded-Proto`, `X-Forwarded-Host`, and `X-Request-ID`.

## Timeouts, Streaming & Error Handling
- Global defaults (`PROXY_CONNECT_TIMEOUT_SECONDS=5.0`, `PROXY_READ_TIMEOUT_SECONDS=30.0`, `PROXY_WRITE_TIMEOUT_SECONDS=30.0`, `PROXY_POOL_TIMEOUT_SECONDS=5.0`) can be overridden per upstream or per route.
- Responses are streamed chunk-by-chunk via `httpx` (`stream=True`) and `StreamingResponse`, with `upstream_resp.aclose()` guaranteed in `finally:` even on client disconnect.
- **Gateway errors:** Unknown route → `404`, disabled route → `503`, upstream connection failure → `502`, upstream timeout → `504`. Upstream 4xx/5xx responses are preserved as-is.

## Local Testing
```bash
pytest tests/unit/test_proxy.py -v
pytest tests/integration/test_proxy_integration.py -v
```
