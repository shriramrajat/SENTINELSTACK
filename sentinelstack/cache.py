import redis.asyncio as redis
from sentinelstack.config import settings


def create_redis_client(redis_url: str) -> redis.Redis:
    """
    Create an async Redis client compatible with standard `redis://` and
    TLS-enabled Upstash `rediss://` URLs using conservative pool limits.
    """
    return redis.from_url(
        redis_url,
        encoding="utf-8",
        decode_responses=True,
        max_connections=20,
        socket_timeout=2.0,
        socket_connect_timeout=1.5,
        health_check_interval=30,
    )


redis_client = create_redis_client(settings.REDIS_URL)


async def get_client():
    return redis_client


async def close_redis_client() -> None:
    """Close the shared Redis client and disconnect pooled connections on the active loop."""
    await redis_client.aclose()
