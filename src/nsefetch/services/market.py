from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from ..cache import (
    CacheKeyBuilder,
    CacheLookup,
    CacheManager,
    MemoryCacheManager,
    RedisCacheManager,
    build_cache_record,
    inspect_cache_value,
)
from ..config import Settings, load_settings, normalize_index_name
from ..exceptions import (
    CacheError,
    DataUnavailableError,
    NormalizationError,
    ProviderRequestError,
    UnsupportedIndexError,
)
from ..fetcher import NSEMarketDataProvider
from ..normalizer import MarketDataNormalizer, NSEMarketDataNormalizer
from ..providers.base import MarketDataProvider
from ..rate_limiter import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from ..schemas import (
    BulkStockQuoteItem,
    BulkStockQuoteResult,
    DeliverySnapshot,
    FuturesSnapshot,
    IndexSnapshot,
    MarketDepthSnapshot,
    OperationName,
    OptionChainSnapshot,
    ResponseEnvelope,
    SectorSnapshot,
    StockQuote,
    WarningInfo,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _LoadedPayload:
    data: Any
    fetched_at: datetime
    cache_hit: bool = False
    stale: bool = False
    stale_error: Exception | None = None


class MarketService:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        provider: MarketDataProvider | None = None,
        cache_manager: CacheManager | None = None,
        rate_limiter: RateLimiter | None = None,
        normalizer: MarketDataNormalizer | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self.provider = provider or NSEMarketDataProvider(settings=self.settings)
        self.cache_manager = cache_manager
        self.rate_limiter = rate_limiter
        self.normalizer = normalizer or NSEMarketDataNormalizer()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._cache_keys = CacheKeyBuilder(
            prefix=self.settings.cache_key_prefix,
            schema_version=self.settings.schema_version,
        )
        self._symbol_registry: dict[str, str] = {}
        self._coalescing_guard = threading.Lock()
        self._coalescing_locks: dict[str, threading.Lock] = {}

    def get_nifty50(self) -> ResponseEnvelope[IndexSnapshot]:
        return self._execute(OperationName.GET_NIFTY50, {})

    def get_index(self, index_name: str) -> ResponseEnvelope[IndexSnapshot]:
        normalized_name = normalize_index_name(
            _require_text_arg(index_name, field_name="index_name")
        )
        if normalized_name not in self.settings.supported_index_names:
            raise UnsupportedIndexError(index_name, self.settings.supported_index_names)
        return self._execute(OperationName.GET_INDEX, {"index_name": normalized_name})

    def get_stock(self, symbol: str) -> ResponseEnvelope[StockQuote]:
        return self._execute(OperationName.GET_STOCK, {"symbol": _normalize_symbol(symbol)})

    def get_bulk_stocks(self, symbols: list[str]) -> ResponseEnvelope[BulkStockQuoteResult]:
        requested_symbols = _normalize_symbols(symbols)
        result = BulkStockQuoteResult(requested_symbols=requested_symbols)
        if not requested_symbols:
            return self._envelope(OperationName.GET_BULK_STOCKS, result)

        cached = self._cache_lookup(
            OperationName.GET_BULK_STOCKS,
            {"symbols": requested_symbols},
        )
        if cached.found and cached.is_fresh:
            cached_payload = _coerce_cached_payload_or_none(
                OperationName.GET_BULK_STOCKS,
                cached.payload,
            )
            if cached_payload is not _INVALID_CACHED_PAYLOAD:
                return self._envelope(
                    OperationName.GET_BULK_STOCKS,
                    cached_payload,
                    fetched_at=cached.metadata.fetched_at
                    if cached.metadata is not None
                    else self._now(),
                    cache_hit=True,
                )
        stale_candidate = cached if cached.found and cached.is_stale else None

        try:
            quotes = self._registry_quotes(requested_symbols)
            for symbol in requested_symbols:
                quote = quotes.get(symbol)
                if quote is None:
                    try:
                        quote = self._fetch_stock_for_bulk(symbol)
                    except _BULK_SYMBOL_FAILURES:
                        quote = None
                if quote is None:
                    result.unresolved_symbols.append(symbol)
                    result.items.append(BulkStockQuoteItem(symbol=symbol, success=False))
                    continue
                result.resolved_symbols.append(symbol)
                result.items.append(BulkStockQuoteItem(symbol=symbol, success=True, quote=quote))
        except _STALE_FALLBACK_ERRORS as exc:
            if stale_candidate is not None and stale_candidate.stale_servable:
                stale_payload = _coerce_cached_payload_or_none(
                    OperationName.GET_BULK_STOCKS,
                    stale_candidate.payload,
                )
                if stale_payload is _INVALID_CACHED_PAYLOAD:
                    raise
                logger.warning(
                    "Serving stale cache for %s after bulk live fetch failed: %s",
                    OperationName.GET_BULK_STOCKS.value,
                    exc,
                )
                return self._envelope(
                    OperationName.GET_BULK_STOCKS,
                    stale_payload,
                    fetched_at=stale_candidate.metadata.fetched_at
                    if stale_candidate.metadata is not None
                    else self._now(),
                    cache_hit=True,
                    stale=True,
                    warnings=_warnings_for_payload(
                        OperationName.GET_BULK_STOCKS, result, stale=True
                    ),
                    extra_degraded_reasons=_stale_degraded_reasons(exc),
                )
            raise

        fetched_at = self._now()
        self._cache_set(
            OperationName.GET_BULK_STOCKS,
            {"symbols": requested_symbols},
            result,
            fetched_at=fetched_at,
        )
        return self._envelope(
            OperationName.GET_BULK_STOCKS,
            result,
            fetched_at=fetched_at,
        )

    def get_option_chain(
        self,
        symbol: str,
        expiry: str | date | None = None,
    ) -> ResponseEnvelope[OptionChainSnapshot]:
        params: dict[str, Any] = {"symbol": _normalize_symbol(symbol)}
        normalized_expiry = _normalize_expiry(expiry)
        if normalized_expiry is not None:
            params["expiry"] = normalized_expiry
        return self._execute(OperationName.GET_OPTION_CHAIN, params)

    def get_option_chain_expiries(self, symbol: str) -> ResponseEnvelope[list[date]]:
        return self._execute(
            OperationName.GET_OPTION_CHAIN_EXPIRIES,
            {"symbol": _normalize_symbol(symbol)},
        )

    def get_futures_data(self, symbol: str) -> ResponseEnvelope[FuturesSnapshot]:
        return self._execute(OperationName.GET_FUTURES_DATA, {"symbol": _normalize_symbol(symbol)})

    def get_delivery_data(self, symbol: str) -> ResponseEnvelope[DeliverySnapshot]:
        return self._execute(OperationName.GET_DELIVERY_DATA, {"symbol": _normalize_symbol(symbol)})

    def get_market_depth(self, symbol: str) -> ResponseEnvelope[MarketDepthSnapshot | None]:
        return self._execute(OperationName.GET_MARKET_DEPTH, {"symbol": _normalize_symbol(symbol)})

    def get_sector_data(self) -> ResponseEnvelope[list[SectorSnapshot]]:
        return self._execute(OperationName.GET_SECTOR_DATA, {})

    def close(self) -> None:
        self.provider.close()

    def __enter__(self) -> MarketService:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        del exc_type, exc, tb
        self.close()

    def _execute(self, operation: OperationName, params: dict[str, Any]) -> Any:
        if not self.provider.supports(operation):
            raise DataUnavailableError(
                f"{operation.value} is not supported by the configured provider."
            )

        loaded = self._load_cached_operation(operation, params)
        data = loaded.data
        if isinstance(data, IndexSnapshot):
            self._remember_index(data)
        return self._envelope(
            operation,
            data,
            fetched_at=loaded.fetched_at,
            cache_hit=loaded.cache_hit,
            stale=loaded.stale,
            warnings=_warnings_for_payload(operation, data, stale=loaded.stale),
            extra_degraded_reasons=_stale_degraded_reasons(loaded.stale_error),
        )

    def _registry_quotes(self, symbols: list[str]) -> dict[str, StockQuote]:
        quotes: dict[str, StockQuote] = {}
        grouped: dict[str, list[str]] = {}
        for symbol in symbols:
            index_name = self._symbol_registry.get(symbol)
            if index_name is not None:
                grouped.setdefault(index_name, []).append(symbol)

        for index_name, group_symbols in grouped.items():
            snapshot = self._load_index_for_bulk(index_name)
            constituents = {quote.symbol.upper(): quote for quote in snapshot.constituents}
            for symbol in group_symbols:
                quote = constituents.get(symbol)
                if quote is not None:
                    quotes[symbol] = quote
        return quotes

    def _load_index_for_bulk(self, index_name: str) -> IndexSnapshot:
        snapshot = self._load_cached_operation(
            OperationName.GET_INDEX,
            {"index_name": index_name},
            limiter_operation=OperationName.GET_BULK_STOCKS,
        ).data
        self._remember_index(snapshot)
        return snapshot

    def _fetch_stock_for_bulk(self, symbol: str) -> StockQuote | None:
        return self._load_cached_operation(OperationName.GET_STOCK, {"symbol": symbol}).data

    def _remember_index(self, snapshot: IndexSnapshot) -> None:
        for quote in snapshot.constituents:
            self._symbol_registry[quote.symbol.upper()] = snapshot.index_name

    def _cache_get(self, operation: OperationName, params: dict[str, Any]) -> Any | None:
        if self.cache_manager is None:
            return None
        try:
            return self.cache_manager.get(self._cache_key(operation, params))
        except CacheError as exc:
            logger.warning("Ignoring cache read failure for %s: %s", operation.value, exc)
            return None

    def _cache_set(
        self,
        operation: OperationName,
        params: dict[str, Any],
        value: Any,
        *,
        fetched_at: datetime | None = None,
    ) -> None:
        if self.cache_manager is None:
            return
        self.cache_manager.set(
            self._cache_key(operation, params),
            build_cache_record(
                payload=_prepare_cache_value(operation, value),
                provider=self.provider.provider_name,
                schema_version=self.settings.schema_version,
                fresh_ttl_seconds=_cache_ttl_seconds(self.settings, operation),
                stale_ttl_seconds=_cache_stale_window_seconds(self.settings, operation),
                fetched_at=fetched_at or self._now(),
            ),
            ttl_seconds=_cache_stale_window_seconds(self.settings, operation),
        )

    def _cache_key(self, operation: OperationName, params: dict[str, Any]) -> str:
        return self._cache_keys.build(operation, params)

    def _cache_lookup(self, operation: OperationName, params: dict[str, Any]) -> CacheLookup:
        return inspect_cache_value(
            self._cache_get(operation, params),
            now=self._now(),
            degraded_stale_window_seconds=self.settings.degraded_stale_window_seconds,
        )

    def _load_cached_operation(
        self,
        operation: OperationName,
        params: dict[str, Any],
        *,
        limiter_operation: OperationName | None = None,
    ) -> _LoadedPayload:
        cached = self._cache_lookup(operation, params)
        if cached.found and cached.is_fresh:
            cached_payload = _coerce_cached_payload_or_none(operation, cached.payload)
            if cached_payload is _INVALID_CACHED_PAYLOAD:
                cached = CacheLookup(found=False)
            else:
                return _LoadedPayload(
                    data=cached_payload,
                    fetched_at=cached.metadata.fetched_at
                    if cached.metadata is not None
                    else self._now(),
                    cache_hit=True,
                )

        stale_candidate = cached if cached.found and cached.is_stale else None
        if stale_candidate is not None:
            stale_payload = _coerce_cached_payload_or_none(operation, stale_candidate.payload)
            if stale_payload is _INVALID_CACHED_PAYLOAD:
                stale_candidate = None
            else:
                stale_candidate = CacheLookup(
                    found=True,
                    payload=stale_payload,
                    metadata=stale_candidate.metadata,
                    is_stale=True,
                    stale_servable=stale_candidate.stale_servable,
                )

        if self.cache_manager is not None:
            coalescing_lock = self._coalescing_lock(self._cache_key(operation, params))
            with coalescing_lock:
                refreshed = self._cache_lookup(operation, params)
                if refreshed.found and refreshed.is_fresh:
                    refreshed_payload = _coerce_cached_payload_or_none(
                        operation,
                        refreshed.payload,
                    )
                    if refreshed_payload is not _INVALID_CACHED_PAYLOAD:
                        return _LoadedPayload(
                            data=refreshed_payload,
                            fetched_at=refreshed.metadata.fetched_at
                            if refreshed.metadata is not None
                            else self._now(),
                            cache_hit=True,
                        )

                refreshed_stale_candidate = (
                    refreshed if refreshed.found and refreshed.is_stale else None
                )
                if refreshed_stale_candidate is not None:
                    refreshed_stale_payload = _coerce_cached_payload_or_none(
                        operation,
                        refreshed_stale_candidate.payload,
                    )
                    if refreshed_stale_payload is _INVALID_CACHED_PAYLOAD:
                        refreshed_stale_candidate = stale_candidate
                    else:
                        refreshed_stale_candidate = CacheLookup(
                            found=True,
                            payload=refreshed_stale_payload,
                            metadata=refreshed_stale_candidate.metadata,
                            is_stale=True,
                            stale_servable=refreshed_stale_candidate.stale_servable,
                        )
                else:
                    refreshed_stale_candidate = stale_candidate

                return self._fetch_live_operation(
                    operation,
                    params,
                    limiter_operation=limiter_operation,
                    stale_candidate=refreshed_stale_candidate,
                )

        return self._fetch_live_operation(
            operation,
            params,
            limiter_operation=limiter_operation,
            stale_candidate=stale_candidate,
        )

    def _fetch_live_operation(
        self,
        operation: OperationName,
        params: dict[str, Any],
        *,
        limiter_operation: OperationName | None,
        stale_candidate: CacheLookup | None,
    ) -> _LoadedPayload:
        if self.rate_limiter is not None:
            self.rate_limiter.acquire(limiter_operation or operation)

        try:
            raw_payload = self.provider.fetch_raw(operation, params)
            data = self.normalizer.normalize(operation, raw_payload)
        except _STALE_FALLBACK_ERRORS as exc:
            if stale_candidate is not None and stale_candidate.stale_servable:
                logger.warning(
                    "Serving stale cache for %s after live fetch failed: %s",
                    operation.value,
                    exc,
                )
                return _LoadedPayload(
                    data=stale_candidate.payload,
                    fetched_at=stale_candidate.metadata.fetched_at
                    if stale_candidate.metadata is not None
                    else self._now(),
                    cache_hit=True,
                    stale=True,
                    stale_error=exc,
                )
            raise

        fetched_at = self._now()
        self._cache_set(operation, params, data, fetched_at=fetched_at)
        return _LoadedPayload(data=data, fetched_at=fetched_at)

    def _envelope(
        self,
        operation: OperationName,
        data: Any,
        *,
        fetched_at: datetime | None = None,
        cache_hit: bool = False,
        stale: bool = False,
        warnings: list[WarningInfo] | None = None,
        extra_degraded_reasons: list[str] | None = None,
    ) -> Any:
        del operation
        degraded, degraded_reason = self._degraded_state(extra_reasons=extra_degraded_reasons)
        return ResponseEnvelope(
            provider=self.provider.provider_name,
            request_id=str(uuid4()),
            fetched_at=fetched_at or self._now(),
            stale=stale,
            cache_hit=cache_hit,
            degraded=degraded,
            degraded_reason=degraded_reason,
            warnings=warnings or [],
            data=data,
        )

    def _degraded_state(self, *, extra_reasons: list[str] | None = None) -> tuple[bool, str | None]:
        degraded_reasons = list(extra_reasons or [])
        for component in (self.cache_manager, self.rate_limiter):
            state = getattr(component, "degraded_state", None)
            if getattr(state, "active", False):
                reason = getattr(state, "reason", None)
                degraded_reasons.append(reason or "degraded backend")
        deduped = list(dict.fromkeys(reason for reason in degraded_reasons if reason))
        return bool(deduped), "; ".join(deduped) or None

    def _now(self) -> datetime:
        return self._clock()

    def _coalescing_lock(self, cache_key: str) -> threading.Lock:
        with self._coalescing_guard:
            lock = self._coalescing_locks.get(cache_key)
            if lock is None:
                lock = threading.Lock()
                self._coalescing_locks[cache_key] = lock
            return lock


def create_market_service(
    *,
    settings: Settings | None = None,
    provider: MarketDataProvider | None = None,
    cache_manager: CacheManager | None = None,
    rate_limiter: RateLimiter | None = None,
    normalizer: MarketDataNormalizer | None = None,
    clock: Callable[[], datetime] | None = None,
) -> MarketService:
    return MarketService(
        settings=settings if settings is not None else load_settings(),
        provider=provider,
        cache_manager=cache_manager,
        rate_limiter=rate_limiter,
        normalizer=normalizer,
        clock=clock,
    )


def create_cached_market_service(
    *,
    settings: Settings | None = None,
    provider: MarketDataProvider | None = None,
    cache_manager: CacheManager | None = None,
    rate_limiter: RateLimiter | None = None,
    normalizer: MarketDataNormalizer | None = None,
    clock: Callable[[], datetime] | None = None,
    requests_per_second: float | None = None,
) -> MarketService:
    resolved_settings = settings if settings is not None else load_settings()
    return MarketService(
        settings=resolved_settings,
        provider=provider,
        cache_manager=cache_manager or MemoryCacheManager(),
        rate_limiter=rate_limiter
        or MemoryRateLimiter(
            requests_per_second=requests_per_second or resolved_settings.global_rate_limit_rps
        ),
        normalizer=normalizer,
        clock=clock,
    )


def create_production_market_service(
    *,
    settings: Settings | None = None,
    provider: MarketDataProvider | None = None,
    cache_manager: CacheManager | None = None,
    rate_limiter: RateLimiter | None = None,
    normalizer: MarketDataNormalizer | None = None,
    clock: Callable[[], datetime] | None = None,
) -> MarketService:
    resolved_settings = settings if settings is not None else load_settings()
    return MarketService(
        settings=resolved_settings,
        provider=provider,
        cache_manager=cache_manager or RedisCacheManager(settings=resolved_settings),
        rate_limiter=rate_limiter or RedisRateLimiter(settings=resolved_settings),
        normalizer=normalizer,
        clock=clock,
    )


def _coerce_cached_payload(operation: OperationName, value: Any) -> Any:
    if operation in {OperationName.GET_NIFTY50, OperationName.GET_INDEX}:
        return value if isinstance(value, IndexSnapshot) else IndexSnapshot.model_validate(value)
    if operation == OperationName.GET_STOCK:
        return value if isinstance(value, StockQuote) else StockQuote.model_validate(value)
    if operation == OperationName.GET_BULK_STOCKS:
        return (
            value
            if isinstance(value, BulkStockQuoteResult)
            else BulkStockQuoteResult.model_validate(value)
        )
    if operation == OperationName.GET_SECTOR_DATA:
        return [
            item if isinstance(item, SectorSnapshot) else SectorSnapshot.model_validate(item)
            for item in value
        ]
    if operation == OperationName.GET_OPTION_CHAIN:
        return (
            value
            if isinstance(value, OptionChainSnapshot)
            else OptionChainSnapshot.model_validate(value)
        )
    if operation == OperationName.GET_OPTION_CHAIN_EXPIRIES:
        return [_coerce_date(item) for item in value]
    if operation == OperationName.GET_FUTURES_DATA:
        return (
            value if isinstance(value, FuturesSnapshot) else FuturesSnapshot.model_validate(value)
        )
    if operation == OperationName.GET_DELIVERY_DATA:
        return (
            value if isinstance(value, DeliverySnapshot) else DeliverySnapshot.model_validate(value)
        )
    if operation == OperationName.GET_MARKET_DEPTH:
        if value == _OPTIONAL_NONE_CACHE_SENTINEL:
            return None
        return (
            value
            if isinstance(value, MarketDepthSnapshot)
            else MarketDepthSnapshot.model_validate(value)
        )
    return value


def _coerce_cached_payload_or_none(operation: OperationName, value: Any) -> Any | None:
    try:
        return _coerce_cached_payload(operation, value)
    except (TypeError, ValueError, ValidationError) as exc:
        logger.warning(
            "Ignoring invalid cached payload for %s: %s",
            operation.value,
            exc,
        )
        return _INVALID_CACHED_PAYLOAD


def _prepare_cache_value(operation: OperationName, value: Any) -> Any:
    if operation == OperationName.GET_MARKET_DEPTH and value is None:
        return dict(_OPTIONAL_NONE_CACHE_SENTINEL)
    return value


def _cache_ttl_seconds(settings: Settings, operation: OperationName) -> int:
    if operation in {OperationName.GET_NIFTY50, OperationName.GET_INDEX}:
        return settings.index_cache_ttl_seconds
    if operation == OperationName.GET_STOCK:
        return settings.stock_cache_ttl_seconds
    if operation == OperationName.GET_BULK_STOCKS:
        return settings.bulk_stocks_cache_ttl_seconds
    if operation == OperationName.GET_OPTION_CHAIN:
        return settings.option_chain_cache_ttl_seconds
    if operation == OperationName.GET_OPTION_CHAIN_EXPIRIES:
        return settings.option_chain_expiries_cache_ttl_seconds
    if operation == OperationName.GET_FUTURES_DATA:
        return settings.futures_cache_ttl_seconds
    if operation == OperationName.GET_DELIVERY_DATA:
        return settings.delivery_cache_ttl_seconds
    if operation == OperationName.GET_MARKET_DEPTH:
        return settings.market_depth_cache_ttl_seconds
    if operation == OperationName.GET_SECTOR_DATA:
        return settings.sector_cache_ttl_seconds
    return settings.cache_ttl_seconds


def _cache_stale_window_seconds(settings: Settings, operation: OperationName) -> int:
    fresh_ttl = _cache_ttl_seconds(settings, operation)
    minimum_stale_window = fresh_ttl + settings.degraded_stale_window_seconds
    return max(settings.stale_window_seconds, minimum_stale_window)


def _warnings_for_payload(
    operation: OperationName, data: Any, *, stale: bool = False
) -> list[WarningInfo]:
    warnings: list[WarningInfo] = []
    if stale:
        warnings.append(
            WarningInfo(
                code="STALE_CACHE_SERVED",
                message="Served stale cached data after the live fetch failed.",
                field=operation.value,
            )
        )
    if operation == OperationName.GET_MARKET_DEPTH and data is None:
        warnings.append(
            WarningInfo(
                code="MARKET_DEPTH_UNAVAILABLE",
                message="Market depth is not available for this symbol.",
                field="market_depth",
            )
        )
    if operation == OperationName.GET_FUTURES_DATA and isinstance(data, FuturesSnapshot):
        if not data.contracts:
            warnings.append(
                WarningInfo(
                    code="FUTURES_DATA_UNAVAILABLE",
                    message="Futures contracts are not available for this symbol.",
                    field="contracts",
                )
            )
    if operation == OperationName.GET_OPTION_CHAIN and isinstance(data, OptionChainSnapshot):
        if not data.entries:
            warnings.append(
                WarningInfo(
                    code="OPTION_CHAIN_UNAVAILABLE",
                    message="Option-chain entries are not available for this symbol.",
                    field="entries",
                )
            )
    return warnings


def _normalize_symbols(symbols: Any) -> list[str]:
    if not isinstance(symbols, list):
        raise TypeError("symbols must be a list of strings.")
    normalized: list[str] = []
    seen: set[str] = set()
    for symbol in symbols:
        normalized_symbol = _normalize_symbol(symbol)
        if normalized_symbol and normalized_symbol not in seen:
            normalized.append(normalized_symbol)
            seen.add(normalized_symbol)
    return normalized


def _normalize_symbol(symbol: Any) -> str:
    normalized = " ".join(_require_text_arg(symbol, field_name="symbol").strip().upper().split())
    if not normalized:
        raise ValueError("symbol must not be empty.")
    return normalized


def _normalize_expiry(expiry: str | date | None) -> str | None:
    if expiry is None:
        return None
    return _coerce_date(expiry).isoformat()


def _coerce_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise TypeError("expiry must be a string, date, or None.")

    text = value.strip()
    if not text:
        raise ValueError("expiry must not be empty.")

    for candidate in (text, text.title(), text.upper()):
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ValueError("expiry must use YYYY-MM-DD, DD-Mon-YYYY, or DD-MM-YYYY format.") from exc


def _require_text_arg(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    return value


_BULK_SYMBOL_FAILURES = (
    DataUnavailableError,
    NormalizationError,
    ProviderRequestError,
)

_STALE_FALLBACK_ERRORS = (
    DataUnavailableError,
    NormalizationError,
    ProviderRequestError,
)

_OPTIONAL_NONE_CACHE_SENTINEL = {"__nsefetch_cached_none__": True}
_INVALID_CACHED_PAYLOAD = object()


def _stale_degraded_reasons(exc: Exception | None) -> list[str] | None:
    if exc is None:
        return None
    return [f"served stale cache after provider failure: {exc}"]
