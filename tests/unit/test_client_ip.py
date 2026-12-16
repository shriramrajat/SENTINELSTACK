from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from sentinelstack.config import Settings
from sentinelstack.gateway.client_ip import parse_trusted_proxies, resolve_client_ip
from sentinelstack.gateway.middleware import RequestContextMiddleware, redis_circuit_breaker
from sentinelstack.rate_limit.resilience import FALLBACK_RATES


def _make_request(peer_host, headers=None):
    raw_headers = []
    for key, value in (headers or []):
        raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/test",
        "headers": raw_headers,
        "client": (peer_host, 12345) if peer_host is not None else None,
    }
    from starlette.requests import Request
    return Request(scope)


class TestTrustedProxyConfig:
    def test_fly_client_ip_defaults_to_false(self):
        s = Settings(ENV="test", _env_file=None)
        assert s.TRUST_FLY_CLIENT_IP is False

    def test_empty_trusted_proxies_parses_to_empty_tuple(self):
        s = Settings(ENV="test", TRUSTED_PROXIES="", _env_file=None)
        assert s.trusted_proxy_networks == ()

    def test_valid_ipv4_and_ipv6_cidrs_accepted(self):
        s = Settings(
            ENV="test",
            TRUSTED_PROXIES="10.0.0.0/8, 192.168.1.10, fdaa::/16, 2001:db8::1",
            _env_file=None,
        )
        nets = s.trusted_proxy_networks
        assert len(nets) == 4

    @pytest.mark.parametrize("bad_proxies", ["not-an-ip", "10.0.0.1,", "10.0.0.1, 999.999.999.999"])
    def test_invalid_trusted_proxies_rejected(self, bad_proxies):
        with pytest.raises(ValidationError, match="TRUSTED_PROXIES"):
            Settings(ENV="test", TRUSTED_PROXIES=bad_proxies, _env_file=None)


class TestResolveClientIP:
    def test_direct_client_with_no_forwarded_header(self):
        req = _make_request("198.51.100.10")
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "198.51.100.10"

    def test_untrusted_peer_supplying_forged_xff_is_ignored(self):
        req = _make_request("198.51.100.10", [("X-Forwarded-For", "1.2.3.4")])
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "198.51.100.10"

    def test_no_trusted_proxies_configured_ignores_xff(self):
        req = _make_request("10.0.0.5", [("X-Forwarded-For", "203.0.113.9")])
        assert resolve_client_ip(req, ()) == "10.0.0.5"

    def test_trusted_proxy_supplying_valid_forwarded_chain(self):
        req = _make_request("10.0.0.5", [("X-Forwarded-For", "203.0.113.9")])
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "203.0.113.9"

    def test_multiple_trusted_and_untrusted_hops_picks_first_untrusted_from_right(self):
        # Client spoofed leftmost 1.1.1.1; real client 203.0.113.9 hit edge proxy 10.0.0.2 -> app proxy 10.0.0.5
        req = _make_request(
            "10.0.0.5",
            [("X-Forwarded-For", "1.1.1.1, 203.0.113.9, 10.0.0.2")],
        )
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "203.0.113.9"

    def test_all_hops_trusted_returns_leftmost_trusted_hop(self):
        req = _make_request("10.0.0.5", [("X-Forwarded-For", "10.0.0.1, 10.0.0.2")])
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "10.0.0.1"

    def test_ipv6_trusted_proxy_and_ipv6_client(self):
        req = _make_request(
            "fdaa:0:1::10",
            [("X-Forwarded-For", "2001:db8:85a3::8a2e:370:7334, fdaa:0:1::2")],
        )
        trusted = parse_trusted_proxies("fdaa::/16")
        assert resolve_client_ip(req, trusted) == "2001:db8:85a3::8a2e:370:7334"

    @pytest.mark.parametrize("bad_peer", [None, "", "not-an-ip", "999.999.999.999"])
    def test_invalid_or_missing_peer_address_returns_unknown_and_ignores_xff(self, bad_peer):
        req = _make_request(bad_peer, [("X-Forwarded-For", "203.0.113.9")])
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "unknown"

    @pytest.mark.parametrize(
        "malformed_xff",
        [
            "not-an-ip",
            "203.0.113.9, invalid",
            "203.0.113.9, ",
            ", 203.0.113.9",
            "999.999.999.999",
        ],
    )
    def test_malformed_forwarded_header_falls_back_to_peer_ip(self, malformed_xff):
        req = _make_request("10.0.0.5", [("X-Forwarded-For", malformed_xff)])
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "10.0.0.5"


