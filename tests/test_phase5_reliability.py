from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from nsefetch.cache import AsyncMemoryCacheManager, MemoryCacheManager, RedisCacheManager
from nsefetch.config import Settings
from nsefetch.exceptions import ProviderRequestError
from nsefetch.providers.base import MarketDataProvider
from nsefetch.rate_limiter import AsyncRedisRateLimiter, MemoryRateLimiter, RedisRateLimiter
from nsefetch.schemas import CoverageLevel, OperationName
from nsefetch.services.market import MarketService
from nsefetch.services.market_async import AsyncMarketService

STOCK_PAYLOAD = {
    "info": {"symbol": "INFY", "companyName": "Infosys Limited"},
    "priceInfo": {
        "lastPrice": "1500.50",
        "change": "10.5",
        "pChange": "1.2",
        "open": "1490",
        "previousClose": "1490",
        "intraDayHighLow": {"max": "1510", "min": "1485"},
    },
}

SECTOR_PAYLOAD = {
    "timestamp": "2026-04-22T15:30:00+00:00",
    "data": [
        {
            "index": "NIFTY IT",
            "last": "35000",
            "percentChange": "1.4",
            "constituentCount": "10",
        }
    ],
}

DELIVERY_PAYLOAD = {
    "symbol": "RELIANCE",
    "securityWiseDP": {
        "quantityTraded": "30957881",
        "deliveryQuantity": "16283197",
        "deliveryToTradedQuantity": "52.6",
        "secWiseDelPosDate": "30-APR-2026 EOD",
    },
}


