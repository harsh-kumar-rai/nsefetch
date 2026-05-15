import inspect
from datetime import date
from typing import get_type_hints

import pytest

from nsefetch.cache import MemoryCacheManager, RedisCacheManager
from nsefetch.exceptions import ConfigurationError, UnsupportedIndexError
from nsefetch.rate_limiter import MemoryRateLimiter, RedisRateLimiter
from nsefetch.schemas import (
    BulkStockQuoteResult,
    DeliverySnapshot,
    FuturesSnapshot,
    IndexSnapshot,
    MarketDepthSnapshot,
    OptionChainSnapshot,
    ResponseEnvelope,
    SectorSnapshot,
    StockQuote,
)
from nsefetch.services.market import (
    MarketService,
    create_cached_market_service,
    create_market_service,
    create_production_market_service,
)
from nsefetch.services.market_async import (
    AsyncMarketService,
    create_async_cached_market_service,
    create_async_market_service,
    create_async_production_market_service,
)


@pytest.mark.parametrize(
    ("method_name", "expected_return"),
    [
        ("get_nifty50", ResponseEnvelope[IndexSnapshot]),
        ("get_index", ResponseEnvelope[IndexSnapshot]),
        ("get_stock", ResponseEnvelope[StockQuote]),
        ("get_bulk_stocks", ResponseEnvelope[BulkStockQuoteResult]),
        ("get_option_chain", ResponseEnvelope[OptionChainSnapshot]),
        ("get_option_chain_expiries", ResponseEnvelope[list[date]]),
        ("get_futures_data", ResponseEnvelope[FuturesSnapshot]),
        ("get_delivery_data", ResponseEnvelope[DeliverySnapshot]),
        ("get_market_depth", ResponseEnvelope[MarketDepthSnapshot | None]),
        ("get_sector_data", ResponseEnvelope[list[SectorSnapshot]]),
    ],
)
def test_sync_and_async_services_have_matching_return_annotations(
    method_name: str, expected_return: object
) -> None:
    sync_hints = get_type_hints(getattr(MarketService, method_name))
    async_hints = get_type_hints(getattr(AsyncMarketService, method_name))

    assert sync_hints["return"] == expected_return
    assert async_hints["return"] == expected_return


def test_sync_and_async_services_expose_same_method_names() -> None:
    sync_methods = {
        name
        for name, member in inspect.getmembers(MarketService, predicate=inspect.isfunction)
        if not name.startswith("_")
    }
    async_methods = {
        name
        for name, member in inspect.getmembers(
            AsyncMarketService, predicate=inspect.iscoroutinefunction
        )
        if not name.startswith("_")
    }

    assert sync_methods - {"close"} == async_methods - {"aclose"}
    assert "close" in sync_methods
    assert "aclose" in async_methods


def test_get_index_rejects_unknown_names_before_phase_one_not_implemented() -> None:
    service = MarketService()

    with pytest.raises(UnsupportedIndexError):
        service.get_index("UNKNOWN INDEX")


def test_service_construction_wraps_invalid_env_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NSEFETCH_MAX_RETRIES", "-1")

    with pytest.raises(ConfigurationError):
        MarketService()


def test_service_factory_wraps_invalid_env_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NSEFETCH_MAX_RETRIES", "-1")

    with pytest.raises(ConfigurationError):
        create_market_service()


def test_async_service_factory_wraps_invalid_env_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NSEFETCH_MAX_RETRIES", "-1")

    with pytest.raises(ConfigurationError):
        create_async_market_service()


def test_cached_service_factory_uses_memory_runtime_components() -> None:
    service = create_cached_market_service()

    assert isinstance(service.cache_manager, MemoryCacheManager)
    assert isinstance(service.rate_limiter, MemoryRateLimiter)


def test_production_service_factory_uses_redis_runtime_components() -> None:
    service = create_production_market_service()

    assert isinstance(service.cache_manager, RedisCacheManager)
    assert isinstance(service.rate_limiter, RedisRateLimiter)


def test_async_cached_and_production_factories_construct_services() -> None:
    cached = create_async_cached_market_service()
    production = create_async_production_market_service()

    assert isinstance(cached, AsyncMarketService)
    assert isinstance(production, AsyncMarketService)
