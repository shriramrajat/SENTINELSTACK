import asyncio
from functools import lru_cache
import logging
import time
from typing import AsyncIterator, Optional, Union
import httpx
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from sentinelstack.config import settings
from sentinelstack.gateway.context import get_context
from sentinelstack.monitoring.metrics import (
    GATEWAY_ACTIVE_PROXY_REQUESTS,
    GATEWAY_NO_HEALTHY_UPSTREAM_TOTAL,
    GATEWAY_PROXY_FAILOVERS_TOTAL,
    GATEWAY_PROXY_INSTANCE_REQUESTS_TOTAL,
    GATEWAY_PROXY_REQUEST_DURATION_SECONDS,
    GATEWAY_PROXY_REQUESTS_TOTAL,
    GATEWAY_PROXY_RETRIES_TOTAL,
    GATEWAY_UPSTREAM_ERRORS_TOTAL,
    GATEWAY_UPSTREAM_TIMEOUTS_TOTAL,
)
from sentinelstack.proxy.config import MatchedRoute, rewrite_request_path
from sentinelstack.proxy.headers import (
    build_upstream_headers,
    filter_upstream_response_headers,
)
from sentinelstack.proxy.upstream import UpstreamInstanceState, UpstreamPool

logger = logging.getLogger(__name__)

MAX_RETRYABLE_BODY_BYTES = 1_048_576  # 1 MiB


def _status_class(status_code: int) -> str:
    return f"{status_code // 100}xx"


def create_proxy_client() -> httpx.AsyncClient:
    """Create a pooled, non-redirecting AsyncClient for upstream proxying."""
    limits = httpx.Limits(
        max_connections=settings.PROXY_MAX_CONNECTIONS,
        max_keepalive_connections=settings.PROXY_MAX_KEEPALIVE_CONNECTIONS,
        keepalive_expiry=settings.PROXY_KEEPALIVE_EXPIRY_SECONDS,
    )
    timeout = httpx.Timeout(
        connect=settings.PROXY_CONNECT_TIMEOUT_SECONDS,
        read=settings.PROXY_READ_TIMEOUT_SECONDS,
        write=settings.PROXY_WRITE_TIMEOUT_SECONDS,
        pool=settings.PROXY_POOL_TIMEOUT_SECONDS,
    )
    return httpx.AsyncClient(
        limits=limits,
        timeout=timeout,
        follow_redirects=False,
    )


@lru_cache(maxsize=64)
def _build_timeout(
    connect: float, read: float, write: float, pool: float
) -> httpx.Timeout:
    return httpx.Timeout(connect=connect, read=read, write=write, pool=pool)


def resolve_timeout(matched: MatchedRoute) -> httpx.Timeout:
    """Resolve effective timeout: route override -> upstream override -> global defaults."""
    override = matched.route.timeout_seconds or matched.upstream.timeout_seconds
    if override is not None:
        return _build_timeout(
            connect=min(settings.PROXY_CONNECT_TIMEOUT_SECONDS, override),
            read=override,
            write=override,
            pool=settings.PROXY_POOL_TIMEOUT_SECONDS,
        )
    return _build_timeout(
        connect=settings.PROXY_CONNECT_TIMEOUT_SECONDS,
        read=settings.PROXY_READ_TIMEOUT_SECONDS,
        write=settings.PROXY_WRITE_TIMEOUT_SECONDS,
        pool=settings.PROXY_POOL_TIMEOUT_SECONDS,
    )


async def _iter_request_body(request: Request, max_bytes: int) -> AsyncIterator[bytes]:
    total = 0
    async for chunk in request.stream():
        if chunk:
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Request body exceeds maximum allowed size.")
            yield chunk


def get_raw_request_path(request: Request) -> str:
    raw_path_bytes = request.scope.get("raw_path")
    if isinstance(raw_path_bytes, (bytes, bytearray)) and raw_path_bytes:
        return raw_path_bytes.decode("ascii", errors="replace")
    return request.url.path


def _has_request_body(request: Request) -> bool:
    if request.method.upper() in {"GET", "HEAD"}:
        return False
    if "transfer-encoding" in request.headers:
        return True
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            return int(content_length) > 0
        except ValueError:
            return True
    return False