class FlakyProvider(MarketDataProvider):
    def __init__(self, *, fail_after: int | None = None) -> None:
        self.fail_after = fail_after
        self.calls: list[tuple[OperationName, dict[str, Any]]] = []

    @property
    def provider_name(self) -> str:
        return "flaky"

    def supports(self, operation: OperationName) -> bool:
        return operation in {
            OperationName.GET_STOCK,
            OperationName.GET_SECTOR_DATA,
        }

    def coverage(self, operation: OperationName) -> CoverageLevel:
        return CoverageLevel.FULL if self.supports(operation) else CoverageLevel.NONE

    def fetch_raw(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise ProviderRequestError("upstream unavailable")
        return self._payload(operation)

    async def fetch_raw_async(
        self, operation: OperationName, params: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise ProviderRequestError("upstream unavailable")
        return self._payload(operation)

    @staticmethod
    def _payload(operation: OperationName) -> Mapping[str, Any]:
        if operation == OperationName.GET_STOCK:
            return STOCK_PAYLOAD
        if operation == OperationName.GET_SECTOR_DATA:
            return SECTOR_PAYLOAD
        raise AssertionError(f"Unexpected operation: {operation}")


class DeliveryProvider(FlakyProvider):
    def supports(self, operation: OperationName) -> bool:
        return operation == OperationName.GET_DELIVERY_DATA

    @staticmethod
    def _payload(operation: OperationName) -> Mapping[str, Any]:
        if operation == OperationName.GET_DELIVERY_DATA:
            return DELIVERY_PAYLOAD
        raise AssertionError(f"Unexpected operation: {operation}")


class SlowProvider(FlakyProvider):
    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def fetch_raw(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        self.started.set()
        assert self.release.wait(timeout=2)
        return self._payload(operation)


class FailingRedis:
    def get(self, key: str) -> None:
        del key
        raise ConnectionError("redis down")

    def setex(self, key: str, ttl: int, value: str) -> None:
        del key, ttl, value
        raise ConnectionError("redis down")

    def eval(self, script: str, key_count: int, key: str, now_us: int, interval_us: int) -> int:
        del script, key_count, key, now_us, interval_us
        raise ConnectionError("redis down")


class CorruptRedis:
    def __init__(self) -> None:
        self.deleted_keys: list[str] = []

    def get(self, key: str) -> str:
        return "{not-json"

    def setex(self, key: str, ttl: int, value: str) -> None:
        del ttl, value

    def delete(self, key: str) -> None:
        self.deleted_keys.append(key)


class AsyncFailingRedis:
    async def eval(
        self, script: str, key_count: int, key: str, now_us: int, interval_us: int
    ) -> int:
        del script, key_count, key, now_us, interval_us
        raise ConnectionError("async redis down")


def test_stale_cache_is_served_on_provider_failure_within_degraded_window() -> None:
    now = 1_000.0
    provider = FlakyProvider(fail_after=1)
    service = MarketService(
        provider=provider,
        cache_manager=MemoryCacheManager(clock=lambda: now),
        clock=lambda: datetime.fromtimestamp(now, tz=UTC),
    )

    first = service.get_stock("INFY")
    now = 1_016.0
    second = service.get_stock("INFY")

    assert first.stale is False
    assert second.stale is True
    assert second.cache_hit is True
    assert second.degraded is True
    assert "served stale cache after provider failure" in (second.degraded_reason or "")
    assert second.warnings[0].code == "STALE_CACHE_SERVED"
    assert second.fetched_at == first.fetched_at
    assert provider.calls == [
        (OperationName.GET_STOCK, {"symbol": "INFY"}),
        (OperationName.GET_STOCK, {"symbol": "INFY"}),
    ]


def test_stale_cache_is_not_served_after_degraded_window_expires() -> None:
    now = 2_000.0
    provider = FlakyProvider(fail_after=1)
    service = MarketService(
        provider=provider,
        cache_manager=MemoryCacheManager(clock=lambda: now),
        clock=lambda: datetime.fromtimestamp(now, tz=UTC),
    )

    service.get_stock("INFY")
    now = 2_050.0

    with pytest.raises(ProviderRequestError):
        service.get_stock("INFY")


def test_fresh_cache_hit_uses_original_fetched_at_and_list_payload_round_trips() -> None:
    now = 3_000.0
    provider = FlakyProvider()
    service = MarketService(
        provider=provider,
        cache_manager=MemoryCacheManager(clock=lambda: now),
        clock=lambda: datetime.fromtimestamp(now, tz=UTC),
    )

    first = service.get_sector_data()
    now = 3_005.0
    second = service.get_sector_data()

    assert second.cache_hit is True
    assert second.stale is False
    assert second.fetched_at == first.fetched_at
    assert second.data[0].sector_name == "NIFTY IT"
    assert provider.calls == [(OperationName.GET_SECTOR_DATA, {})]


def test_delivery_cache_uses_operation_ttl_longer_than_global_stale_window() -> None:
    now = 7_000.0
    provider = DeliveryProvider()
    service = MarketService(
        settings=Settings(stale_window_seconds=300),
        provider=provider,
        cache_manager=MemoryCacheManager(clock=lambda: now),
        clock=lambda: datetime.fromtimestamp(now, tz=UTC),
    )

    first = service.get_delivery_data("RELIANCE")
    now = 7_500.0
    second = service.get_delivery_data("RELIANCE")

    assert first.cache_hit is False
    assert second.cache_hit is True
    assert second.data.symbol == "RELIANCE"
    assert provider.calls == [(OperationName.GET_DELIVERY_DATA, {"symbol": "RELIANCE"})]


def test_cached_service_coalesces_duplicate_inflight_requests() -> None:
    provider = SlowProvider()
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())
    responses = []

    def worker() -> None:
        responses.append(service.get_stock("INFY"))

    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker)

    first.start()
    assert provider.started.wait(timeout=2)
    second.start()
    provider.release.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert len(provider.calls) == 1
    assert sorted(response.cache_hit for response in responses) == [False, True]


def test_service_envelope_reports_rate_limiter_degraded_mode() -> None:
    provider = FlakyProvider()
    limiter = RedisRateLimiter(
        settings=Settings(global_rate_limit_rps=1000.0),
        redis_client=FailingRedis(),
        fallback=MemoryRateLimiter(requests_per_second=1000.0, sleeper=lambda _: None),
        sleeper=lambda _: None,
    )
    service = MarketService(provider=provider, rate_limiter=limiter)

    response = service.get_stock("INFY")

    assert response.degraded is True
    assert "redis down" in (response.degraded_reason or "")


def test_service_ignores_corrupt_cache_entries_and_fetches_live() -> None:
    provider = FlakyProvider()
    redis = CorruptRedis()
    service = MarketService(
        provider=provider,
        cache_manager=RedisCacheManager(redis_client=redis),
    )

    response = service.get_stock("INFY")

    assert response.data.symbol == "INFY"
    assert redis.deleted_keys
    assert provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


def test_service_treats_json_valid_but_schema_invalid_cache_payload_as_miss() -> None:
    provider = FlakyProvider()
    cache = MemoryCacheManager()
    cache.set(
        "manual",
        {"symbol": 123, "priceInfo": "bad-shape"},
        ttl_seconds=60,
    )
    service = MarketService(
        provider=provider,
        cache_manager=cache,
    )
    cache.set(
        service._cache_key(OperationName.GET_STOCK, {"symbol": "INFY"}),  # noqa: SLF001
        {"symbol": 123, "priceInfo": "bad-shape"},
        ttl_seconds=60,
    )

    response = service.get_stock("INFY")

    assert response.cache_hit is False
    assert response.data.symbol == "INFY"
    assert provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


def test_service_treats_json_valid_but_invalid_cache_record_shape_as_miss() -> None:
    provider = FlakyProvider()
    cache = MemoryCacheManager()
    service = MarketService(provider=provider, cache_manager=cache)
    cache.set(
        service._cache_key(OperationName.GET_STOCK, {"symbol": "INFY"}),  # noqa: SLF001
        {
            "metadata": {"provider": "nse"},
            "payload": {"info": {"symbol": "BROKEN"}},
        },
        ttl_seconds=60,
    )

    response = service.get_stock("INFY")

    assert response.cache_hit is False
    assert response.data.symbol == "INFY"
    assert provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


def test_service_rejects_invalid_public_inputs() -> None:
    service = MarketService(provider=FlakyProvider())

    with pytest.raises(TypeError, match="symbol must be a string"):
        service.get_stock(None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="symbol must be a string"):
        service.get_stock(123)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="symbol must be a string"):
        service.get_bulk_stocks(["INFY", None])  # type: ignore[list-item]

    with pytest.raises(TypeError, match="index_name must be a string"):
        service.get_index(None)  # type: ignore[arg-type]


