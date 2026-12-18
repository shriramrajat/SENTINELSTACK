"""Phase 9 security hardening regression tests."""
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from starlette.requests import Request

from sentinelstack.auth.models import User
from sentinelstack.auth.schemas import UserCreate
from sentinelstack.auth.security import get_password_hash, verify_password
from sentinelstack.auth.service import AuthService
from sentinelstack.config import Settings, settings
from sentinelstack.gateway.main import app
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.proxy.config import (
    MatchedRoute,
    RouteConfig,
    RouteRegistry,
    UpstreamConfig,
    UpstreamInstanceConfig,
)
from sentinelstack.proxy.service import ProxyService
from sentinelstack.proxy.upstream import UpstreamPool
from test_upstream.app import create_test_upstream_app


@pytest.mark.asyncio
class TestSecurityHardening:
    @pytest.fixture(autouse=True)
    async def _reset(self):
        await redis_circuit_breaker.reset()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()
        with patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            yield
        app.state.route_registry = None
        await redis_circuit_breaker.reset()

    @pytest.mark.parametrize(
        "bad_path",
        [
            "/proxy-test/%2e%2e/secret",
            "/proxy-test/%2E%2E/secret",
            "/proxy-test/a%5Cb",
        ],
    )
    async def test_proxy_rejects_path_traversal_with_400(self, bad_path):
        up = UpstreamConfig(id="u", instances=(UpstreamInstanceConfig(id="i1", base_url="http://u:8000"),))
        rt = RouteConfig(id="r", path_prefix="/proxy-test", upstream_id="u", rewrite_prefix="/")
        app.state.route_registry = RouteRegistry([up], [rt])

        transport = ASGITransport(app=app, client=("198.51.100.10", 12345))
        async with AsyncClient(transport=transport, base_url="http://gw.local") as ac:
            resp = await ac.get(bad_path)
            assert resp.status_code == 400
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("X-Frame-Options") == "DENY"

    async def test_proxy_rejects_literal_dot_dot_raw_path(self):
        from fastapi import HTTPException
        from sentinelstack.proxy.router import proxy_catch_all

        up = UpstreamConfig(id="u", instances=(UpstreamInstanceConfig(id="i1", base_url="http://u:8000"),))
        rt = RouteConfig(id="r", path_prefix="/proxy-test", upstream_id="u", rewrite_prefix="/")
        app.state.route_registry = RouteRegistry([up], [rt])

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/proxy-test/../secret",
            "raw_path": b"/proxy-test/../secret",
            "headers": [],
            "scheme": "http",
            "query_string": b"",
            "app": app,
        }
        with pytest.raises(HTTPException) as exc_info:
            await proxy_catch_all(Request(scope), full_path="proxy-test/../secret")
        assert exc_info.value.status_code == 400

    async def test_proxy_enforces_max_request_body_bytes(self):
        up = UpstreamConfig(id="u", instances=(UpstreamInstanceConfig(id="i1", base_url="http://u:8000"),))
        rt = RouteConfig(id="r", path_prefix="/api", upstream_id="u", methods=["POST"])
        matched = MatchedRoute(rt, up, "/api", {})

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/upload",
            "raw_path": b"/api/upload",
            "headers": [(b"content-length", str(settings.PROXY_MAX_REQUEST_BODY_BYTES + 1).encode())],
            "scheme": "http",
            "query_string": b"",
        }
        req = Request(scope)
        mock_client = MagicMock(spec=httpx.AsyncClient)
        resp = await ProxyService().forward(req, matched, mock_client, pool=UpstreamPool(up))
        assert resp.status_code == 413
        mock_client.send.assert_not_called()

    async def test_password_policy_long_password_and_inactive_user_rejected(self):
        with pytest.raises(ValidationError):
            UserCreate(email="a@example.com", password="short")
        with pytest.raises(ValidationError):
            UserCreate(email="a@example.com", password="x" * 73)

        hashed = get_password_hash("valid-password-123")
        assert verify_password("valid-password-123", hashed) is True
        assert verify_password("x" * 100, hashed) is False

        inactive_user = MagicMock(spec=User)
        inactive_user.is_active = False
        inactive_user.hashed_password = hashed
        mock_res = MagicMock()
        mock_res.scalar_one_or_none.return_value = inactive_user
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_res)

        auth_svc = AuthService(mock_db)
        assert await auth_svc.authenticate_user("a@example.com", "valid-password-123") is None

    async def test_metrics_auth_token_enforced_when_configured(self, monkeypatch):
        monkeypatch.setattr(settings, "METRICS_AUTH_TOKEN", "metrics-secret-token") if not settings.model_config.get("frozen") else None
        # Settings is frozen, so patch sentinelstack.gateway.main.settings
        fake_settings = Settings(ENV="test", METRICS_AUTH_TOKEN="metrics-secret-token")
        with patch("sentinelstack.gateway.main.settings", fake_settings):
            transport = ASGITransport(app=app, client=("198.51.100.10", 12345))
            async with AsyncClient(transport=transport, base_url="http://gw.local") as ac:
                assert (await ac.get("/metrics")).status_code == 401
                assert (await ac.get("/metrics", headers={"Authorization": "Bearer wrong"})).status_code == 401
                assert (await ac.get("/metrics", headers={"Authorization": "Bearer metrics-secret-token"})).status_code == 200

    async def test_controlled_upstream_shared_secret_and_body_cap(self, monkeypatch):
        monkeypatch.setenv("INSTANCE_ID", "up-sec")
        monkeypatch.setenv("UPSTREAM_SHARED_SECRET", "up-secret-123")
        up_app = create_test_upstream_app()

        async with AsyncClient(transport=ASGITransport(app=up_app), base_url="http://up.local") as ac:
            assert (await ac.get("/health")).status_code == 200
            assert (await ac.get("/identity")).status_code == 401
            assert (await ac.get("/identity", headers={"X-Upstream-Secret": "up-secret-123"})).status_code == 200
            r_413 = await ac.post(
                "/echo",
                headers={"X-Upstream-Secret": "up-secret-123", "Content-Length": "2000000"},
                content=b"{}",
            )
            assert r_413.status_code == 413


