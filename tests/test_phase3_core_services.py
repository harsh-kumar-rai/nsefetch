from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from nsefetch.cache import AsyncMemoryCacheManager, MemoryCacheManager, RedisCacheManager
from nsefetch.exceptions import DataUnavailableError
from nsefetch.providers.base import MarketDataProvider
from nsefetch.schemas import CoverageLevel, OperationName
from nsefetch.services.market import MarketService
from nsefetch.services.market_async import AsyncMarketService

INDEX_PAYLOAD = {
    "metadata": {"indexName": "NIFTY 50", "asOnDate": "22-Apr-2026 15:30:00"},
    "advance": {"advances": "2", "declines": "0", "unchanged": "0"},
    "data": [
        {
            "symbol": "INFY",
            "companyName": "Infosys Limited",
            "lastPrice": "1500.50",
            "pChange": "1.2",
            "totalTradedVolume": "1000",
        },
        {
            "symbol": "TCS",
            "companyName": "Tata Consultancy Services",
            "lastPrice": "3900",
            "pChange": "0.4",
        },
    ],
}

STOCK_PAYLOADS = {
    "INFY": {
        "info": {"symbol": "INFY", "companyName": "Infosys Limited"},
        "priceInfo": {
            "lastPrice": "1500.50",
            "change": "10.5",
            "pChange": "1.2",
            "open": "1490",
            "previousClose": "1490",
            "intraDayHighLow": {"max": "1510", "min": "1485"},
        },
    },
    "WIPRO": {
        "info": {"symbol": "WIPRO", "companyName": "Wipro Limited"},
        "priceInfo": {"lastPrice": "500", "pChange": "-0.5"},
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


class MockProvider(MarketDataProvider):
    def __init__(self) -> None:
        self.calls: list[tuple[OperationName, dict[str, Any]]] = []

    @property
    def provider_name(self) -> str:
        return "mock-nse"

    def supports(self, operation: OperationName) -> bool:
        return operation in {
            OperationName.GET_NIFTY50,
            OperationName.GET_INDEX,
            OperationName.GET_SECTOR_DATA,
            OperationName.GET_STOCK,
            OperationName.GET_BULK_STOCKS,
        }

    def coverage(self, operation: OperationName) -> CoverageLevel:
        return CoverageLevel.FULL if self.supports(operation) else CoverageLevel.NONE

    def fetch_raw(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        return self._payload(operation, params)

    async def fetch_raw_async(
        self, operation: OperationName, params: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self.calls.append((operation, dict(params)))
        return self._payload(operation, params)

    def _payload(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        if operation in {OperationName.GET_NIFTY50, OperationName.GET_INDEX}:
            return INDEX_PAYLOAD
        if operation == OperationName.GET_SECTOR_DATA:
            return SECTOR_PAYLOAD
        if operation == OperationName.GET_STOCK:
            return STOCK_PAYLOADS[str(params["symbol"])]
        raise AssertionError(f"Unexpected operation: {operation}")


class FailingSymbolProvider(MockProvider):
    def _payload(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        if operation == OperationName.GET_STOCK and params["symbol"] == "BAD":
            raise DataUnavailableError("symbol not found")
        return super()._payload(operation, params)


class MissingCompanyNameIndexProvider(MockProvider):
    def _payload(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        if operation in {OperationName.GET_NIFTY50, OperationName.GET_INDEX}:
            return {
                "metadata": {"indexName": "NIFTY 50", "asOnDate": "22-Apr-2026 15:30:00"},
                "data": [
                    {
                        "symbol": "INFY",
                        "lastPrice": "1500.50",
                        "pChange": "1.2",
                    }
                ],
            }
        return super()._payload(operation, params)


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


def test_get_index_normalizes_and_uses_cache_first() -> None:
    provider = MockProvider()
    service = MarketService(provider=provider, cache_manager=MemoryCacheManager())

    first = service.get_index("nifty 50")
    second = service.get_index("NIFTY 50")

    assert first.data.index_name == "NIFTY 50"
    assert first.data.constituents[0].symbol == "INFY"
    assert first.cache_hit is False
    assert second.cache_hit is True
    assert len(provider.calls) == 1


def test_index_constituents_allow_missing_company_name() -> None:
    provider = MissingCompanyNameIndexProvider()
    service = MarketService(provider=provider)

    response = service.get_nifty50()

    assert response.data.constituents[0].symbol == "INFY"
    assert response.data.constituents[0].company_name is None


def test_index_metadata_populates_snapshot_and_summary_row_is_not_constituent() -> None:
    provider = MissingCompanyNameIndexProvider()
    provider._payload = lambda operation, params: {
        "metadata": {
            "indexName": "NIFTY 50",
            "last": "23997.55",
            "open": "23996.95",
            "high": "24087.45",
            "low": "23796.85",
            "previousClose": "24177.65",
            "percChange": "-0.74",
            "change": "-180.10",
        },
        "timestamp": "30-Apr-2026 16:00:00",
        "data": [
            {
                "symbol": "NIFTY 50",
                "lastPrice": "23997.55",
                "pChange": "-0.74",
            },
            {
                "symbol": "INFY",
                "lastPrice": "1500.50",
                "pChange": "1.2",
            },
        ],
    }
    service = MarketService(provider=provider)

    response = service.get_nifty50()

    assert response.data.last_price is not None
    assert response.data.last_price.to_eng_string() == "23997.55"
    assert response.data.percent_change is not None
    assert response.data.percent_change.to_eng_string() == "-0.74"
    assert [quote.symbol for quote in response.data.constituents] == ["INFY"]


def test_get_stock_and_sector_data_normalize_core_payloads() -> None:
    provider = MockProvider()
    service = MarketService(provider=provider)

    quote = service.get_stock(" infy ")
    sectors = service.get_sector_data()

    assert quote.data.symbol == "INFY"
    assert quote.data.company_name == "Infosys Limited"
    assert sectors.data[0].sector_name == "NIFTY IT"
    assert sectors.data[0].constituent_count == 10


def test_bulk_stocks_uses_registry_for_known_symbols_without_speculative_lookup() -> None:
    provider = MockProvider()
    service = MarketService(provider=provider)

    service.get_index("NIFTY 50")
    provider.calls.clear()

    response = service.get_bulk_stocks(["INFY", "TCS", "WIPRO"])

    assert response.data.resolved_symbols == ["INFY", "TCS", "WIPRO"]
    assert [item.symbol for item in response.data.items] == ["INFY", "TCS", "WIPRO"]
    assert provider.calls == [
        (OperationName.GET_INDEX, {"index_name": "NIFTY 50"}),
        (OperationName.GET_STOCK, {"symbol": "WIPRO"}),
    ]


def test_bulk_stocks_continues_after_per_symbol_failure() -> None:
    provider = FailingSymbolProvider()
    service = MarketService(provider=provider)

    response = service.get_bulk_stocks(["INFY", "BAD", "WIPRO"])

    assert response.data.resolved_symbols == ["INFY", "WIPRO"]
    assert response.data.unresolved_symbols == ["BAD"]
    assert [(item.symbol, item.success) for item in response.data.items] == [
        ("INFY", True),
        ("BAD", False),
        ("WIPRO", True),
    ]


def test_sector_data_round_trips_through_redis_cache_list_serialization() -> None:
    provider = MockProvider()
    cache = RedisCacheManager(redis_client=RedisStore())
    service = MarketService(provider=provider, cache_manager=cache)

    first = service.get_sector_data()
    second = service.get_sector_data()

    assert first.cache_hit is False
    assert second.cache_hit is True
    assert second.data[0].sector_name == "NIFTY IT"
    assert provider.calls == [(OperationName.GET_SECTOR_DATA, {})]


@pytest.mark.asyncio
async def test_async_core_services_match_sync_behavior() -> None:
    provider = MockProvider()
    service = AsyncMarketService(
        provider=provider,
        cache_manager=AsyncMemoryCacheManager(),
    )

    first = await service.get_stock("infy")
    second = await service.get_stock("INFY")

    assert first.data.symbol == "INFY"
    assert second.cache_hit is True
    assert provider.calls == [(OperationName.GET_STOCK, {"symbol": "INFY"})]


@pytest.mark.asyncio
async def test_async_bulk_stocks_uses_registry_for_known_symbols() -> None:
    provider = MockProvider()
    service = AsyncMarketService(provider=provider)

    await service.get_index("NIFTY 50")
    provider.calls.clear()

    response = await service.get_bulk_stocks(["INFY", "WIPRO"])

    assert response.data.resolved_symbols == ["INFY", "WIPRO"]
    assert provider.calls == [
        (OperationName.GET_INDEX, {"index_name": "NIFTY 50"}),
        (OperationName.GET_STOCK, {"symbol": "WIPRO"}),
    ]


@pytest.mark.asyncio
async def test_async_bulk_stocks_continues_after_per_symbol_failure() -> None:
    provider = FailingSymbolProvider()
    service = AsyncMarketService(provider=provider)

    response = await service.get_bulk_stocks(["INFY", "BAD", "WIPRO"])

    assert response.data.resolved_symbols == ["INFY", "WIPRO"]
    assert response.data.unresolved_symbols == ["BAD"]
    assert [(item.symbol, item.success) for item in response.data.items] == [
        ("INFY", True),
        ("BAD", False),
        ("WIPRO", True),
    ]