def test_live_fetch_and_cache_hit_share_fetched_at_for_sync_stock_and_bulk() -> None:
    stock_now = 5_000.0
    stock_provider = FlakyProvider()
    stock_service = MarketService(
        provider=stock_provider,
        cache_manager=MemoryCacheManager(clock=lambda: stock_now),
        clock=lambda: datetime.fromtimestamp(stock_now, tz=UTC),
    )

    stock_first = stock_service.get_stock("INFY")
    stock_now = 5_005.0
    stock_second = stock_service.get_stock("INFY")

    assert stock_first.cache_hit is False
    assert stock_second.cache_hit is True
    assert stock_second.fetched_at == stock_first.fetched_at

    bulk_now = 5_100.0
    bulk_provider = FlakyProvider()
    bulk_service = MarketService(
        provider=bulk_provider,
        cache_manager=MemoryCacheManager(clock=lambda: bulk_now),
        clock=lambda: datetime.fromtimestamp(bulk_now, tz=UTC),
    )

    bulk_first = bulk_service.get_bulk_stocks(["INFY"])
    bulk_now = 5_105.0
    bulk_second = bulk_service.get_bulk_stocks(["INFY"])

    assert bulk_first.cache_hit is False
    assert bulk_second.cache_hit is True
    assert bulk_second.fetched_at == bulk_first.fetched_at
    assert bulk_provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


@pytest.mark.asyncio
async def test_async_service_serves_stale_cache_on_provider_failure() -> None:
    now = 4_000.0
    provider = FlakyProvider(fail_after=1)
    service = AsyncMarketService(
        provider=provider,
        cache_manager=AsyncMemoryCacheManager(clock=lambda: now),
        clock=lambda: datetime.fromtimestamp(now, tz=UTC),
    )

    first = await service.get_stock("INFY")
    now = 4_016.0
    second = await service.get_stock("INFY")

    assert second.stale is True
    assert second.cache_hit is True
    assert second.fetched_at == first.fetched_at
    assert second.warnings[0].code == "STALE_CACHE_SERVED"