class TestSyncSecurityConfig:
    def test_cors_origins_validation_rejects_wildcard(self):
        with pytest.raises(ValidationError, match="Wildcard"):
            Settings(ENV="test", CORS_ALLOWED_ORIGINS="*")
        with pytest.raises(ValidationError, match="Invalid CORS origin"):
            Settings(ENV="test", CORS_ALLOWED_ORIGINS="example.com")
        s = Settings(ENV="test", CORS_ALLOWED_ORIGINS="https://app.example.com, http://localhost:3000")
        assert s.cors_origins == ("https://app.example.com", "http://localhost:3000")

    def test_user_create_password_utf8_byte_length_validation(self):
        # Valid ASCII password (>= 8 chars, <= 72 bytes)
        valid_ascii = UserCreate(email="a@example.com", password="valid-password-123")
        assert valid_ascii.password == "valid-password-123"

        # Valid multibyte UTF-8 password within 72 bytes (36 * 2 = 72 bytes)
        multibyte_ok = "é" * 36
        assert len(multibyte_ok) == 36
        assert len(multibyte_ok.encode("utf-8")) == 72
        valid_utf8 = UserCreate(email="a@example.com", password=multibyte_ok)
        hashed = get_password_hash(valid_utf8.password)
        assert verify_password(multibyte_ok, hashed) is True

        # Exceeds 72 UTF-8 bytes despite being <= 72 characters (19 * 4 = 76 bytes)
        multibyte_too_long = "😀" * 19
        assert len(multibyte_too_long) == 19
        assert len(multibyte_too_long.encode("utf-8")) == 76
        with pytest.raises(ValidationError, match="72 UTF-8 bytes"):
            UserCreate(email="a@example.com", password=multibyte_too_long)

        # Minimum-length rejection preserved
        with pytest.raises(ValidationError):
            UserCreate(email="a@example.com", password="short")
