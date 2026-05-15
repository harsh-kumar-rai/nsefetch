from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

import pytest

from nsefetch.cache import (
    AsyncMemoryCacheManager,
    AsyncRedisCacheManager,
    MemoryCacheManager,
    RedisCacheManager,
)
from nsefetch.exceptions import DataUnavailableError, NormalizationError
from nsefetch.providers.base import MarketDataProvider
from nsefetch.schemas import CoverageLevel, OperationName
from nsefetch.services.market import MarketService
from nsefetch.services.market_async import AsyncMarketService

OPTION_CHAIN_PAYLOAD = {
    "records": {
        "timestamp": "22-Apr-2026 15:30:00",
        "underlying": "NIFTY",
        "underlyingValue": "22450.50",
        "expiryDates": ["30-Apr-2026", "07-May-2026"],
        "data": [
            {
                "strikePrice": "22500",
                "expiryDate": "30-Apr-2026",
                "CE": {
                    "lastPrice": "120.50",
                    "openInterest": "15000",
                    "changeinOpenInterest": "200",
                    "impliedVolatility": "12.5",
                    "totalTradedVolume": "1200",
                    "bidprice": "120.25",
                    "bidQty": "75",
                    "askPrice": "121.00",
                    "askQty": "100",
                },
                "PE": {
                    "lastPrice": "98.10",
                    "openInterest": "18000",
                    "changeinOpenInterest": "-150",
                    "impliedVolatility": "13.1",
                    "totalTradedVolume": "900",
                    "bidprice": "97.80",
                    "bidQty": "50",
                    "askPrice": "98.40",
                    "askQty": "60",
                },
            }
        ],
    }
}

OPTION_CHAIN_EXPIRIES_PAYLOAD = {"expiryDates": ["30-Apr-2026", "07-May-2026"]}

FUTURES_PAYLOAD = {
    "symbol": "NIFTY",
    "timestamp": "22-Apr-2026 15:30:00",
    "data": [
        {
            "metadata": {"symbol": "NIFTY", "expiryDate": "30-Apr-2026"},
            "priceInfo": {"lastPrice": "22480.25"},
            "marketDeptOrderBook": {
                "tradeInfo": {
                    "openInterest": "250000",
                    "changeinOpenInterest": "5500",
                    "tradedVolume": "18000",
                },
                "buy": [{"price": "22479.50"}],
                "sell": [{"price": "22481.00"}],
            },
        }
    ],
}

DELIVERY_PAYLOAD = {
    "data": [
        {
            "symbol": "RELIANCE",
            "secDate": "22-Apr-2026",
            "quantityTraded": "100000",
            "deliveryQuantity": "45200",
            "deliveryToTradedQuantity": "45.2",
        }
    ]
}

MARKET_DEPTH_PAYLOAD = {
    "info": {"symbol": "RELIANCE"},
    "lastUpdateTime": "22-Apr-2026 15:30:00",
    "marketDeptOrderBook": {
        "buy": [
            {"price": "2500.10", "quantity": "120", "orders": "3"},
            {"price": "2499.90", "quantity": "80", "orders": "2"},
        ],
        "sell": [
            {"price": "2500.30", "quantity": "90", "orders": "4"},
            {"price": "2500.50", "quantity": "110", "orders": "5"},
        ],
    },
}

NO_MARKET_DEPTH_PAYLOAD = {
    "info": {"symbol": "RELIANCE"},
    "lastUpdateTime": "22-Apr-2026 15:30:00",
}


class RedisStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def setex(self, key: str, ttl: int, value: str) -> None:
        del ttl
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


class AsyncRedisStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def setex(self, key: str, ttl: int, value: str) -> None:
        del ttl
        self.values[key] = value

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)


