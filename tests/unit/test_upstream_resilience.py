import asyncio
from unittest.mock import AsyncMock, MagicMock
import httpx
import pytest
from pydantic import ValidationError
from starlette.requests import Request

from sentinelstack.proxy.config import (
    CircuitBreakerConfig,
    HealthCheckConfig,
    MatchedRoute,
    RouteConfig,
    UpstreamConfig,
    UpstreamInstanceConfig,
)
from sentinelstack.proxy.health import UpstreamHealthMonitor
from sentinelstack.proxy.service import ProxyService
from sentinelstack.proxy.upstream import (
    CircuitState,
    InstanceCircuitBreaker,
    UpstreamManager,
    UpstreamPool,
)


class TestMultiInstanceConfigValidation:
    def test_valid_multi_instance_and_backward_compatible_config(self):
        legacy = UpstreamConfig(id="legacy", base_url="http://svc:8000")
        assert len(legacy.instances) == 1
        assert legacy.instances[0].base_url == "http://svc:8000"

        multi = UpstreamConfig(
            id="users",
            load_balancing="weighted_round_robin",
            instances=(
                UpstreamInstanceConfig(id="u1", base_url="http://u1:8000", weight=3),
                UpstreamInstanceConfig(id="u2", base_url="http://u2:8000", weight=1, enabled=False),
            ),
            health_check=HealthCheckConfig(path="/healthz", interval_seconds=5.0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=3, recovery_timeout_seconds=10.0),
        )
        assert len(multi.instances) == 2
        assert multi.load_balancing == "weighted_round_robin"

    def test_rejects_invalid_urls_duplicate_ids_and_invalid_weights(self):
        with pytest.raises(ValidationError):
            UpstreamInstanceConfig(id="u1", base_url="ftp://u1:8000")
        with pytest.raises(ValidationError):
            UpstreamInstanceConfig(id="u1", base_url="http://u1:8000", weight=0)
        with pytest.raises(ValidationError):
            UpstreamInstanceConfig(id="u1", base_url="http://u1:8000", weight=1001)
        with pytest.raises(ValidationError, match="Duplicate instance id"):
            UpstreamConfig(
                id="dup",
                instances=(
                    UpstreamInstanceConfig(id="same", base_url="http://a:8000"),
                    UpstreamInstanceConfig(id="same", base_url="http://b:8000"),
                ),
            )
        with pytest.raises(ValidationError, match="cannot specify both"):
            UpstreamConfig(
                id="both",
                base_url="http://a:8000",
                instances=(UpstreamInstanceConfig(id="i1", base_url="http://a:8000"),),
            )
        with pytest.raises(ValidationError, match="load_balancing"):
            UpstreamConfig(
                id="badlb",
                base_url="http://a:8000",
                load_balancing="random",
            )


@pytest.mark.asyncio
class TestLoadBalancing:
    async def test_round_robin_distribution_and_exclusion(self):
        cfg = UpstreamConfig(
            id="svc",
            load_balancing="round_robin",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
                UpstreamInstanceConfig(id="i3", base_url="http://i3:8000", enabled=False),
            ),
        )
        pool = UpstreamPool(cfg)
        picks = [(await pool.select_instance()).config.id for _ in range(4)]
        assert picks == ["i1", "i2", "i1", "i2"]

        pool.instances[0].mark_unhealthy("down")
        picks2 = [(await pool.select_instance()).config.id for _ in range(3)]
        assert picks2 == ["i2", "i2", "i2"]

        pool.instances[1].mark_unhealthy("down")
        assert await pool.select_instance() is None

    async def test_weighted_round_robin_smooth_distribution(self):
        cfg = UpstreamConfig(
            id="wsvc",
            load_balancing="weighted_round_robin",
            instances=(
                UpstreamInstanceConfig(id="heavy", base_url="http://h:8000", weight=3),
                UpstreamInstanceConfig(id="light", base_url="http://l:8000", weight=1),
            ),
        )
        pool = UpstreamPool(cfg)
        picks = [(await pool.select_instance()).config.id for _ in range(8)]
        assert picks.count("heavy") == 6
        assert picks.count("light") == 2

    async def test_concurrent_selection_is_safe(self):
        cfg = UpstreamConfig(
            id="csvc",
            load_balancing="round_robin",
            instances=(
                UpstreamInstanceConfig(id="a", base_url="http://a:8000"),
                UpstreamInstanceConfig(id="b", base_url="http://b:8000"),
            ),
        )
        pool = UpstreamPool(cfg)
        results = await asyncio.gather(*(pool.select_instance() for _ in range(20)))
        ids = [r.config.id for r in results]
        assert ids.count("a") == 10
        assert ids.count("b") == 10


