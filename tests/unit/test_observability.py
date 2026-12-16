import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from sentinelstack.gateway.context import RequestCtx, reset_context, set_context
from sentinelstack.gateway.middleware import RequestContextMiddleware, redis_circuit_breaker
from sentinelstack.monitoring.logging import SensitiveDataFilter, redact_sensitive_text
from sentinelstack.monitoring.metrics import (
    HTTP_REQUESTS_TOTAL,
    _get_or_create_counter,
    _get_or_create_gauge,
    _get_or_create_histogram,
)


def _make_obs_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/items/{item_id}")
    async def get_item(item_id: str):
        return {"item_id": item_id}

    return app


@pytest.mark.asyncio
class TestRouteNormalizationAndMetrics:
    @pytest.fixture(autouse=True)
    async def _reset_breaker(self):
        await redis_circuit_breaker.reset()
        yield
        await redis_circuit_breaker.reset()

    async def test_dynamic_routes_normalize_to_route_template(self):
        app = _make_obs_app()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()
        fake_settings = SimpleNamespace(
            SECRET_KEY="test_secret",
            ALGORITHM="HS256",
            trusted_proxy_networks=(),
            TRUST_FLY_CLIENT_IP=False,
            RATE_LIMIT_FAILURE_MODE="fallback",
            REDIS_CIRCUIT_BREAKER_SECONDS=5.0,
        )

        before = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="/items/{item_id}", status_code="200"
        )._value.get()

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.20", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                r1 = await ac.get("/items/101")
                r2 = await ac.get("/items/202")
                assert r1.status_code == 200
                assert r2.status_code == 200

        after = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="/items/{item_id}", status_code="200"
        )._value.get()
        assert after == before + 2

    async def test_unmatched_404_routes_collapse_to_unmatched(self):
        app = _make_obs_app()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(return_value=(True, {}))
        mock_log = MagicMock()
        fake_settings = SimpleNamespace(
            SECRET_KEY="test_secret",
            ALGORITHM="HS256",
            trusted_proxy_networks=(),
            TRUST_FLY_CLIENT_IP=False,
            RATE_LIMIT_FAILURE_MODE="fallback",
            REDIS_CIRCUIT_BREAKER_SECONDS=5.0,
        )

        before = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="unmatched", status_code="404"
        )._value.get()

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.20", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                r = await ac.get("/arbitrary-scan-path-abc123")
                assert r.status_code == 404

        after = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="unmatched", status_code="404"
        )._value.get()
        assert after == before + 1


class TestMetricRegistrationAndRedaction:
    def test_duplicate_metric_registration_returns_existing_collector(self):
        c1 = _get_or_create_counter("http_requests_total", "dup", ["method", "path", "status_code"])
        c2 = _get_or_create_counter("http_requests_total", "dup", ["method", "path", "status_code"])
        assert c1 is c2

        h1 = _get_or_create_histogram("http_request_duration_seconds", "dup", ["method", "path"])
        h2 = _get_or_create_histogram("http_request_duration_seconds", "dup", ["method", "path"])
        assert h1 is h2

        g1 = _get_or_create_gauge("log_queue_size", "dup")
        g2 = _get_or_create_gauge("log_queue_size", "dup")
        assert g1 is g2

    def test_sensitive_data_redaction_and_request_id_correlation(self):
        raw = "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def password=mysecret123"
        redacted = redact_sensitive_text(raw)
        assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
        assert "mysecret123" not in redacted
        assert "[REDACTED]" in redacted

        ctx_token = set_context(
            RequestCtx(
                request_id="req-xyz-123",
                client_ip="127.0.0.1",
                path="/test",
                method="GET",
            )
        )
        try:
            flt = SensitiveDataFilter()
            record = logging.LogRecord(
                name="sentinelstack.test",
                level=logging.INFO,
                pathname=__file__,
                lineno=1,
                msg="Auth failed with token=%s",
                args=("secret-jwt-value",),
                exc_info=None,
            )
            assert flt.filter(record) is True
            assert record.request_id == "req-xyz-123"
            assert "secret-jwt-value" not in record.getMessage()
            assert "token=[REDACTED]" in record.getMessage()
        finally:
            reset_context(ctx_token)

    def test_exception_traceback_redacts_secrets_while_preserving_traceback(self):
        flt = SensitiveDataFilter()
        formatter = logging.Formatter("%(levelname)s %(message)s")

        try:
            raise RuntimeError(
                "Upstream failed: Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig password=hunter2"
            )
        except RuntimeError:
            exc_info = sys.exc_info()
            record = logging.LogRecord(
                name="sentinelstack.test",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="Background task crashed",
                args=(),
                exc_info=exc_info,
            )

        assert flt.filter(record) is True
        rendered = formatter.format(record)

        assert "eyJhbGciOiJIUzI1NiJ9" not in rendered
        assert "hunter2" not in rendered
        assert "Authorization: [REDACTED]" in rendered
        assert "password=[REDACTED]" in rendered
        assert "RuntimeError" in rendered
        assert "Traceback" in rendered