class AdvancedMockProvider(MarketDataProvider):
    def __init__(self, payloads: Mapping[OperationName, Mapping[str, Any]]) -> None:
        self.payloads = payloads
        self.calls: list[tuple[OperationName, dict[str, Any]]] = []
        self.closed = False
        self.async_closed = False

    @property
    def provider_name(self) -> str:
        return "mock-advanced"

    def supports(self, operation: OperationName) -> bool:
        return operation in self.payloads

    def coverage(self, operation: OperationName) -> CoverageLevel:
        if not self.supports(operation):
            return CoverageLevel.NONE
        if operation == OperationName.GET_MARKET_DEPTH:
            return CoverageLevel.PARTIAL
        return CoverageLevel.FULL

    def fetch_raw(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        return self.payloads[operation]

    async def fetch_raw_async(
        self, operation: OperationName, params: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        return self.payloads[operation]

    def close(self) -> None:
        self.closed = True

    async def aclose(self) -> None:
        self.async_closed = True


def _phase4_payloads() -> dict[OperationName, Mapping[str, Any]]:
    return {
        OperationName.GET_OPTION_CHAIN: OPTION_CHAIN_PAYLOAD,
        OperationName.GET_OPTION_CHAIN_EXPIRIES: OPTION_CHAIN_EXPIRIES_PAYLOAD,
        OperationName.GET_FUTURES_DATA: FUTURES_PAYLOAD,
        OperationName.GET_DELIVERY_DATA: DELIVERY_PAYLOAD,
        OperationName.GET_MARKET_DEPTH: MARKET_DEPTH_PAYLOAD,
    }


def test_advanced_sync_methods_normalize_and_cache() -> None:
    provider = AdvancedMockProvider(_phase4_payloads())
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    option_chain = service.get_option_chain("nifty")
    futures = service.get_futures_data("nifty")
    delivery = service.get_delivery_data("reliance")
    depth_first = service.get_market_depth("reliance")
    depth_second = service.get_market_depth("RELIANCE")

    assert option_chain.data.symbol == "NIFTY"
    assert option_chain.data.entries[0].option_type == "CE"
    assert len(option_chain.data.entries) == 2
    assert futures.data.contracts[0].open_interest == 250000
    assert delivery.data.delivery_percentage is not None
    assert depth_first.data is not None
    assert depth_first.data.bids[0].quantity == 120
    assert depth_second.cache_hit is True
    assert provider.calls == [
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
        (OperationName.GET_FUTURES_DATA, {"symbol": "NIFTY"}),
        (OperationName.GET_DELIVERY_DATA, {"symbol": "RELIANCE"}),
        (OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"}),
    ]


def test_option_chain_expiry_methods_normalize_params_and_cache() -> None:
    provider = AdvancedMockProvider(_phase4_payloads())
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    expiries_first = service.get_option_chain_expiries("nifty")
    expiries_second = service.get_option_chain_expiries("NIFTY")
    chain_first = service.get_option_chain("nifty", expiry="07-May-2026")
    chain_second = service.get_option_chain("NIFTY", expiry=date(2026, 5, 7))

    assert [item.isoformat() for item in expiries_first.data] == [
        "2026-04-30",
        "2026-05-07",
    ]
    assert expiries_second.cache_hit is True
    assert chain_first.data.symbol == "NIFTY"
    assert chain_second.cache_hit is True
    assert provider.calls == [
        (OperationName.GET_OPTION_CHAIN_EXPIRIES, {"symbol": "NIFTY"}),
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY", "expiry": "2026-05-07"}),
    ]


def test_option_chain_expiries_round_trip_through_redis_cache() -> None:
    provider = AdvancedMockProvider(_phase4_payloads())
    service = MarketService(
        provider=provider,
        cache_manager=RedisCacheManager(redis_client=RedisStore()),
    )

    first = service.get_option_chain_expiries("NIFTY")
    second = service.get_option_chain_expiries("NIFTY")

    assert [item.isoformat() for item in first.data] == ["2026-04-30", "2026-05-07"]
    assert second.cache_hit is True
    assert [item.isoformat() for item in second.data] == ["2026-04-30", "2026-05-07"]
    assert provider.calls == [(OperationName.GET_OPTION_CHAIN_EXPIRIES, {"symbol": "NIFTY"})]


def test_market_depth_unavailable_returns_warning_and_caches_optional_none() -> None:
    provider = AdvancedMockProvider({OperationName.GET_MARKET_DEPTH: NO_MARKET_DEPTH_PAYLOAD})
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    first = service.get_market_depth("reliance")
    second = service.get_market_depth("RELIANCE")

    assert first.data is None
    assert first.warnings[0].code == "MARKET_DEPTH_UNAVAILABLE"
    assert second.data is None
    assert second.cache_hit is True
    assert second.warnings[0].code == "MARKET_DEPTH_UNAVAILABLE"
    assert provider.calls == [(OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"})]


def test_empty_futures_contracts_return_warning() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_FUTURES_DATA: {
                "info": {"symbol": "NIFTY"},
                "stocks": [],
            }
        }
    )
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    response = service.get_futures_data("NIFTY")

    assert response.data.symbol == "NIFTY"
    assert response.data.contracts == []
    assert response.warnings[0].code == "FUTURES_DATA_UNAVAILABLE"


def test_current_option_chain_v3_shape_normalizes() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_OPTION_CHAIN: {
                "symbol": "NIFTY",
                "records": {
                    "timestamp": "30-Apr-2026 16:00:00",
                    "underlyingValue": "23997.55",
                    "expiryDates": ["05-May-2026"],
                    "data": [
                        {
                            "strikePrice": "24000",
                            "expiryDates": "05-May-2026",
                            "CE": {
                                "lastPrice": "120.5",
                                "openInterest": "100",
                                "buyPrice1": "120.25",
                                "buyQuantity1": "75",
                                "sellPrice1": "121.00",
                                "sellQuantity1": "100",
                            },
                        }
                    ],
                },
            }
        }
    )
    service = MarketService(provider=provider)

    response = service.get_option_chain("NIFTY")

    assert response.data.symbol == "NIFTY"
    assert response.data.underlying_price is not None
    assert response.data.entries[0].expiry_date.isoformat() == "2026-05-05"
    assert response.data.entries[0].bid_price is not None
    assert response.data.entries[0].ask_quantity == 100


def test_current_delivery_trade_info_shape_normalizes() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_DELIVERY_DATA: {
                "symbol": "RELIANCE",
                "securityWiseDP": {
                    "quantityTraded": "30957881",
                    "deliveryQuantity": "16283197",
                    "deliveryToTradedQuantity": "52.6",
                    "secWiseDelPosDate": "30-APR-2026 EOD",
                },
            }
        }
    )
    service = MarketService(provider=provider)

    response = service.get_delivery_data("RELIANCE")

    assert response.data.symbol == "RELIANCE"
    assert response.data.traded_quantity == 30957881
    assert response.data.delivery_quantity == 16283197
    assert response.data.delivery_percentage is not None


