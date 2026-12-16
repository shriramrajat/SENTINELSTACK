import asyncio
import datetime
import logging
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sentinelstack.aggregation.models import RequestMetric
from sentinelstack.database import AsyncSessionLocal
from sentinelstack.logging.models import RequestLog
from sentinelstack.monitoring.metrics import AGGREGATION_FAILURES_TOTAL, WORKER_RUNNING

logger = logging.getLogger(__name__)


class AggregationService:
    def __init__(self):
        self.is_running = False
        self._stop_requested = False
        self._stop_event: asyncio.Event | None = None
        self._run_lock = asyncio.Lock()

    def prepare_start(self) -> None:
        """Reset stop state before scheduling a new worker task."""
        self._stop_requested = False
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        """Signal the aggregation worker to stop sleeping and exit."""
        self._stop_requested = True
        self.is_running = False
        if self._stop_event is not None:
            self._stop_event.set()

    async def aggregate_last_period(self, session: AsyncSession, period_minutes: int = 1):
        """
        Aggregates logs from the last period into the metrics table.
        Computes avg_latency_ms and p95_latency_ms per (method, path, status_code) group.
        Protected by an in-process lock to prevent overlapping runs.
        """
        if self._run_lock.locked():
            logger.warning("Aggregation run skipped because a previous run is still active.")
            return

        async with self._run_lock:
            now = datetime.datetime.utcnow()
            bucket_end = now.replace(second=0, microsecond=0)
            bucket_start = bucket_end - datetime.timedelta(minutes=period_minutes)

            try:
                stmt_check = select(RequestMetric).where(
                    RequestMetric.bucket_time == bucket_start
                ).limit(1)
                existing = await session.execute(stmt_check)
                if existing.scalar():
                    return

                stmt = (
                    select(
                        RequestLog.method,
                        RequestLog.path,
                        RequestLog.status_code,
                        func.count(RequestLog.id).label("count"),
                        func.sum(
                            case((RequestLog.error_flag == True, 1), else_=0)
                        ).label("errors"),
                        func.avg(RequestLog.latency_ms).label("avg_latency"),
                    )
                    .where(RequestLog.timestamp >= bucket_start)
                    .where(RequestLog.timestamp < bucket_end)
                    .group_by(RequestLog.method, RequestLog.path, RequestLog.status_code)
                )

                result = await session.execute(stmt)
                rows = result.all()

                if not rows:
                    return

                p95_stmt = (
                    select(
                        RequestLog.method,
                        RequestLog.path,
                        RequestLog.status_code,
                        func.percentile_cont(0.95)
                        .within_group(RequestLog.latency_ms.asc())
                        .label("p95_latency"),
                    )
                    .where(RequestLog.timestamp >= bucket_start)
                    .where(RequestLog.timestamp < bucket_end)
                    .group_by(RequestLog.method, RequestLog.path, RequestLog.status_code)
                )

                p95_result = await session.execute(p95_stmt)
                p95_map: dict = {
                    (r.method, r.path, r.status_code): float(r.p95_latency)
                    for r in p95_result.all()
                    if r.p95_latency is not None
                }

                metrics_to_insert = []
                for row in rows:
                    key = (row.method, row.path, row.status_code)
                    metrics_to_insert.append(
                        RequestMetric(
                            bucket_time=bucket_start,
                            method=row.method,
                            path=row.path,
                            status_code=row.status_code,
                            total_requests=row.count,
                            total_errors=row.errors or 0,
                            avg_latency_ms=float(row.avg_latency) if row.avg_latency else 0.0,
                            p95_latency_ms=p95_map.get(key, 0.0),
                        )
                    )

                session.add_all(metrics_to_insert)
                await session.commit()
                logger.info(
                    "Aggregated %d metric groups for %s",
                    len(metrics_to_insert),
                    bucket_start.isoformat(),
                )

                from sentinelstack.incidents.service import incident_service
                await incident_service.check_thresholds(session, bucket_start)

            except asyncio.CancelledError:
                await session.rollback()
                raise
            except Exception:
                AGGREGATION_FAILURES_TOTAL.inc()
                logger.exception("Aggregation failed for bucket %s", bucket_start.isoformat())
                await session.rollback()

    async def worker(self) -> None:
        """Background task that triggers aggregation every minute."""
        if self.is_running:
            logger.warning("Aggregation worker already running; skipping duplicate start.")
            return

        if self._stop_event is None:
            self._stop_event = asyncio.Event()

        if self._stop_requested:
            self.is_running = False
            self._stop_requested = False
            WORKER_RUNNING.labels(worker="aggregation").set(0)
            return

        self.is_running = True
        WORKER_RUNNING.labels(worker="aggregation").set(1)
        logger.info("Aggregation worker started.")

        try:
            while self.is_running and not self._stop_event.is_set():
                now = datetime.datetime.utcnow()
                next_minute = (now + datetime.timedelta(minutes=1)).replace(
                    second=0, microsecond=0
                )
                delay = max(0.0, (next_minute - now).total_seconds() + 2.0)

                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                    break
                except asyncio.TimeoutError:
                    pass

                if not self.is_running or self._stop_event.is_set():
                    break

                try:
                    async with AsyncSessionLocal() as db:
                        await self.aggregate_last_period(db)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    AGGREGATION_FAILURES_TOTAL.inc()
                    logger.exception("Unhandled error in aggregation worker loop; continuing.")
        except asyncio.CancelledError:
            logger.info("Aggregation worker cancelled.")
            raise
        finally:
            self.is_running = False
            self._stop_requested = False
            WORKER_RUNNING.labels(worker="aggregation").set(0)
            logger.info("Aggregation worker stopped.")


# Global Instance
aggregation_service = AggregationService()