def _build_target_url(
    request: Request,
    matched: MatchedRoute,
    instance_base_url: str,
) -> str:
    incoming_path = get_raw_request_path(request)
    rewritten = rewrite_request_path(
        incoming_path=incoming_path,
        matched_prefix=matched.matched_prefix,
        rewrite_prefix=matched.route.rewrite_prefix,
    )
    target = f"{instance_base_url}{rewritten}"
    query = request.url.query
    if query:
        target = f"{target}?{query}"
    return target


class ProxyService:
    """Executes streaming HTTP reverse-proxy requests with load balancing, circuit breaking, and safe retries."""

    async def forward(
        self,
        request: Request,
        matched: MatchedRoute,
        client: httpx.AsyncClient,
        pool: Optional[UpstreamPool] = None,
    ) -> Response:
        route_id = matched.route.id
        upstream_id = matched.upstream.id
        method = request.method.upper()
        ctx = get_context()
        request_id = ctx.request_id if ctx else "unknown"
        client_ip = ctx.client_ip if ctx else "unknown"

        active_pool = pool or UpstreamPool(matched.upstream)
        has_body = _has_request_body(request)
        max_body_bytes = settings.PROXY_MAX_REQUEST_BODY_BYTES
        if has_body:
            raw_cl_check = request.headers.get("content-length")
            if raw_cl_check is not None:
                try:
                    if int(raw_cl_check) > max_body_bytes:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": "Request payload too large."},
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header."},
                    )

        is_chunked = "transfer-encoding" in request.headers
        method_retryable = method in matched.route.retry_methods and matched.route.max_retries > 0

        buffered_body: Optional[bytes] = None
        can_retry = False

        if method_retryable:
            if not has_body:
                can_retry = True
            elif not is_chunked:
                raw_cl = request.headers.get("content-length")
                try:
                    cl_val = int(raw_cl) if raw_cl is not None else -1
                except ValueError:
                    cl_val = -1
                if 0 < cl_val <= MAX_RETRYABLE_BODY_BYTES:
                    buffered_body = await request.body()
                    can_retry = True

        max_attempts = 1 + (matched.route.max_retries if can_retry else 0)
        tried_instances: set[str] = set()
        last_failure_response: Optional[Response] = None
        timeout = resolve_timeout(matched)
        overall_start = time.monotonic()

        for attempt in range(max_attempts):
            instance: Optional[UpstreamInstanceState] = await active_pool.select_instance(
                exclude_ids=tried_instances
            )
            if instance is None:
                if attempt == 0:
                    GATEWAY_NO_HEALTHY_UPSTREAM_TOTAL.labels(upstream_id=upstream_id).inc()
                    GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                        route_id=route_id,
                        upstream_id=upstream_id,
                        method=method,
                        status_class="5xx",
                    ).inc()
                    logger.warning(
                        "No healthy upstream available request_id=%s route_id=%s upstream_id=%s method=%s status=503",
                        request_id,
                        route_id,
                        upstream_id,
                        method,
                    )
                    return JSONResponse(
                        status_code=503,
                        content={"detail": "No healthy upstream instances available."},
                    )
                break

            tried_instances.add(instance.config.id)
            if attempt > 0:
                GATEWAY_PROXY_RETRIES_TOTAL.labels(
                    route_id=route_id, upstream_id=upstream_id
                ).inc()
                GATEWAY_PROXY_FAILOVERS_TOTAL.labels(
                    route_id=route_id, upstream_id=upstream_id
                ).inc()
                logger.info(
                    "Proxy failover retry request_id=%s route_id=%s upstream_id=%s instance_id=%s attempt=%d",
                    request_id,
                    route_id,
                    upstream_id,
                    instance.config.id,
                    attempt + 1,
                )

            target_url = _build_target_url(request, matched, instance.config.base_url)
            req_headers = build_upstream_headers(
                request.headers,
                upstream_base_url=instance.config.base_url,
                client_ip=client_ip,
                request_id=request_id,
                request_scheme=request.url.scheme,
                preserve_host=matched.upstream.preserve_host,
                forward_auth_headers=matched.upstream.forward_auth_headers,
            )

            body_content: Optional[Union[bytes, AsyncIterator[bytes]]] = None
            if buffered_body is not None:
                body_content = buffered_body
            elif has_body:
                body_content = _iter_request_body(request, max_body_bytes)

            upstream_req = client.build_request(
                method=method,
                url=target_url,
                headers=req_headers,
                content=body_content,
                timeout=timeout,
            )

            GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                route_id=route_id, upstream_id=upstream_id
            ).inc()
            stream_handed_off = False

            try:
                upstream_resp = await client.send(upstream_req, stream=True)
                stream_handed_off = True
            except httpx.TimeoutException as exc:
                await instance.circuit_breaker.record_failure(type(exc).__name__)
                is_connect_timeout = isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout))
                retryable_failure = can_retry and (is_connect_timeout or matched.route.retry_on_timeout)
                GATEWAY_UPSTREAM_TIMEOUTS_TOTAL.labels(
                    route_id=route_id, upstream_id=upstream_id
                ).inc()
                GATEWAY_UPSTREAM_ERRORS_TOTAL.labels(
                    route_id=route_id, upstream_id=upstream_id, error_type="timeout"
                ).inc()
                last_failure_response = JSONResponse(
                    status_code=504,
                    content={"detail": "Upstream request timed out."},
                )
                if retryable_failure and (attempt + 1) < max_attempts:
                    continue
                duration = time.monotonic() - overall_start
                GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                    route_id=route_id,
                    upstream_id=upstream_id,
                    method=method,
                    status_class="5xx",
                ).inc()
                GATEWAY_PROXY_REQUEST_DURATION_SECONDS.labels(
                    route_id=route_id, upstream_id=upstream_id, method=method
                ).observe(duration)
                logger.warning(
                    "Proxy timeout request_id=%s route_id=%s upstream_id=%s instance_id=%s method=%s status=504 duration_ms=%.2f failure_category=timeout exc=%s",
                    request_id,
                    route_id,
                    upstream_id,
                    instance.config.id,
                    method,
                    duration * 1000,
                    type(exc).__name__,
                )
                return last_failure_response
            except httpx.RequestError as exc:
                await instance.circuit_breaker.record_failure(type(exc).__name__)
                error_cat = "connect_error" if isinstance(exc, httpx.ConnectError) else "request_error"
                retryable_failure = can_retry and isinstance(exc, httpx.ConnectError)
                GATEWAY_UPSTREAM_ERRORS_TOTAL.labels(
                    route_id=route_id, upstream_id=upstream_id, error_type=error_cat
                ).inc()
                last_failure_response = JSONResponse(
                    status_code=502,
                    content={"detail": "Upstream service unavailable."},
                )
                if retryable_failure and (attempt + 1) < max_attempts:
                    continue
                duration = time.monotonic() - overall_start
                GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                    route_id=route_id,
                    upstream_id=upstream_id,
                    method=method,
                    status_class="5xx",
                ).inc()
                GATEWAY_PROXY_REQUEST_DURATION_SECONDS.labels(
                    route_id=route_id, upstream_id=upstream_id, method=method
                ).observe(duration)
                logger.warning(
                    "Proxy upstream failure request_id=%s route_id=%s upstream_id=%s instance_id=%s method=%s status=502 duration_ms=%.2f failure_category=%s exc=%s",
                    request_id,
                    route_id,
                    upstream_id,
                    instance.config.id,
                    method,
                    duration * 1000,
                    error_cat,
                    type(exc).__name__,
                )
                return last_failure_response
            except ValueError as exc:
                if "maximum allowed size" in str(exc):
                    await instance.circuit_breaker.release_probe()
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request payload too large."},
                    )
                await instance.circuit_breaker.release_probe()
                raise
            except ClientDisconnect:
                await instance.circuit_breaker.release_probe()
                duration = time.monotonic() - overall_start
                GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                    route_id=route_id,
                    upstream_id=upstream_id,
                    method=method,
                    status_class="4xx",
                ).inc()
                GATEWAY_PROXY_REQUEST_DURATION_SECONDS.labels(
                    route_id=route_id, upstream_id=upstream_id, method=method
                ).observe(duration)
                logger.info(
                    "Downstream client disconnected during request body streaming request_id=%s route_id=%s upstream_id=%s",
                    request_id,
                    route_id,
                    upstream_id,
                )
                return Response(status_code=499)
            except BaseException:
                await instance.circuit_breaker.release_probe()
                raise
            finally:
                if not stream_handed_off:
                    GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                        route_id=route_id, upstream_id=upstream_id
                    ).dec()

            # Upstream response headers received: update circuit breaker and stream response.
            if upstream_resp.status_code in {502, 503, 504}:
                await instance.circuit_breaker.record_failure(
                    f"status_{upstream_resp.status_code}"
                )
            else:
                await instance.circuit_breaker.record_success()

            GATEWAY_PROXY_INSTANCE_REQUESTS_TOTAL.labels(
                upstream_id=upstream_id,
                instance_id=instance.config.id,
                method=method,
                status_class=_status_class(upstream_resp.status_code),
            ).inc()

            decoded_raw = [
                (
                    k.decode("latin-1") if isinstance(k, bytes) else k,
                    v.decode("latin-1") if isinstance(v, bytes) else v,
                )
                for k, v in upstream_resp.headers.raw
            ]
            resp_headers = filter_upstream_response_headers(decoded_raw)

            async def _stream_body(
                resp: httpx.Response = upstream_resp,
                inst: UpstreamInstanceState = instance,
            ) -> AsyncIterator[bytes]:
                failure_cat = "none"
                try:
                    async for chunk in resp.aiter_raw():
                        yield chunk
                except asyncio.CancelledError:
                    failure_cat = "client_cancelled"
                    raise
                except (httpx.StreamClosed, httpx.ReadError, httpx.RemoteProtocolError) as exc:
                    failure_cat = "stream_error"
                    GATEWAY_UPSTREAM_ERRORS_TOTAL.labels(
                        route_id=route_id, upstream_id=upstream_id, error_type="stream_error"
                    ).inc()
                    logger.warning(
                        "Upstream stream interrupted request_id=%s route_id=%s upstream_id=%s instance_id=%s exc=%s",
                        request_id,
                        route_id,
                        upstream_id,
                        inst.config.id,
                        type(exc).__name__,
                    )
                finally:
                    await resp.aclose()
                    duration = time.monotonic() - overall_start
                    GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                        route_id=route_id, upstream_id=upstream_id
                    ).dec()
                    GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                        route_id=route_id,
                        upstream_id=upstream_id,
                        method=method,
                        status_class=_status_class(resp.status_code),
                    ).inc()
                    GATEWAY_PROXY_REQUEST_DURATION_SECONDS.labels(
                        route_id=route_id, upstream_id=upstream_id, method=method
                    ).observe(duration)
                    logger.info(
                        "Proxy request completed request_id=%s route_id=%s upstream_id=%s instance_id=%s method=%s status=%d duration_ms=%.2f failure_category=%s",
                        request_id,
                        route_id,
                        upstream_id,
                        inst.config.id,
                        method,
                        resp.status_code,
                        duration * 1000,
                        failure_cat,
                    )

            response = StreamingResponse(
                content=_stream_body(),
                status_code=upstream_resp.status_code,
            )
            for k, v in resp_headers:
                response.headers.append(k, v)
            return response

        # Exhausted retries because no further healthy instances were available
        duration = time.monotonic() - overall_start
        GATEWAY_PROXY_REQUESTS_TOTAL.labels(
            route_id=route_id,
            upstream_id=upstream_id,
            method=method,
            status_class="5xx",
        ).inc()
        GATEWAY_PROXY_REQUEST_DURATION_SECONDS.labels(
            route_id=route_id, upstream_id=upstream_id, method=method
        ).observe(duration)
        return last_failure_response or JSONResponse(
            status_code=503,
            content={"detail": "No healthy upstream instances available."},
        )


proxy_service = ProxyService()