def test_current_market_depth_trade_info_shape_normalizes() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_MARKET_DEPTH: {
                "symbol": "RELIANCE",
                "marketDeptOrderBook": {
                    "bid": [{"price": "1435.50", "quantity": "20"}],
                    "ask": [{"price": "1436.00", "quantity": "30"}],
                },
            }
        }
    )
    service = MarketService(provider=provider)

    response = service.get_market_depth("RELIANCE")

    assert response.data is not None
    assert response.data.bids[0].quantity == 20
    assert response.data.asks[0].price is not None


def test_market_depth_optional_none_round_trips_through_redis_cache() -> None:
    provider = AdvancedMockProvider({OperationName.GET_MARKET_DEPTH: NO_MARKET_DEPTH_PAYLOAD})
    service = MarketService(
        provider=provider,
        cache_manager=RedisCacheManager(redis_client=RedisStore()),
    )

    first = service.get_market_depth("RELIANCE")
    second = service.get_market_depth("RELIANCE")

    assert first.data is None
    assert second.data is None
    assert second.cache_hit is True
    assert second.warnings[0].code == "MARKET_DEPTH_UNAVAILABLE"
    assert provider.calls == [(OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"})]


def test_advanced_methods_raise_for_unsupported_provider_operation() -> None:
    provider = AdvancedMockProvider({})
    service = MarketService(provider=provider)

    with pytest.raises(DataUnavailableError):
        service.get_option_chain("NIFTY")


def test_advanced_methods_raise_for_malformed_payloads() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_OPTION_CHAIN: {"records": {"data": [{"strikePrice": "bad"}]}},
            OperationName.GET_MARKET_DEPTH: {
                "info": {"symbol": "RELIANCE"},
                "marketDeptOrderBook": {"buy": "bad-type", "sell": []},
            },
        }
    )
    service = MarketService(provider=provider)

    with pytest.raises(NormalizationError):
        service.get_option_chain("NIFTY")
    with pytest.raises(NormalizationError):
        service.get_market_depth("RELIANCE")


