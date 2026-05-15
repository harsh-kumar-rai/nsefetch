from __future__ import annotations

from typing import Any

import pytest

import nsefetch.fetcher as fetcher_module
from nsefetch.exceptions import DataUnavailableError
from nsefetch.fetcher import NSEMarketDataProvider
from nsefetch.schemas import CoverageLevel, OperationName


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request_json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((method, url, kwargs))
        if url == "/api/option-chain-contract-info":
            return {"expiryDates": ["05-May-2026", "12-May-2026"]}
        if url == "/api/option-chain-v3":
            return {"records": {"data": []}}
        return {"ok": True}


class OwnedFakeClient(FakeClient):
    instances: list[OwnedFakeClient] = []

    def __init__(self, **kwargs: Any) -> None:
        del kwargs
        super().__init__()
        self.closed = False
        self.instances.append(self)

    def close(self) -> None:
        self.closed = True


class AsyncFakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def request_json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((method, url, kwargs))
        if url == "/api/option-chain-contract-info":
            return {"expiryDates": ["05-May-2026", "12-May-2026"]}
        if url == "/api/option-chain-v3":
            return {"records": {"data": []}}
        return {"ok": True}


class AsyncOwnedFakeClient(AsyncFakeClient):
    instances: list[AsyncOwnedFakeClient] = []

    def __init__(self, **kwargs: Any) -> None:
        del kwargs
        super().__init__()
        self.closed = False
        self.instances.append(self)

    async def aclose(self) -> None:
        self.closed = True


def test_nse_provider_routes_core_operations_to_expected_endpoints() -> None:
    client = FakeClient()
    provider = NSEMarketDataProvider(client=client)

    assert provider.coverage(OperationName.GET_INDEX) is CoverageLevel.FULL
    assert provider.coverage(OperationName.GET_OPTION_CHAIN) is CoverageLevel.FULL
    assert provider.coverage(OperationName.GET_MARKET_DEPTH) is CoverageLevel.PARTIAL
    assert provider.fetch_raw(OperationName.GET_STOCK, {"symbol": "infy"}) == {"ok": True}
    assert provider.fetch_raw(OperationName.GET_INDEX, {"index_name": "nifty 50"}) == {"ok": True}
    assert provider.fetch_raw(OperationName.GET_SECTOR_DATA, {}) == {"ok": True}
    assert provider.fetch_raw(OperationName.GET_OPTION_CHAIN, {"symbol": "nifty"}) == {
        "records": {"data": []},
        "symbol": "NIFTY",
    }
    assert provider.fetch_raw(OperationName.GET_OPTION_CHAIN, {"symbol": "banknifty"}) == {
        "records": {"data": []},
        "symbol": "BANKNIFTY",
    }
    assert provider.fetch_raw(OperationName.GET_OPTION_CHAIN, {"symbol": "reliance"}) == {
        "records": {"data": []},
        "symbol": "RELIANCE",
    }
    assert provider.fetch_raw(OperationName.GET_FUTURES_DATA, {"symbol": "nifty"}) == {"ok": True}
    assert provider.fetch_raw(OperationName.GET_DELIVERY_DATA, {"symbol": "infy"}) == {
        "ok": True,
        "symbol": "INFY",
    }
    assert provider.fetch_raw(OperationName.GET_MARKET_DEPTH, {"symbol": "infy"}) == {
        "ok": True,
        "symbol": "INFY",
    }

    assert client.calls == [
        ("GET", "/api/quote-equity", {"params": {"symbol": "INFY"}}),
        ("GET", "/api/equity-stockIndices", {"params": {"index": "NIFTY 50"}}),
        ("GET", "/api/allIndices", {"params": {}}),
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "NIFTY"}}),
        (
            "GET",
            "/api/option-chain-v3",
            {"params": {"type": "Indices", "symbol": "NIFTY", "expiry": "05-May-2026"}},
        ),
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "BANKNIFTY"}}),
        (
            "GET",
            "/api/option-chain-v3",
            {"params": {"type": "Indices", "symbol": "BANKNIFTY", "expiry": "05-May-2026"}},
        ),
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "RELIANCE"}}),
        (
            "GET",
            "/api/option-chain-v3",
            {"params": {"type": "Equity", "symbol": "RELIANCE", "expiry": "05-May-2026"}},
        ),
        ("GET", "/api/quote-derivative", {"params": {"symbol": "NIFTY"}}),
        ("GET", "/api/quote-equity", {"params": {"symbol": "INFY", "section": "trade_info"}}),
        ("GET", "/api/quote-equity", {"params": {"symbol": "INFY", "section": "trade_info"}}),
    ]


