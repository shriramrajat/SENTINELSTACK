import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient

from sentinelstack.auth.security import create_access_token
from sentinelstack.gateway.main import app
from sentinelstack.gateway.middleware import redis_circuit_breaker
from sentinelstack.monitoring.metrics import GATEWAY_ACTIVE_PROXY_REQUESTS
from sentinelstack.proxy.config import RouteConfig, RouteRegistry, UpstreamConfig
from sentinelstack.proxy.service import create_proxy_client


class _MockUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length > 0 else b""

    def _send_json(self, status: int, payload: dict, extra_headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "X-Upstream-Hop")
        self.send_header("X-Upstream-Hop", "should-be-stripped")
        self.send_header("X-Upstream-Custom", "preserved")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle_common(self):
        if self.path.startswith("/slow"):
            self.server.slow_gate.wait(timeout=2.0)
            self._send_json(200, {"slow": True})
            return

        if self.path.startswith("/stream"):
            chunks = [b"chunk-1|", b"chunk-2|", b"chunk-3"]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(f"{len(chunks[0]):x}\r\n".encode("ascii") + chunks[0] + b"\r\n")
            self.wfile.flush()
            self.server.stream_gate.wait(timeout=5.0)
            for chunk in chunks[1:]:
                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return

        if self.path.startswith("/status/"):
            code = int(self.path.split("/status/")[1].split("?")[0])
            self._send_json(code, {"upstream_status": code})
            return

        body = self._read_body()
        self._send_json(
            200,
            {
                "method": self.command,
                "path": self.path,
                "body": body.decode("utf-8", errors="replace"),
                "transfer_encoding": self.headers.get("Transfer-Encoding"),
                "content_length": self.headers.get("Content-Length"),
                "x_forwarded_for": self.headers.get("X-Forwarded-For"),
                "x_request_id": self.headers.get("X-Request-ID"),
                "host": self.headers.get("Host"),
            },
        )

    def do_GET(self):
        self._handle_common()

    def do_POST(self):
        self._handle_common()

    def do_PUT(self):
        self._handle_common()

    def do_PATCH(self):
        self._handle_common()

    def do_DELETE(self):
        self._handle_common()

    def do_HEAD(self):
        self._handle_common()

    def do_OPTIONS(self):
        self._handle_common()


@pytest.fixture(scope="module")
def upstream_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockUpstreamHandler)
    server.slow_gate = threading.Event()
    server.stream_gate = threading.Event()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", server.slow_gate, server.stream_gate
    server.slow_gate.set()
    server.stream_gate.set()
    server.shutdown()
    server.server_close()


def _closed_port_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


