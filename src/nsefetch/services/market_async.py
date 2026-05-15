from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from ..cache import (
    AsyncCacheManager,
    AsyncMemoryCacheManager,
    AsyncRedisCacheManager,
    CacheKeyBuilder,
    CacheLookup,
    build_cache_record,
    inspect_cache_value,
)
from ..config import Settings, load_settings, normalize_index_name
from ..exceptions import CacheError, DataUnavailableError, UnsupportedIndexError
from ..fetcher import NSEMarketDataProvider
from ..normalizer import MarketDataNormalizer, NSEMarketDataNormalizer
from ..providers.base import MarketDataProvider
from ..rate_limiter import AsyncMemoryRateLimiter, AsyncRateLimiter, AsyncRedisRateLimiter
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
from .market import (
    _BULK_SYMBOL_FAILURES,
    _INVALID_CACHED_PAYLOAD,
    _STALE_FALLBACK_ERRORS,
    _cache_stale_window_seconds,
    _cache_ttl_seconds,
    _coerce_cached_payload_or_none,
    _LoadedPayload,
    _normalize_expiry,
    _normalize_symbol,
    _normalize_symbols,
    _prepare_cache_value,
    _require_text_arg,
    _stale_degraded_reasons,
    _warnings_for_payload,
)

logger = logging.getLogger(__name__)