class TestFlyClientIPResolution:
    def test_fly_mode_disabled_ignores_forged_fly_header(self):
        req = _make_request(
            "198.51.100.10",
            [("Fly-Client-IP", "203.0.113.9")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=False) == "198.51.100.10"

    def test_valid_ipv4_fly_header_in_fly_mode(self):
        req = _make_request(
            "172.19.0.2",
            [("Fly-Client-IP", "  203.0.113.9  "), ("X-Forwarded-For", "1.1.1.1")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "203.0.113.9"

    def test_valid_ipv6_fly_header_returns_canonical_ip(self):
        req = _make_request(
            "fdaa:0:1::2",
            [("Fly-Client-IP", "2001:0db8:0000:0000:0000:0000:0000:0001")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "2001:db8::1"

    def test_missing_fly_header_falls_back_to_peer_ip(self):
        req = _make_request("172.19.0.2")
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    @pytest.mark.parametrize("bad_fly", ["", "   "])
    def test_empty_fly_header_falls_back_to_peer_ip(self, bad_fly):
        req = _make_request("172.19.0.2", [("Fly-Client-IP", bad_fly)])
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    @pytest.mark.parametrize(
        "bad_fly",
        [
            "not-an-ip",
            "999.999.999.999",
            "203.0.113.9/32",
            "203.0.113.9:8080",
            "[2001:db8::1]:443",
            "203.0.113.9, 198.51.100.1",
        ],
    )
    def test_malformed_cidr_port_or_comma_fly_header_rejected(self, bad_fly):
        req = _make_request("172.19.0.2", [("Fly-Client-IP", bad_fly)])
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    def test_duplicate_fly_headers_rejected(self):
        req = _make_request(
            "172.19.0.2",
            [("Fly-Client-IP", "203.0.113.9"), ("Fly-Client-IP", "198.51.100.1")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    def test_invalid_fly_header_with_trusted_peer_uses_valid_xff(self):
        req = _make_request(
            "10.0.0.5",
            [("Fly-Client-IP", "bad-ip"), ("X-Forwarded-For", "203.0.113.44, 10.0.0.2")],
        )
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted, trust_fly_client_ip=True) == "203.0.113.44"

    def test_invalid_fly_header_with_untrusted_peer_ignores_forged_xff(self):
        req = _make_request(
            "198.51.100.10",
            [("Fly-Client-IP", "bad-ip"), ("X-Forwarded-For", "203.0.113.44")],
        )
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted, trust_fly_client_ip=True) == "198.51.100.10"

    @pytest.mark.parametrize("headers", [[], [("X-Forwarded-For", "")], [("X-Forwarded-For", "   ")]])
    def test_empty_or_missing_header_from_trusted_proxy_returns_peer_ip(self, headers):
        req = _make_request("10.0.0.5", headers)
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted) == "10.0.0.5"


class TestFlyClientIPResolution:
    def test_fly_mode_disabled_ignores_forged_fly_header(self):
        req = _make_request(
            "198.51.100.10",
            [("Fly-Client-IP", "203.0.113.9")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=False) == "198.51.100.10"

    def test_valid_ipv4_fly_header_in_fly_mode(self):
        req = _make_request(
            "172.19.0.2",
            [("Fly-Client-IP", "  203.0.113.9  "), ("X-Forwarded-For", "1.1.1.1")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "203.0.113.9"

    def test_valid_ipv6_fly_header_returns_canonical_ip(self):
        req = _make_request(
            "fdaa:0:1::2",
            [("Fly-Client-IP", "2001:0db8:0000:0000:0000:0000:0000:0001")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "2001:db8::1"

    def test_missing_fly_header_falls_back_to_peer_ip(self):
        req = _make_request("172.19.0.2")
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    @pytest.mark.parametrize("bad_fly", ["", "   "])
    def test_empty_fly_header_falls_back_to_peer_ip(self, bad_fly):
        req = _make_request("172.19.0.2", [("Fly-Client-IP", bad_fly)])
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    @pytest.mark.parametrize(
        "bad_fly",
        [
            "not-an-ip",
            "999.999.999.999",
            "203.0.113.9/32",
            "203.0.113.9:8080",
            "[2001:db8::1]:443",
            "203.0.113.9, 198.51.100.1",
        ],
    )
    def test_malformed_cidr_port_or_comma_fly_header_rejected(self, bad_fly):
        req = _make_request("172.19.0.2", [("Fly-Client-IP", bad_fly)])
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    def test_duplicate_fly_headers_rejected(self):
        req = _make_request(
            "172.19.0.2",
            [("Fly-Client-IP", "203.0.113.9"), ("Fly-Client-IP", "198.51.100.1")],
        )
        assert resolve_client_ip(req, (), trust_fly_client_ip=True) == "172.19.0.2"

    def test_invalid_fly_header_with_trusted_peer_uses_valid_xff(self):
        req = _make_request(
            "10.0.0.5",
            [("Fly-Client-IP", "bad-ip"), ("X-Forwarded-For", "203.0.113.44, 10.0.0.2")],
        )
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted, trust_fly_client_ip=True) == "203.0.113.44"

    def test_invalid_fly_header_with_untrusted_peer_ignores_forged_xff(self):
        req = _make_request(
            "198.51.100.10",
            [("Fly-Client-IP", "bad-ip"), ("X-Forwarded-For", "203.0.113.44")],
        )
        trusted = parse_trusted_proxies("10.0.0.0/8")
        assert resolve_client_ip(req, trusted, trust_fly_client_ip=True) == "198.51.100.10"


@pytest.mark.asyncio
class TestMiddlewareClientIdentityIntegration:
    @pytest.fixture(autouse=True)
    async def _reset_breaker(self):
        FALLBACK_RATES.clear()
        await redis_circuit_breaker.reset()
        yield
        FALLBACK_RATES.clear()
        await redis_circuit_breaker.reset()

    async def test_spoofed_xff_does_not_alter_rate_limiter_or_log_identity(self):
        mini_app = FastAPI()
        mini_app.add_middleware(RequestContextMiddleware)

        @mini_app.get("/api/ping")
        async def ping():
            return {"ok": True}

        mock_rate_limiter = MagicMock()
        mock_rate_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log_service = MagicMock()

        fake_settings = SimpleNamespace(
            SECRET_KEY="test_secret",
            ALGORITHM="HS256",
            trusted_proxy_networks=parse_trusted_proxies("10.0.0.0/8"),
            TRUST_FLY_CLIENT_IP=False,
        )

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_rate_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log_service):
            # ASGITransport sets client=(127.0.0.1, 123), which is NOT in 10.0.0.0/8.
            transport = ASGITransport(app=mini_app, client=("198.51.100.44", 54321))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.get(
                    "/api/ping",
                    headers={"X-Forwarded-For": "203.0.113.99"},
                )

        assert resp.status_code == 200
        called_ctx = mock_rate_limiter.check_request.call_args[0][0]
        assert called_ctx.client_ip == "198.51.100.44"
        logged_data = mock_log_service.log_request.call_args[0][0]
        assert logged_data["client_ip"] == "198.51.100.44"

    async def test_trusted_proxy_passes_resolved_client_ip_to_rate_limiter_and_logger(self):
        mini_app = FastAPI()
        mini_app.add_middleware(RequestContextMiddleware)

        @mini_app.get("/api/ping")
        async def ping():
            return {"ok": True}

        mock_rate_limiter = MagicMock()
        mock_rate_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log_service = MagicMock()

        fake_settings = SimpleNamespace(
            SECRET_KEY="test_secret",
            ALGORITHM="HS256",
            trusted_proxy_networks=parse_trusted_proxies("10.0.0.0/8"),
            TRUST_FLY_CLIENT_IP=False,
        )

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_rate_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log_service):
            transport = ASGITransport(app=mini_app, client=("10.0.0.25", 54321))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.get(
                    "/api/ping",
                    headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.77, 10.0.0.2"},
                )

        assert resp.status_code == 200
        called_ctx = mock_rate_limiter.check_request.call_args[0][0]
        assert called_ctx.client_ip == "203.0.113.77"
        logged_data = mock_log_service.log_request.call_args[0][0]
        assert logged_data["client_ip"] == "203.0.113.77"

    async def test_fly_mode_disabled_ignores_forged_fly_header_in_middleware(self):
        mini_app = FastAPI()
        mini_app.add_middleware(RequestContextMiddleware)

        @mini_app.get("/api/ping")
        async def ping():
            return {"ok": True}

        mock_rate_limiter = MagicMock()
        mock_rate_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log_service = MagicMock()

        fake_settings = SimpleNamespace(
            SECRET_KEY="test_secret",
            ALGORITHM="HS256",
            trusted_proxy_networks=(),
            TRUST_FLY_CLIENT_IP=False,
        )

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_rate_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log_service):
            transport = ASGITransport(app=mini_app, client=("198.51.100.44", 54321))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.get(
                    "/api/ping",
                    headers={"Fly-Client-IP": "203.0.113.99"},
                )

        assert resp.status_code == 200
        called_ctx = mock_rate_limiter.check_request.call_args[0][0]
        assert called_ctx.client_ip == "198.51.100.44"
        logged_data = mock_log_service.log_request.call_args[0][0]
        assert logged_data["client_ip"] == "198.51.100.44"

    async def test_fly_mode_passes_resolved_ip_to_rate_limiter_emergency_and_logger(self):
        mini_app = FastAPI()
        mini_app.add_middleware(RequestContextMiddleware)

        @mini_app.get("/api/ping")
        async def ping():
            return {"ok": True}

        mock_rate_limiter = MagicMock()
        mock_rate_limiter.check_request = AsyncMock(side_effect=ConnectionError("redis down"))
        mock_log_service = MagicMock()
        mock_emergency = MagicMock(return_value=True)

        fake_settings = SimpleNamespace(
            SECRET_KEY="test_secret",
            ALGORITHM="HS256",
            trusted_proxy_networks=(),
            TRUST_FLY_CLIENT_IP=True,
            RATE_LIMIT_FAILURE_MODE="fallback",
            REDIS_CIRCUIT_BREAKER_SECONDS=5.0,
        )

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_rate_limiter), \
             patch("sentinelstack.gateway.middleware.check_emergency_limit", mock_emergency), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log_service):
            transport = ASGITransport(app=mini_app, client=("172.19.0.2", 54321))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                resp = await ac.get(
                    "/api/ping",
                    headers={"Fly-Client-IP": "203.0.113.88"},
                )

        assert resp.status_code == 200
        called_ctx = mock_rate_limiter.check_request.call_args[0][0]
        assert called_ctx.client_ip == "203.0.113.88"
        mock_emergency.assert_called_once_with("203.0.113.88")
        logged_data = mock_log_service.log_request.call_args[0][0]
        assert logged_data["client_ip"] == "203.0.113.88"
