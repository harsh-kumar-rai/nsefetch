from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ValidationError

from .config import Settings, load_settings
from .exceptions import CacheError
from .schemas import CacheMetadata, CacheRecord, DegradedBackend, DegradedModeState, OperationName

logger = logging.getLogger(__name__)


class CacheManager(ABC):
    @abstractmethod
    def get(self, key: str) -> Any | None:
        raise NotImplementedError

    @abstractmethod
    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        raise NotImplementedError


class AsyncCacheManager(ABC):
    @abstractmethod
    async def get(self, key: str) -> Any | None:
        raise NotImplementedError

    @abstractmethod
    async def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class CacheLookup:
    found: bool
    payload: Any | None = None
    metadata: CacheMetadata | None = None
    is_fresh: bool = False
    is_stale: bool = False
    stale_servable: bool = False


def build_cache_record(
    *,
    payload: Any,
    provider: str,
    schema_version: str,
    fresh_ttl_seconds: int,
    stale_ttl_seconds: int,
    fetched_at: datetime | None = None,
) -> CacheRecord:
    fetched = fetched_at or datetime.now(UTC)
    return CacheRecord(
        metadata=CacheMetadata(
            provider=provider,
            fetched_at=fetched,
            fresh_until=fetched + timedelta(seconds=fresh_ttl_seconds),
            stale_until=fetched + timedelta(seconds=stale_ttl_seconds),
            schema_version=schema_version,
        ),
        payload=_wrap_cache_payload(payload),
    )


def inspect_cache_value(
    value: Any,
    *,
    now: datetime,
    degraded_stale_window_seconds: int,
) -> CacheLookup:
    if value is None:
        return CacheLookup(found=False)

    record = _coerce_cache_record(value)
    if record is None:
        if _looks_like_cache_record(value):
            return CacheLookup(found=False)
        return CacheLookup(found=True, payload=value, is_fresh=True)

    if now <= record.metadata.fresh_until:
        return CacheLookup(
            found=True,
            payload=_unwrap_cache_payload(record.payload),
            metadata=record.metadata,
            is_fresh=True,
        )

    if now > record.metadata.stale_until:
        return CacheLookup(found=False)

    degraded_until = min(
        record.metadata.stale_until,
        record.metadata.fresh_until + timedelta(seconds=degraded_stale_window_seconds),
    )
    return CacheLookup(
        found=True,
        payload=_unwrap_cache_payload(record.payload),
        metadata=record.metadata,
        is_stale=True,
        stale_servable=now <= degraded_until,
    )


@dataclass(frozen=True)
class CacheKeyBuilder:
    prefix: str = "nsefetch:cache"
    schema_version: str = "v1"

    def build(self, operation: OperationName, params: Mapping[str, Any]) -> str:
        normalized = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return f"{self.prefix}:{self.schema_version}:{operation.value}:{digest}"


class MemoryCacheManager(CacheManager):
    def __init__(self, *, clock: Any = time.time) -> None:
        self._clock = clock
        self._values: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        item = self._values.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at <= self._clock():
            self._values.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        self._values[key] = (self._clock() + ttl_seconds, value)


