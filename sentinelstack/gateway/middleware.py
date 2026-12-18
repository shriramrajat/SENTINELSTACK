import uuid
import time
import datetime

from redis.exceptions import RedisError
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from jose import jwt, JWTError

from sentinelstack.config import settings
from sentinelstack.gateway.client_ip import resolve_client_ip
from sentinelstack.gateway.context import RequestCtx, set_context, reset_context
from sentinelstack.rate_limit.resilience import (
    MAX_FALLBACK_IPS,
    FALLBACK_RATES,
    check_emergency_limit,
    RedisCircuitBreaker,
)
from sentinelstack.rate_limit.service import rate_limiter
from sentinelstack.logging.service import log_service
from sentinelstack.monitoring.metrics import (
    HTTP_REQUESTS_TOTAL,
    HTTP_REQUEST_DURATION_SECONDS,
    RATE_LIMIT_HITS,
    RATE_LIMIT_REDIS_FAILURES_TOTAL,
    RATE_LIMIT_FALLBACK_TOTAL,
    SYSTEM_ERRORS,
    LOG_QUEUE_SIZE
)

redis_circuit_breaker = RedisCircuitBreaker(
    cooldown_seconds=settings.REDIS_CIRCUIT_BREAKER_SECONDS
)


def resolve_route_label(request: Request) -> str:
    """
    Resolve a bounded Prometheus route template for `request`.
    Returns the matched FastAPI/Starlette route path (e.g. '/auth/login',
    '/admin/users/{user_id}'), the matched proxy route prefix, or 'unmatched'
    for 404/unrouted paths so raw URLs never create unbounded metric cardinality.
    """
    proxy_label = getattr(request.state, "proxy_route_label", None)
    if proxy_label:
        return proxy_label

    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if route_path:
        if route_path == "/{full_path:path}":
            return "unmatched"
        return route_path

    app = request.scope.get("app")
    router = getattr(app, "router", None)
    routes = getattr(router, "routes", None)
    if routes:
        for candidate in routes:
            try:
                match, _ = candidate.matches(request.scope)
            except Exception:
                continue
            if match == Match.FULL:
                candidate_path = getattr(candidate, "path", None)
                if candidate_path:
                    return candidate_path

    return "unmatched"


