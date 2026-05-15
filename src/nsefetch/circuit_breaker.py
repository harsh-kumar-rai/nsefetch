from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from .config import Settings, load_settings
from .exceptions import CircuitBreakerOpenError


class CircuitBreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class CircuitBreakerSnapshot:
    state: CircuitBreakerState
    failure_count: int
    block_count: int
    opened_at: float | None = None
    reason: str | None = None


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int,
        block_threshold: int,
        window_seconds: int,
        cooldown_seconds: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.block_threshold = block_threshold
        self.window_seconds = window_seconds
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._state = CircuitBreakerState.CLOSED
        self._opened_at: float | None = None
        self._reason: str | None = None
        self._failure_events: deque[float] = deque()
        self._block_events: deque[float] = deque()
        self._half_open_probe_in_flight = False
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> CircuitBreaker:
        resolved_settings = settings if settings is not None else load_settings()
        return cls(
            failure_threshold=resolved_settings.circuit_breaker_failure_threshold,
            block_threshold=resolved_settings.circuit_breaker_block_threshold,
            window_seconds=resolved_settings.circuit_breaker_window_seconds,
            cooldown_seconds=resolved_settings.circuit_breaker_cooldown_seconds,
        )

    def check(self) -> None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            if self._state == CircuitBreakerState.OPEN:
                opened_at = self._opened_at or now
                elapsed = now - opened_at
                if elapsed < self.cooldown_seconds:
                    remaining = max(0.0, self.cooldown_seconds - elapsed)
                    reason = self._reason or "provider failures exceeded threshold"
                    raise CircuitBreakerOpenError(
                        "NSE circuit breaker is open; "
                        f"retry after {remaining:.1f}s. Reason: {reason}."
                    )
                self._state = CircuitBreakerState.HALF_OPEN
                self._half_open_probe_in_flight = False

            if self._state == CircuitBreakerState.HALF_OPEN:
                if self._half_open_probe_in_flight:
                    raise CircuitBreakerOpenError(
                        "NSE circuit breaker is half-open; a recovery probe is already running."
                    )
                self._half_open_probe_in_flight = True

    def record_success(self) -> None:
        with self._lock:
            self._state = CircuitBreakerState.CLOSED
            self._opened_at = None
            self._reason = None
            self._failure_events.clear()
            self._block_events.clear()
            self._half_open_probe_in_flight = False

    def record_failure(self, reason: str | None = None) -> None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            self._failure_events.append(now)
            self._half_open_probe_in_flight = False
            if (
                self._state == CircuitBreakerState.HALF_OPEN
                or len(self._failure_events) >= self.failure_threshold
            ):
                self._open(now, reason or "provider failures exceeded threshold")

    def record_block(self, reason: str | None = None) -> None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            self._failure_events.append(now)
            self._block_events.append(now)
            self._half_open_probe_in_flight = False
            if (
                self._state == CircuitBreakerState.HALF_OPEN
                or len(self._block_events) >= self.block_threshold
            ):
                self._open(now, reason or "provider block threshold exceeded")

    def snapshot(self) -> CircuitBreakerSnapshot:
        with self._lock:
            now = self._clock()
            self._prune(now)
            return CircuitBreakerSnapshot(
                state=self._state,
                failure_count=len(self._failure_events),
                block_count=len(self._block_events),
                opened_at=self._opened_at,
                reason=self._reason,
            )

    def _open(self, now: float, reason: str) -> None:
        self._state = CircuitBreakerState.OPEN
        self._opened_at = now
        self._reason = reason

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._failure_events and self._failure_events[0] < cutoff:
            self._failure_events.popleft()
        while self._block_events and self._block_events[0] < cutoff:
            self._block_events.popleft()
