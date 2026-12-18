import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import FastAPI

from sentinelstack.aggregation.service import AggregationService
from sentinelstack.gateway.main import lifespan
from sentinelstack.logging.service import LogService, log_service
from sentinelstack.monitoring.metrics import (
    AGGREGATION_FAILURES_TOTAL,
    LOG_FLUSH_FAILURES_TOTAL,
    LOG_QUEUE_DROPPED_TOTAL,
    WORKER_RUNNING,
)


@pytest.mark.asyncio
class TestLogWorkerReliability:
    async def test_queue_full_drops_and_increments_metric(self):
        svc = LogService(maxsize=2)
        before = LOG_QUEUE_DROPPED_TOTAL._value.get()

        assert svc.log_request({"id": 1}) is True
        assert svc.log_request({"id": 2}) is True
        assert svc.log_request({"id": 3}) is False

        assert svc.queue.qsize() == 2
        assert LOG_QUEUE_DROPPED_TOTAL._value.get() == before + 1

    async def test_duplicate_worker_start_is_prevented(self):
        svc = LogService(maxsize=10)
        svc.is_running = True
        # Should return immediately without entering loop
        await svc.worker()
        assert svc.is_running is True

    async def test_graceful_shutdown_drains_queued_logs_and_cleans_up_session(self):
        svc = LogService(maxsize=10)
        svc.log_request({"request_id": "r1"})
        svc.log_request({"request_id": "r2"})

        mock_db = AsyncMock()
        mock_cm = AsyncMock()
        mock_cm.__aenter__.return_value = mock_db
        mock_cm.__aexit__.return_value = False

        with patch("sentinelstack.logging.service.AsyncSessionLocal", return_value=mock_cm):
            task = asyncio.create_task(svc.worker())
            await asyncio.sleep(0.05)
            svc.request_stop()
            await asyncio.wait_for(task, timeout=2.0)

        assert task.done()
        assert svc.is_running is False
        assert svc.queue.empty()
        assert WORKER_RUNNING.labels(worker="log")._value.get() == 0
        assert mock_db.commit.await_count >= 1
        assert mock_cm.__aexit__.await_count >= 1

    async def test_flush_error_rolls_back_and_worker_recovers_for_next_batch(self):
        svc = LogService(maxsize=10)
        before_failures = LOG_FLUSH_FAILURES_TOTAL._value.get()

        bad_db = AsyncMock()
        bad_db.execute.side_effect = RuntimeError("db error")
        bad_cm = AsyncMock()
        bad_cm.__aenter__.return_value = bad_db
        bad_cm.__aexit__.return_value = False

        good_db = AsyncMock()
        good_cm = AsyncMock()
        good_cm.__aenter__.return_value = good_db
        good_cm.__aexit__.return_value = False

        with patch(
            "sentinelstack.logging.service.AsyncSessionLocal",
            side_effect=[bad_cm, good_cm],
        ):
            await svc._flush_batch([{"request_id": "bad"}])
            assert LOG_FLUSH_FAILURES_TOTAL._value.get() == before_failures + 1
            bad_db.rollback.assert_awaited_once()
            bad_cm.__aexit__.assert_awaited_once()

            await svc._flush_batch([{"request_id": "good"}])
            good_db.commit.assert_awaited_once()
            good_cm.__aexit__.assert_awaited_once()

    async def test_log_worker_cancellation_resets_state(self):
        svc = LogService(maxsize=10)
        task = asyncio.create_task(svc.worker())
        await asyncio.sleep(0.02)
        assert svc.is_running is True

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert svc.is_running is False
        assert WORKER_RUNNING.labels(worker="log")._value.get() == 0

    async def test_flush_batch_yields_to_event_loop_and_handles_concurrent_enqueues(self):
        svc = LogService(maxsize=5)
        before_dropped = LOG_QUEUE_DROPPED_TOTAL._value.get()
        for i in range(12):
            svc.log_request({"request_id": f"r-{i}"})
        assert svc.queue.qsize() == 5
        assert LOG_QUEUE_DROPPED_TOTAL._value.get() == before_dropped + 7

        io_started = asyncio.Event()
        release_io = asyncio.Event()
        concurrent_progress = 0

        async def _slow_async_commit():
            io_started.set()
            await release_io.wait()

        mock_db = AsyncMock()
        mock_db.commit.side_effect = _slow_async_commit
        mock_cm = AsyncMock()
        mock_cm.__aenter__.return_value = mock_db
        mock_cm.__aexit__.return_value = False

        async def _other_loop_work():
            nonlocal concurrent_progress
            await io_started.wait()
            for _ in range(5):
                concurrent_progress += 1
                await asyncio.sleep(0)
            release_io.set()

        with patch("sentinelstack.logging.service.AsyncSessionLocal", return_value=mock_cm):
            await asyncio.gather(
                svc._flush_batch([{"request_id": "b1"}]),
                _other_loop_work(),
            )

        assert concurrent_progress == 5
        mock_db.execute.assert_awaited_once()
        mock_cm.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
