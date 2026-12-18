"""Phase 4 stress, concurrency, failure, and resource-leak integration tests."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import time
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import ClientDisconnect, Request

from sentinelstack.gateway.main import app, lifespan
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.monitoring.metrics import (
    GATEWAY_ACTIVE_PROXY_REQUESTS,
    GATEWAY_NO_HEALTHY_UPSTREAM_TOTAL,
    GATEWAY_UPSTREAM_TIMEOUTS_TOTAL,
    HTTP_REQUESTS_TOTAL,
)
from sentinelstack.proxy.config import (
    CircuitBreakerConfig,
    MatchedRoute,
    RouteConfig,
    RouteRegistry,
    UpstreamConfig,
    UpstreamInstanceConfig,
)
from sentinelstack.proxy.service import ProxyService, create_proxy_client
from sentinelstack.proxy.upstream import CircuitState, UpstreamManager, UpstreamPool


def _make_stress_upstream(name: str):
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path == "/slow":
                time.sleep(0.25)
                body = b'{"slow":true}'
            elif self.path == "/large":
                body = b"A" * (512 * 1024)
            else:
                body = json.dumps({"instance": name, "path": self.path}).encode()

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            body = json.dumps({"instance": name, "bytes": len(raw)}).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    import threading

    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _dead_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


@pytest.fixture(scope="module")
def stress_upstreams():
    s1, u1 = _make_stress_upstream("stress-1")
    s2, u2 = _make_stress_upstream("stress-2")
    yield u1, u2
    s1.shutdown()
    s1.server_close()
    s2.shutdown()
    s2.server_close()


@pytest.mark.asyncio
class TestPhase4StressAndFailures:
    @pytest.fixture(autouse=True)
    async def _reset_breaker(self):
        await redis_circuit_breaker.reset()
        yield
        await redis_circuit_breaker.reset()

    async def test_concurrent_spike_large_streaming_timeout_and_cardinality(self, stress_upstreams):
        u1, u2 = stress_upstreams
        up_ok = UpstreamConfig(
            id="stress-ok",
            load_balancing="round_robin",
            instances=(
                UpstreamInstanceConfig(id="s1", base_url=u1),
                UpstreamInstanceConfig(id="s2", base_url=u2),
            ),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=3, recovery_timeout_seconds=10.0),
        )
        up_dead = UpstreamConfig(
            id="stress-dead",
            instances=(UpstreamInstanceConfig(id="d1", base_url=_dead_url()),),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, recovery_timeout_seconds=10.0),
        )
        routes = [
            RouteConfig(id="r-fast", path_prefix="/stress/users", upstream_id="stress-ok", rewrite_prefix="/users", methods=["GET", "POST"], max_retries=1),
            RouteConfig(id="r-large", path_prefix="/stress/large", upstream_id="stress-ok", rewrite_prefix="/large", methods=["GET"]),
            RouteConfig(id="r-slow", path_prefix="/stress/slow", upstream_id="stress-ok", rewrite_prefix="/slow", methods=["GET"], timeout_seconds=0.05),
            RouteConfig(id="r-dead", path_prefix="/stress/dead", upstream_id="stress-dead", methods=["GET"]),
        ]

        registry = RouteRegistry([up_ok, up_dead], routes)
        manager = UpstreamManager(registry.upstreams.values())
        proxy_client = create_proxy_client()
        app.state.route_registry = registry
        app.state.upstream_manager = manager
        app.state.proxy_client = proxy_client

        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()

        try:
            with patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
                 patch("sentinelstack.gateway.middleware.log_service", mock_log):
                transport = ASGITransport(app=app, client=("198.51.100.99", 40000))
                async with AsyncClient(transport=transport, base_url="http://gw.local") as ac:
                    # 1. Sustained concurrent spike across dynamic user IDs + POSTs
                    async def _hit(i: int):
                        if i % 4 == 0:
                            r = await ac.post("/stress/users/items", json={"i": i})
                            assert r.status_code == 201
                        else:
                            r = await ac.get(f"/stress/users/{i}/profile")
                            assert r.status_code == 200
                        return r

                    results = await asyncio.gather(*(_hit(i) for i in range(40)))
                    assert len(results) == 40
                    # Verify bounded metric cardinality: /stress/users/* collapses to '/stress/users'
                    metric_paths = {
                        sample.labels.get("path")
                        for mf in HTTP_REQUESTS_TOTAL.collect()
                        for sample in mf.samples
                    }
                    assert "/stress/users" in metric_paths
                    assert "/stress/users/1/profile" not in metric_paths

                    # 2. Large 512 KiB response streaming
                    r_large = await ac.get("/stress/large")
                    assert r_large.status_code == 200
                    assert len(r_large.content) == 512 * 1024

                    # 3. Slow upstream triggers 504 + timeout metric, active gauge returns to 0
                    before_to = GATEWAY_UPSTREAM_TIMEOUTS_TOTAL.labels(
                        route_id="r-slow", upstream_id="stress-ok"
                    )._value.get()
                    r_slow = await ac.get("/stress/slow")
                    assert r_slow.status_code == 504
                    assert (
                        GATEWAY_UPSTREAM_TIMEOUTS_TOTAL.labels(
                            route_id="r-slow", upstream_id="stress-ok"
                        )._value.get()
                        == before_to + 1
                    )
                    assert (
                        GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                            route_id="r-slow", upstream_id="stress-ok"
                        )._value.get()
                        == 0
                    )

                    # 4. Dead upstream trips circuit breaker under load -> subsequent call returns 503
                    before_no_up = GATEWAY_NO_HEALTHY_UPSTREAM_TOTAL.labels(
                        upstream_id="stress-dead"
                    )._value.get()
                    assert (await ac.get("/stress/dead/1")).status_code == 502
                    assert (await ac.get("/stress/dead/2")).status_code == 502
                    assert manager.get_pool("stress-dead").instances[0].circuit_breaker.state == CircuitState.OPEN
                    assert (await ac.get("/stress/dead/3")).status_code == 503
                    assert (
                        GATEWAY_NO_HEALTHY_UPSTREAM_TOTAL.labels(
                            upstream_id="stress-dead"
                        )._value.get()
                        == before_no_up + 1
                    )
        finally:
            await proxy_client.aclose()
            app.state.proxy_client = None
            app.state.route_registry = None
            app.state.upstream_manager = None

    async def test_client_disconnect_during_body_streaming_returns_499_without_leaks(self):
        u = UpstreamConfig(
            id="disc-up",
            instances=(UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),),
        )
        r = RouteConfig(id="disc-route", path_prefix="/api", upstream_id="disc-up", methods=["POST"])
        pool = UpstreamPool(u)
        matched = MatchedRoute(r, u, "/api", {})

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/upload",
            "raw_path": b"/api/upload",
            "headers": [(b"content-length", b"10")],
            "scheme": "http",
            "query_string": b"",
        }

        async def _disconnect_receive():
            raise ClientDisconnect()

        req = Request(scope, receive=_disconnect_receive)
        mock_client = MagicMock()
        mock_client.build_request.return_value = MagicMock()
        mock_client.send = AsyncMock(side_effect=ClientDisconnect())

        svc = ProxyService()
        resp = await svc.forward(req, matched, mock_client, pool=pool)
        assert resp.status_code == 499
        assert (
            GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                route_id="disc-route", upstream_id="disc-up"
            )._value.get()
            == 0
        )

    async def test_graceful_shutdown_during_active_lifespan(self):
        async with lifespan(app):
            await asyncio.sleep(0.05)
            assert len(app.state.worker_tasks) == 3
        assert app.state.worker_tasks == {}
        assert app.state.proxy_client is None
        pending = [
            t for t in asyncio.all_tasks()
            if not t.done() and t.get_name().startswith("sentinelstack-")
        ]
        assert pending == []
