"""Unit tests for secured /admin/gateway/* console endpoints."""
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import ASGITransport, AsyncClient

from sentinelstack.auth.dependencies import get_admin_user, get_current_user
from sentinelstack.auth.models import User
from sentinelstack.database import get_db
from sentinelstack.gateway.main import app
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.proxy.config import (
    RouteConfig,
    RouteRegistry,
    UpstreamConfig,
    UpstreamInstanceConfig,
)
from sentinelstack.proxy.upstream import UpstreamManager


@pytest.mark.asyncio
class TestAdminGatewayConsoleAPI:
    @pytest.fixture(autouse=True)
    async def _reset(self):
        await redis_circuit_breaker.reset()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()
        with patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            yield
        app.dependency_overrides.clear()
        await redis_circuit_breaker.reset()

    async def test_unauthenticated_requests_are_rejected(self):
        transport = ASGITransport(app=app, client=("198.51.100.10", 12345))
        async with AsyncClient(transport=transport, base_url="http://gw.local") as ac:
            for path in (
                "/admin/gateway/routes",
                "/admin/gateway/upstreams",
                "/admin/gateway/logs",
                "/admin/gateway/analytics",
                "/admin/gateway/metrics",
                "/admin/gateway/settings",
            ):
                resp = await ac.get(path)
                assert resp.status_code == 401

    async def test_non_admin_user_receives_403_forbidden(self):
        regular_user = MagicMock(spec=User)
        regular_user.role = "user"
        regular_user.is_active = True
        app.dependency_overrides[get_current_user] = lambda: regular_user

        transport = ASGITransport(app=app, client=("198.51.100.12", 12345))
        async with AsyncClient(transport=transport, base_url="http://gw.local") as ac:
            for path in (
                "/admin/gateway/routes",
                "/admin/gateway/upstreams",
                "/admin/gateway/logs",
                "/admin/gateway/analytics",
                "/admin/gateway/metrics",
                "/admin/gateway/settings",
            ):
                resp = await ac.get(path)
                assert resp.status_code == 403

    async def test_authenticated_admin_receives_routes_upstreams_metrics_and_sanitized_settings(self):
        admin_user = MagicMock(spec=User)
        admin_user.role = "admin"
        admin_user.is_active = True
        app.dependency_overrides[get_admin_user] = lambda: admin_user

        up = UpstreamConfig(
            id="users-svc",
            load_balancing="weighted_round_robin",
            instances=(
                UpstreamInstanceConfig(id="u1", base_url="http://u1:8000", weight=3),
                UpstreamInstanceConfig(id="u2", base_url="http://u2:8000", weight=1),
            ),
        )
        rt = RouteConfig(
            id="users-route",
            path_prefix="/api/users",
            upstream_id="users-svc",
            rewrite_prefix="/users",
            methods=["GET", "POST"],
        )
        app.state.route_registry = RouteRegistry([up], [rt])
        app.state.upstream_manager = UpstreamManager([up])

        mock_db = AsyncMock()
        mock_count = MagicMock()
        mock_count.scalar.return_value = 0
        mock_rows = MagicMock()
        mock_rows.scalars.return_value.all.return_value = []
        mock_analytics_rows = MagicMock()
        mock_analytics_rows.all.return_value = []
        mock_db.execute = AsyncMock(side_effect=[mock_count, mock_rows, mock_analytics_rows])

        async def _fake_db():
            yield mock_db

        app.dependency_overrides[get_db] = _fake_db

        transport = ASGITransport(app=app, client=("198.51.100.11", 12345))
        async with AsyncClient(transport=transport, base_url="http://gw.local") as ac:
            r_routes = await ac.get("/admin/gateway/routes")
            assert r_routes.status_code == 200
            assert r_routes.json()["total"] == 1
            assert r_routes.json()["routes"][0]["id"] == "users-route"

            r_up = await ac.get("/admin/gateway/upstreams")
            assert r_up.status_code == 200
            assert r_up.json()["summary"]["total_instances"] == 2

            r_logs = await ac.get("/admin/gateway/logs")
            assert r_logs.status_code == 200
            assert r_logs.json()["items"] == []

            r_ana = await ac.get("/admin/gateway/analytics")
            assert r_ana.status_code == 200
            assert r_ana.json()["summary"]["total_requests"] == 0

            r_met = await ac.get("/admin/gateway/metrics")
            assert r_met.status_code == 200
            assert r_met.json()["total_families"] >= 1

            r_set = await ac.get("/admin/gateway/settings")
            assert r_set.status_code == 200
            body_text = r_set.text
            assert "SECRET_KEY" not in body_text
            assert "DATABASE_URL" not in body_text
            assert "REDIS_URL" not in body_text
            assert r_set.json()["capabilities"]["routes_editable"] is False
