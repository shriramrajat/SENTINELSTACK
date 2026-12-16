import asyncio
from collections import OrderedDict
import logging
import time
from typing import Callable

from sentinelstack.monitoring.metrics import (
    REDIS_CIRCUIT_BREAKER_STATE,
    REDIS_CIRCUIT_BREAKER_TRANSITIONS_TOTAL,
)

logger = logging.getLogger(__name__)

MAX_FALLBACK_IPS = 10_000
EMERGENCY_CAPACITY = 10.0
EMERGENCY_WINDOW_SECONDS = 60.0
EMERGENCY_REFILL_RATE = EMERGENCY_CAPACITY / EMERGENCY_WINDOW_SECONDS

FALLBACK_RATES: OrderedDict[str, dict] = OrderedDict()


def check_emergency_limit(ip: str, clock: Callable[[], float] = time.time) -> bool:
    """
    Bounded in-memory LRU token-bucket fallback (10 requests / 60s per IP).
    Evicts the least-recently-used IP when MAX_FALLBACK_IPS is reached.
    Note: Local to the worker process; does not provide global distributed state.
    """
    now = clock()

    if ip in FALLBACK_RATES:
        FALLBACK_RATES.move_to_end(ip)
        state = FALLBACK_RATES[ip]
    else:
        if len(FALLBACK_RATES) >= MAX_FALLBACK_IPS:
            FALLBACK_RATES.popitem(last=False)
        state = {"tokens": EMERGENCY_CAPACITY, "last_refill": now}
        FALLBACK_RATES[ip] = state

    delta = max(0.0, now - state["last_refill"])
    tokens = min(EMERGENCY_CAPACITY, state["tokens"] + (delta * EMERGENCY_REFILL_RATE))

    if tokens >= 1.0:
        state["tokens"] = tokens - 1.0
        state["last_refill"] = now
        return True

    state["tokens"] = tokens
    state["last_refill"] = now
    return False


class RedisCircuitBreaker:
    """
    Lightweight process-local circuit breaker for Redis rate limiting.
    Opens for `cooldown_seconds` on Redis/network failure, allows a single
    concurrent half-open probe after cooldown, and closes on probe success.
    """

    def __init__(
        self,
        cooldown_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._opened_at: float | None = None
        self._probe_in_flight: bool = False
        self._lock = asyncio.Lock()

    @property
    def is_open(self) -> bool:
        return self._opened_at is not None

    async def should_attempt_redis(self) -> bool:
        """Return True if this request should call Redis, False to skip during cooldown."""
        async with self._lock:
            if self._opened_at is None:
                return True
            elapsed = self._clock() - self._opened_at
            if elapsed < self.cooldown_seconds:
                return False
            if self._probe_in_flight:
                return False
            self._probe_in_flight = True
            return True

    async def record_success(self) -> None:
        async with self._lock:
            was_open = self._opened_at is not None
            self._opened_at = None
            self._probe_in_flight = False
        if was_open:
            REDIS_CIRCUIT_BREAKER_STATE.set(0)
            REDIS_CIRCUIT_BREAKER_TRANSITIONS_TOTAL.labels(to_state="closed").inc()
            logger.info("Redis rate limiter recovered; resuming distributed rate limiting.")

    async def record_failure(self, exc: BaseException) -> None:
        async with self._lock:
            was_closed = self._opened_at is None
            self._opened_at = self._clock()
            self._probe_in_flight = False
        if was_closed:
            REDIS_CIRCUIT_BREAKER_STATE.set(1)
            REDIS_CIRCUIT_BREAKER_TRANSITIONS_TOTAL.labels(to_state="open").inc()
            logger.warning(
                "Redis rate limiter unavailable (%s); opening circuit for %.1fs.",
                type(exc).__name__,
                self.cooldown_seconds,
            )

    async def release_probe(self) -> None:
        """Release half-open probe slot if a non-Redis exception or cancellation occurred."""
        async with self._lock:
            self._probe_in_flight = False

    async def reset(self) -> None:
        async with self._lock:
            self._opened_at = None
            self._probe_in_flight = False
        REDIS_CIRCUIT_BREAKER_STATE.set(0)
