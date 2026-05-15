from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from .client import AsyncNSEHttpClient, NSEHttpClient
from .config import Settings, load_settings, normalize_index_name
from .exceptions import DataUnavailableError
from .providers.base import MarketDataProvider
from .schemas import CoverageLevel, FallbackPolicy, OperationName, SymbolKind


class EndpointCapability(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    operation: OperationName
    primary_endpoint_key: str
    supports_bulk: bool
    requires_symbol: bool
    requires_index_name: bool
    symbol_kind: SymbolKind
    fallback_policy: FallbackPolicy
    allows_speculative_bulk_lookup: bool = False


ENDPOINT_CAPABILITY_MATRIX: dict[OperationName, EndpointCapability] = {
    OperationName.GET_NIFTY50: EndpointCapability(
        operation=OperationName.GET_NIFTY50,
        primary_endpoint_key="equity_stock_indices",
        supports_bulk=True,
        requires_symbol=False,
        requires_index_name=False,
        symbol_kind=SymbolKind.NONE,
        fallback_policy=FallbackPolicy.FRESH_CACHE_THEN_LIVE_THEN_STALE,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_INDEX: EndpointCapability(
        operation=OperationName.GET_INDEX,
        primary_endpoint_key="equity_stock_indices",
        supports_bulk=True,
        requires_symbol=False,
        requires_index_name=True,
        symbol_kind=SymbolKind.NONE,
        fallback_policy=FallbackPolicy.CONFIGURED_INDEX_ONLY,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_STOCK: EndpointCapability(
        operation=OperationName.GET_STOCK,
        primary_endpoint_key="equity_quote",
        supports_bulk=False,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.EQUITY,
        fallback_policy=FallbackPolicy.SINGLE_SYMBOL_ONLY,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_BULK_STOCKS: EndpointCapability(
        operation=OperationName.GET_BULK_STOCKS,
        primary_endpoint_key="equity_quote_bulk_registry_guided",
        supports_bulk=True,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.EQUITY,
        fallback_policy=FallbackPolicy.REGISTRY_GUIDED_BULK_THEN_SINGLE,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_OPTION_CHAIN: EndpointCapability(
        operation=OperationName.GET_OPTION_CHAIN,
        primary_endpoint_key="option_chain",
        supports_bulk=False,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.DERIVATIVE,
        fallback_policy=FallbackPolicy.SINGLE_SYMBOL_ONLY,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_OPTION_CHAIN_EXPIRIES: EndpointCapability(
        operation=OperationName.GET_OPTION_CHAIN_EXPIRIES,
        primary_endpoint_key="option_chain_contract_info",
        supports_bulk=False,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.DERIVATIVE,
        fallback_policy=FallbackPolicy.SINGLE_SYMBOL_ONLY,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_FUTURES_DATA: EndpointCapability(
        operation=OperationName.GET_FUTURES_DATA,
        primary_endpoint_key="futures_quote",
        supports_bulk=False,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.DERIVATIVE,
        fallback_policy=FallbackPolicy.SINGLE_SYMBOL_ONLY,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_DELIVERY_DATA: EndpointCapability(
        operation=OperationName.GET_DELIVERY_DATA,
        primary_endpoint_key="delivery_data",
        supports_bulk=False,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.EQUITY,
        fallback_policy=FallbackPolicy.SINGLE_SYMBOL_ONLY,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_MARKET_DEPTH: EndpointCapability(
        operation=OperationName.GET_MARKET_DEPTH,
        primary_endpoint_key="equity_quote",
        supports_bulk=False,
        requires_symbol=True,
        requires_index_name=False,
        symbol_kind=SymbolKind.EQUITY,
        fallback_policy=FallbackPolicy.OPTIONAL_SYMBOL_DATA,
        allows_speculative_bulk_lookup=False,
    ),
    OperationName.GET_SECTOR_DATA: EndpointCapability(
        operation=OperationName.GET_SECTOR_DATA,
        primary_endpoint_key="sector_indices",
        supports_bulk=True,
        requires_symbol=False,
        requires_index_name=False,
        symbol_kind=SymbolKind.NONE,
        fallback_policy=FallbackPolicy.FRESH_CACHE_THEN_LIVE_THEN_STALE,
        allows_speculative_bulk_lookup=False,
    ),
}


def get_endpoint_capability(operation: OperationName) -> EndpointCapability:
    return ENDPOINT_CAPABILITY_MATRIX[operation]


class NSEMarketDataProvider(MarketDataProvider):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: NSEHttpClient | None = None,
        async_client: AsyncNSEHttpClient | None = None,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self._client = client
        self._async_client = async_client
        self._owns_client = client is None
        self._owns_async_client = async_client is None

    @property
    def provider_name(self) -> str:
        return "nse"

    def supports(self, operation: OperationName) -> bool:
        return operation in _SUPPORTED_OPERATIONS

    def coverage(self, operation: OperationName) -> CoverageLevel:
        if not self.supports(operation):
            return CoverageLevel.NONE
        if operation == OperationName.GET_MARKET_DEPTH:
            return CoverageLevel.PARTIAL
        return CoverageLevel.FULL

    def fetch_raw(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.supports(operation):
            raise DataUnavailableError(f"{operation.value} is not supported by the NSE provider.")
        client = self._sync_client()
        if operation == OperationName.GET_OPTION_CHAIN:
            return self._fetch_option_chain_raw(client, params)
        endpoint = _endpoint_for(operation, params)
        payload = client.request_json("GET", endpoint.url, params=endpoint.params)
        return _with_request_context(operation, payload, params)

    async def fetch_raw_async(
        self, operation: OperationName, params: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if not self.supports(operation):
            raise DataUnavailableError(f"{operation.value} is not supported by the NSE provider.")
        client = self._async_http_client()
        if operation == OperationName.GET_OPTION_CHAIN:
            return await self._fetch_option_chain_raw_async(client, params)
        endpoint = _endpoint_for(operation, params)
        payload = await client.request_json("GET", endpoint.url, params=endpoint.params)
        return _with_request_context(operation, payload, params)

    def close(self) -> None:
        if self._client is not None and self._owns_client:
            self._client.close()

    async def aclose(self) -> None:
        if self._async_client is not None and self._owns_async_client:
            await self._async_client.aclose()

    def _sync_client(self) -> NSEHttpClient:
        if self._client is None:
            self._client = NSEHttpClient(settings=self.settings)
        return self._client

    def _async_http_client(self) -> AsyncNSEHttpClient:
        if self._async_client is None:
            self._async_client = AsyncNSEHttpClient(settings=self.settings)
        return self._async_client

    def _fetch_option_chain_raw(
        self,
        client: NSEHttpClient,
        params: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        symbol = _normalize_symbol_param(params)
        contract_info = client.request_json(
            "GET",
            "/api/option-chain-contract-info",
            params={"symbol": symbol},
        )
        expiry = _resolve_option_expiry(
            contract_info,
            symbol=symbol,
            requested_expiry=params.get("expiry"),
        )
        payload = client.request_json(
            "GET",
            "/api/option-chain-v3",
            params={
                "type": _option_chain_type(symbol),
                "symbol": symbol,
                "expiry": expiry,
            },
        )
        if not payload:
            raise DataUnavailableError(f"NSE returned an empty option chain for {symbol}.")
        return _with_request_context(OperationName.GET_OPTION_CHAIN, payload, params)

    async def _fetch_option_chain_raw_async(
        self,
        client: AsyncNSEHttpClient,
        params: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        symbol = _normalize_symbol_param(params)
        contract_info = await client.request_json(
            "GET",
            "/api/option-chain-contract-info",
            params={"symbol": symbol},
        )
        expiry = _resolve_option_expiry(
            contract_info,
            symbol=symbol,
            requested_expiry=params.get("expiry"),
        )
        payload = await client.request_json(
            "GET",
            "/api/option-chain-v3",
            params={
                "type": _option_chain_type(symbol),
                "symbol": symbol,
                "expiry": expiry,
            },
        )
        if not payload:
            raise DataUnavailableError(f"NSE returned an empty option chain for {symbol}.")
        return _with_request_context(OperationName.GET_OPTION_CHAIN, payload, params)


class _EndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    params: dict[str, str]


_SUPPORTED_OPERATIONS = {
    OperationName.GET_NIFTY50,
    OperationName.GET_INDEX,
    OperationName.GET_SECTOR_DATA,
    OperationName.GET_STOCK,
    OperationName.GET_OPTION_CHAIN,
    OperationName.GET_OPTION_CHAIN_EXPIRIES,
    OperationName.GET_FUTURES_DATA,
    OperationName.GET_DELIVERY_DATA,
    OperationName.GET_MARKET_DEPTH,
}


def _endpoint_for(operation: OperationName, params: Mapping[str, Any]) -> _EndpointRequest:
    capability = get_endpoint_capability(operation)

    if operation == OperationName.GET_BULK_STOCKS:
        raise DataUnavailableError(
            "get_bulk_stocks is a service orchestration operation and requires "
            "symbol registry context."
        )

    symbol = ""
    if capability.requires_symbol:
        symbol = _normalize_symbol_param(params)

    if operation == OperationName.GET_NIFTY50:
        return _EndpointRequest(url="/api/equity-stockIndices", params={"index": "NIFTY 50"})
    if operation == OperationName.GET_INDEX:
        index_name = normalize_index_name(str(params["index_name"]))
        return _EndpointRequest(url="/api/equity-stockIndices", params={"index": index_name})
    if operation == OperationName.GET_SECTOR_DATA:
        return _EndpointRequest(url="/api/allIndices", params={})
    if operation == OperationName.GET_STOCK:
        return _EndpointRequest(url="/api/quote-equity", params={"symbol": symbol})
    if operation == OperationName.GET_OPTION_CHAIN:
        return _EndpointRequest(
            url="/api/option-chain-v3",
            params={"type": _option_chain_type(symbol), "symbol": symbol},
        )
    if operation == OperationName.GET_OPTION_CHAIN_EXPIRIES:
        return _EndpointRequest(
            url="/api/option-chain-contract-info",
            params={"symbol": symbol},
        )
    if operation == OperationName.GET_FUTURES_DATA:
        return _EndpointRequest(url="/api/quote-derivative", params={"symbol": symbol})
    if operation == OperationName.GET_DELIVERY_DATA:
        return _EndpointRequest(
            url="/api/quote-equity",
            params={"symbol": symbol, "section": "trade_info"},
        )
    if operation == OperationName.GET_MARKET_DEPTH:
        return _EndpointRequest(
            url="/api/quote-equity",
            params={"symbol": symbol, "section": "trade_info"},
        )
    raise DataUnavailableError(f"{operation.value} is not supported by the NSE provider.")


def _normalize_symbol_param(params: Mapping[str, Any]) -> str:
    return str(params["symbol"]).strip().upper()


def _is_index_derivative_symbol(symbol: str) -> bool:
    return symbol in {
        "NIFTY",
        "BANKNIFTY",
        "FINNIFTY",
        "MIDCPNIFTY",
        "NIFTYNXT50",
    }


def _option_chain_type(symbol: str) -> str:
    return "Indices" if _is_index_derivative_symbol(symbol) else "Equity"


def _first_option_expiry(payload: Mapping[str, Any], *, symbol: str) -> str:
    return _resolve_option_expiry(payload, symbol=symbol, requested_expiry=None)


def _resolve_option_expiry(
    payload: Mapping[str, Any],
    *,
    symbol: str,
    requested_expiry: Any,
) -> str:
    expiry_dates = _option_expiry_dates(payload, symbol=symbol)
    if requested_expiry is None or requested_expiry == "":
        return expiry_dates[0]

    requested_date = _parse_option_expiry_date(requested_expiry)
    if requested_date is not None:
        for expiry in expiry_dates:
            if _parse_option_expiry_date(expiry) == requested_date:
                return expiry

    requested_text = str(requested_expiry).strip().lower()
    for expiry in expiry_dates:
        if expiry.lower() == requested_text:
            return expiry

    raise DataUnavailableError(
        f"Requested option expiry '{requested_expiry}' is not available for {symbol}. "
        f"Available expiries: {', '.join(expiry_dates)}"
    )


def _option_expiry_dates(payload: Mapping[str, Any], *, symbol: str) -> list[str]:
    expiry_dates = payload.get("expiryDates")
    if not isinstance(expiry_dates, list) or not expiry_dates:
        raise DataUnavailableError(f"NSE returned no option expiries for {symbol}.")
    normalized = [str(expiry).strip() for expiry in expiry_dates if str(expiry).strip()]
    if not normalized:
        raise DataUnavailableError(f"NSE returned a blank option expiry for {symbol}.")
    return normalized


def _parse_option_expiry_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for candidate in (text, text.title(), text.upper()):
        for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _with_request_context(
    operation: OperationName,
    payload: Mapping[str, Any],
    params: Mapping[str, Any],
) -> Mapping[str, Any]:
    if operation not in {
        OperationName.GET_OPTION_CHAIN,
        OperationName.GET_OPTION_CHAIN_EXPIRIES,
        OperationName.GET_DELIVERY_DATA,
        OperationName.GET_MARKET_DEPTH,
    }:
        return payload

    enriched = dict(payload)
    enriched.setdefault("symbol", _normalize_symbol_param(params))
    return enriched
