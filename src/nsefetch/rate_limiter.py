from __future__ import annotations

import asyncio
import logging
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .config import Settings, load_settings
from .schemas import DegradedBackend, DegradedModeState, OperationName

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    scope: str
    degraded: bool = False
    degraded_reason: str | None = None


class RateLimiter(ABC):
    @abstractmethod
    def acquire(self, operation: OperationName, scope: str = "global") -> RateLimitResult:
        raise NotImplementedError


class AsyncRateLimiter(ABC):
    @abstractmethod
    async def acquire(self, operation: OperationName, scope: str = "global") -> RateLimitResult:
        raise NotImplementedError


class MemoryRateLimiter(RateLimiter):
    def __init__(
        self,
        *,
        requests_per_second: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.requests_per_second = requests_per_second
        self._clock = clock
        self._sleeper = sleeper
        self._next_available: dict[str, float] = {}
        self._lock = threading.Lock()

    def acquire(self, operation: OperationName, scope: str = "global") -> RateLimitResult:
        del operation
        interval = 1 / self.requests_per_second
        with self._lock:
            now = self._clock()
            next_available = self._next_available.get(scope, now)
            wait_seconds = max(0.0, next_available - now)
            self._next_available[scope] = max(now, next_available) + interval
        if wait_seconds:
            self._sleeper(wait_seconds)
        return RateLimitResult(scope=scope)


class AsyncMemoryRateLimiter(AsyncRateLimiter):
    def __init__(
        self,
        *,
        requests_per_second: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Any] | None = None,
    ) -> None:
        self.requests_per_second = requests_per_second
        self._clock = clock
        self._sleeper = sleeper
        self._next_available: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def acquire(self, operation: OperationName, scope: str = "global") -> RateLimitResult:
        del operation
        interval = 1 / self.requests_per_second
        async with self._lock:
            now = self._clock()
            next_available = self._next_available.get(scope, now)
            wait_seconds = max(0.0, next_available - now)
            self._next_available[scope] = max(now, next_available) + interval
        if wait_seconds:
            if self._sleeper is not None:
                result = self._sleeper(wait_seconds)
                if asyncio.iscoroutine(result):
                    await result
            else:
                await asyncio.sleep(wait_seconds)
        return RateLimitResult(scope=scope)


class RedisRateLimiter(RateLimiter):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        redis_client: Any | None = None,
        fallback: MemoryRateLimiter | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self._redis_client = redis_client or self._build_client()
        self._fallback = fallback or MemoryRateLimiter(
            requests_per_second=self.settings.global_rate_limit_rps,
            sleeper=sleeper,
        )
        self._sleeper = sleeper
        self.degraded_state = DegradedModeState()

    def acquire(self, operation: OperationName, scope: str = "global") -> RateLimitResult:
        key = self._key(operation, scope)
        try:
            wait_seconds = self._reserve_slot(key)
            if wait_seconds:
                self._sleeper(wait_seconds)
            self.degraded_state = DegradedModeState()
            return RateLimitResult(scope=scope)
        except Exception as exc:
            logger.warning("Redis rate limiter entered degraded mode: %s", exc)
            self.degraded_state = DegradedModeState(
                active=True,
                reason=str(exc),
                backend=DegradedBackend.REDIS_LIMITER,
                entered_at=datetime.now(UTC),
            )
            self._fallback.acquire(operation, scope)
            return RateLimitResult(
                scope=scope,
                degraded=True,
                degraded_reason="redis limiter unavailable",
            )

    def _key(self, operation: OperationName, scope: str) -> str:
        del operation
        normalized_scope = scope.strip() or "global"
        return f"{self.settings.rate_limiter_key_prefix}:{normalized_scope}"

    def _reserve_slot(self, key: str) -> float:
        now_us = int(time.time() * 1_000_000)
        interval_us = max(1, int(1_000_000 / self.settings.global_rate_limit_rps))
        wait_us = int(self._redis_client.eval(_GCRA_LUA, 1, key, now_us, interval_us))
        return wait_us / 1_000_000

    def _build_client(self) -> Any:
        from redis import Redis

        return Redis.from_url(self.settings.redis_limiter_url, decode_responses=True)


class AsyncRedisRateLimiter(AsyncRateLimiter):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        redis_client: Any | None = None,
        fallback: AsyncMemoryRateLimiter | None = None,
        sleeper: Callable[[float], Any] | None = None,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self._redis_client = redis_client
        self._fallback = fallback or AsyncMemoryRateLimiter(
            requests_per_second=self.settings.global_rate_limit_rps,
            sleeper=sleeper,
        )
        self._sleeper = sleeper
        self.degraded_state = DegradedModeState()

    async def acquire(self, operation: OperationName, scope: str = "global") -> RateLimitResult:
        if self._redis_client is None:
            self._redis_client = await self._build_client()
        key = self._key(operation, scope)
        try:
            wait_seconds = await self._reserve_slot(key)
            if wait_seconds:
                await self._sleep(wait_seconds)
            self.degraded_state = DegradedModeState()
            return RateLimitResult(scope=scope)
        except Exception as exc:
            logger.warning("Async Redis rate limiter entered degraded mode: %s", exc)
            self.degraded_state = DegradedModeState(
                active=True,
                reason=str(exc),
                backend=DegradedBackend.REDIS_LIMITER,
                entered_at=datetime.now(UTC),
            )
            await self._fallback.acquire(operation, scope)
            return RateLimitResult(
                scope=scope,
                degraded=True,
                degraded_reason="redis limiter unavailable",
            )

    def _key(self, operation: OperationName, scope: str) -> str:
        del operation
        normalized_scope = scope.strip() or "global"
        return f"{self.settings.rate_limiter_key_prefix}:{normalized_scope}"

    async def _reserve_slot(self, key: str) -> float:
        now_us = int(time.time() * 1_000_000)
        interval_us = max(1, int(1_000_000 / self.settings.global_rate_limit_rps))
        wait_us = int(await self._redis_client.eval(_GCRA_LUA, 1, key, now_us, interval_us))
        return wait_us / 1_000_000

    async def _build_client(self) -> Any:
        from redis.asyncio import Redis

        return Redis.from_url(self.settings.redis_limiter_url, decode_responses=True)

    async def _sleep(self, seconds: float) -> None:
        if self._sleeper is not None:
            result = self._sleeper(seconds)
            if asyncio.iscoroutine(result):
                await result
            return
        await asyncio.sleep(seconds)


_GCRA_LUA = """
local key = KEYS[1]
local now_us = tonumber(ARGV[1])
local interval_us = tonumber(ARGV[2])
local tat_us = tonumber(redis.call("GET", key) or now_us)
local wait_us = 0

if tat_us > now_us then
    wait_us = tat_us - now_us
else
    tat_us = now_us
end

local next_tat_us = tat_us + interval_us
local ttl_ms = math.ceil((next_tat_us - now_us) / 1000) + 1000
redis.call("SET", key, next_tat_us, "PX", ttl_ms)
return wait_us
"""