def test_invalid_option_legs_raise_and_do_not_get_treated_as_empty_chain() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_OPTION_CHAIN: {
                "records": {
                    "underlying": "NIFTY",
                    "timestamp": "22-Apr-2026 15:30:00",
                    "data": [
                        {
                            "strikePrice": "22500",
                            "expiryDate": "30-Apr-2026",
                            "CE": None,
                        }
                    ],
                }
            }
        }
    )
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    with pytest.raises(NormalizationError):
        service.get_option_chain("NIFTY")

    with pytest.raises(NormalizationError):
        service.get_option_chain("NIFTY")

    assert provider.calls == [
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
    ]


def test_malformed_option_chain_rows_raise_and_are_not_cached() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_OPTION_CHAIN: {
                "records": {
                    "underlying": "NIFTY",
                    "timestamp": "22-Apr-2026 15:30:00",
                    "data": ["bad-row"],
                }
            }
        }
    )
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    with pytest.raises(NormalizationError):
        service.get_option_chain("NIFTY")
    with pytest.raises(NormalizationError):
        service.get_option_chain("NIFTY")

    assert provider.calls == [
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
    ]


def test_malformed_futures_rows_raise_and_are_not_cached() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_FUTURES_DATA: {
                "symbol": "NIFTY",
                "timestamp": "22-Apr-2026 15:30:00",
                "data": ["bad-row"],
            }
        }
    )
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    with pytest.raises(NormalizationError):
        service.get_futures_data("NIFTY")
    with pytest.raises(NormalizationError):
        service.get_futures_data("NIFTY")

    assert provider.calls == [
        (OperationName.GET_FUTURES_DATA, {"symbol": "NIFTY"}),
        (OperationName.GET_FUTURES_DATA, {"symbol": "NIFTY"}),
    ]