class RequestContextMiddleware:
    """Pure ASGI middleware for request context, trusted IP, JWT, rate limiting, metrics, and logging."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start_time = time.perf_counter()
        request = Request(scope)

        # 1. Generate Request ID & Resolve Trusted Client IP
        request_id = str(uuid.uuid4())
        client_ip = resolve_client_ip(
            request,
            settings.trusted_proxy_networks,
            trust_fly_client_ip=settings.TRUST_FLY_CLIENT_IP,
        )

        # 2. Attempt Identity Extraction (Optimistic — failures are silent)
        user_id = None
        role = None
        tier = None
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ")[1]
            try:
                # Verify signature only (CPU-bound but fast; no DB hit)
                payload = jwt.decode(
                    token,
                    settings.SECRET_KEY,
                    algorithms=[settings.ALGORITHM],
                )
                user_id = payload.get("sub")
                role = payload.get("role")
                tier = payload.get("tier", "free")
            except JWTError:
                # Invalid/Expired token → treat as anonymous
                pass

        # 3. Create Context
        ctx = RequestCtx(
            request_id=request_id,
            client_ip=client_ip,
            user_id=user_id,
            role=role,
            tier=tier,
            path=request.url.path,
            method=request.method,
        )
        ctx_token = set_context(ctx)

        status_code = 500
        used_fallback_limiter = False

        try:
            # 4. Rate Limit Check (Identity-Aware)
            if ctx.path not in ["/health", "/docs", "/openapi.json", "/metrics"] and \
               not ctx.path.startswith(("/stats", "/dashboard", "/static")):

                redis_unavailable = False
                if await redis_circuit_breaker.should_attempt_redis():
                    try:
                        allowed, headers = await rate_limiter.check_request(ctx)
                        await redis_circuit_breaker.record_success()
                        if not allowed:
                            status_code = 429
                            RATE_LIMIT_HITS.labels(path=resolve_route_label(request)).inc()
                            resp = JSONResponse(
                                status_code=429,
                                content={"detail": "Rate limit exceeded"},
                                headers=headers,
                            )
                            await resp(scope, receive, send)
                            return
                    except (RedisError, TimeoutError, ConnectionError, OSError) as exc:
                        RATE_LIMIT_REDIS_FAILURES_TOTAL.inc()
                        await redis_circuit_breaker.record_failure(exc)
                        redis_unavailable = True
                    except BaseException:
                        await redis_circuit_breaker.release_probe()
                        raise
                else:
                    redis_unavailable = True

                if redis_unavailable:
                    mode = settings.RATE_LIMIT_FAILURE_MODE
                    if mode == "fail_closed":
                        status_code = 503
                        RATE_LIMIT_FALLBACK_TOTAL.labels(mode="fail_closed", outcome="rejected").inc()
                        retry_after = str(max(1, int(settings.REDIS_CIRCUIT_BREAKER_SECONDS)))
                        resp = JSONResponse(
                            status_code=503,
                            content={"detail": "Rate limiting service unavailable."},
                            headers={"Retry-After": retry_after},
                        )
                        await resp(scope, receive, send)
                        return
                    if mode == "fail_open":
                        RATE_LIMIT_FALLBACK_TOTAL.labels(mode="fail_open", outcome="allowed").inc()
                    else:
                        used_fallback_limiter = True
                        if not check_emergency_limit(ctx.client_ip):
                            status_code = 429
                            RATE_LIMIT_HITS.labels(path=resolve_route_label(request)).inc()
                            RATE_LIMIT_FALLBACK_TOTAL.labels(mode="fallback", outcome="rejected").inc()
                            resp = JSONResponse(
                                status_code=429,
                                content={"detail": "Emergency rate limit exceeded. Service degraded."},
                                headers={
                                    "X-RateLimit-Fallback": "True",
                                    "X-RateLimit-Limit": "10",
                                    "X-RateLimit-Remaining": "0",
                                    "Retry-After": "6",
                                },
                            )
                            await resp(scope, receive, send)
                            return
                        RATE_LIMIT_FALLBACK_TOTAL.labels(mode="fallback", outcome="allowed").inc()

            # 5. Process Request (pure ASGI send wrapper preserves streaming backpressure)
            async def send_wrapper(message: Message) -> None:
                nonlocal status_code
                if message["type"] == "http.response.start":
                    status_code = message["status"]
                    headers = MutableHeaders(scope=message)
                    headers["X-Request-ID"] = request_id
                    headers.setdefault("X-Content-Type-Options", "nosniff")
                    headers.setdefault("X-Frame-Options", "DENY")
                    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                    if used_fallback_limiter:
                        headers["X-RateLimit-Fallback"] = "True"
                await send(message)

            await self.app(scope, receive, send_wrapper)

        except Exception as exc:
            # 6. Capture internal errors
            status_code = 500
            SYSTEM_ERRORS.labels(
                path=resolve_route_label(request),
                error_type=type(exc).__name__,
            ).inc()
            raise

        finally:
            # 7. Metrics & Logging (always runs)
            duration = time.perf_counter() - start_time
            route_label = resolve_route_label(request)

            HTTP_REQUESTS_TOTAL.labels(
                method=ctx.method,
                path=route_label,
                status_code=status_code,
            ).inc()

            HTTP_REQUEST_DURATION_SECONDS.labels(
                method=ctx.method,
                path=route_label,
            ).observe(duration)

            # Async logging — fire-and-forget, never blocks the request
            if ctx.path not in ["/health", "/metrics"]:
                log_data = {
                    "request_id": ctx.request_id,
                    "timestamp": datetime.datetime.utcnow(),
                    "client_ip": ctx.client_ip,
                    "user_id": ctx.user_id,
                    "method": ctx.method,
                    "path": ctx.path,
                    "status_code": status_code,
                    "latency_ms": duration * 1000,
                    "error_flag": status_code >= 400,
                }
                log_service.log_request(log_data)
            elif hasattr(log_service, "queue"):
                LOG_QUEUE_SIZE.set(log_service.queue.qsize())

            reset_context(ctx_token)