@pytest.mark.asyncio
class TestInstanceCircuitBreaker:
    async def test_full_state_machine_and_isolation(self):
        now = [100.0]
        cb_cfg = CircuitBreakerConfig(
            failure_threshold=2,
            recovery_timeout_seconds=10.0,
            half_open_max_probes=1,
        )
        cb_a = InstanceCircuitBreaker("up", "inst-a", cb_cfg, clock=lambda: now[0])
        cb_b = InstanceCircuitBreaker("up", "inst-b", cb_cfg, clock=lambda: now[0])

        assert cb_a.state == CircuitState.CLOSED
        assert await cb_a.allow_request() is True
        await cb_a.record_failure("err1")
        assert cb_a.state == CircuitState.CLOSED
        await cb_a.record_failure("err2")
        assert cb_a.state == CircuitState.OPEN
        assert await cb_a.allow_request() is False

        # Isolation: inst-b remains CLOSED
        assert cb_b.state == CircuitState.CLOSED
        assert await cb_b.allow_request() is True

        # Recovery timeout -> HALF_OPEN, limited to 1 concurrent probe
        now[0] = 110.0
        assert await cb_a.allow_request() is True
        assert cb_a.state == CircuitState.HALF_OPEN
        assert await cb_a.allow_request() is False

        # Probe failure -> back to OPEN
        await cb_a.record_failure("probe_err")
        assert cb_a.state == CircuitState.OPEN
        assert await cb_a.allow_request() is False

        # Second recovery -> probe success -> CLOSED
        now[0] = 120.0
        assert await cb_a.allow_request() is True
        await cb_a.record_success()
        assert cb_a.state == CircuitState.CLOSED
        assert await cb_a.allow_request() is True


@pytest.mark.asyncio
class TestHealthMonitor:
    async def test_health_thresholds_and_clean_shutdown(self):
        cfg = UpstreamConfig(
            id="hup",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000", enabled=False),
            ),
            health_check=HealthCheckConfig(
                path="/health",
                interval_seconds=0.05,
                timeout_seconds=1.0,
                unhealthy_threshold=2,
                healthy_threshold=2,
            ),
        )
        manager = UpstreamManager([cfg])
        pool = manager.get_pool("hup")
        inst1 = pool.instances[0]

        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("down"))

        monitor = UpstreamHealthMonitor(manager=manager, client=mock_client)

        # 1st failure: still healthy (threshold=2)
        await monitor.probe_instance(pool, inst1, mock_client)
        assert inst1.healthy is True

        # 2nd failure: marked unhealthy
        await monitor.probe_instance(pool, inst1, mock_client)
        assert inst1.healthy is False

        # Recover: requires 2 consecutive 200s
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_client.get = AsyncMock(return_value=mock_resp)

        await monitor.probe_instance(pool, inst1, mock_client)
        assert inst1.healthy is False
        await monitor.probe_instance(pool, inst1, mock_client)
        assert inst1.healthy is True

        # Clean worker startup & shutdown
        monitor.prepare_start()
        task = asyncio.create_task(monitor.worker())
        await asyncio.sleep(0.02)
        assert monitor.is_running is True
        monitor.request_stop()
        await asyncio.wait_for(task, timeout=1.0)
        assert monitor.is_running is False

    async def test_health_monitor_immediate_stop_before_start(self):
        monitor = UpstreamHealthMonitor()
        monitor.prepare_start()
        task = asyncio.create_task(monitor.worker())
        monitor.request_stop()
        await asyncio.wait_for(task, timeout=0.5)
        assert task.done()
        assert monitor.is_running is False


