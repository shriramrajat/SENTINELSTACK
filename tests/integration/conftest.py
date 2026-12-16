import os
import pytest

# Set explicit test environment before importing application settings/app.
os.environ.setdefault("ENV", "test")

from httpx import AsyncClient, ASGITransport
from sentinelstack.cache import close_redis_client
from sentinelstack.gateway.main import app
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.rate_limit.resilience import FALLBACK_RATES


@pytest.fixture(autouse=True)
async def _isolate_redis_lifecycle():
    """
    Ensure any Redis connections opened during a test are closed on that
    test's active event loop before the loop tears down.
    """
    FALLBACK_RATES.clear()
    await redis_circuit_breaker.reset()
    try:
        yield
    finally:
        FALLBACK_RATES.clear()
        await redis_circuit_breaker.reset()
        await close_redis_client()


@pytest.fixture(scope="function")
async def client():
    """
    Setup an async client on the active test event loop.
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
