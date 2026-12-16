import asyncio
from enum import Enum
import logging
import time
from typing import Callable, Dict, Iterable, List, Optional, Set
from sentinelstack.monitoring.metrics import (
    GATEWAY_CIRCUIT_BREAKER_STATE,
    GATEWAY_CIRCUIT_BREAKER_TRANSITIONS_TOTAL,
    GATEWAY_LOAD_BALANCER_SELECTIONS_TOTAL,
    GATEWAY_UPSTREAM_INSTANCE_HEALTH,
)
from sentinelstack.proxy.config import (
    CircuitBreakerConfig,
    UpstreamConfig,
    UpstreamInstanceConfig,
)

logger = logging.getLogger(__name__)


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


_STATE_TO_GAUGE = {
    CircuitState.CLOSED: 0,
    CircuitState.OPEN: 1,
    CircuitState.HALF_OPEN: 2,
}


class InstanceCircuitBreaker:
    """
    Independent, concurrency-safe per-instance circuit breaker.
    Supports CLOSED -> OPEN -> HALF_OPEN -> CLOSED/OPEN transitions.
    """

    def __init__(
        self,
        upstream_id: str,
        instance_id: str,
        config: CircuitBreakerConfig,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.upstream_id = upstream_id
        self.instance_id = instance_id
        self.config = config
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: Optional[float] = None
        self._half_open_in_flight = 0
        self._lock = asyncio.Lock()
        GATEWAY_CIRCUIT_BREAKER_STATE.labels(
            upstream_id=upstream_id, instance_id=instance_id
        ).set(0)

    @property
    def state(self) -> CircuitState:
        return self._state

    def can_attempt_sync(self) -> bool:
        """Non-mutating eligibility check for candidate filtering."""
        if self._state == CircuitState.CLOSED:
            return True
        if self._state == CircuitState.OPEN:
            if self._opened_at is None:
                return False
            return (self._clock() - self._opened_at) >= self.config.recovery_timeout_seconds
        return self._half_open_in_flight < self.config.half_open_max_probes

    async def allow_request(self) -> bool:
        """Acquire permission to send a request to this instance."""
        transitioned_to: Optional[CircuitState] = None
        async with self._lock:
            if self._state == CircuitState.CLOSED:
                return True

            if self._state == CircuitState.OPEN:
                if (
                    self._opened_at is not None
                    and (self._clock() - self._opened_at) >= self.config.recovery_timeout_seconds
                ):
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_in_flight = 1
                    transitioned_to = CircuitState.HALF_OPEN
                else:
                    return False
            elif self._state == CircuitState.HALF_OPEN:
                if self._half_open_in_flight < self.config.half_open_max_probes:
                    self._half_open_in_flight += 1
                    return True
                return False

        if transitioned_to is not None:
            GATEWAY_CIRCUIT_BREAKER_STATE.labels(
                upstream_id=self.upstream_id, instance_id=self.instance_id
            ).set(_STATE_TO_GAUGE[transitioned_to])
            GATEWAY_CIRCUIT_BREAKER_TRANSITIONS_TOTAL.labels(
                upstream_id=self.upstream_id,
                instance_id=self.instance_id,
                to_state=transitioned_to.value,
            ).inc()
            logger.info(
                "Upstream circuit breaker half-open upstream_id=%s instance_id=%s",
                self.upstream_id,
                self.instance_id,
            )
        return True

    async def record_success(self) -> None:
        transitioned_to: Optional[CircuitState] = None
        async with self._lock:
            self._consecutive_failures = 0
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.CLOSED
                self._opened_at = None
                self._half_open_in_flight = 0
                transitioned_to = CircuitState.CLOSED

        if transitioned_to is not None:
            GATEWAY_CIRCUIT_BREAKER_STATE.labels(
                upstream_id=self.upstream_id, instance_id=self.instance_id
            ).set(0)
            GATEWAY_CIRCUIT_BREAKER_TRANSITIONS_TOTAL.labels(
                upstream_id=self.upstream_id,
                instance_id=self.instance_id,
                to_state=transitioned_to.value,
            ).inc()
            logger.info(
                "Upstream circuit breaker closed upstream_id=%s instance_id=%s",
                self.upstream_id,
                self.instance_id,
            )

    async def record_failure(self, reason: str = "") -> None:
        transitioned_to: Optional[CircuitState] = None
        async with self._lock:
            self._consecutive_failures += 1
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                self._half_open_in_flight = 0
                transitioned_to = CircuitState.OPEN
            elif (
                self._state == CircuitState.CLOSED
                and self._consecutive_failures >= self.config.failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                transitioned_to = CircuitState.OPEN

        if transitioned_to is not None:
            GATEWAY_CIRCUIT_BREAKER_STATE.labels(
                upstream_id=self.upstream_id, instance_id=self.instance_id
            ).set(1)
            GATEWAY_CIRCUIT_BREAKER_TRANSITIONS_TOTAL.labels(
                upstream_id=self.upstream_id,
                instance_id=self.instance_id,
                to_state=transitioned_to.value,
            ).inc()
            logger.warning(
                "Upstream circuit breaker opened upstream_id=%s instance_id=%s failures=%d reason=%s",
                self.upstream_id,
                self.instance_id,
                self._consecutive_failures,
                reason or "error",
            )

    async def release_probe(self) -> None:
        async with self._lock:
            if self._state == CircuitState.HALF_OPEN and self._half_open_in_flight > 0:
                self._half_open_in_flight -= 1


class UpstreamInstanceState:
    """Runtime health, weight, and circuit-breaker state for one upstream instance."""

    def __init__(
        self,
        upstream_id: str,
        config: UpstreamInstanceConfig,
        cb_config: CircuitBreakerConfig,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.upstream_id = upstream_id
        self.config = config
        self.healthy: bool = True
        self.consecutive_health_failures: int = 0
        self.consecutive_health_successes: int = 0
        self.last_error: Optional[str] = None
        self.current_weight: int = 0
        self.circuit_breaker = InstanceCircuitBreaker(
            upstream_id=upstream_id,
            instance_id=config.id,
            config=cb_config,
            clock=clock,
        )
        GATEWAY_UPSTREAM_INSTANCE_HEALTH.labels(
            upstream_id=upstream_id, instance_id=config.id
        ).set(1 if config.enabled else 0)

    def mark_healthy(self) -> None:
        was_healthy = self.healthy
        self.healthy = True
        self.consecutive_health_failures = 0
        self.last_error = None
        GATEWAY_UPSTREAM_INSTANCE_HEALTH.labels(
            upstream_id=self.upstream_id, instance_id=self.config.id
        ).set(1)
        if not was_healthy:
            logger.info(
                "Upstream instance recovered upstream_id=%s instance_id=%s",
                self.upstream_id,
                self.config.id,
            )

    def mark_unhealthy(self, error: str) -> None:
        was_healthy = self.healthy
        self.healthy = False
        self.consecutive_health_successes = 0
        self.last_error = error
        GATEWAY_UPSTREAM_INSTANCE_HEALTH.labels(
            upstream_id=self.upstream_id, instance_id=self.config.id
        ).set(0)
        if was_healthy:
            logger.warning(
                "Upstream instance marked unhealthy upstream_id=%s instance_id=%s reason=%s",
                self.upstream_id,
                self.config.id,
                error,
            )


class UpstreamPool:
    """Manages instance selection (RR / Smooth WRR) for one upstream service."""

    def __init__(
        self,
        config: UpstreamConfig,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config
        self.instances: List[UpstreamInstanceState] = [
            UpstreamInstanceState(
                upstream_id=config.id,
                config=inst_cfg,
                cb_config=config.circuit_breaker,
                clock=clock,
            )
            for inst_cfg in config.instances
        ]
        self._rr_index = 0
        self._lock = asyncio.Lock()

    async def select_instance(
        self, exclude_ids: Optional[Set[str]] = None
    ) -> Optional[UpstreamInstanceState]:
        excluded = set(exclude_ids) if exclude_ids else set()

        selected: Optional[UpstreamInstanceState] = None

        async with self._lock:
            while True:
                candidates = [
                    inst
                    for inst in self.instances
                    if inst.config.enabled
                    and inst.healthy
                    and inst.config.id not in excluded
                    and inst.circuit_breaker.can_attempt_sync()
                ]
                if not candidates:
                    return None

                if self.config.load_balancing == "weighted_round_robin":
                    total_weight = sum(c.config.weight for c in candidates)
                    trial_weights = {
                        c.config.id: c.current_weight + c.config.weight
                        for c in candidates
                    }
                    best = max(candidates, key=lambda c: trial_weights[c.config.id])
                    if await best.circuit_breaker.allow_request():
                        for c in candidates:
                            c.current_weight = trial_weights[c.config.id]
                        best.current_weight -= total_weight
                        selected = best
                        break
                    excluded.add(best.config.id)
                else:
                    n = len(self.instances)
                    candidate_set = {c.config.id for c in candidates}
                    picked: Optional[UpstreamInstanceState] = None
                    next_rr_index = self._rr_index
                    for offset in range(n):
                        idx = (self._rr_index + offset) % n
                        inst = self.instances[idx]
                        if inst.config.id in candidate_set:
                            picked = inst
                            next_rr_index = (idx + 1) % n
                            break
                    if picked is None:
                        return None
                    if await picked.circuit_breaker.allow_request():
                        self._rr_index = next_rr_index
                        selected = picked
                        break
                    excluded.add(picked.config.id)

        GATEWAY_LOAD_BALANCER_SELECTIONS_TOTAL.labels(
            upstream_id=self.config.id,
            instance_id=selected.config.id,
            strategy=self.config.load_balancing,
        ).inc()
        return selected


class UpstreamManager:
    """Registry of UpstreamPools keyed by upstream_id."""

    def __init__(
        self,
        upstreams: Iterable[UpstreamConfig],
        clock: Callable[[], float] = time.monotonic,
    ):
        self.pools: Dict[str, UpstreamPool] = {
            up.id: UpstreamPool(up, clock=clock) for up in upstreams
        }

    def get_pool(self, upstream_id: str) -> Optional[UpstreamPool]:
        return self.pools.get(upstream_id)
