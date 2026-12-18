from fastapi import APIRouter, HTTPException, Request, status
from starlette.responses import JSONResponse

from sentinelstack.config import settings
from sentinelstack.gateway.context import get_context
from sentinelstack.proxy.config import ALLOWED_HTTP_METHODS, RouteRegistry
from sentinelstack.proxy.service import (
    create_proxy_client,
    get_raw_request_path,
    proxy_service,
)
from sentinelstack.proxy.upstream import UpstreamManager

router = APIRouter(tags=["Gateway Proxy"])


def _get_registry(request: Request) -> RouteRegistry:
    registry = getattr(request.app.state, "route_registry", None)
    if registry is None:
        registry = settings.build_route_registry()
        request.app.state.route_registry = registry
    return registry


def _get_client(request: Request):
    client = getattr(request.app.state, "proxy_client", None)
    if client is None:
        client = create_proxy_client()
        request.app.state.proxy_client = client
    return client


def _get_upstream_manager(request: Request, registry: RouteRegistry) -> UpstreamManager:
    manager = getattr(request.app.state, "upstream_manager", None)
    if manager is None:
        manager = UpstreamManager(registry.upstreams.values())
        request.app.state.upstream_manager = manager
    return manager


def _has_path_traversal(raw_path: str) -> bool:
    if "\\" in raw_path:
        return True
    lower = raw_path.lower()
    if "%2e" in lower or "%5c" in lower:
        return True
    for seg in raw_path.split("/"):
        if seg in {".", ".."}:
            return True
    return False


@router.api_route(
    "/{full_path:path}",
    methods=sorted(ALLOWED_HTTP_METHODS),
    include_in_schema=False,
)
async def proxy_catch_all(request: Request, full_path: str = ""):
    registry = _get_registry(request)
    raw_path = get_raw_request_path(request)
    if _has_path_traversal(raw_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid request path.",
        )
    matched, allowed_methods = registry.resolve(raw_path, request.method)

    if matched is None:
        if allowed_methods:
            return JSONResponse(
                status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
                content={"detail": "Method not allowed for this route."},
                headers={"Allow": ", ".join(allowed_methods)},
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Route not found.",
        )

    if not matched.route.enabled:
        request.state.proxy_route_label = matched.route.path_prefix
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Route is currently disabled."},
        )

    request.state.proxy_route_label = matched.route.path_prefix

    if matched.route.require_auth:
        ctx = get_context()
        if not ctx or not ctx.user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required for this route.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    client = _get_client(request)
    manager = _get_upstream_manager(request, registry)
    pool = manager.get_pool(matched.upstream.id)
    return await proxy_service.forward(
        request=request,
        matched=matched,
        client=client,
        pool=pool,
    )