@pytest.mark.asyncio
class TestSafeRetryAndFailover:
    def _make_request(self, method: str, path: str, headers=None, body: bytes = b""):
        raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or [])]
        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "raw_path": path.encode("ascii"),
            "headers": raw_headers,
            "scheme": "http",
            "query_string": b"",
        }

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive=receive)

    async def test_safe_retry_excludes_failed_instance_and_succeeds_on_second(self):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(id="r1", path_prefix="/api", upstream_id="svc", max_retries=1)
        pool = UpstreamPool(u)
        matched = MatchedRoute(r, u, "/api", {})

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.headers = httpx.Headers({"content-type": "application/json"})
        ok_resp.aclose = AsyncMock()

        async def _ok_chunks():
            yield b'{"ok":true}'

        ok_resp.aiter_raw = _ok_chunks

        seen_urls = []
        mock_client = MagicMock(spec=httpx.AsyncClient)

        def build_req(method, url, headers=None, content=None, timeout=None):
            seen_urls.append(url)
            return MagicMock(url=url)

        mock_client.build_request.side_effect = build_req
        mock_client.send = AsyncMock(side_effect=[httpx.ConnectError("refused"), ok_resp])

        svc = ProxyService()
        resp = await svc.forward(self._make_request("GET", "/api/items"), matched, mock_client, pool=pool)
        assert resp.status_code == 200
        assert len(seen_urls) == 2
        assert seen_urls[0].startswith("http://i1:8000")
        assert seen_urls[1].startswith("http://i2:8000")

    async def test_does_not_retry_post_or_chunked_streaming_body(self):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(id="r1", path_prefix="/api", upstream_id="svc", max_retries=2)
        svc = ProxyService()

        # 1. POST is never retried by default
        pool1 = UpstreamPool(u)
        mock_client1 = MagicMock(spec=httpx.AsyncClient)
        mock_client1.build_request.return_value = MagicMock()
        mock_client1.send = AsyncMock(side_effect=httpx.ConnectError("refused"))
        resp1 = await svc.forward(
            self._make_request("POST", "/api/items", [("Content-Length", "2")], b"{}"),
            MatchedRoute(r, u, "/api", {}),
            mock_client1,
            pool=pool1,
        )
        assert resp1.status_code == 502
        assert mock_client1.send.await_count == 1

        # 2. Chunked streaming PUT is never retried (non-replayable body)
        pool2 = UpstreamPool(u)
        mock_client2 = MagicMock(spec=httpx.AsyncClient)
        mock_client2.build_request.return_value = MagicMock()
        mock_client2.send = AsyncMock(side_effect=httpx.ConnectError("refused"))
        resp2 = await svc.forward(
            self._make_request("PUT", "/api/items", [("Transfer-Encoding", "chunked")], b"{}"),
            MatchedRoute(r, u, "/api", {}),
            mock_client2,
            pool=pool2,
        )
        assert resp2.status_code == 502
        assert mock_client2.send.await_count == 1

    async def test_does_not_retry_upstream_4xx_or_5xx_or_cancellation(self):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(id="r1", path_prefix="/api", upstream_id="svc", max_retries=1)
        svc = ProxyService()

        # 400 error response is not retried
        err_resp = MagicMock()
        err_resp.status_code = 400
        err_resp.headers = httpx.Headers({})
        err_resp.aclose = AsyncMock()
        err_resp.aiter_raw = AsyncMock(return_value=iter([]))

        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.build_request.return_value = MagicMock()
        mock_client.send = AsyncMock(return_value=err_resp)
        resp = await svc.forward(
            self._make_request("GET", "/api/items"),
            MatchedRoute(r, u, "/api", {}),
            mock_client,
            pool=UpstreamPool(u),
        )
        assert resp.status_code == 400
        assert mock_client.send.await_count == 1

        # CancelledError propagates immediately without retry
        mock_client_cancel = MagicMock(spec=httpx.AsyncClient)
        mock_client_cancel.build_request.return_value = MagicMock()
        mock_client_cancel.send = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await svc.forward(
                self._make_request("GET", "/api/items"),
                MatchedRoute(r, u, "/api", {}),
                mock_client_cancel,
                pool=UpstreamPool(u),
            )
        assert mock_client_cancel.send.await_count == 1

    @pytest.mark.parametrize("exc_cls", [httpx.ConnectTimeout, httpx.PoolTimeout])
    async def test_connect_and_pool_timeouts_retry_and_succeed(self, exc_cls):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(id="r1", path_prefix="/api", upstream_id="svc", max_retries=1)
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.headers = httpx.Headers({})
        ok_resp.aclose = AsyncMock()
        ok_resp.aiter_raw = AsyncMock(return_value=iter([]))

        seen_urls = []
        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.build_request.side_effect = lambda method, url, **kw: (seen_urls.append(url) or MagicMock())
        mock_client.send = AsyncMock(side_effect=[exc_cls("timeout"), ok_resp])

        svc = ProxyService()
        resp = await svc.forward(
            self._make_request("GET", "/api/items"),
            MatchedRoute(r, u, "/api", {}),
            mock_client,
            pool=UpstreamPool(u),
        )
        assert resp.status_code == 200
        assert mock_client.send.await_count == 2
        assert seen_urls[0].startswith("http://i1:8000")
        assert seen_urls[1].startswith("http://i2:8000")

    @pytest.mark.parametrize("exc_cls", [httpx.ReadTimeout, httpx.WriteTimeout])
    async def test_read_and_write_timeouts_do_not_retry_by_default(self, exc_cls):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(
            id="r1",
            path_prefix="/api",
            upstream_id="svc",
            max_retries=2,
            retry_on_timeout=False,
        )
        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.build_request.return_value = MagicMock()
        mock_client.send = AsyncMock(side_effect=exc_cls("rw timeout"))

        svc = ProxyService()
        resp = await svc.forward(
            self._make_request("GET", "/api/items"),
            MatchedRoute(r, u, "/api", {}),
            mock_client,
            pool=UpstreamPool(u),
        )
        assert resp.status_code == 504
        assert mock_client.send.await_count == 1

    @pytest.mark.parametrize("exc_cls", [httpx.ReadTimeout, httpx.WriteTimeout])
    async def test_read_and_write_timeouts_when_retry_on_timeout_enabled_respect_safety(self, exc_cls):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(
            id="r1",
            path_prefix="/api",
            upstream_id="svc",
            max_retries=1,
            retry_on_timeout=True,
        )
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.headers = httpx.Headers({})
        ok_resp.aclose = AsyncMock()
        ok_resp.aiter_raw = AsyncMock(return_value=iter([]))

        svc = ProxyService()

        # Idempotent GET retries when retry_on_timeout=True
        mock_get_client = MagicMock(spec=httpx.AsyncClient)
        mock_get_client.build_request.return_value = MagicMock()
        mock_get_client.send = AsyncMock(side_effect=[exc_cls("rw timeout"), ok_resp])
        resp_get = await svc.forward(
            self._make_request("GET", "/api/items"),
            MatchedRoute(r, u, "/api", {}),
            mock_get_client,
            pool=UpstreamPool(u),
        )
        assert resp_get.status_code == 200
        assert mock_get_client.send.await_count == 2

        # Non-idempotent POST does not retry even when retry_on_timeout=True
        mock_post_client = MagicMock(spec=httpx.AsyncClient)
        mock_post_client.build_request.return_value = MagicMock()
        mock_post_client.send = AsyncMock(side_effect=exc_cls("rw timeout"))
        resp_post = await svc.forward(
            self._make_request("POST", "/api/items", [("Content-Length", "2")], b"{}"),
            MatchedRoute(r, u, "/api", {}),
            mock_post_client,
            pool=UpstreamPool(u),
        )
        assert resp_post.status_code == 504
        assert mock_post_client.send.await_count == 1

        # Chunked PUT does not retry even when retry_on_timeout=True
        mock_chunked_client = MagicMock(spec=httpx.AsyncClient)
        mock_chunked_client.build_request.return_value = MagicMock()
        mock_chunked_client.send = AsyncMock(side_effect=exc_cls("rw timeout"))
        resp_chunked = await svc.forward(
            self._make_request("PUT", "/api/items", [("Transfer-Encoding", "chunked")], b"{}"),
            MatchedRoute(r, u, "/api", {}),
            mock_chunked_client,
            pool=UpstreamPool(u),
        )
        assert resp_chunked.status_code == 504
        assert mock_chunked_client.send.await_count == 1

    async def test_max_retry_exhaustion_excludes_failed_instances_and_returns_502(self):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
                UpstreamInstanceConfig(id="i3", base_url="http://i3:8000"),
            ),
        )
        r = RouteConfig(id="r1", path_prefix="/api", upstream_id="svc", max_retries=1)

        seen_urls = []
        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.build_request.side_effect = lambda method, url, **kw: (seen_urls.append(url) or MagicMock())
        mock_client.send = AsyncMock(side_effect=httpx.ConnectError("refused"))

        svc = ProxyService()
        resp = await svc.forward(
            self._make_request("GET", "/api/items"),
            MatchedRoute(r, u, "/api", {}),
            mock_client,
            pool=UpstreamPool(u),
        )
        assert resp.status_code == 502
        # Initial attempt + max_retries (1 + 1 = 2), even though 3 instances exist
        assert mock_client.send.await_count == 2
        assert len(seen_urls) == 2
        assert len(set(seen_urls)) == 2

    async def test_patch_and_large_body_over_1mib_are_not_retried(self):
        u = UpstreamConfig(
            id="svc",
            instances=(
                UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),
                UpstreamInstanceConfig(id="i2", base_url="http://i2:8000"),
            ),
        )
        r = RouteConfig(id="r1", path_prefix="/api", upstream_id="svc", max_retries=2)
        svc = ProxyService()

        # PATCH is not retried by default
        mock_patch_client = MagicMock(spec=httpx.AsyncClient)
        mock_patch_client.build_request.return_value = MagicMock()
        mock_patch_client.send = AsyncMock(side_effect=httpx.ConnectError("refused"))
        resp_patch = await svc.forward(
            self._make_request("PATCH", "/api/items", [("Content-Length", "2")], b"{}"),
            MatchedRoute(r, u, "/api", {}),
            mock_patch_client,
            pool=UpstreamPool(u),
        )
        assert resp_patch.status_code == 502
        assert mock_patch_client.send.await_count == 1

        # PUT with Content-Length > 1 MiB is not buffered or retried
        large_req = self._make_request("PUT", "/api/items", [("Content-Length", "1048577")], b"x")
        large_req.body = AsyncMock(side_effect=AssertionError("should not buffer >1MiB body"))
        mock_large_client = MagicMock(spec=httpx.AsyncClient)
        mock_large_client.build_request.return_value = MagicMock()
        mock_large_client.send = AsyncMock(side_effect=httpx.ConnectError("refused"))
        resp_large = await svc.forward(
            large_req,
            MatchedRoute(r, u, "/api", {}),
            mock_large_client,
            pool=UpstreamPool(u),
        )
        assert resp_large.status_code == 502
        assert mock_large_client.send.await_count == 1
        assert large_req.body.await_count == 0


