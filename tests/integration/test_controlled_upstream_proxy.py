"""End-to-end integration tests wiring SentinelStack gateway to two real test_upstream servers."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from sentinelstack.auth.dependencies import get_admin_user
from sentinelstack.auth.models import User
from sentinelstack.gateway.main import app
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.monitoring.metrics import (
    GATEWAY_LOAD_BALANCER_SELECTIONS_TOTAL,
    GATEWAY_PROXY_REQUESTS_TOTAL,
    GATEWAY_UPSTREAM_TIMEOUTS_TOTAL,
)
from sentinelstack.proxy.config import RouteRegistry
from sentinelstack.proxy.health import UpstreamHealthMonitor
from sentinelstack.proxy.service import create_proxy_client
from sentinelstack.proxy.upstream import CircuitState, UpstreamManager


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Upstream {url} did not start within {timeout}s")


@pytest.fixture(scope="module")
def two_controlled_upstreams():
    p1_port = _free_port()
    p2_port = _free_port()

    env1 = os.environ.copy()
    env1["INSTANCE_ID"] = "upstream-1"
    env2 = os.environ.copy()
    env2["INSTANCE_ID"] = "upstream-2"

    proc1 = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "test_upstream.app:app", "--host", "127.0.0.1", "--port", str(p1_port), "--log-level", "error"],
        env=env1,
    )
    proc2 = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "test_upstream.app:app", "--host", "127.0.0.1", "--port", str(p2_port), "--log-level", "error"],
        env=env2,
    )
    try:
        u1 = f"http://127.0.0.1:{p1_port}"
        u2 = f"http://127.0.0.1:{p2_port}"
        _wait_ready(f"{u1}/health")
        _wait_ready(f"{u2}/health")
        yield (proc1, u1), (proc2, u2)
    finally:
        for pr in (proc1, proc2):
            if pr.poll() is None:
                pr.terminate()
                try:
                    pr.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pr.kill()


@pytest.mark.asyncio
class TestControlledUpstreamProxyIntegration:
    @pytest.fixture(autouse=True)
    async def _reset(self):
        await redis_circuit_breaker.reset()
        yield
        app.dependency_overrides.clear()
        await redis_circuit_breaker.reset()

    async def test_full_proxy_lifecycle_against_two_controlled_upstreams(self, two_controlled_upstreams):
        (proc1, u1), (_, u2) = two_controlled_upstreams

        upstreams_json = json.dumps([
            {
                "id": "controlled-upstream",
                "load_balancing": "round_robin",
                "forward_auth_headers": False,
                "instances": [
                    {"id": "upstream-1", "base_url": u1, "weight": 1, "enabled": True},
                    {"id": "upstream-2", "base_url": u2, "weight": 1, "enabled": True},
                ],
                "health_check": {
                    "enabled": True,
                    "path": "/health",
                    "interval_seconds": 5.0,
                    "timeout_seconds": 2.0,
                    "unhealthy_threshold": 2,
                    "healthy_threshold": 2,
                },
                "circuit_breaker": {
                    "failure_threshold": 2,
                    "recovery_timeout_seconds": 1.0,
                    "half_open_max_probes": 1,
                },
            }
        ])
        routes_json = json.dumps([
            {
                "id": "proxy-test-route",
                "path_prefix": "/proxy-test",
                "upstream_id": "controlled-upstream",
                "rewrite_prefix": "/",
                "methods": ["GET", "POST"],
                "timeout_seconds": 0.4,
                "enabled": True,
                "require_auth": False,
                "max_retries": 1,
                "retry_methods": ["GET"],
                "retry_on_timeout": False,
            }
        ])

        registry = RouteRegistry.from_json_strings(upstreams_json, routes_json)
        manager = UpstreamManager(registry.upstreams.values())
        proxy_client = create_proxy_client()
        monitor = UpstreamHealthMonitor(manager=manager, client=proxy_client)

        app.state.route_registry = registry
        app.state.upstream_manager = manager
        app.state.proxy_client = proxy_client

        admin_user = MagicMock(spec=User)
        admin_user.role = "admin"
        admin_user.is_active = True
        app.dependency_overrides[get_admin_user] = lambda: admin_user

        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()

        try:
            with patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
                 patch("sentinelstack.gateway.middleware.log_service", mock_log):
                transport = ASGITransport(app=app, client=("198.51.100.77", 45000))
                async with AsyncClient(transport=transport, base_url="http://gateway.local") as ac:
                    # 1. Active health monitor probes both instances cleanly
                    await monitor.run_once(force=True)
                    pool = manager.get_pool("controlled-upstream")
                    assert all(inst.healthy for inst in pool.instances)

                    # 2. Round-robin GET /proxy-test/identity distributes across both instances
                    r1 = await ac.get("/proxy-test/identity")
                    r2 = await ac.get("/proxy-test/identity")
                    assert r1.status_code == 200 and r2.status_code == 200
                    assert {r1.json()["instance_id"], r2.json()["instance_id"]} == {"upstream-1", "upstream-2"}

                    # 3. POST /proxy-test/echo preserves body, safe headers, and strips Authorization/Cookie
                    r_post = await ac.post(
                        "/proxy-test/echo?q=1",
                        json={"hello": "world"},
                        headers={
                            "X-Trace-Demo": "abc",
                            "Authorization": "Bearer secret-jwt",
                            "Cookie": "sid=secret",
                        },
                    )
                    assert r_post.status_code == 200
                    echo_data = r_post.json()
                    assert echo_data["method"] == "POST"
                    assert echo_data["body"] == {"hello": "world"}
                    assert echo_data["query_params"] == {"q": "1"}
                    lower_hdrs = {k.lower(): v for k, v in echo_data["headers"].items()}
                    assert lower_hdrs["x-trace-demo"] == "abc"
                    assert "authorization" not in lower_hdrs
                    assert "cookie" not in lower_hdrs

                    # 4. Status pass-through
                    r_st = await ac.get("/proxy-test/status/418")
                    assert r_st.status_code == 418

                    # 5. Slow upstream triggers 504 timeout
                    before_to = GATEWAY_UPSTREAM_TIMEOUTS_TOTAL.labels(
                        route_id="proxy-test-route", upstream_id="controlled-upstream"
                    )._value.get()
                    r_slow = await ac.get("/proxy-test/slow?delay_ms=1000")
                    assert r_slow.status_code == 504
                    assert (
                        GATEWAY_UPSTREAM_TIMEOUTS_TOTAL.labels(
                            route_id="proxy-test-route", upstream_id="controlled-upstream"
                        )._value.get()
                        == before_to + 1
                    )

                    # 6. Verify Admin Gateway Console APIs reflect 2/2 instances & LB metrics
                    r_adm_up = await ac.get("/admin/gateway/upstreams")
                    assert r_adm_up.status_code == 200
                    assert r_adm_up.json()["summary"]["total_instances"] == 2
                    assert r_adm_up.json()["summary"]["healthy_instances"] == 2
                    assert GATEWAY_PROXY_REQUESTS_TOTAL.labels(
                        route_id="proxy-test-route",
                        upstream_id="controlled-upstream",
                        method="GET",
                        status_class="2xx",
                    )._value.get() >= 2
                    assert GATEWAY_LOAD_BALANCER_SELECTIONS_TOTAL.labels(
                        upstream_id="controlled-upstream",
                        instance_id="upstream-1",
                        strategy="round_robin",
                    )._value.get() >= 1

                    # 7. Stop upstream-1 -> health monitor marks it unhealthy; traffic continues on upstream-2
                    proc1.terminate()
                    proc1.wait(timeout=3)
                    await monitor.run_once(force=True)
                    await monitor.run_once(force=True)
                    assert pool.instances[0].healthy is False
                    assert pool.instances[1].healthy is True
                    r_failover = await ac.get("/proxy-test/identity")
                    assert r_failover.status_code == 200
                    assert r_failover.json()["instance_id"] == "upstream-2"

                    # 8. Trip circuit breaker on upstream-2 via 503 responses -> OPEN -> HALF_OPEN -> CLOSED
                    assert (await ac.get("/proxy-test/status/503")).status_code == 503
                    assert (await ac.get("/proxy-test/status/503")).status_code == 503
                    assert pool.instances[1].circuit_breaker.state == CircuitState.OPEN
                    # All instances unavailable/open -> 503 from gateway
                    assert (await ac.get("/proxy-test/identity")).status_code == 503
                    # Wait past 1.0s recovery_timeout -> probe succeeds -> CLOSED
                    await asyncio.sleep(1.05)
                    r_rec = await ac.get("/proxy-test/identity")
                    assert r_rec.status_code == 200
                    assert pool.instances[1].circuit_breaker.state == CircuitState.CLOSED
        finally:
            await proxy_client.aclose()
            app.state.proxy_client = None
            app.state.route_registry = None
            app.state.upstream_manager = None