class AsyncMarketService:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        provider: MarketDataProvider | None = None,
        cache_manager: AsyncCacheManager | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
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
        self._coalescing_guard = asyncio.Lock()
        self._coalescing_locks: dict[str, asyncio.Lock] = {}

    async def get_nifty50(self) -> ResponseEnvelope[IndexSnapshot]:
        return await self._execute(OperationName.GET_NIFTY50, {})

    async def get_index(self, index_name: str) -> ResponseEnvelope[IndexSnapshot]:
        normalized_name = normalize_index_name(
            _require_text_arg(index_name, field_name="index_name")
        )
        if normalized_name not in self.settings.supported_index_names:
            raise UnsupportedIndexError(index_name, self.settings.supported_index_names)
        return await self._execute(OperationName.GET_INDEX, {"index_name": normalized_name})

    async def get_stock(self, symbol: str) -> ResponseEnvelope[StockQuote]:
        return await self._execute(OperationName.GET_STOCK, {"symbol": _normalize_symbol(symbol)})

    async def get_bulk_stocks(self, symbols: list[str]) -> ResponseEnvelope[BulkStockQuoteResult]:
        requested_symbols = _normalize_symbols(symbols)
        result = BulkStockQuoteResult(requested_symbols=requested_symbols)
        if not requested_symbols:
            return self._envelope(OperationName.GET_BULK_STOCKS, result)

        cached = await self._cache_lookup(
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
            quotes = await self._registry_quotes(requested_symbols)
            for symbol in requested_symbols:
                quote = quotes.get(symbol)
                if quote is None:
                    try:
                        quote = await self._fetch_stock_for_bulk(symbol)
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
                    "Serving stale cache for %s after bulk async live fetch failed: %s",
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
        await self._cache_set(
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

    async def get_option_chain(
        self,
        symbol: str,
        expiry: str | date | None = None,
    ) -> ResponseEnvelope[OptionChainSnapshot]:
        params: dict[str, Any] = {"symbol": _normalize_symbol(symbol)}
        normalized_expiry = _normalize_expiry(expiry)
        if normalized_expiry is not None:
            params["expiry"] = normalized_expiry
        return await self._execute(
            OperationName.GET_OPTION_CHAIN,
            params,
        )

    async def get_option_chain_expiries(self, symbol: str) -> ResponseEnvelope[list[date]]:
        return await self._execute(
            OperationName.GET_OPTION_CHAIN_EXPIRIES,
            {"symbol": _normalize_symbol(symbol)},
        )

    async def get_futures_data(self, symbol: str) -> ResponseEnvelope[FuturesSnapshot]:
        return await self._execute(
            OperationName.GET_FUTURES_DATA,
            {"symbol": _normalize_symbol(symbol)},
        )

    async def get_delivery_data(self, symbol: str) -> ResponseEnvelope[DeliverySnapshot]:
        return await self._execute(
            OperationName.GET_DELIVERY_DATA,
            {"symbol": _normalize_symbol(symbol)},
        )

    async def get_market_depth(self, symbol: str) -> ResponseEnvelope[MarketDepthSnapshot | None]:
        return await self._execute(
            OperationName.GET_MARKET_DEPTH,
            {"symbol": _normalize_symbol(symbol)},
        )

    async def get_sector_data(self) -> ResponseEnvelope[list[SectorSnapshot]]:
        return await self._execute(OperationName.GET_SECTOR_DATA, {})

    async def aclose(self) -> None:
        await self.provider.aclose()

    async def __aenter__(self) -> AsyncMarketService:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        del exc_type, exc, tb
        await self.aclose()

    async def _execute(self, operation: OperationName, params: dict[str, Any]) -> Any:
        if not self.provider.supports(operation):
            raise DataUnavailableError(
                f"{operation.value} is not supported by the configured provider."
            )

        loaded = await self._load_cached_operation(operation, params)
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

    async def _registry_quotes(self, symbols: list[str]) -> dict[str, StockQuote]:
        quotes: dict[str, StockQuote] = {}
        grouped: dict[str, list[str]] = {}
        for symbol in symbols:
            index_name = self._symbol_registry.get(symbol)
            if index_name is not None:
                grouped.setdefault(index_name, []).append(symbol)

        for index_name, group_symbols in grouped.items():
            snapshot = await self._load_index_for_bulk(index_name)
            constituents = {quote.symbol.upper(): quote for quote in snapshot.constituents}
            for symbol in group_symbols:
                quote = constituents.get(symbol)
                if quote is not None:
                    quotes[symbol] = quote
        return quotes

    async def _load_index_for_bulk(self, index_name: str) -> IndexSnapshot:
        snapshot = (
            await self._load_cached_operation(
                OperationName.GET_INDEX,
                {"index_name": index_name},
                limiter_operation=OperationName.GET_BULK_STOCKS,
            )
        ).data
        self._remember_index(snapshot)
        return snapshot

    async def _fetch_stock_for_bulk(self, symbol: str) -> StockQuote | None:
        return (await self._load_cached_operation(OperationName.GET_STOCK, {"symbol": symbol})).data

    def _remember_index(self, snapshot: IndexSnapshot) -> None:
        for quote in snapshot.constituents:
            self._symbol_registry[quote.symbol.upper()] = snapshot.index_name

    async def _cache_get(self, operation: OperationName, params: dict[str, Any]) -> Any | None:
        if self.cache_manager is None:
            return None
        try:
            return await self.cache_manager.get(self._cache_key(operation, params))
        except CacheError as exc:
            logger.warning("Ignoring async cache read failure for %s: %s", operation.value, exc)
            return None

    async def _cache_set(
        self,
        operation: OperationName,
        params: dict[str, Any],
        value: Any,
        *,
        fetched_at: datetime | None = None,
    ) -> None:
        if self.cache_manager is None:
            return
        await self.cache_manager.set(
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

    async def _cache_lookup(self, operation: OperationName, params: dict[str, Any]) -> CacheLookup:
        return inspect_cache_value(
            await self._cache_get(operation, params),
            now=self._now(),
            degraded_stale_window_seconds=self.settings.degraded_stale_window_seconds,
        )

    async def _load_cached_operation(
        self,
        operation: OperationName,
        params: dict[str, Any],
        *,
        limiter_operation: OperationName | None = None,
    ) -> _LoadedPayload:
        cached = await self._cache_lookup(operation, params)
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
            coalescing_lock = await self._coalescing_lock(self._cache_key(operation, params))
            async with coalescing_lock:
                refreshed = await self._cache_lookup(operation, params)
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

                return await self._fetch_live_operation(
                    operation,
                    params,
                    limiter_operation=limiter_operation,
                    stale_candidate=refreshed_stale_candidate,
                )

        return await self._fetch_live_operation(
            operation,
            params,
            limiter_operation=limiter_operation,
            stale_candidate=stale_candidate,
        )

    async def _fetch_live_operation(
        self,
        operation: OperationName,
        params: dict[str, Any],
        *,
        limiter_operation: OperationName | None,
        stale_candidate: CacheLookup | None,
    ) -> _LoadedPayload:
        if self.rate_limiter is not None:
            await self.rate_limiter.acquire(limiter_operation or operation)

        try:
            raw_payload = await self.provider.fetch_raw_async(operation, params)
            data = self.normalizer.normalize(operation, raw_payload)
        except _STALE_FALLBACK_ERRORS as exc:
            if stale_candidate is not None and stale_candidate.stale_servable:
                logger.warning(
                    "Serving stale cache for %s after live async fetch failed: %s",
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
        await self._cache_set(operation, params, data, fetched_at=fetched_at)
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

    async def _coalescing_lock(self, cache_key: str) -> asyncio.Lock:
        async with self._coalescing_guard:
            lock = self._coalescing_locks.get(cache_key)
            if lock is None:
                lock = asyncio.Lock()
                self._coalescing_locks[cache_key] = lock
            return lock


def create_async_market_service(
    *,
    settings: Settings | None = None,
    provider: MarketDataProvider | None = None,
    cache_manager: AsyncCacheManager | None = None,
    rate_limiter: AsyncRateLimiter | None = None,
    normalizer: MarketDataNormalizer | None = None,
    clock: Callable[[], datetime] | None = None,
) -> AsyncMarketService:
    return AsyncMarketService(
        settings=settings if settings is not None else load_settings(),
        provider=provider,
        cache_manager=cache_manager,
        rate_limiter=rate_limiter,
        normalizer=normalizer,
        clock=clock,
    )


def create_async_cached_market_service(
    *,
    settings: Settings | None = None,
    provider: MarketDataProvider | None = None,
    cache_manager: AsyncCacheManager | None = None,
    rate_limiter: AsyncRateLimiter | None = None,
    normalizer: MarketDataNormalizer | None = None,
    clock: Callable[[], datetime] | None = None,
    requests_per_second: float | None = None,
) -> AsyncMarketService:
    resolved_settings = settings if settings is not None else load_settings()
    return AsyncMarketService(
        settings=resolved_settings,
        provider=provider,
        cache_manager=cache_manager or AsyncMemoryCacheManager(),
        rate_limiter=rate_limiter
        or AsyncMemoryRateLimiter(
            requests_per_second=requests_per_second or resolved_settings.global_rate_limit_rps
        ),
        normalizer=normalizer,
        clock=clock,
    )


def create_async_production_market_service(
    *,
    settings: Settings | None = None,
    provider: MarketDataProvider | None = None,
    cache_manager: AsyncCacheManager | None = None,
    rate_limiter: AsyncRateLimiter | None = None,
    normalizer: MarketDataNormalizer | None = None,
    clock: Callable[[], datetime] | None = None,
) -> AsyncMarketService:
    resolved_settings = settings if settings is not None else load_settings()
    return AsyncMarketService(
        settings=resolved_settings,
        provider=provider,
        cache_manager=cache_manager or AsyncRedisCacheManager(settings=resolved_settings),
        rate_limiter=rate_limiter or AsyncRedisRateLimiter(settings=resolved_settings),
        normalizer=normalizer,
        clock=clock,
    )
