"""
nsefetch — Production-grade NSE data engine for Python.

DISCLAIMER: This library is for educational and research purposes only.
It is not affiliated with, endorsed by, or connected to the National Stock
Exchange of India (NSE). Data accuracy is not guaranteed. Users are solely
responsible for ensuring compliance with SEBI/NSE terms of service and all
applicable laws. This software is provided "as is", without warranty of any kind.

See DISCLAIMER.md and LICENSE for full details.
"""

from .circuit_breaker import CircuitBreaker, CircuitBreakerSnapshot, CircuitBreakerState
from .config import Settings, load_settings
from .exceptions import (
    CacheError,
    CircuitBreakerOpenError,
    ConfigurationError,
    DataUnavailableError,
    NormalizationError,
    NSEEngineError,
    ProviderBlockedError,
    ProviderRequestError,
    RateLimiterError,
    SessionInitializationError,
    UnsupportedIndexError,
)
from .fetcher import NSEMarketDataProvider
from .normalizer import NSEMarketDataNormalizer
from .schemas import (
    BulkStockQuoteItem,
    BulkStockQuoteResult,
    CacheMetadata,
    CacheRecord,
    CoverageLevel,
    DegradedBackend,
    DegradedModeState,
    DeliverySnapshot,
    DepthLevel,
    FuturesContract,
    FuturesSnapshot,
    IndexSnapshot,
    MarketDepthSnapshot,
    OperationName,
    OptionChainEntry,
    OptionChainSnapshot,
    ResponseEnvelope,
    SectorSnapshot,
    StockQuote,
    WarningInfo,
)
from .services.market import (
    MarketService,
    create_cached_market_service,
    create_market_service,
    create_production_market_service,
)
from .services.market_async import (
    AsyncMarketService,
    create_async_cached_market_service,
    create_async_market_service,
    create_async_production_market_service,
)

__all__ = [
    "AsyncMarketService",
    "BulkStockQuoteItem",
    "BulkStockQuoteResult",
    "CacheMetadata",
    "CacheRecord",
    "CacheError",
    "CircuitBreakerOpenError",
    "CircuitBreaker",
    "CircuitBreakerSnapshot",
    "CircuitBreakerState",
    "ConfigurationError",
    "CoverageLevel",
    "DataUnavailableError",
    "DeliverySnapshot",
    "DepthLevel",
    "DegradedBackend",
    "DegradedModeState",
    "FuturesContract",
    "FuturesSnapshot",
    "IndexSnapshot",
    "MarketDepthSnapshot",
    "MarketService",
    "NSEEngineError",
    "NSEMarketDataProvider",
    "NSEMarketDataNormalizer",
    "NormalizationError",
    "OperationName",
    "OptionChainEntry",
    "OptionChainSnapshot",
    "ProviderBlockedError",
    "ProviderRequestError",
    "RateLimiterError",
    "ResponseEnvelope",
    "SectorSnapshot",
    "SessionInitializationError",
    "Settings",
    "StockQuote",
    "UnsupportedIndexError",
    "WarningInfo",
    "create_async_cached_market_service",
    "create_async_market_service",
    "create_async_production_market_service",
    "create_cached_market_service",
    "create_market_service",
    "create_production_market_service",
    "load_settings",
]