@pytest.mark.asyncio
async def test_async_service_treats_json_valid_but_schema_invalid_cache_payload_as_miss() -> None:
    provider = FlakyProvider()
    cache = AsyncMemoryCacheManager()
    service = AsyncMarketService(provider=provider, cache_manager=cache)
    await cache.set(
        service._cache_key(OperationName.GET_STOCK, {"symbol": "INFY"}),  # noqa: SLF001
        {"symbol": 123, "priceInfo": "bad-shape"},
        ttl_seconds=60,
    )

    response = await service.get_stock("INFY")

    assert response.cache_hit is False
    assert response.data.symbol == "INFY"
    assert provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


@pytest.mark.asyncio
async def test_async_service_treats_json_valid_but_invalid_cache_record_shape_as_miss() -> None:
    provider = FlakyProvider()
    cache = AsyncMemoryCacheManager()
    service = AsyncMarketService(provider=provider, cache_manager=cache)
    await cache.set(
        service._cache_key(OperationName.GET_STOCK, {"symbol": "INFY"}),  # noqa: SLF001
        {
            "metadata": {"provider": "nse"},
            "payload": {"info": {"symbol": "BROKEN"}},
        },
        ttl_seconds=60,
    )

    response = await service.get_stock("INFY")

    assert response.cache_hit is False
    assert response.data.symbol == "INFY"
    assert provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


@pytest.mark.asyncio
async def test_async_service_rejects_invalid_public_inputs() -> None:
    service = AsyncMarketService(provider=FlakyProvider())

    with pytest.raises(TypeError, match="symbol must be a string"):
        await service.get_stock(None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="symbol must be a string"):
        await service.get_stock(123)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="symbol must be a string"):
        await service.get_bulk_stocks(["INFY", None])  # type: ignore[list-item]

    with pytest.raises(TypeError, match="index_name must be a string"):
        await service.get_index(None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_live_fetch_and_cache_hit_share_fetched_at_for_async_stock_and_bulk() -> None:
    stock_now = 6_000.0
    stock_provider = FlakyProvider()
    stock_service = AsyncMarketService(
        provider=stock_provider,
        cache_manager=AsyncMemoryCacheManager(clock=lambda: stock_now),
        clock=lambda: datetime.fromtimestamp(stock_now, tz=UTC),
    )

    stock_first = await stock_service.get_stock("INFY")
    stock_now = 6_005.0
    stock_second = await stock_service.get_stock("INFY")

    assert stock_first.cache_hit is False
    assert stock_second.cache_hit is True
    assert stock_second.fetched_at == stock_first.fetched_at

    bulk_now = 6_100.0
    bulk_provider = FlakyProvider()
    bulk_service = AsyncMarketService(
        provider=bulk_provider,
        cache_manager=AsyncMemoryCacheManager(clock=lambda: bulk_now),
        clock=lambda: datetime.fromtimestamp(bulk_now, tz=UTC),
    )

    bulk_first = await bulk_service.get_bulk_stocks(["INFY"])
    bulk_now = 6_105.0
    bulk_second = await bulk_service.get_bulk_stocks(["INFY"])

    assert bulk_first.cache_hit is False
    assert bulk_second.cache_hit is True
    assert bulk_second.fetched_at == bulk_first.fetched_at
    assert bulk_provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


@pytest.mark.asyncio
async def test_async_service_context_manager_and_degraded_limiter_propagation() -> None:
    provider = FlakyProvider()
    async with AsyncMarketService(
        provider=provider,
        rate_limiter=AsyncRedisRateLimiter(
            settings=Settings(global_rate_limit_rps=1000.0),
            redis_client=AsyncFailingRedis(),
            sleeper=lambda _: None,
        ),
    ) as service:
        response = await service.get_stock("INFY")

    assert response.degraded is True
    assert "async redis down" in (response.degraded_reason or "")
