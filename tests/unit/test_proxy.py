import asyncio
import json
from unittest.mock import AsyncMock, MagicMock
import httpx
import pytest
from pydantic import ValidationError
from starlette.datastructures import Headers
from starlette.requests import Request

from sentinelstack.config import Settings
from sentinelstack.monitoring.metrics import GATEWAY_ACTIVE_PROXY_REQUESTS
from sentinelstack.proxy.config import (
    MatchedRoute,
    RouteConfig,
    RouteRegistry,
    UpstreamConfig,
    rewrite_request_path,
)
from sentinelstack.proxy.headers import (
    build_upstream_headers,
    filter_upstream_response_headers,
)
from sentinelstack.proxy.service import ProxyService, resolve_timeout


class TestUpstreamAndRouteValidation:
    def test_rejects_unsupported_schemes_and_embedded_credentials(self):
        for bad_url in [
            "ftp://files.internal:21",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://user:pass@service:8000",
            "http://service:8000?a=1",
            "not-a-url",
        ]:
            with pytest.raises(ValidationError):
                UpstreamConfig(id="bad", base_url=bad_url)

    def test_normalizes_valid_upstream_url(self):
        u = UpstreamConfig(id="users", base_url="HTTPS://users.internal:8443/")
        assert u.base_url == "https://users.internal:8443"

    def test_rejects_invalid_route_paths_and_methods(self):
        with pytest.raises(ValidationError):
            RouteConfig(id="r1", path_prefix="api/users", upstream_id="u1")
        with pytest.raises(ValidationError):
            RouteConfig(id="r1", path_prefix="/api/../secret", upstream_id="u1")
        with pytest.raises(ValidationError):
            RouteConfig(id="r1", path_prefix="/api/users?x=1", upstream_id="u1")
        with pytest.raises(ValidationError):
            RouteConfig(id="r1", path_prefix="/api/users", upstream_id="u1", methods=["TRACE"])

    def test_registry_rejects_duplicate_ids_unknown_upstream_and_ambiguous_routes(self):
        u1 = UpstreamConfig(id="u1", base_url="http://localhost:9001")
        with pytest.raises(ValueError, match="Duplicate upstream"):
            RouteRegistry([u1, u1], [])

        r_unknown = RouteConfig(id="r1", path_prefix="/api/a", upstream_id="missing")
        with pytest.raises(ValueError, match="unknown upstream"):
            RouteRegistry([u1], [r_unknown])

        r1 = RouteConfig(id="r1", path_prefix="/api/a", upstream_id="u1", methods=["GET"])
        r2 = RouteConfig(id="r2", path_prefix="/api/a", upstream_id="u1", methods=["GET", "POST"])
        with pytest.raises(ValueError, match="Ambiguous route"):
            RouteRegistry([u1], [r1, r2])

        rp1 = RouteConfig(id="rp1", path_prefix="/api/users/{id}", upstream_id="u1", methods=["GET"])
        rp2 = RouteConfig(id="rp2", path_prefix="/api/users/{user_id}", upstream_id="u1", methods=["GET"])
        with pytest.raises(ValueError, match="Ambiguous route"):
            RouteRegistry([u1], [rp1, rp2])

    def test_param_routes_with_different_names_and_disjoint_methods_resolve(self):
        u1 = UpstreamConfig(id="u1", base_url="http://localhost:9001")
        r_get = RouteConfig(id="r-get", path_prefix="/api/users/{id}", upstream_id="u1", methods=["GET"])
        r_post = RouteConfig(id="r-post", path_prefix="/api/users/{user_id}", upstream_id="u1", methods=["POST"])
        reg = RouteRegistry([u1], [r_get, r_post])

        m_get, _ = reg.resolve("/api/users/42", "GET")
        assert m_get is not None and m_get.route.id == "r-get"

        m_post, _ = reg.resolve("/api/users/42", "POST")
        assert m_post is not None and m_post.route.id == "r-post"

        m_del, allowed = reg.resolve("/api/users/42", "DELETE")
        assert m_del is None
        assert set(allowed) == {"GET", "POST"}

    def test_settings_validates_proxy_routing_json_at_startup(self):
        bad_routes = json.dumps([{"id": "r1", "path_prefix": "/api/a", "upstream_id": "missing"}])
        with pytest.raises(ValidationError, match="unknown upstream"):
            Settings(ENV="test", PROXY_UPSTREAMS="[]", PROXY_ROUTES=bad_routes, _env_file=None)