def test_malformed_depth_ladder_elements_raise_and_are_not_cached() -> None:
    provider = AdvancedMockProvider(
        {
            OperationName.GET_MARKET_DEPTH: {
                "info": {"symbol": "RELIANCE"},
                "lastUpdateTime": "22-Apr-2026 15:30:00",
                "marketDeptOrderBook": {"buy": [1, 2], "sell": []},
            }
        }
    )
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    with pytest.raises(NormalizationError):
        service.get_market_depth("RELIANCE")

    with pytest.raises(NormalizationError):
        service.get_market_depth("RELIANCE")

    assert provider.calls == [
        (OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"}),
        (OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"}),
    ]


def test_market_service_close_passthroughs_to_provider() -> None:
    provider = AdvancedMockProvider(_phase4_payloads())
    service = MarketService(provider=provider)

    service.close()

    assert provider.closed is True


@pytest.mark.asyncio
async def test_advanced_async_methods_match_sync_parity() -> None:
    sync_service = MarketService(
        provider=AdvancedMockProvider(_phase4_payloads()),
        cache_manager=MemoryCacheManager(),
    )
    async_provider = AdvancedMockProvider(_phase4_payloads())
    async_service = AsyncMarketService(
        provider=async_provider,
        cache_manager=AsyncMemoryCacheManager(),
    )

    sync_option_chain = sync_service.get_option_chain("NIFTY")
    sync_expiries = sync_service.get_option_chain_expiries("NIFTY")
    sync_futures = sync_service.get_futures_data("NIFTY")
    sync_delivery = sync_service.get_delivery_data("RELIANCE")
    sync_depth = sync_service.get_market_depth("RELIANCE")

    async_option_chain = await async_service.get_option_chain("NIFTY")
    async_expiries_first = await async_service.get_option_chain_expiries("NIFTY")
    async_expiries_second = await async_service.get_option_chain_expiries("NIFTY")
    async_futures = await async_service.get_futures_data("NIFTY")
    async_delivery = await async_service.get_delivery_data("RELIANCE")
    async_depth_first = await async_service.get_market_depth("RELIANCE")
    async_depth_second = await async_service.get_market_depth("RELIANCE")

    assert async_option_chain.data.model_dump(mode="json") == sync_option_chain.data.model_dump(
        mode="json"
    )
    assert async_expiries_first.data == sync_expiries.data
    assert async_expiries_second.cache_hit is True
    assert async_futures.data.model_dump(mode="json") == sync_futures.data.model_dump(mode="json")
    assert async_delivery.data.model_dump(mode="json") == sync_delivery.data.model_dump(mode="json")
    assert async_depth_first.data is not None
    assert async_depth_first.data.model_dump(mode="json") == sync_depth.data.model_dump(mode="json")
    assert async_depth_second.cache_hit is True
    assert async_provider.calls == [
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
        (OperationName.GET_OPTION_CHAIN_EXPIRIES, {"symbol": "NIFTY"}),
        (OperationName.GET_FUTURES_DATA, {"symbol": "NIFTY"}),
        (OperationName.GET_DELIVERY_DATA, {"symbol": "RELIANCE"}),
        (OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"}),
    ]


@pytest.mark.asyncio
async def test_async_market_depth_unavailable_and_close_passthrough() -> None:
    provider = AdvancedMockProvider({OperationName.GET_MARKET_DEPTH: NO_MARKET_DEPTH_PAYLOAD})
    service = AsyncMarketService(
        provider=provider,
        cache_manager=AsyncMemoryCacheManager(),
    )

    first = await service.get_market_depth("RELIANCE")
    second = await service.get_market_depth("RELIANCE")
    await service.aclose()

    assert first.data is None
    assert second.cache_hit is True
    assert first.warnings[0].code == "MARKET_DEPTH_UNAVAILABLE"
    assert provider.async_closed is True


@pytest.mark.asyncio
async def test_async_market_depth_optional_none_round_trips_through_redis_cache() -> None:
    provider = AdvancedMockProvider({OperationName.GET_MARKET_DEPTH: NO_MARKET_DEPTH_PAYLOAD})
    service = AsyncMarketService(
        provider=provider,
        cache_manager=AsyncRedisCacheManager(redis_client=AsyncRedisStore()),
    )

    first = await service.get_market_depth("RELIANCE")
    second = await service.get_market_depth("RELIANCE")

    assert first.data is None
    assert second.data is None
    assert second.cache_hit is True
    assert second.warnings[0].code == "MARKET_DEPTH_UNAVAILABLE"
    assert provider.calls == [(OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"})]


@pytest.mark.asyncio
async def test_async_advanced_methods_raise_for_unsupported_and_malformed_payloads() -> None:
    unsupported = AsyncMarketService(provider=AdvancedMockProvider({}))
    malformed = AsyncMarketService(
        provider=AdvancedMockProvider(
            {
                OperationName.GET_FUTURES_DATA: {"symbol": "NIFTY", "data": [{"metadata": {}}]},
                OperationName.GET_MARKET_DEPTH: {
                    "info": {"symbol": "RELIANCE"},
                    "marketDeptOrderBook": {"buy": "bad-type"},
                },
            }
        )
    )

    with pytest.raises(DataUnavailableError):
        await unsupported.get_delivery_data("RELIANCE")
    with pytest.raises(NormalizationError):
        await malformed.get_futures_data("NIFTY")
    with pytest.raises(NormalizationError):
        await malformed.get_market_depth("RELIANCE")


@pytest.mark.asyncio
async def test_async_invalid_option_legs_and_depth_ladders_are_not_cached() -> None:
    option_service = AsyncMarketService(
        provider=AdvancedMockProvider(
            {
                OperationName.GET_OPTION_CHAIN: {
                    "records": {
                        "underlying": "NIFTY",
                        "timestamp": "22-Apr-2026 15:30:00",
                        "data": [
                            {
                                "strikePrice": "22500",
                                "expiryDate": "30-Apr-2026",
                                "PE": "invalid",
                            }
                        ],
                    }
                }
            }
        ),
        cache_manager=AsyncMemoryCacheManager(),
    )
    depth_provider = AdvancedMockProvider(
        {
            OperationName.GET_MARKET_DEPTH: {
                "info": {"symbol": "RELIANCE"},
                "lastUpdateTime": "22-Apr-2026 15:30:00",
                "marketDeptOrderBook": {"buy": [{"price": "2500.10"}, "bad"], "sell": []},
            }
        }
    )
    depth_service = AsyncMarketService(
        provider=depth_provider,
        cache_manager=AsyncMemoryCacheManager(),
    )

    with pytest.raises(NormalizationError):
        await option_service.get_option_chain("NIFTY")
    with pytest.raises(NormalizationError):
        await option_service.get_option_chain("NIFTY")
    with pytest.raises(NormalizationError):
        await depth_service.get_market_depth("RELIANCE")
    with pytest.raises(NormalizationError):
        await depth_service.get_market_depth("RELIANCE")

    assert depth_provider.calls == [
        (OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"}),
        (OperationName.GET_MARKET_DEPTH, {"symbol": "RELIANCE"}),
    ]


@pytest.mark.asyncio
async def test_async_malformed_option_chain_and_futures_rows_are_not_cached() -> None:
    option_provider = AdvancedMockProvider(
        {
            OperationName.GET_OPTION_CHAIN: {
                "records": {
                    "underlying": "NIFTY",
                    "timestamp": "22-Apr-2026 15:30:00",
                    "data": ["bad-row"],
                }
            }
        }
    )
    futures_provider = AdvancedMockProvider(
        {
            OperationName.GET_FUTURES_DATA: {
                "symbol": "NIFTY",
                "timestamp": "22-Apr-2026 15:30:00",
                "data": ["bad-row"],
            }
        }
    )
    option_service = AsyncMarketService(
        provider=option_provider,
        cache_manager=AsyncMemoryCacheManager(),
    )
    futures_service = AsyncMarketService(
        provider=futures_provider,
        cache_manager=AsyncMemoryCacheManager(),
    )

    with pytest.raises(NormalizationError):
        await option_service.get_option_chain("NIFTY")
    with pytest.raises(NormalizationError):
        await option_service.get_option_chain("NIFTY")
    with pytest.raises(NormalizationError):
        await futures_service.get_futures_data("NIFTY")
    with pytest.raises(NormalizationError):
        await futures_service.get_futures_data("NIFTY")

    assert option_provider.calls == [
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
        (OperationName.GET_OPTION_CHAIN, {"symbol": "NIFTY"}),
    ]
    assert futures_provider.calls == [
        (OperationName.GET_FUTURES_DATA, {"symbol": "NIFTY"}),
        (OperationName.GET_FUTURES_DATA, {"symbol": "NIFTY"}),
    ]
