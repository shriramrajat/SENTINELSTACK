import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from redis.exceptions import RedisError

from sentinelstack.config import Settings
from sentinelstack.gateway.middleware import RequestContextMiddleware, redis_circuit_breaker
from sentinelstack.monitoring.metrics import (
    HTTP_REQUESTS_TOTAL,
    RATE_LIMIT_FALLBACK_TOTAL,
    SYSTEM_ERRORS,
)
from sentinelstack.rate_limit.resilience import (
    FALLBACK_RATES,
    MAX_FALLBACK_IPS,
    RedisCircuitBreaker,
    check_emergency_limit,
)


def _build_test_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/api/data")
    async def data():
        return {"ok": True}

    return app


def _make_settings(mode: str = "fallback", cooldown: float = 5.0) -> SimpleNamespace:
    return SimpleNamespace(
        SECRET_KEY="test_secret",
        ALGORITHM="HS256",
        trusted_proxy_networks=(),
        TRUST_FLY_CLIENT_IP=False,
        RATE_LIMIT_FAILURE_MODE=mode,
        REDIS_CIRCUIT_BREAKER_SECONDS=cooldown,
    )


@pytest.fixture(autouse=True)
async def _reset_resilience_state():
    FALLBACK_RATES.clear()
    await redis_circuit_breaker.reset()
    yield
    FALLBACK_RATES.clear()
    await redis_circuit_breaker.reset()


class TestFailureModeConfig:
    @pytest.mark.parametrize("mode", ["fallback", "fail_open", "fail_closed", " FALLBACK "])
    def test_valid_failure_modes_accepted(self, mode):
        s = Settings(ENV="test", RATE_LIMIT_FAILURE_MODE=mode, _env_file=None)
        assert s.RATE_LIMIT_FAILURE_MODE == mode.strip().lower()

    @pytest.mark.parametrize("bad_mode", ["", "   ", "ignore", "fail-open", "unknown"])
    def test_invalid_failure_mode_rejected(self, bad_mode):
        with pytest.raises(ValidationError, match="RATE_LIMIT_FAILURE_MODE"):
            Settings(ENV="test", RATE_LIMIT_FAILURE_MODE=bad_mode, _env_file=None)

    def test_negative_circuit_breaker_cooldown_rejected(self):
        with pytest.raises(ValidationError, match="REDIS_CIRCUIT_BREAKER_SECONDS"):
            Settings(ENV="test", REDIS_CIRCUIT_BREAKER_SECONDS=-1.0, _env_file=None)


class TestEmergencyLimiterLRUAndBounds:
    def test_fallback_allows_10_then_blocks_on_11th(self):
        now = 1000.0
        for _ in range(10):
            assert check_emergency_limit("198.51.100.1", clock=lambda: now) is True
        assert check_emergency_limit("198.51.100.1", clock=lambda: now) is False

    def test_memory_never_exceeds_max_fallback_ips_and_evicts_lru(self):
        now = 1000.0
        for i in range(MAX_FALLBACK_IPS):
            check_emergency_limit(f"10.0.{i // 256}.{i % 256}", clock=lambda: now)

        assert len(FALLBACK_RATES) == MAX_FALLBACK_IPS

        # Touch oldest IP (10.0.0.0) so it becomes most recently used; 10.0.0.1 becomes LRU.
        check_emergency_limit("10.0.0.0", clock=lambda: now)
        check_emergency_limit("203.0.113.250", clock=lambda: now)

        assert len(FALLBACK_RATES) == MAX_FALLBACK_IPS
        assert "10.0.0.0" in FALLBACK_RATES
        assert "10.0.0.1" not in FALLBACK_RATES
        assert "203.0.113.250" in FALLBACK_RATES


@pytest.mark.asyncio
class TestCircuitBreaker:
    async def test_skips_redis_during_cooldown_and_recovers_after_probe(self):
        clock_now = [100.0]
        breaker = RedisCircuitBreaker(cooldown_seconds=5.0, clock=lambda: clock_now[0])

        assert await breaker.should_attempt_redis() is True
        await breaker.record_failure(ConnectionError("down"))
        assert breaker.is_open is True

        # Within cooldown -> skip Redis
        clock_now[0] = 104.9
        assert await breaker.should_attempt_redis() is False

        # Cooldown expired -> single probe allowed; concurrent second request skips
        clock_now[0] = 105.0
        assert await breaker.should_attempt_redis() is True
        assert await breaker.should_attempt_redis() is False

        # Probe succeeds -> circuit closes
        await breaker.record_success()
        assert breaker.is_open is False
        assert await breaker.should_attempt_redis() is True

    async def test_failed_probe_reopens_circuit(self):
        clock_now = [100.0]
        breaker = RedisCircuitBreaker(cooldown_seconds=5.0, clock=lambda: clock_now[0])
        await breaker.record_failure(TimeoutError("timeout"))

        clock_now[0] = 105.0
        assert await breaker.should_attempt_redis() is True
        await breaker.record_failure(TimeoutError("still down"))

        clock_now[0] = 106.0
        assert await breaker.should_attempt_redis() is False


