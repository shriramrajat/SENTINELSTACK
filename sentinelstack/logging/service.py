import asyncio
import logging
import time
from typing import Dict, List
from sqlalchemy import insert
from sentinelstack.database import AsyncSessionLocal
from sentinelstack.logging.models import RequestLog
from sentinelstack.monitoring.metrics import (
    LOG_FLUSH_FAILURES_TOTAL,
    LOG_QUEUE_DROPPED_TOTAL,
    LOG_QUEUE_SIZE,
    WORKER_RUNNING,
)

logger = logging.getLogger(__name__)

# Configuration
BATCH_SIZE = 100
FLUSH_INTERVAL = 5.0  # Seconds


class LogService:
    def __init__(self, maxsize: int = 10_000):
        # maxsize prevents unbounded memory growth under extreme load.
        # Logs are intentionally dropped when the queue is full — availability
        # beats data completeness here (documented trade-off).
        self.queue: asyncio.Queue[Dict] = asyncio.Queue(maxsize=maxsize)
        self.is_running = False
        self._stop_requested = False
        self._stop_event: asyncio.Event | None = None
        self._last_drop_log_at: float = 0.0

    def log_request(self, log_data: Dict) -> bool:
        """Non-blocking add to queue. Returns True if enqueued, False if dropped."""
        try:
            self.queue.put_nowait(log_data)
            LOG_QUEUE_SIZE.set(self.queue.qsize())
            return True
        except asyncio.QueueFull:
            LOG_QUEUE_DROPPED_TOTAL.inc()
            now = time.monotonic()
            if now - self._last_drop_log_at >= 10.0:
                self._last_drop_log_at = now
                logger.warning(
                    "Request log queue is full (maxsize=%d); dropping log entries.",
                    self.queue.maxsize,
                )
            return False

    def prepare_start(self) -> None:
        """Reset stop state before scheduling a new worker task."""
        self._stop_requested = False
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        """Signal the worker to drain remaining logs and exit."""
        self._stop_requested = True
        self.is_running = False
        if self._stop_event is not None:
            self._stop_event.set()

    async def worker(self) -> None:
        """Background task to drain queue in batches."""
        if self.is_running:
            logger.warning("Log worker already running; skipping duplicate start.")
            return

        if self._stop_event is None:
            self._stop_event = asyncio.Event()

        if self._stop_requested:
            try:
                await self.drain()
            finally:
                self.is_running = False
                self._stop_requested = False
                WORKER_RUNNING.labels(worker="log").set(0)
                LOG_QUEUE_SIZE.set(self.queue.qsize())
            return

        self.is_running = True
        WORKER_RUNNING.labels(worker="log").set(1)
        logger.info("Log worker started.")

        try:
            while self.is_running and not self._stop_event.is_set():
                batch: List[Dict] = []
                try:
                    get_task = asyncio.create_task(self.queue.get())
                    stop_task = asyncio.create_task(self._stop_event.wait())
                    done, pending = await asyncio.wait(
                        {get_task, stop_task},
                        timeout=FLUSH_INTERVAL,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

                    if get_task in done and not get_task.cancelled():
                        batch.append(get_task.result())
                        self.queue.task_done()

                    while not self.queue.empty() and len(batch) < BATCH_SIZE:
                        batch.append(self.queue.get_nowait())
                        self.queue.task_done()

                    if batch:
                        await self._flush_batch(batch)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Log worker iteration failed; continuing.")

            # Graceful shutdown drain: flush remaining queued items in bounded batches.
            await self.drain()
        except asyncio.CancelledError:
            logger.info("Log worker cancelled.")
            raise
        finally:
            self.is_running = False
            self._stop_requested = False
            WORKER_RUNNING.labels(worker="log").set(0)
            LOG_QUEUE_SIZE.set(self.queue.qsize())
            logger.info("Log worker stopped.")

    async def drain(self) -> None:
        """Drain all currently queued items to the database."""
        while not self.queue.empty():
            batch: List[Dict] = []
            while not self.queue.empty() and len(batch) < BATCH_SIZE:
                batch.append(self.queue.get_nowait())
                self.queue.task_done()
            if batch:
                await self._flush_batch(batch)

    async def _flush_batch(self, batch: List[Dict]) -> None:
        async with AsyncSessionLocal() as db:
            try:
                await db.execute(insert(RequestLog).values(batch))
                await db.commit()
            except Exception:
                LOG_FLUSH_FAILURES_TOTAL.inc()
                logger.exception("Failed to flush %d request logs to database.", len(batch))
                await db.rollback()
        LOG_QUEUE_SIZE.set(self.queue.qsize())


# Global Instance
log_service = LogService()
