import pytest

from nsefetch.cache import (
    AsyncMemoryCacheManager,
    AsyncRedisCacheManager,
    CacheKeyBuilder,
    MemoryCacheManager,
    RedisCacheManager,
)
from nsefetch.config import Settings
from nsefetch.exceptions import CacheError
from nsefetch.rate_limiter import (
    AsyncMemoryRateLimiter,
    AsyncRedisRateLimiter,
    MemoryRateLimiter,
    RedisRateLimiter,
)
from nsefetch.schemas import OperationName


class FailingRedis:
    def get(self, key: str) -> None:
        raise ConnectionError("redis down")

    def setex(self, key: str, ttl: int, value: str) -> None:
        raise ConnectionError("redis down")

    def incr(self, key: str) -> int:
        raise ConnectionError("redis down")

    def expire(self, key: str, ttl: int) -> None:
        raise ConnectionError("redis down")


class AsyncFailingRedis:
    async def get(self, key: str) -> None:
        raise ConnectionError("redis down")

    async def setex(self, key: str, ttl: int, value: str) -> None:
        raise ConnectionError("redis down")

    async def eval(
        self, script: str, key_count: int, key: str, now_us: int, interval_us: int
    ) -> int:
        raise ConnectionError("redis down")


class CorruptRedis:
    def __init__(self) -> None:
        self.deleted_keys: list[str] = []

    def get(self, key: str) -> str:
        return "{not-json"

    def delete(self, key: str) -> None:
        self.deleted_keys.append(key)


class FakeGCRARedis:
    def __init__(self) -> None:
        self.tat_by_key: dict[str, int] = {}
        self.keys: list[str] = []

    def eval(self, script: str, key_count: int, key: str, now_us: int, interval_us: int) -> int:
        del script, key_count
        self.keys.append(key)
        tat_us = self.tat_by_key.get(key, now_us)
        wait_us = max(0, tat_us - now_us)
        self.tat_by_key[key] = max(tat_us, now_us) + interval_us
        return wait_us


def test_cache_key_builder_is_deterministic() -> None:
    builder = CacheKeyBuilder(prefix="test", schema_version="v1")

    first = builder.build(OperationName.GET_STOCK, {"symbol": "INFY", "x": 1})
    second = builder.build(OperationName.GET_STOCK, {"x": 1, "symbol": "INFY"})

    assert first == second
    assert first.startswith("test:v1:get_stock:")


def test_memory_cache_get_set_and_expiry() -> None:
    now = 100.0
    cache = MemoryCacheManager(clock=lambda: now)

    cache.set("key", {"ok": True}, ttl_seconds=10)
    assert cache.get("key") == {"ok": True}

    now = 111.0
    assert cache.get("key") is None


def test_redis_cache_degrades_to_memory_fallback() -> None:
    fallback = MemoryCacheManager()
    cache = RedisCacheManager(redis_client=FailingRedis(), fallback=fallback)

    cache.set("key", {"ok": True}, ttl_seconds=10)

    assert cache.degraded_state.active is True
    assert cache.get("key") == {"ok": True}


def test_redis_cache_evicts_and_surfaces_corrupt_values() -> None:
    redis = CorruptRedis()
    fallback = MemoryCacheManager()
    fallback.set("key", {"stale": True}, ttl_seconds=10)
    cache = RedisCacheManager(redis_client=redis, fallback=fallback)

    with pytest.raises(CacheError):
        cache.get("key")

    assert redis.deleted_keys == ["key"]


@pytest.mark.asyncio
async def test_async_redis_cache_degrades_to_memory_fallback() -> None:
    fallback = AsyncMemoryCacheManager()
    cache = AsyncRedisCacheManager(redis_client=AsyncFailingRedis(), fallback=fallback)

    await cache.set("key", {"ok": True}, ttl_seconds=10)

    assert cache.degraded_state.active is True
    assert await cache.get("key") == {"ok": True}


def test_memory_rate_limiter_returns_success_result() -> None:
    limiter = MemoryRateLimiter(requests_per_second=1_000, sleeper=lambda _: None)

    result = limiter.acquire(OperationName.GET_STOCK)

    assert result.scope == "global"
    assert result.degraded is False


def test_redis_rate_limiter_degrades_to_memory_fallback() -> None:
    limiter = RedisRateLimiter(
        redis_client=FailingRedis(),
        fallback=MemoryRateLimiter(requests_per_second=1_000, sleeper=lambda _: None),
        sleeper=lambda _: None,
    )

    result = limiter.acquire(OperationName.GET_STOCK)

    assert result.degraded is True
    assert limiter.degraded_state.active is True


def test_redis_rate_limiter_uses_shared_global_key_across_operations() -> None:
    redis = FakeGCRARedis()
    sleeps: list[float] = []
    settings = Settings(global_rate_limit_rps=1.0)
    limiter = RedisRateLimiter(
        settings=settings,
        redis_client=redis,
        fallback=MemoryRateLimiter(requests_per_second=1_000, sleeper=lambda _: None),
        sleeper=sleeps.append,
    )

    limiter.acquire(OperationName.GET_STOCK)
    limiter.acquire(OperationName.GET_INDEX)

    assert redis.keys == ["nsefetch:rate:global", "nsefetch:rate:global"]
    assert len(sleeps) == 1
    assert sleeps[0] > 0


def test_redis_rate_limiter_queues_boundary_bursts() -> None:
    redis = FakeGCRARedis()
    sleeps: list[float] = []
    limiter = RedisRateLimiter(
        settings=Settings(global_rate_limit_rps=2.0),
        redis_client=redis,
        fallback=MemoryRateLimiter(requests_per_second=1_000, sleeper=lambda _: None),
        sleeper=sleeps.append,
    )

    for _ in range(3):
        limiter.acquire(OperationName.GET_STOCK)

    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]


@pytest.mark.asyncio
async def test_async_redis_rate_limiter_degrades_to_memory_fallback() -> None:
    limiter = AsyncRedisRateLimiter(
        redis_client=AsyncFailingRedis(),
        fallback=AsyncMemoryRateLimiter(requests_per_second=1_000, sleeper=lambda _: None),
        sleeper=lambda _: None,
    )

    result = await limiter.acquire(OperationName.GET_STOCK)

    assert result.degraded is True
    assert limiter.degraded_state.active is True


@pytest.mark.asyncio
async def test_async_memory_rate_limiter_returns_success_result() -> None:
    limiter = AsyncMemoryRateLimiter(requests_per_second=1_000, sleeper=lambda _: None)

    result = await limiter.acquire(OperationName.GET_STOCK)

    assert result.scope == "global"
    assert result.degraded is False