class TestRouteMatchingAndPrecedence:
    def setup_method(self):
        self.u_users = UpstreamConfig(id="users", base_url="http://users:8000")
        self.u_admin = UpstreamConfig(id="admin-api", base_url="http://admin:8000")
        self.registry = RouteRegistry(
            upstreams=[self.u_users, self.u_admin],
            routes=[
                RouteConfig(id="users-base", path_prefix="/api/users", upstream_id="users"),
                RouteConfig(id="users-param", path_prefix="/api/users/{id}", upstream_id="users"),
                RouteConfig(id="users-profile", path_prefix="/api/users/profile", upstream_id="admin-api"),
                RouteConfig(
                    id="users-write-only",
                    path_prefix="/api/items",
                    upstream_id="users",
                    methods=["POST"],
                ),
                RouteConfig(
                    id="disabled-route",
                    path_prefix="/api/disabled",
                    upstream_id="users",
                    enabled=False,
                ),
            ],
        )

    def test_most_specific_static_route_wins(self):
        matched, allowed = self.registry.resolve("/api/users/profile", "GET")
        assert allowed == ()
        assert matched is not None
        assert matched.route.id == "users-profile"

    def test_param_route_beats_shorter_prefix(self):
        matched, _ = self.registry.resolve("/api/users/42", "GET")
        assert matched is not None
        assert matched.route.id == "users-param"
        assert matched.params == {"id": "42"}

    def test_boundary_safe_prefix_does_not_match_sibling(self):
        matched, allowed = self.registry.resolve("/api/users-admin", "GET")
        assert matched is None
        assert allowed == ()

    def test_method_mismatch_returns_allowed_methods(self):
        matched, allowed = self.registry.resolve("/api/items", "GET")
        assert matched is None
        assert allowed == ("POST",)

    def test_disabled_route_still_resolves_for_503_handling(self):
        matched, _ = self.registry.resolve("/api/disabled/123", "GET")
        assert matched is not None
        assert matched.route.enabled is False


class TestPathRewriting:
    @pytest.mark.parametrize(
        "incoming,matched,rewrite,expected",
        [
            ("/api/users/123", "/api/users", "/users", "/users/123"),
            ("/api/users", "/api/users", "/users", "/users"),
            ("/api/users/", "/api/users", "/users", "/users/"),
            ("/api/users/123", "/api/users", "/", "/123"),
            ("/api/users", "/api/users", "/", "/"),
            ("/api/users/", "/api/users", "/", "/"),
            ("/", "/", "/v1", "/v1/"),
            ("/items", "/", "/v1", "/v1/items"),
            ("/api/users/john%20doe%2F1", "/api/users", "/users", "/users/john%20doe%2F1"),
            ("/api/users/a%2Bb%20c", "/api/users", "/users", "/users/a%2Bb%20c"),
            ("/api/users/123", "/api/users", None, "/api/users/123"),
        ],
    )
    def test_rewrite_request_path(self, incoming, matched, rewrite, expected):
        assert rewrite_request_path(incoming, matched, rewrite) == expected

    @pytest.mark.parametrize(
        "raw_incoming,expected",
        [
            ("/api/users/john%20doe/profile", "/users/profile"),
            ("/api/users/john%2Fdoe/profile", "/users/profile"),
            ("/api/users/a%2Bb/profile", "/users/profile"),
            ("/api/users/a%20b/items/c%2Bd%2Fe", "/users/items/c%2Bd%2Fe"),
            ("/api/users/john%20doe/", "/users/"),
            ("/api/users/john%20doe", "/users"),
        ],
    )
    def test_param_route_resolve_and_rewrite_with_encoded_segments(self, raw_incoming, expected):
        u = UpstreamConfig(id="u1", base_url="http://users:8000")
        r = RouteConfig(
            id="r-param",
            path_prefix="/api/users/{id}",
            upstream_id="u1",
            rewrite_prefix="/users",
        )
        reg = RouteRegistry([u], [r])
        matched, _ = reg.resolve(raw_incoming, "GET")
        assert matched is not None
        assert rewrite_request_path(raw_incoming, matched.matched_prefix, r.rewrite_prefix) == expected