class TestAggregationWorkerReliability:
    async def test_aggregation_failure_rolls_back_and_allows_subsequent_runs(self):
        svc = AggregationService()
        before_failures = AGGREGATION_FAILURES_TOTAL._value.get()

        bad_session = AsyncMock()
        bad_session.execute.side_effect = RuntimeError("query failed")
        await svc.aggregate_last_period(bad_session)

        assert AGGREGATION_FAILURES_TOTAL._value.get() == before_failures + 1
        bad_session.rollback.assert_awaited_once()

        good_session = AsyncMock()
        scalar_result = MagicMock()
        scalar_result.scalar.return_value = 1  # Already aggregated
        good_session.execute.return_value = scalar_result
        await svc.aggregate_last_period(good_session)
        assert AGGREGATION_FAILURES_TOTAL._value.get() == before_failures + 1

    async def test_aggregation_worker_stops_cleanly_on_request_stop(self):
        svc = AggregationService()
        task = asyncio.create_task(svc.worker())
        await asyncio.sleep(0.02)
        assert svc.is_running is True

        svc.request_stop()
        await asyncio.wait_for(task, timeout=2.0)

        assert svc.is_running is False
        assert WORKER_RUNNING.labels(worker="aggregation")._value.get() == 0


@pytest.mark.asyncio
class TestLifespanLifecycle:
    async def test_lifespan_starts_workers_once_and_shuts_down_cleanly(self):
        test_app = FastAPI()

        async def _fake_worker(stop_flag_getter):
            try:
                while stop_flag_getter():
                    await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                raise

        log_started = 0
        agg_started = 0
        log_running = True
        agg_running = True

        async def fake_log_worker():
            nonlocal log_started
            log_started += 1
            await _fake_worker(lambda: log_running)

        async def fake_agg_worker():
            nonlocal agg_started
            agg_started += 1
            await _fake_worker(lambda: agg_running)

        def stop_log():
            nonlocal log_running
            log_running = False

        def stop_agg():
            nonlocal agg_running
            agg_running = False

        with patch("sentinelstack.gateway.main.log_service.worker", side_effect=fake_log_worker), \
             patch("sentinelstack.gateway.main.log_service.request_stop", side_effect=stop_log), \
             patch("sentinelstack.gateway.main.aggregation_service.worker", side_effect=fake_agg_worker), \
             patch("sentinelstack.gateway.main.aggregation_service.request_stop", side_effect=stop_agg):
            async with lifespan(test_app):
                await asyncio.sleep(0)
                tasks = list(test_app.state.worker_tasks.values())
                assert len(tasks) == 3
                assert log_started == 1
                assert agg_started == 1
                assert all(not t.done() for t in tasks)

            assert test_app.state.worker_tasks == {}
            assert all(t.done() for t in tasks)

    async def test_lifespan_immediate_exit_with_real_workers_completes_under_half_second(self):
        while not log_service.queue.empty():
            log_service.queue.get_nowait()
            log_service.queue.task_done()

        test_app = FastAPI()
        start = asyncio.get_running_loop().time()

        async with lifespan(test_app):
            # Exit immediately without yielding control to workers.
            tasks = list(test_app.state.worker_tasks.values())
            assert len(tasks) == 3

        elapsed = asyncio.get_running_loop().time() - start
        assert elapsed < 0.5
        assert test_app.state.worker_tasks == {}
        assert all(t.done() for t in tasks)

    async def test_lifespan_cleans_up_on_route_registry_startup_failure(self):
        test_app = FastAPI()
        with patch("sentinelstack.config.Settings.build_route_registry", side_effect=ValueError("bad routes")):
            with pytest.raises(ValueError, match="bad routes"):
                async with lifespan(test_app):
                    pass

        assert getattr(test_app.state, "worker_tasks", {}) == {}
        assert getattr(test_app.state, "proxy_client", None) is None
        pending = [
            t for t in asyncio.all_tasks()
            if not t.done() and t.get_name().startswith("sentinelstack-")
        ]
        assert pending == []

    async def test_lifespan_cleans_up_on_proxy_client_and_partial_startup_failure(self):
        test_app = FastAPI()
        with patch("sentinelstack.gateway.main.create_proxy_client", side_effect=RuntimeError("client init failed")):
            with pytest.raises(RuntimeError, match="client init failed"):
                async with lifespan(test_app):
                    pass

        assert test_app.state.worker_tasks == {}
        assert getattr(test_app.state, "proxy_client", None) is None
        pending = [
            t for t in asyncio.all_tasks()
            if not t.done() and t.get_name().startswith("sentinelstack-")
        ]
        assert pending == []

        # Failure after proxy_client and first two workers are started
        mock_client = MagicMock()
        mock_client.aclose = AsyncMock()
        with patch("sentinelstack.gateway.main.create_proxy_client", return_value=mock_client), \
             patch("sentinelstack.gateway.main.health_monitor.prepare_start", side_effect=RuntimeError("health fail")):
            with pytest.raises(RuntimeError, match="health fail"):
                async with lifespan(test_app):
                    pass

        mock_client.aclose.assert_awaited_once()
        assert test_app.state.worker_tasks == {}
        assert test_app.state.proxy_client is None
        pending_after = [
            t for t in asyncio.all_tasks()
            if not t.done() and t.get_name().startswith("sentinelstack-")
        ]
        assert pending_after == []

    async def test_lifespan_cleans_up_workers_and_clients_on_context_exception(self):
        test_app = FastAPI()
        mock_client = MagicMock()
        mock_client.aclose = AsyncMock()
        tasks = []

        with patch("sentinelstack.gateway.main.create_proxy_client", return_value=mock_client):
            with pytest.raises(RuntimeError, match="app runtime error"):
                async with lifespan(test_app):
                    await asyncio.sleep(0)
                    tasks = list(test_app.state.worker_tasks.values())
                    assert len(tasks) == 3
                    raise RuntimeError("app runtime error")

        assert all(t.done() for t in tasks)
        mock_client.aclose.assert_awaited_once()
        assert test_app.state.worker_tasks == {}
        assert test_app.state.proxy_client is None
        pending = [
            t for t in asyncio.all_tasks()
            if not t.done() and t.get_name().startswith("sentinelstack-")
        ]
        assert pending == []
