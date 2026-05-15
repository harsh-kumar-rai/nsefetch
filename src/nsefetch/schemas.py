from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Generic, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

PayloadT = TypeVar("PayloadT")


class NSEBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)


class OperationName(str, Enum):
    GET_NIFTY50 = "get_nifty50"
    GET_INDEX = "get_index"
    GET_STOCK = "get_stock"
    GET_BULK_STOCKS = "get_bulk_stocks"
    GET_OPTION_CHAIN = "get_option_chain"
    GET_OPTION_CHAIN_EXPIRIES = "get_option_chain_expiries"
    GET_FUTURES_DATA = "get_futures_data"
    GET_DELIVERY_DATA = "get_delivery_data"
    GET_MARKET_DEPTH = "get_market_depth"
    GET_SECTOR_DATA = "get_sector_data"


class CoverageLevel(str, Enum):
    FULL = "full"
    PARTIAL = "partial"
    NONE = "none"


class DegradedBackend(str, Enum):
    REDIS_CACHE = "redis-cache"
    REDIS_LIMITER = "redis-limiter"
    NSE_PROVIDER = "nse-provider"


class SymbolKind(str, Enum):
    NONE = "none"
    EQUITY = "equity"
    DERIVATIVE = "derivative"


class FallbackPolicy(str, Enum):
    FRESH_CACHE_THEN_LIVE_THEN_STALE = "fresh_cache_then_live_then_stale"
    CONFIGURED_INDEX_ONLY = "configured_index_only"
    REGISTRY_GUIDED_BULK_THEN_SINGLE = "registry_guided_bulk_then_single"
    SINGLE_SYMBOL_ONLY = "single_symbol_only"
    OPTIONAL_SYMBOL_DATA = "optional_symbol_data"


class WarningInfo(NSEBaseModel):
    code: str
    message: str
    field: str | None = None


class DegradedModeState(NSEBaseModel):
    active: bool = False
    reason: str | None = None
    backend: DegradedBackend | None = None
    entered_at: AwareDatetime | None = None


class CacheMetadata(NSEBaseModel):
    provider: str
    fetched_at: AwareDatetime
    fresh_until: AwareDatetime
    stale_until: AwareDatetime
    schema_version: str


class CacheRecord(NSEBaseModel):
    metadata: CacheMetadata
    payload: dict[str, object]


class StockQuote(NSEBaseModel):
    symbol: str
    company_name: str | None = None
    last_price: Decimal | None = None
    change: Decimal | None = None
    percent_change: Decimal | None = None
    open_price: Decimal | None = None
    high_price: Decimal | None = None
    low_price: Decimal | None = None
    previous_close: Decimal | None = None
    volume: int | None = None
    traded_value: Decimal | None = None
    market_cap: Decimal | None = None
    market_depth_available: bool = False
    last_trade_time: AwareDatetime | None = None


class IndexSnapshot(NSEBaseModel):
    index_name: str
    timestamp: AwareDatetime
    last_price: Decimal | None = None
    change: Decimal | None = None
    percent_change: Decimal | None = None
    open_price: Decimal | None = None
    high_price: Decimal | None = None
    low_price: Decimal | None = None
    previous_close: Decimal | None = None
    advance_count: int | None = None
    decline_count: int | None = None
    unchanged_count: int | None = None
    constituents: list[StockQuote] = Field(default_factory=list)


class BulkStockQuoteItem(NSEBaseModel):
    symbol: str
    success: bool
    quote: StockQuote | None = None
    warning: str | None = None


class BulkStockQuoteResult(NSEBaseModel):
    requested_symbols: list[str]
    resolved_symbols: list[str] = Field(default_factory=list)
    unresolved_symbols: list[str] = Field(default_factory=list)
    items: list[BulkStockQuoteItem] = Field(default_factory=list)


class OptionChainEntry(NSEBaseModel):
    strike_price: Decimal
    expiry_date: date
    option_type: str
    last_price: Decimal | None = None
    open_interest: int | None = None
    change_in_open_interest: int | None = None
    implied_volatility: Decimal | None = None
    volume: int | None = None
    bid_price: Decimal | None = None
    bid_quantity: int | None = None
    ask_price: Decimal | None = None
    ask_quantity: int | None = None


class OptionChainSnapshot(NSEBaseModel):
    symbol: str
    timestamp: AwareDatetime
    underlying_price: Decimal | None = None
    expiry_dates: list[date] = Field(default_factory=list)
    entries: list[OptionChainEntry] = Field(default_factory=list)


class FuturesContract(NSEBaseModel):
    symbol: str
    expiry_date: date
    last_price: Decimal | None = None
    open_interest: int | None = None
    change_in_open_interest: int | None = None
    volume: int | None = None
    bid_price: Decimal | None = None
    ask_price: Decimal | None = None


class FuturesSnapshot(NSEBaseModel):
    symbol: str
    timestamp: AwareDatetime
    contracts: list[FuturesContract] = Field(default_factory=list)


class DeliverySnapshot(NSEBaseModel):
    symbol: str
    timestamp: AwareDatetime
    traded_quantity: int | None = None
    delivery_quantity: int | None = None
    delivery_percentage: Decimal | None = None


class DepthLevel(NSEBaseModel):
    price: Decimal
    quantity: int
    order_count: int | None = None


class MarketDepthSnapshot(NSEBaseModel):
    symbol: str
    timestamp: AwareDatetime
    bids: list[DepthLevel] = Field(default_factory=list)
    asks: list[DepthLevel] = Field(default_factory=list)


class SectorSnapshot(NSEBaseModel):
    sector_name: str
    index_name: str | None = None
    timestamp: AwareDatetime
    last_price: Decimal | None = None
    change: Decimal | None = None
    percent_change: Decimal | None = None
    constituent_count: int | None = None


class ResponseEnvelope(NSEBaseModel, Generic[PayloadT]):
    success: bool = True
    provider: str
    request_id: str
    fetched_at: AwareDatetime
    stale: bool = False
    cache_hit: bool = False
    degraded: bool = False
    degraded_reason: str | None = None
    warnings: list[WarningInfo] = Field(default_factory=list)
    data: PayloadT
