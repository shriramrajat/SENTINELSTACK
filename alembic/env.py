import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# IMPORT OUR APPLICATION CONFIG & MODELS
from sentinelstack.config import settings
from sentinelstack.database import Base, prepare_asyncpg_url_and_connect_args
from sentinelstack.auth.models import User  # Must import models so Alembic 'sees' them
from sentinelstack.logging.models import RequestLog
from sentinelstack.aggregation.models import RequestMetric
from sentinelstack.incidents.models import Incident

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Normalize DATABASE_URL for asyncpg (strip sslmode/channel_binding) and escape '%' for configparser.
_alembic_db_url, _alembic_connect_args = prepare_asyncpg_url_and_connect_args(
    settings.DATABASE_URL, settings.ENV
)
escaped_url = _alembic_db_url.replace("%", "%%")
config.set_main_option("sqlalchemy.url", escaped_url)

# target_metadata is what allows autogenerate to see the difference between
# your Python models and the SQL database
target_metadata = Base.metadata

def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.
    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.
    Calls to context.execute() here emit the given string to the
    script output.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """In this scenario we need to create an Engine
    and associate a connection with the context.
    """

    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=_alembic_connect_args,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.
    In this scenario we need to create an Engine
    and associate a connection with the context.
    """
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()