class AsyncMemoryCacheManager(AsyncCacheManager):
    def __init__(self, *, clock: Any = time.time) -> None:
        self._clock = clock
        self._values: dict[str, tuple[float, Any]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Any | None:
        async with self._lock:
            item = self._values.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at <= self._clock():
                self._values.pop(key, None)
                return None
            return value

    async def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        async with self._lock:
            self._values[key] = (self._clock() + ttl_seconds, value)


class RedisCacheManager(CacheManager):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        redis_client: Any | None = None,
        fallback: MemoryCacheManager | None = None,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self._redis_client = redis_client or self._build_client()
        self._fallback = fallback or MemoryCacheManager()
        self.degraded_state = DegradedModeState()

    def get(self, key: str) -> Any | None:
        try:
            raw_value = self._redis_client.get(key)
            self.degraded_state = DegradedModeState()
        except _redis_unavailable_errors() as exc:
            self._mark_degraded(exc)
            return self._fallback.get(key)

        if raw_value is None:
            return None
        try:
            return json.loads(raw_value)
        except json.JSONDecodeError as exc:
            self._evict_corrupt_key(key)
            raise CacheError(f"Corrupt Redis cache value for key '{key}'.") from exc

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        serialized = self._serialize(value)
        try:
            self._redis_client.setex(key, ttl_seconds, serialized)
            self.degraded_state = DegradedModeState()
        except _redis_unavailable_errors() as exc:
            self._mark_degraded(exc)
            self._fallback.set(key, value, ttl_seconds)

    def _evict_corrupt_key(self, key: str) -> None:
        try:
            self._redis_client.delete(key)
            logger.warning("Evicted corrupt Redis cache key '%s'.", key)
        except _redis_unavailable_errors() as exc:
            self._mark_degraded(exc)

    def _mark_degraded(self, exc: Exception) -> None:
        logger.warning("Redis cache manager entered degraded mode: %s", exc)
        self.degraded_state = DegradedModeState(
            active=True,
            reason=str(exc),
            backend=DegradedBackend.REDIS_CACHE,
            entered_at=datetime.now(UTC),
        )

    def _build_client(self) -> Any:
        from redis import Redis

        return Redis.from_url(self.settings.redis_cache_url, decode_responses=True)

    @staticmethod
    def _serialize(value: Any) -> str:
        return json.dumps(_to_jsonable(value), separators=(",", ":"))


class AsyncRedisCacheManager(AsyncCacheManager):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        redis_client: Any | None = None,
        fallback: AsyncMemoryCacheManager | None = None,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self._redis_client = redis_client
        self._fallback = fallback or AsyncMemoryCacheManager()
        self.degraded_state = DegradedModeState()

    async def get(self, key: str) -> Any | None:
        if self._redis_client is None:
            self._redis_client = await self._build_client()
        try:
            raw_value = await self._redis_client.get(key)
            self.degraded_state = DegradedModeState()
        except _redis_unavailable_errors() as exc:
            self._mark_degraded(exc)
            return await self._fallback.get(key)

        if raw_value is None:
            return None
        try:
            return json.loads(raw_value)
        except json.JSONDecodeError as exc:
            await self._evict_corrupt_key(key)
            raise CacheError(f"Corrupt Redis cache value for key '{key}'.") from exc

    async def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        if self._redis_client is None:
            self._redis_client = await self._build_client()
        serialized = self._serialize(value)
        try:
            await self._redis_client.setex(key, ttl_seconds, serialized)
            self.degraded_state = DegradedModeState()
        except _redis_unavailable_errors() as exc:
            self._mark_degraded(exc)
            await self._fallback.set(key, value, ttl_seconds)

    async def _evict_corrupt_key(self, key: str) -> None:
        try:
            await self._redis_client.delete(key)
            logger.warning("Evicted corrupt Redis cache key '%s'.", key)
        except _redis_unavailable_errors() as exc:
            self._mark_degraded(exc)

    def _mark_degraded(self, exc: Exception) -> None:
        logger.warning("Async Redis cache manager entered degraded mode: %s", exc)
        self.degraded_state = DegradedModeState(
            active=True,
            reason=str(exc),
            backend=DegradedBackend.REDIS_CACHE,
            entered_at=datetime.now(UTC),
        )

    async def _build_client(self) -> Any:
        from redis.asyncio import Redis

        return Redis.from_url(self.settings.redis_cache_url, decode_responses=True)

    @staticmethod
    def _serialize(value: Any) -> str:
        return json.dumps(_to_jsonable(value), separators=(",", ":"))


def _redis_unavailable_errors() -> tuple[type[Exception], ...]:
    from redis.exceptions import RedisError

    return (RedisError, OSError, TimeoutError)


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_to_jsonable(item) for item in value]
    return value


def _wrap_cache_payload(value: Any) -> dict[str, object]:
    jsonable = _to_jsonable(value)
    if isinstance(jsonable, dict):
        return jsonable
    return {
        _WRAPPED_PAYLOAD_MARKER_KEY: True,
        _WRAPPED_PAYLOAD_VALUE_KEY: jsonable,
    }


def _coerce_cache_record(value: Any) -> CacheRecord | None:
    try:
        record = value if isinstance(value, CacheRecord) else CacheRecord.model_validate(value)
    except ValidationError:
        return None
    return record


def _looks_like_cache_record(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    return bool(
        {"metadata", "payload"} & set(value) or value.get(_WRAPPED_PAYLOAD_MARKER_KEY) is True
    )


def _unwrap_cache_payload(value: dict[str, object]) -> Any:
    if value.get(_WRAPPED_PAYLOAD_MARKER_KEY) is True and _WRAPPED_PAYLOAD_VALUE_KEY in value:
        return value[_WRAPPED_PAYLOAD_VALUE_KEY]
    return value


_WRAPPED_PAYLOAD_MARKER_KEY = "__nsefetch_wrapped_payload__"
_WRAPPED_PAYLOAD_VALUE_KEY = "value"
