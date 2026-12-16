import asyncio
from contextlib import asynccontextmanager, suppress
import logging
from fastapi import FastAPI, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from sentinelstack.admin.router import router as admin_router
from sentinelstack.aggregation.service import aggregation_service
from sentinelstack.ai.router import router as ai_router
from sentinelstack.auth.router import router as auth_router
from sentinelstack.cache import close_redis_client
from sentinelstack.config import settings
from sentinelstack.gateway.context import get_context
from sentinelstack.gateway.middleware import RequestContextMiddleware
from sentinelstack.logging.service import log_service
from sentinelstack.monitoring.logging import SensitiveDataFilter
from sentinelstack.proxy.router import router as proxy_router
from sentinelstack.proxy.service import create_proxy_client
from sentinelstack.stats.router import router as stats_router

logger = logging.getLogger(__name__)
logging.getLogger("sentinelstack").addFilter(SensitiveDataFilter())

WORKER_SHUTDOWN_TIMEOUT_SECONDS = 10.0


async def _stop_worker_task(task: asyncio.Task, name: str, timeout: float) -> None:
    if task.done():
        with suppress(asyncio.CancelledError):
            await task
        return
    try:
        await asyncio.wait_for(task, timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("%s worker did not exit within %.1fs; cancelling.", name, timeout)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    except asyncio.CancelledError:
        with suppress(asyncio.CancelledError):
            await task


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting %s (env=%s)", settings.APP_NAME, settings.ENV)

    existing_tasks = getattr(app.state, "worker_tasks", None) or {}
    task_log = existing_tasks.get("log")
    if task_log is None or task_log.done():
        log_service.prepare_start()
        task_log = asyncio.create_task(log_service.worker(), name="sentinelstack-log-worker")

    task_agg = existing_tasks.get("aggregation")
    if task_agg is None or task_agg.done():
        aggregation_service.prepare_start()
        task_agg = asyncio.create_task(
            aggregation_service.worker(), name="sentinelstack-aggregation-worker"
        )

    app.state.worker_tasks = {"log": task_log, "aggregation": task_agg}
    app.state.route_registry = settings.build_route_registry()
    proxy_client = create_proxy_client()
    app.state.proxy_client = proxy_client

    try:
        yield
    finally:
        logger.info("Shutting down %s", settings.APP_NAME)
        log_service.request_stop()
        aggregation_service.request_stop()

        await _stop_worker_task(task_log, "Log", WORKER_SHUTDOWN_TIMEOUT_SECONDS)
        await _stop_worker_task(task_agg, "Aggregation", WORKER_SHUTDOWN_TIMEOUT_SECONDS)
        app.state.worker_tasks = {}

        if getattr(app.state, "proxy_client", None) is not None:
            try:
                await app.state.proxy_client.aclose()
            except Exception:
                logger.exception("Error closing proxy HTTP client during shutdown.")
            finally:
                app.state.proxy_client = None

        try:
            await close_redis_client()
        except Exception:
            logger.exception("Error closing Redis client during shutdown.")


app = FastAPI(
    title=settings.APP_NAME,
    lifespan=lifespan,
)

app.add_middleware(RequestContextMiddleware)

app.include_router(auth_router)
app.include_router(stats_router)
app.include_router(ai_router)
app.include_router(admin_router)

# Mount static files for dashboard (ensure directory exists)
app.mount("/dashboard", StaticFiles(directory="sentinelstack/static", html=True), name="static")


@app.get("/health")
async def health_check():
    """
    Returns system status and current request context.
    """
    ctx = get_context()
    return {
        "status": "active",
        "env": settings.ENV,
        "request_id": ctx.request_id if ctx else "unknown",
        "your_ip": ctx.client_ip if ctx else "unknown",
    }


@app.get("/metrics")
async def metrics():
    """
    Exposes Prometheus metrics.
    Scraped by Prometheus server every 15s.
    """
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# Catch-all reverse proxy router MUST be registered last so built-in
# gateway endpoints (/health, /metrics, /auth, /stats, /ai, /admin, /dashboard)
# always take precedence.
app.include_router(proxy_router)