@pytest.mark.asyncio
class TestConcurrencyAndSchedulingRegressions:
    async def test_concurrent_half_open_probe_limit_and_state_transitions(self):
        for outcome in ("success", "failure"):
            for _ in range(10):
                now = [100.0]
                cb_cfg = CircuitBreakerConfig(
                    failure_threshold=1,
                    recovery_timeout_seconds=5.0,
                    half_open_max_probes=2,
                )
                cb = InstanceCircuitBreaker("up", "inst-1", cb_cfg, clock=lambda: now[0])
                await cb.record_failure("trip")
                assert cb.state == CircuitState.OPEN

                now[0] = 105.0
                results = await asyncio.gather(*(cb.allow_request() for _ in range(12)))
                assert results.count(True) == 2
                assert results.count(False) == 10
                assert cb.state == CircuitState.HALF_OPEN

                if outcome == "success":
                    await cb.record_success()
                    assert cb.state == CircuitState.CLOSED
                else:
                    await cb.record_failure("probe_failed")
                    assert cb.state == CircuitState.OPEN

    async def test_health_monitor_runs_first_check_immediately_at_low_loop_time(self):
        cfg = UpstreamConfig(
            id="lowclock",
            instances=(UpstreamInstanceConfig(id="i1", base_url="http://i1:8000"),),
            health_check=HealthCheckConfig(path="/health", interval_seconds=30.0),
        )
        manager = UpstreamManager([cfg])
        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_client.get = AsyncMock(return_value=mock_resp)

        monitor = UpstreamHealthMonitor(manager=manager, client=mock_client)
        fake_loop = MagicMock()
        fake_loop.time.side_effect = [1.0, 5.0, 32.0]

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(asyncio, "get_running_loop", lambda: fake_loop)
            await monitor.run_once(force=False)
            assert mock_client.get.await_count == 1
            await monitor.run_once(force=False)
            assert mock_client.get.await_count == 1
            await monitor.run_once(force=False)
            assert mock_client.get.await_count == 2

    async def test_wrr_concurrent_half_open_rejection_does_not_perturb_weights(self):
        now = [100.0]
        cfg = UpstreamConfig(
            id="wrr-cb",
            load_balancing="weighted_round_robin",
            instances=(
                UpstreamInstanceConfig(id="heavy", base_url="http://h:8000", weight=3),
                UpstreamInstanceConfig(id="light", base_url="http://l:8000", weight=1),
            ),
            circuit_breaker=CircuitBreakerConfig(
                failure_threshold=1,
                recovery_timeout_seconds=10.0,
                half_open_max_probes=1,
            ),
        )
        pool = UpstreamPool(cfg, clock=lambda: now[0])
        heavy, light = pool.instances[0], pool.instances[1]

        await heavy.circuit_breaker.record_failure("trip")
        assert heavy.circuit_breaker.state == CircuitState.OPEN

        now[0] = 110.0
        selections = await asyncio.gather(*(pool.select_instance() for _ in range(5)))
        picked_ids = [s.config.id for s in selections]
        assert picked_ids.count("heavy") == 1
        assert picked_ids.count("light") == 4
        # Subsequent normal WRR after heavy closes preserves exact 3:1 sum
        await heavy.circuit_breaker.record_success()
        assert (heavy.current_weight + light.current_weight) == 0