@pytest.mark.asyncio
class TestReverseProxyIntegration:
    @pytest.fixture(autouse=True)
    async def _reset_state(self):
        await redis_circuit_breaker.reset()
        yield
        await redis_circuit_breaker.reset()

    async def test_full_proxy_behaviors_with_real_upstream(self, upstream_server):
        base_url, slow_gate, stream_gate = upstream_server
        dead_url = _closed_port_url()

        registry = RouteRegistry(
            upstreams=[
                UpstreamConfig(id="mock-up", base_url=base_url),
                UpstreamConfig(id="dead-up", base_url=dead_url),
            ],
            routes=[
                RouteConfig(
                    id="users-rewrite",
                    path_prefix="/api/users",
                    upstream_id="mock-up",
                    rewrite_prefix="/users",
                ),
                RouteConfig(
                    id="items-param-rewrite",
                    path_prefix="/api/items/{id}",
                    upstream_id="mock-up",
                    rewrite_prefix="/v2/items",
                ),
                RouteConfig(
                    id="raw-up",
                    path_prefix="/proxy",
                    upstream_id="mock-up",
                    rewrite_prefix="/",
                ),
                RouteConfig(
                    id="slow-route",
                    path_prefix="/api/slow",
                    upstream_id="mock-up",
                    rewrite_prefix="/slow",
                    timeout_seconds=0.1,
                ),
                RouteConfig(
                    id="disabled-route",
                    path_prefix="/api/disabled",
                    upstream_id="mock-up",
                    enabled=False,
                ),
                RouteConfig(
                    id="dead-route",
                    path_prefix="/api/dead",
                    upstream_id="dead-up",
                ),
                RouteConfig(
                    id="auth-route",
                    path_prefix="/api/private",
                    upstream_id="mock-up",
                    rewrite_prefix="/private",
                    require_auth=True,
                ),
            ],
        )

        proxy_client = create_proxy_client()
        app.state.route_registry = registry
        app.state.proxy_client = proxy_client

        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()

        try:
            with patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
                 patch("sentinelstack.gateway.middleware.log_service", mock_log):
                transport = ASGITransport(app=app, client=("198.51.100.77", 54321))
                async with AsyncClient(transport=transport, base_url="http://gateway.local") as ac:
                    # 1. GET + path rewrite + query preservation + header filtering + spoofed XFF stripped
                    r_get = await ac.get(
                        "/api/users/john%20doe?role=admin&page=2",
                        headers={"X-Forwarded-For": "1.2.3.4"},
                    )
                    assert r_get.status_code == 200
                    data = r_get.json()
                    assert data["method"] == "GET"
                    assert data["path"] == "/users/john%20doe?role=admin&page=2"
                    assert data["x_forwarded_for"] == "198.51.100.77"
                    assert data["x_request_id"] == r_get.headers.get("X-Request-ID")
                    assert r_get.headers.get("X-Upstream-Custom") == "preserved"
                    assert "x-upstream-hop" not in {k.lower() for k in r_get.headers.keys()}

                    # 2. POST JSON body
                    r_post = await ac.post("/api/users", json={"name": "Alice"})
                    assert r_post.status_code == 200
                    assert json.loads(r_post.json()["body"]) == {"name": "Alice"}

                    # 3. PUT / PATCH / DELETE (with body)
                    for method in ("PUT", "PATCH", "DELETE"):
                        r_m = await ac.request(method, "/api/users/99", json={"op": method})
                        assert r_m.status_code == 200
                        assert r_m.json()["method"] == method
                        assert json.loads(r_m.json()["body"]) == {"op": method}

                    # 3b. Empty DELETE & OPTIONS do not emit Transfer-Encoding: chunked
                    for empty_method in ("DELETE", "OPTIONS"):
                        r_empty = await ac.request(empty_method, "/api/users/99")
                        assert r_empty.status_code == 200
                        payload = r_empty.json()
                        assert payload["method"] == empty_method
                        assert payload["body"] == ""
                        assert payload["transfer_encoding"] is None

                    # 3c. OPTIONS with body forwards body
                    r_opt_body = await ac.request("OPTIONS", "/api/users/99", json={"probe": True})
                    assert r_opt_body.status_code == 200
                    assert json.loads(r_opt_body.json()["body"]) == {"probe": True}

                    # 3d. Encoded parameter route rewrite preserves query & avoids offset corruption
                    r_param_enc = await ac.get("/api/items/john%20doe%2F1%2B2/details?raw=a%20b")
                    assert r_param_enc.status_code == 200
                    assert r_param_enc.json()["path"] == "/v2/items/details?raw=a%20b"

                    # 4. Upstream error status preservation (422, 500)
                    r_422 = await ac.get("/proxy/status/422")
                    assert r_422.status_code == 422
                    r_500 = await ac.get("/proxy/status/500")
                    assert r_500.status_code == 500

                    # 5. Unknown route -> 404, Disabled route -> 503
                    r_404 = await ac.get("/api/does-not-exist")
                    assert r_404.status_code == 404
                    r_503 = await ac.get("/api/disabled/1")
                    assert r_503.status_code == 503

                    # 6. Upstream connection failure -> 502
                    r_502 = await ac.get("/api/dead/ping")
                    assert r_502.status_code == 502

                    # 7. Upstream timeout -> 504
                    slow_gate.clear()
                    r_504 = await ac.get("/api/slow")
                    assert r_504.status_code == 504
                    slow_gate.set()

                    # 8. Incremental gated streaming response over a real TCP Uvicorn server
                    # (httpx.ASGITransport buffers ASGI body inline; real TCP proves true chunk streaming)
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                        s.bind(("127.0.0.1", 0))
                        gw_port = s.getsockname()[1]

                    uv_config = uvicorn.Config(
                        app,
                        host="127.0.0.1",
                        port=gw_port,
                        log_level="warning",
                        lifespan="off",
                    )
                    uv_server = uvicorn.Server(uv_config)
                    uv_task = asyncio.create_task(uv_server.serve())
                    try:
                        for _ in range(50):
                            if uv_server.started:
                                break
                            await asyncio.sleep(0.02)
                        assert uv_server.started

                        stream_gate.clear()
                        async with AsyncClient() as tcp_client:
                            async with tcp_client.stream(
                                "GET", f"http://127.0.0.1:{gw_port}/proxy/stream"
                            ) as r_stream:
                                assert r_stream.status_code == 200
                                chunk_iter = r_stream.aiter_bytes()
                                first_chunk = await chunk_iter.__anext__()
                                assert first_chunk == b"chunk-1|"
                                stream_gate.set()
                                rest = b"".join([c async for c in chunk_iter])
                                assert rest == b"chunk-2|chunk-3"
                    finally:
                        stream_gate.set()
                        uv_server.should_exit = True
                        await uv_task

                    # 9. Auth enforcement on require_auth route
                    r_unauth = await ac.get("/api/private/secret")
                    assert r_unauth.status_code == 401
                    token = create_access_token(subject="user-42", role="user", tier="pro")
                    r_auth = await ac.get(
                        "/api/private/secret",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    assert r_auth.status_code == 200
                    assert r_auth.json()["path"] == "/private/secret"

                    # 10. Rate limiting still applies to proxied routes
                    mock_limiter.check_request = AsyncMock(
                        return_value=(False, {"X-RateLimit-Remaining": "0"})
                    )
                    r_429 = await ac.get("/api/users/1")
                    assert r_429.status_code == 429

                    # 11. /health and /metrics remain independent of proxy routing
                    r_health = await ac.get("/health")
                    assert r_health.status_code == 200
                    assert r_health.json()["status"] == "active"

                    r_metrics = await ac.get("/metrics")
                    assert r_metrics.status_code == 200
                    assert "gateway_proxy_requests_total" in r_metrics.text

            # Active proxy requests gauge must return to 0 after completion/failures.
            assert (
                GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                    route_id="users-rewrite", upstream_id="mock-up"
                )._value.get()
                == 0
            )
            assert (
                GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                    route_id="dead-route", upstream_id="dead-up"
                )._value.get()
                == 0
            )
        finally:
            await proxy_client.aclose()
            app.state.proxy_client = None
            app.state.route_registry = None