@pytest.mark.asyncio
class TestMiddlewareRedisFailurePolicies:
    @pytest.mark.parametrize(
        "exc",
        [RedisError("redis down"), TimeoutError("timed out"), ConnectionError("refused")],
    )
    async def test_redis_and_network_errors_trigger_fallback_and_record_429(self, exc):
        app = _build_test_app()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(side_effect=exc)
        mock_log = MagicMock()
        fake_settings = _make_settings(mode="fallback", cooldown=5.0)

        before_429 = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="/api/data", status_code="429"
        )._value.get()
        before_500 = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="/api/data", status_code="500"
        )._value.get()

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.10", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                for _ in range(10):
                    r = await ac.get("/api/data")
                    assert r.status_code == 200
                    assert r.headers.get("X-RateLimit-Fallback") == "True"

                r11 = await ac.get("/api/data")
                assert r11.status_code == 429
                assert r11.headers.get("X-RateLimit-Fallback") == "True"
                assert "Retry-After" in r11.headers

        after_429 = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="/api/data", status_code="429"
        )._value.get()
        after_500 = HTTP_REQUESTS_TOTAL.labels(
            method="GET", path="/api/data", status_code="500"
        )._value.get()

        assert after_429 == before_429 + 1
        assert after_500 == before_500

        last_log = mock_log.log_request.call_args[0][0]
        assert last_log["status_code"] == 429
        assert last_log["error_flag"] is True

    @pytest.mark.parametrize("prog_err", [TypeError("bad arg"), ValueError("bad val")])
    async def test_programming_errors_are_not_swallowed(self, prog_err):
        app = _build_test_app()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(side_effect=prog_err)
        mock_log = MagicMock()
        fake_settings = _make_settings(mode="fallback", cooldown=5.0)

        before_sys_err = SYSTEM_ERRORS.labels(
            path="/api/data", error_type=type(prog_err).__name__
        )._value.get()

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.10", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                with pytest.raises(type(prog_err)):
                    await ac.get("/api/data")

        after_sys_err = SYSTEM_ERRORS.labels(
            path="/api/data", error_type=type(prog_err).__name__
        )._value.get()
        assert after_sys_err == before_sys_err + 1
        assert redis_circuit_breaker.is_open is False

    async def test_fail_open_allows_requests_and_records_metric(self):
        app = _build_test_app()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(side_effect=RedisError("down"))
        mock_log = MagicMock()
        fake_settings = _make_settings(mode="fail_open", cooldown=5.0)

        before = RATE_LIMIT_FALLBACK_TOTAL.labels(
            mode="fail_open", outcome="allowed"
        )._value.get()

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.11", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                r = await ac.get("/api/data")
                assert r.status_code == 200

        after = RATE_LIMIT_FALLBACK_TOTAL.labels(
            mode="fail_open", outcome="allowed"
        )._value.get()
        assert after == before + 1

    async def test_fail_closed_returns_503_without_calling_emergency_limiter(self):
        app = _build_test_app()
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(side_effect=RedisError("down"))
        mock_emergency = MagicMock()
        mock_log = MagicMock()
        fake_settings = _make_settings(mode="fail_closed", cooldown=5.0)

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.check_emergency_limit", mock_emergency), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.12", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                r = await ac.get("/api/data")
                assert r.status_code == 503
                assert "Retry-After" in r.headers

        mock_emergency.assert_not_called()
        last_log = mock_log.log_request.call_args[0][0]
        assert last_log["status_code"] == 503
        assert last_log["error_flag"] is True

    async def test_middleware_circuit_breaker_skips_redis_and_resumes_on_recovery(self):
        app = _build_test_app()
        clock_now = [200.0]
        breaker = RedisCircuitBreaker(cooldown_seconds=5.0, clock=lambda: clock_now[0])
        mock_limiter = MagicMock()
        mock_limiter.check_request = AsyncMock(side_effect=ConnectionError("redis down"))
        mock_log = MagicMock()
        fake_settings = _make_settings(mode="fallback", cooldown=5.0)

        with patch("sentinelstack.gateway.middleware.settings", fake_settings), \
             patch("sentinelstack.gateway.middleware.redis_circuit_breaker", breaker), \
             patch("sentinelstack.gateway.middleware.rate_limiter", mock_limiter), \
             patch("sentinelstack.gateway.middleware.log_service", mock_log):
            transport = ASGITransport(app=app, client=("198.51.100.13", 5000))
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                # Request 1: hits Redis, fails, opens circuit
                await ac.get("/api/data")
                assert mock_limiter.check_request.call_count == 1

                # Request 2 during cooldown: skips Redis
                clock_now[0] = 202.0
                await ac.get("/api/data")
                assert mock_limiter.check_request.call_count == 1

                # Redis recovers; after cooldown, probe succeeds and closes circuit
                mock_limiter.check_request = AsyncMock(return_value=(True, {"X-RateLimit-Remaining": "9"}))
                clock_now[0] = 205.0
                r3 = await ac.get("/api/data")
                assert r3.status_code == 200
                assert "X-RateLimit-Fallback" not in r3.headers
                assert mock_limiter.check_request.call_count == 1
                assert breaker.is_open is False

                # Request 4: normal distributed Redis limiting continues
                r4 = await ac.get("/api/data")
                assert r4.status_code == 200
                assert mock_limiter.check_request.call_count == 2