def test_nse_provider_routes_option_expiry_operations() -> None:
    client = FakeClient()
    provider = NSEMarketDataProvider(client=client)

    assert provider.fetch_raw(OperationName.GET_OPTION_CHAIN_EXPIRIES, {"symbol": "nifty"}) == {
        "expiryDates": ["05-May-2026", "12-May-2026"],
        "symbol": "NIFTY",
    }
    assert provider.fetch_raw(
        OperationName.GET_OPTION_CHAIN,
        {"symbol": "nifty", "expiry": "2026-05-12"},
    ) == {
        "records": {"data": []},
        "symbol": "NIFTY",
    }

    assert client.calls == [
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "NIFTY"}}),
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "NIFTY"}}),
        (
            "GET",
            "/api/option-chain-v3",
            {"params": {"type": "Indices", "symbol": "NIFTY", "expiry": "12-May-2026"}},
        ),
    ]


def test_nse_provider_rejects_unavailable_option_expiry() -> None:
    provider = NSEMarketDataProvider(client=FakeClient())

    with pytest.raises(DataUnavailableError, match="Available expiries"):
        provider.fetch_raw(
            OperationName.GET_OPTION_CHAIN,
            {"symbol": "NIFTY", "expiry": "19-May-2026"},
        )


def test_nse_provider_rejects_direct_bulk_fetch_with_clear_error() -> None:
    provider = NSEMarketDataProvider(client=FakeClient())

    assert provider.supports(OperationName.GET_BULK_STOCKS) is False
    assert provider.coverage(OperationName.GET_BULK_STOCKS) is CoverageLevel.NONE
    with pytest.raises(DataUnavailableError):
        provider.fetch_raw(OperationName.GET_BULK_STOCKS, {"symbols": ["INFY"]})


def test_nse_provider_reuses_and_closes_owned_sync_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    OwnedFakeClient.instances = []
    monkeypatch.setattr(fetcher_module, "NSEHttpClient", OwnedFakeClient)
    provider = NSEMarketDataProvider()

    provider.fetch_raw(OperationName.GET_STOCK, {"symbol": "INFY"})
    provider.fetch_raw(OperationName.GET_INDEX, {"index_name": "NIFTY 50"})
    provider.close()

    assert len(OwnedFakeClient.instances) == 1
    assert len(OwnedFakeClient.instances[0].calls) == 2
    assert OwnedFakeClient.instances[0].closed is True


@pytest.mark.asyncio
async def test_nse_provider_async_routes_core_operations() -> None:
    client = AsyncFakeClient()
    provider = NSEMarketDataProvider(async_client=client)

    assert await provider.fetch_raw_async(OperationName.GET_NIFTY50, {}) == {"ok": True}
    assert await provider.fetch_raw_async(
        OperationName.GET_OPTION_CHAIN,
        {"symbol": "NIFTY"},
    ) == {"records": {"data": []}, "symbol": "NIFTY"}
    assert await provider.fetch_raw_async(
        OperationName.GET_MARKET_DEPTH,
        {"symbol": "INFY"},
    ) == {"ok": True, "symbol": "INFY"}

    assert client.calls == [
        ("GET", "/api/equity-stockIndices", {"params": {"index": "NIFTY 50"}}),
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "NIFTY"}}),
        (
            "GET",
            "/api/option-chain-v3",
            {"params": {"type": "Indices", "symbol": "NIFTY", "expiry": "05-May-2026"}},
        ),
        ("GET", "/api/quote-equity", {"params": {"symbol": "INFY", "section": "trade_info"}}),
    ]


@pytest.mark.asyncio
async def test_nse_provider_async_routes_option_expiries() -> None:
    client = AsyncFakeClient()
    provider = NSEMarketDataProvider(async_client=client)

    assert await provider.fetch_raw_async(
        OperationName.GET_OPTION_CHAIN_EXPIRIES,
        {"symbol": "nifty"},
    ) == {"expiryDates": ["05-May-2026", "12-May-2026"], "symbol": "NIFTY"}

    assert client.calls == [
        ("GET", "/api/option-chain-contract-info", {"params": {"symbol": "NIFTY"}}),
    ]


@pytest.mark.asyncio
async def test_nse_provider_reuses_and_closes_owned_async_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    AsyncOwnedFakeClient.instances = []
    monkeypatch.setattr(fetcher_module, "AsyncNSEHttpClient", AsyncOwnedFakeClient)
    provider = NSEMarketDataProvider()

    await provider.fetch_raw_async(OperationName.GET_STOCK, {"symbol": "INFY"})
    await provider.fetch_raw_async(OperationName.GET_INDEX, {"index_name": "NIFTY 50"})
    await provider.aclose()

    assert len(AsyncOwnedFakeClient.instances) == 1
    assert len(AsyncOwnedFakeClient.instances[0].calls) == 2
    assert AsyncOwnedFakeClient.instances[0].closed is True
