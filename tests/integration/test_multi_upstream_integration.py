import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import ASGITransport, AsyncClient

from sentinelstack.gateway.main import app, lifespan
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.monitoring.metrics import (
    GATEWAY_PROXY_FAILOVERS_TOTAL,
    GATEWAY_PROXY_RETRIES_TOTAL,
)
from sentinelstack.proxy.config import (
    CircuitBreakerConfig,
    HealthCheckConfig,
    RouteConfig,
    RouteRegistry,
    UpstreamConfig,
    UpstreamInstanceConfig,
)
from sentinelstack.proxy.health import UpstreamHealthMonitor
from sentinelstack.proxy.service import create_proxy_client
from sentinelstack.proxy.upstream import UpstreamManager


def _make_upstream_server(instance_name: str):
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path == "/healthz":
                code = 200 if self.server.healthy_flag.is_set() else 503
                body = json.dumps({"instance": instance_name, "healthy": code == 200}).encode()
            else:
                code = 200
                body = json.dumps({"instance": instance_name, "path": self.path}).encode()

            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Served-By", instance_name)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.healthy_flag = threading.Event()
    server.healthy_flag.set()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def _closed_port_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


@pytest.fixture(scope="module")
def two_upstreams():
    s1, t1, url1 = _make_upstream_server("up-1")
    s2, t2, url2 = _make_upstream_server("up-2")
    yield (s1, url1), (s2, url2)
    s1.shutdown()
    s1.server_close()
    s2.shutdown()
    s2.server_close()


@pytest.mark.asyncio
class TestMultiUpstreamIntegration:
    @pytest.fixture(autouse=True)
    async def _reset_breaker(self):
        await redis_circuit_breaker.reset()
        yield
        await redis_circuit_breaker.reset()

    async def test_load_balancing_failover_health_recovery_and_all_down(self, two_upstreams):
        (s1, url1), (s2, url2) = two_upstreams
        s1.healthy_flag.set()
        s2.healthy_flag.set()

        up_cfg = UpstreamConfig(
            id="multi-api",
            load_balancing="round_robin",
            instances=(
                UpstreamInstanceConfig(id="inst-1", base_url=url1),
                UpstreamInstanceConfig(id="inst-2", base_url=url2),
            ),
            health_check=HealthCheckConfig(
                path="/healthz",
                interval_seconds=0.05,
                timeout_seconds=1.0,
                unhealthy_threshold=2,
                healthy_threshold=2,
            ),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, recovery_timeout_seconds=30.0),
        )
        route_cfg = RouteConfig(
            id="multi-route",
            path_prefix="/v2/items",
            upstream_id="multi-api",
            rewrite_prefix="/items",
            max_retries=1,
        )

        # Also configure an upstream with 1 dead + 1 live instance to test real connect failover
        failover_up = UpstreamConfig(
            id="failover-api",
            load_balancing="round_robin",
            instances=(
                UpstreamInstanceConfig(id="dead-1", base_url=_closed_port_url()),
                UpstreamInstanceConfig(id="live-2", base_url=url2),
            ),
        )
        failover_route = RouteConfig(
            id="failover-route",
            path_prefix="/v2/failover",
            upstream_id="failover-api",
            max_retries=1,
        )

        registry = RouteRegistry([up_cfg, failover_up], [route_cfg, failover_route])
        manager = UpstreamManager(registry.upstreams.values())
        proxy_client = create_proxy_client()
        monitor = UpstreamHealthMonitor(manager=manager, client=proxy_client)

        app.state.route_registry = registry
        app.state.upstream_manager = manager
        app.state.proxy_client = proxy_client

        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()

        try:
            with patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
                 patch("sentinelstack.gateway.middleware.log_service", mock_log):
                transport = ASGITransport(app=app, client=("198.51.100.80", 54321))
                async with AsyncClient(transport=transport, base_url="http://gateway.local") as ac:
                    # 1. Round Robin distributes across both real upstream servers
                    r1 = await ac.get("/v2/items/1")
                    r2 = await ac.get("/v2/items/2")
                    assert r1.status_code == 200 and r2.status_code == 200
                    assert {r1.json()["instance"], r2.json()["instance"]} == {"up-1", "up-2"}
                    assert r1.headers.get("X-Served-By") in {"up-1", "up-2"}

                    # 2. Failover from dead-1 to live-2 on ConnectError
                    before_retries = GATEWAY_PROXY_RETRIES_TOTAL.labels(
                        route_id="failover-route", upstream_id="failover-api"
                    )._value.get()
                    before_failovers = GATEWAY_PROXY_FAILOVERS_TOTAL.labels(
                        route_id="failover-route", upstream_id="failover-api"
                    )._value.get()

                    rf = await ac.get("/v2/failover/check")
                    assert rf.status_code == 200
                    assert rf.json()["instance"] == "up-2"
                    assert (
                        GATEWAY_PROXY_RETRIES_TOTAL.labels(
                            route_id="failover-route", upstream_id="failover-api"
                        )._value.get()
                        == before_retries + 1
                    )
                    assert (
                        GATEWAY_PROXY_FAILOVERS_TOTAL.labels(
                            route_id="failover-route", upstream_id="failover-api"
                        )._value.get()
                        == before_failovers + 1
                    )

                    # 3. Health monitor marks up-1 unhealthy when /healthz returns 503; traffic shifts to up-2
                    s1.healthy_flag.clear()
                    await monitor.run_once(force=True)
                    await monitor.run_once(force=True)
                    assert manager.get_pool("multi-api").instances[0].healthy is False

                    for _ in range(3):
                        r_only_2 = await ac.get("/v2/items/only2")
                        assert r_only_2.status_code == 200
                        assert r_only_2.json()["instance"] == "up-2"

                    # 4. Both instances unhealthy -> 503 Service Unavailable
                    s2.healthy_flag.clear()
                    await monitor.run_once(force=True)
                    await monitor.run_once(force=True)
                    r_503 = await ac.get("/v2/items/none")
                    assert r_503.status_code == 503

                    # 5. up-1 recovers when /healthz returns 200
                    s1.healthy_flag.set()
                    await monitor.run_once(force=True)
                    await monitor.run_once(force=True)
                    assert manager.get_pool("multi-api").instances[0].healthy is True
                    r_rec = await ac.get("/v2/items/recovered")
                    assert r_rec.status_code == 200
                    assert r_rec.json()["instance"] == "up-1"
        finally:
            await proxy_client.aclose()
            app.state.proxy_client = None
            app.state.route_registry = None
            app.state.upstream_manager = None

    async def test_lifespan_starts_and_stops_all_workers_cleanly(self):
        test_app = app
        async with lifespan(test_app):
            await asyncio.sleep(0)
            tasks = list(test_app.state.worker_tasks.values())
            assert len(tasks) == 3
            assert all(not t.done() for t in tasks)

        assert test_app.state.worker_tasks == {}
        assert all(t.done() for t in tasks)
        assert test_app.state.proxy_client is None
