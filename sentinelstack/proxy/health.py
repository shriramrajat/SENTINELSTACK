import asyncio
import logging
from typing import Optional
import httpx

from sentinelstack.monitoring.metrics import GATEWAY_HEALTH_CHECK_TOTAL
from sentinelstack.proxy.upstream import UpstreamInstanceState, UpstreamManager, UpstreamPool

logger = logging.getLogger(__name__)

MAX_CONCURRENT_HEALTH_CHECKS = 10


class UpstreamHealthMonitor:
    """
    Active asynchronous health-check loop for configured upstream pools.
    Uses bounded concurrency and a reusable httpx.AsyncClient.
    """

    def __init__(
        self,
        manager: Optional[UpstreamManager] = None,
        client: Optional[httpx.AsyncClient] = None,
    ):
        self._manager = manager
        self._client = client
        self._owns_client = client is None
        self.is_running = False
        self._stop_requested = False
        self._stop_event: Optional[asyncio.Event] = None
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_HEALTH_CHECKS)
        self._last_checked_at: dict[str, float] = {}

    def set_manager(self, manager: UpstreamManager) -> None:
        self._manager = manager
        self._last_checked_at.clear()

    def prepare_start(self) -> None:
        self._stop_requested = False
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        self._stop_requested = True
        self.is_running = False
        if self._stop_event is not None:
            self._stop_event.set()

    async def probe_instance(
        self,
        pool: UpstreamPool,
        instance: UpstreamInstanceState,
        client: httpx.AsyncClient,
    ) -> None:
        hc = pool.config.health_check
        if hc is None or not hc.enabled or not instance.config.enabled:
            return

        url = f"{instance.config.base_url}{hc.path}"
        outcome = "unhealthy"
        error_reason = ""

        async with self._semaphore:
            try:
                resp = await client.get(url, timeout=hc.timeout_seconds)
                if 200 <= resp.status_code < 400:
                    outcome = "healthy"
                else:
                    error_reason = f"status_{resp.status_code}"
            except httpx.TimeoutException as exc:
                error_reason = type(exc).__name__
            except httpx.RequestError as exc:
                error_reason = type(exc).__name__

        GATEWAY_HEALTH_CHECK_TOTAL.labels(
            upstream_id=pool.config.id,
            instance_id=instance.config.id,
            outcome=outcome,
        ).inc()

        if outcome == "healthy":
            instance.consecutive_health_failures = 0
            instance.consecutive_health_successes += 1
            if (
                not instance.healthy
                and instance.consecutive_health_successes >= hc.healthy_threshold
            ):
                instance.mark_healthy()
        else:
            instance.consecutive_health_successes = 0
            instance.consecutive_health_failures += 1
            if (
                instance.healthy
                and instance.consecutive_health_failures >= hc.unhealthy_threshold
            ):
                instance.mark_unhealthy(error_reason or "probe_failed")

    async def run_once(self, force: bool = False) -> None:
        if self._manager is None or self._client is None:
            return

        now = asyncio.get_running_loop().time()
        tasks = []
        for pool in self._manager.pools.values():
            hc = pool.config.health_check
            if hc is None or not hc.enabled:
                continue
            last = self._last_checked_at.get(pool.config.id)
            if not force and last is not None and (now - last) < hc.interval_seconds:
                continue
            self._last_checked_at[pool.config.id] = now
            for inst in pool.instances:
                if inst.config.enabled:
                    tasks.append(self.probe_instance(pool, inst, self._client))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def worker(self) -> None:
        if self.is_running:
            logger.warning("Health monitor already running; skipping duplicate start.")
            return

        if self._stop_event is None:
            self._stop_event = asyncio.Event()

        if self._stop_requested:
            self.is_running = False
            self._stop_requested = False
            return

        if self._client is None:
            self._client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                follow_redirects=False,
            )
            self._owns_client = True

        self.is_running = True
        logger.info("Upstream health monitor started.")

        try:
            while self.is_running and not self._stop_event.is_set():
                await self.run_once(force=False)

                # Compute shortest poll interval among enabled health-checked pools (cap 1s for fast stop).
                wait_seconds = 1.0
                if self._manager is not None:
                    intervals = [
                        p.config.health_check.interval_seconds
                        for p in self._manager.pools.values()
                        if p.config.health_check and p.config.health_check.enabled
                    ]
                    if intervals:
                        wait_seconds = min(1.0, min(intervals))

                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=wait_seconds)
                    break
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            logger.info("Upstream health monitor cancelled.")
            raise
        finally:
            self.is_running = False
            self._stop_requested = False
            if self._owns_client and self._client is not None:
                try:
                    await self._client.aclose()
                except Exception:
                    logger.exception("Error closing health monitor HTTP client.")
                finally:
                    self._client = None
            logger.info("Upstream health monitor stopped.")


health_monitor = UpstreamHealthMonitor()
