"""Unit tests for Phase 6 hybrid cloud configuration (Neon, Upstash, Render, Vercel)."""
import inspect
import json
from pathlib import Path
import asyncpg
from sqlalchemy.ext.asyncio import create_async_engine
import yaml

from sentinelstack.cache import create_redis_client
from sentinelstack.database import prepare_asyncpg_url_and_connect_args

ROOT = Path(__file__).resolve().parents[2]


class TestNeonDatabaseConfig:
    def test_neon_url_normalizes_scheme_strips_libpq_params_and_enables_ssl(self):
        raw = (
            "postgresql://user:pass@ep-cool-123.us-east-2.aws.neon.tech/neondb"
            "?sslmode=require&channel_binding=require"
        )
        cleaned, connect_args = prepare_asyncpg_url_and_connect_args(raw, env="production")
        assert cleaned == "postgresql+asyncpg://user:pass@ep-cool-123.us-east-2.aws.neon.tech/neondb"
        assert "sslmode" not in cleaned
        assert "channel_binding" not in cleaned
        assert connect_args["ssl"] == "require"
        assert connect_args["statement_cache_size"] == 0
        assert connect_args["prepared_statement_cache_size"] == 0

    def test_local_database_url_disables_ssl(self):
        raw = "postgresql+asyncpg://u:p@localhost:5432/sentinel"
        cleaned, connect_args = prepare_asyncpg_url_and_connect_args(raw, env="test")
        assert cleaned == raw
        assert connect_args["ssl"] is False

    def test_non_local_production_url_requires_ssl(self):
        raw = "postgresql+asyncpg://u:p@db.internal:5432/sentinel"
        _, connect_args = prepare_asyncpg_url_and_connect_args(raw, env="production")
        assert connect_args["ssl"] == "require"

    def test_create_async_engine_initializes_with_neon_url_and_valid_asyncpg_args(self):
        raw = (
            "postgresql://user:pass@ep-cool-123.us-east-2.aws.neon.tech/neondb"
            "?sslmode=require&channel_binding=require"
        )
        cleaned, connect_args = prepare_asyncpg_url_and_connect_args(raw, env="production")
        eng = create_async_engine(
            cleaned,
            pool_size=5,
            max_overflow=5,
            pool_timeout=10,
            pool_recycle=300,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        try:
            args, opts = eng.dialect.create_connect_args(eng.url)
            assert args == []
            assert opts["host"] == "ep-cool-123.us-east-2.aws.neon.tech"
            assert opts["database"] == "neondb"
            assert "sslmode" not in opts
            assert "channel_binding" not in opts
            # Verify asyncpg.connect actually accepts statement_cache_size and ssl
            sig = inspect.signature(asyncpg.connect)
            assert "statement_cache_size" in sig.parameters
            assert "ssl" in sig.parameters
            assert eng.pool.size() == 5
            assert eng.pool._max_overflow == 5
            assert eng.pool._pre_ping is True
        finally:
            eng.sync_engine.dispose()


class TestUpstashRedisConfig:
    def test_rediss_tls_url_creates_bounded_client(self):
        client = create_redis_client("rediss://default:placeholder@sample.upstash.io:6379")
        kwargs = client.connection_pool.connection_kwargs
        assert client.connection_pool.max_connections == 20
        assert kwargs["socket_timeout"] == 2.0
        assert kwargs["socket_connect_timeout"] == 1.5


class TestDeploymentManifests:
    def test_render_blueprint_uses_free_plan_port_and_healthcheck(self):
        render_file = ROOT / "render.yaml"
        assert render_file.exists()
        data = yaml.safe_load(render_file.read_text(encoding="utf-8"))
        svc = data["services"][0]
        assert svc["plan"] == "free"
        assert svc["healthCheckPath"] == "/health"
        assert "--host 0.0.0.0" in svc["startCommand"]
        assert "--port $PORT" in svc["startCommand"]
        assert "--workers 1" in svc["startCommand"]
        assert "alembic" not in svc["startCommand"]
        upstream_svcs = [s for s in data["services"] if s["name"].startswith("sentinelstack-upstream-")]
        assert len(upstream_svcs) == 2
        assert all(u["plan"] == "free" and u["healthCheckPath"] == "/health" for u in upstream_svcs)

    def test_vercel_config_is_valid_json(self):
        vercel_file = ROOT / "frontend" / "vercel.json"
        assert vercel_file.exists()
        data = json.loads(vercel_file.read_text(encoding="utf-8"))
        assert "functions" in data
