import asyncio
import sys
from urllib.parse import urlsplit, urlunsplit
import asyncpg
from sentinelstack.config import settings


def _to_asyncpg_dsn(database_url: str) -> str:
    if database_url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + database_url[len("postgresql+asyncpg://"):]
    return database_url


def _redact_dsn(dsn: str) -> str:
    parsed = urlsplit(dsn)
    if parsed.password is None:
        return dsn
    netloc = parsed.hostname or ""
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    if parsed.username:
        netloc = f"{parsed.username}:***@{netloc}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


async def test_conn():
    raw_url = (settings.DATABASE_URL or "").strip()
    if not raw_url:
        print("ERROR: DATABASE_URL is not configured.")
        sys.exit(1)

    connection_url = _to_asyncpg_dsn(raw_url)
    print(f"DEBUG: Attempting to connect to '{_redact_dsn(connection_url)}'")
    try:
        conn = await asyncpg.connect(connection_url)
        print("SUCCESS: Connection established!")
        await conn.close()
    except Exception as e:
        print(f"FAILURE: Could not connect to DB.\nError: {e}")
        import socket
        try:
            print(f"DEBUG: Resolver test for 127.0.0.1: {socket.gethostbyname('127.0.0.1')}")
        except Exception as se:
            print(f"DEBUG: Resolver failed: {se}")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(test_conn())
