import asyncio
import logging
import time
from typing import AsyncIterator, Optional
import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from sentinelstack.config import settings
from sentinelstack.gateway.context import get_context
from sentinelstack.monitoring.metrics import (
    GATEWAY_ACTIVE_PROXY_REQUESTS,
    GATEWAY_PROXY_REQUEST_DURATION_SECONDS,
    GATEWAY_PROXY_REQUESTS_TOTAL,
    GATEWAY_UPSTREAM_ERRORS_TOTAL,
    GATEWAY_UPSTREAM_TIMEOUTS_TOTAL,
)
from sentinelstack.proxy.config import MatchedRoute, rewrite_request_path
from sentinelstack.proxy.headers import (
    build_upstream_headers,
    filter_upstream_response_headers,
)

logger = logging.getLogger(__name__)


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


def resolve_timeout(matched: MatchedRoute) -> httpx.Timeout:
    """Resolve effective timeout: route override -> upstream override -> global defaults."""
    override = matched.route.timeout_seconds or matched.upstream.timeout_seconds
    if override is not None:
        return httpx.Timeout(
            connect=min(settings.PROXY_CONNECT_TIMEOUT_SECONDS, override),
            read=override,
            write=override,
            pool=settings.PROXY_POOL_TIMEOUT_SECONDS,
        )
    return httpx.Timeout(
        connect=settings.PROXY_CONNECT_TIMEOUT_SECONDS,
        read=settings.PROXY_READ_TIMEOUT_SECONDS,
        write=settings.PROXY_WRITE_TIMEOUT_SECONDS,
        pool=settings.PROXY_POOL_TIMEOUT_SECONDS,
    )


async def _iter_request_body(request: Request) -> AsyncIterator[bytes]:
    async for chunk in request.stream():
        if chunk:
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


def _build_target_url(request: Request, matched: MatchedRoute) -> str:
    incoming_path = get_raw_request_path(request)

    rewritten = rewrite_request_path(
        incoming_path=incoming_path,
        matched_prefix=matched.matched_prefix,
        rewrite_prefix=matched.route.rewrite_prefix,
    )
    target = f"{matched.upstream.base_url}{rewritten}"
    query = request.url.query
    if query:
        target = f"{target}?{query}"
    return target


class ProxyService:
    """Executes streaming HTTP reverse-proxy requests against configured upstreams."""

    async def forward(
        self,
        request: Request,
        matched: MatchedRoute,
        client: httpx.AsyncClient,
    ) -> Response:
        route_id = matched.route.id
        upstream_id = matched.upstream.id
        method = request.method.upper()
        ctx = get_context()
        request_id = ctx.request_id if ctx else "unknown"
        client_ip = ctx.client_ip if ctx else "unknown"

        target_url = _build_target_url(request, matched)
        req_headers = build_upstream_headers(
            request.headers,
            upstream_base_url=matched.upstream.base_url,
            client_ip=client_ip,
            request_id=request_id,
            request_scheme=request.url.scheme,
            preserve_host=matched.upstream.preserve_host,
            forward_auth_headers=matched.upstream.forward_auth_headers,
        )

        body_stream: Optional[AsyncIterator[bytes]] = None
        if _has_request_body(request):
            body_stream = _iter_request_body(request)

        timeout = resolve_timeout(matched)
        upstream_req = client.build_request(
            method=method,
            url=target_url,
            headers=req_headers,
            content=body_stream,
            timeout=timeout,
        )

        start = time.monotonic()
        GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
            route_id=route_id, upstream_id=upstream_id
        ).inc()
        stream_handed_off = False

        try:
            upstream_resp = await client.send(upstream_req, stream=True)
            stream_handed_off = True
        except httpx.TimeoutException as exc:
            duration = time.monotonic() - start
            GATEWAY_UPSTREAM_TIMEOUTS_TOTAL.labels(
                route_id=route_id, upstream_id=upstream_id
            ).inc()
            GATEWAY_UPSTREAM_ERRORS_TOTAL.labels(
                route_id=route_id, upstream_id=upstream_id, error_type="timeout"
            ).inc()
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
                "Proxy timeout request_id=%s route_id=%s upstream_id=%s method=%s status=504 duration_ms=%.2f failure_category=timeout exc=%s",
                request_id,
                route_id,
                upstream_id,
                method,
                duration * 1000,
                type(exc).__name__,
            )
            return JSONResponse(
                status_code=504,
                content={"detail": "Upstream request timed out."},
            )
        except httpx.RequestError as exc:
            duration = time.monotonic() - start
            error_cat = "connect_error" if isinstance(exc, httpx.ConnectError) else "request_error"
            GATEWAY_UPSTREAM_ERRORS_TOTAL.labels(
                route_id=route_id, upstream_id=upstream_id, error_type=error_cat
            ).inc()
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
                "Proxy upstream failure request_id=%s route_id=%s upstream_id=%s method=%s status=502 duration_ms=%.2f failure_category=%s exc=%s",
                request_id,
                route_id,
                upstream_id,
                method,
                duration * 1000,
                error_cat,
                type(exc).__name__,
            )
            return JSONResponse(
                status_code=502,
                content={"detail": "Upstream service unavailable."},
            )
        finally:
            if not stream_handed_off:
                GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                    route_id=route_id, upstream_id=upstream_id
                ).dec()

        decoded_raw = [
            (
                k.decode("latin-1") if isinstance(k, bytes) else k,
                v.decode("latin-1") if isinstance(v, bytes) else v,
            )
            for k, v in upstream_resp.headers.raw
        ]
        resp_headers = filter_upstream_response_headers(decoded_raw)

        async def _stream_body() -> AsyncIterator[bytes]:
            failure_cat = "none"
            try:
                async for chunk in upstream_resp.aiter_raw():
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
                    "Upstream stream interrupted request_id=%s route_id=%s upstream_id=%s exc=%s",
                    request_id,
                    route_id,
                    upstream_id,
                    type(exc).__name__,
                )
            finally:
                await upstream_resp.aclose()
                duration = time.monotonic() - start
                GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                    route_id=route_id, upstream_id=upstream_id
                ).dec()
                GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                    route_id=route_id,
                    upstream_id=upstream_id,
                    method=method,
                    status_class=_status_class(upstream_resp.status_code),
                ).inc()
                GATEWAY_PROXY_REQUEST_DURATION_SECONDS.labels(
                    route_id=route_id, upstream_id=upstream_id, method=method
                ).observe(duration)
                logger.info(
                    "Proxy request completed request_id=%s route_id=%s upstream_id=%s method=%s status=%d duration_ms=%.2f failure_category=%s",
                    request_id,
                    route_id,
                    upstream_id,
                    method,
                    upstream_resp.status_code,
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


proxy_service = ProxyService()