class TestHeaderFilteringAndTimeouts:
    def test_strips_hop_by_hop_and_forged_forwarding_headers(self):
        incoming = Headers(
            raw=[
                (b"host", b"gateway.example.com"),
                (b"connection", b"keep-alive, X-Custom-Hop"),
                (b"keep-alive", b"timeout=5"),
                (b"x-custom-hop", b"secret-hop"),
                (b"proxy-authorization", b"Basic abc"),
                (b"x-forwarded-for", b"1.2.3.4"),
                (b"fly-client-ip", b"5.6.7.8"),
                (b"content-length", b"999"),
                (b"accept", b"application/json"),
                (b"authorization", b"Bearer user-jwt"),
            ]
        )
        out = build_upstream_headers(
            incoming,
            upstream_base_url="http://users-svc:9000",
            client_ip="203.0.113.50",
            request_id="req-123",
            request_scheme="https",
            preserve_host=False,
            forward_auth_headers=True,
        )
        out_dict = {k.lower(): v for k, v in out}
        assert out_dict["host"] == "users-svc:9000"
        assert out_dict["x-forwarded-for"] == "203.0.113.50"
        assert out_dict["x-forwarded-proto"] == "https"
        assert out_dict["x-forwarded-host"] == "gateway.example.com"
        assert out_dict["x-request-id"] == "req-123"
        assert out_dict["accept"] == "application/json"
        assert out_dict["authorization"] == "Bearer user-jwt"
        for stripped in (
            "connection",
            "keep-alive",
            "x-custom-hop",
            "proxy-authorization",
            "fly-client-ip",
        ):
            assert stripped not in out_dict
        assert out_dict["content-length"] == "999"

    def test_can_strip_auth_headers_when_configured(self):
        incoming = Headers({"authorization": "Bearer secret", "cookie": "sid=1", "accept": "*/*"})
        out = build_upstream_headers(
            incoming,
            upstream_base_url="http://users-svc:9000",
            client_ip="203.0.113.50",
            request_id="req-123",
            request_scheme="http",
            forward_auth_headers=False,
        )
        keys = {k.lower() for k, _ in out}
        assert "authorization" not in keys
        assert "cookie" not in keys
        assert "accept" in keys

    def test_response_header_filtering_removes_hop_by_hop_and_dynamic_connection(self):
        raw = [
            ("Connection", "X-Resp-Hop"),
            ("X-Resp-Hop", "internal"),
            ("Transfer-Encoding", "chunked"),
            ("Content-Length", "100"),
            ("Content-Type", "application/json"),
            ("Set-Cookie", "a=1"),
            ("Set-Cookie", "b=2"),
        ]
        filtered = filter_upstream_response_headers(raw)
        keys = [k.lower() for k, _ in filtered]
        assert "connection" not in keys
        assert "x-resp-hop" not in keys
        assert "transfer-encoding" not in keys
        assert "content-length" not in keys
        assert keys.count("set-cookie") == 2
        assert "content-type" in keys

    def test_timeout_resolution_precedence(self):
        u = UpstreamConfig(id="u1", base_url="http://u1:8000", timeout_seconds=12.0)
        r_override = RouteConfig(id="r1", path_prefix="/a", upstream_id="u1", timeout_seconds=2.5)
        r_inherit = RouteConfig(id="r2", path_prefix="/b", upstream_id="u1")

        t1 = resolve_timeout(MatchedRoute(r_override, u, "/a", {}))
        assert t1.read == 2.5

        t2 = resolve_timeout(MatchedRoute(r_inherit, u, "/b", {}))
        assert t2.read == 12.0


@pytest.mark.asyncio
class TestStreamingCancellationCleanup:
    async def test_client_disconnect_closes_upstream_response_and_resets_gauge(self):
        async def _chunks():
            yield b"first-"
            await asyncio.sleep(10)
            yield b"never"

        mock_upstream_resp = MagicMock()
        mock_upstream_resp.status_code = 200
        mock_upstream_resp.headers = httpx.Headers({"content-type": "text/plain"})
        mock_upstream_resp.aiter_raw = _chunks
        mock_upstream_resp.aclose = AsyncMock()

        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.build_request.return_value = MagicMock()
        mock_client.send = AsyncMock(return_value=mock_upstream_resp)

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/stream",
            "headers": [],
            "scheme": "http",
            "query_string": b"",
        }
        req = Request(scope)
        u = UpstreamConfig(id="stream-up", base_url="http://stream:8000")
        r = RouteConfig(id="stream-route", path_prefix="/api/stream", upstream_id="stream-up")
        matched = MatchedRoute(r, u, "/api/stream", {})

        svc = ProxyService()
        resp = await svc.forward(req, matched, mock_client)

        iterator = resp.body_iterator
        first = await iterator.__anext__()
        assert first == b"first-"

        # Simulate downstream client disconnect / cancellation mid-stream
        await iterator.aclose()

        mock_upstream_resp.aclose.assert_awaited_once()
        assert (
            GATEWAY_ACTIVE_PROXY_REQUESTS.labels(
                route_id="stream-route", upstream_id="stream-up"
            )._value.get()
            == 0
        )
