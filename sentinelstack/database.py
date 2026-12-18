from typing import Any, Dict, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, declarative_base
from sentinelstack.config import settings

_UNSUPPORTED_ASYNCPG_QUERY_PARAMS = frozenset({"sslmode", "channel_binding"})
_SSL_REQUIRED_MODES = frozenset({"require", "verify-ca", "verify-full"})


def prepare_asyncpg_url_and_connect_args(
    database_url: str,
    env: str,
) -> Tuple[str, Dict[str, Any]]:
    """
    Normalize a PostgreSQL URL for SQLAlchemy + asyncpg and derive connect_args.

    - Converts `postgres://` or `postgresql://` to `postgresql+asyncpg://`.
    - Strips libpq query parameters (`sslmode`, `channel_binding`) that asyncpg rejects.
    - Enables SSL (`ssl="require"`) for Neon, Supabase, explicit `sslmode=require`,
      or non-local production hosts.
    """
    parsed = urlsplit(database_url)
    scheme = parsed.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"

    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    sslmode_val = ""
    filtered_pairs = []
    for k, v in query_pairs:
        lk = k.lower()
        if lk == "sslmode":
            sslmode_val = v.strip().lower()
        if lk in _UNSUPPORTED_ASYNCPG_QUERY_PARAMS:
            continue
        filtered_pairs.append((k, v))

    cleaned_url = urlunsplit(
        (scheme, parsed.netloc, parsed.path, urlencode(filtered_pairs), parsed.fragment)
    )

    hostname = (parsed.hostname or "").lower()
    is_local_host = hostname in {"localhost", "127.0.0.1", "db", ""}
    is_cloud_db = (
        sslmode_val in _SSL_REQUIRED_MODES
        or hostname.endswith(".neon.tech")
        or "neon.tech" in hostname
        or "supabase.co" in hostname
        or (env.strip().lower() in {"production", "prod"} and not is_local_host)
    )

    connect_args: Dict[str, Any] = {
        "ssl": "require" if is_cloud_db else False,
        "statement_cache_size": 0,
        "prepared_statement_cache_size": 0,
    }
    return cleaned_url, connect_args


_db_url, _connect_args = prepare_asyncpg_url_and_connect_args(
    settings.DATABASE_URL, settings.ENV
)

# 1. Create the Async Engine (conservative pool sizing for single 512 MB instance + Neon auto-suspend)
engine = create_async_engine(
    _db_url,
    echo=False,
    future=True,
    pool_size=5,
    max_overflow=5,
    pool_timeout=10,
    pool_recycle=300,
    pool_pre_ping=True,
    connect_args=_connect_args,
)

# 2. Create the Session Factory
AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

# 3. Base Class for Models
Base = declarative_base()


# 4. Dependency Injection
async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()
