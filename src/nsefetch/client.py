from __future__ import annotations

import asyncio
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

from .circuit_breaker import CircuitBreaker
from .config import Settings, load_settings
from .exceptions import (
    CircuitBreakerOpenError,
    ProviderBlockedError,
    ProviderRequestError,
    SessionInitializationError,
)
from .transport import (
    AsyncTransport,
    ResponseLike,
    SyncTransport,
    build_async_transport,
    build_sync_transport,
    is_transport_error,
    wrap_async_transport,
    wrap_sync_transport,
)


class SessionClient(ABC):
    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


class AsyncSessionClient(ABC):
    @abstractmethod
    async def aclose(self) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    backoff_base_ms: int
    backoff_cap_ms: int

    @classmethod
    def from_settings(cls, settings: Settings) -> RetryPolicy:
        return cls(
            max_attempts=settings.max_retries + 1,
            backoff_base_ms=settings.retry_backoff_base_ms,
            backoff_cap_ms=settings.retry_backoff_cap_ms,
        )

    def delay_seconds(self, attempt: int) -> float:
        raw_delay_ms = self.backoff_base_ms * (2 ** max(attempt - 1, 0))
        capped_delay_ms = min(raw_delay_ms, self.backoff_cap_ms)
        return random.uniform(0, capped_delay_ms / 1000)


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or 500 <= status_code <= 599


def _looks_like_block_response(response: ResponseLike) -> bool:
    content_type = response.headers.get("content-type", "").lower()
    return "text/html" in content_type and response.text.lstrip().startswith("<")


class NSEHttpClient(SessionClient):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: Any | None = None,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self.retry_policy = retry_policy or RetryPolicy.from_settings(self.settings)
        self.circuit_breaker = circuit_breaker or CircuitBreaker.from_settings(self.settings)
        self._sleeper = sleeper
        self._owns_client = client is None
        self._client: SyncTransport = (
            build_sync_transport(self.settings) if client is None else wrap_sync_transport(client)
        )
        self.session_initialized = False

    def bootstrap_session(self, *, force: bool = False) -> None:
        if self.session_initialized and not force:
            return

        last_error: Exception | None = None
        for attempt in range(1, self.retry_policy.max_attempts + 1):
            try:
                response = self._client.get(self.settings.nse_homepage_url)
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                last_error = exc
                if attempt == self.retry_policy.max_attempts:
                    break
                self._sleeper(self.retry_policy.delay_seconds(attempt))
                continue

            if _is_retryable_status(response.status_code):
                if attempt == self.retry_policy.max_attempts:
                    raise SessionInitializationError(
                        f"NSE homepage bootstrap failed with HTTP {response.status_code}."
                    )
                self._sleeper(self.retry_policy.delay_seconds(attempt))
                continue

            if response.status_code >= 400:
                raise SessionInitializationError(
                    f"NSE homepage bootstrap failed with HTTP {response.status_code}."
                )
            if len(self._client.cookies) == 0:
                raise SessionInitializationError("NSE homepage did not provide session cookies.")

            self.session_initialized = True
            return

        raise SessionInitializationError("Failed to initialize NSE session.") from last_error

    def request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        self.circuit_breaker.check()
        try:
            result = self._request_json(method, url, **kwargs)
        except ProviderBlockedError as exc:
            self.circuit_breaker.record_block(str(exc))
            raise
        except ProviderRequestError as exc:
            if isinstance(exc, CircuitBreakerOpenError):
                raise
            self.circuit_breaker.record_failure(str(exc))
            raise
        except SessionInitializationError as exc:
            self.circuit_breaker.record_failure(str(exc))
            raise
        self.circuit_breaker.record_success()
        return result

    def _request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        self.bootstrap_session()
        rebootstrap_attempted = False
        last_error: Exception | None = None

        for attempt in range(1, self.retry_policy.max_attempts + 1):
            try:
                response = self._client.request(method, self._absolute_url(url), **kwargs)
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                last_error = exc
                if attempt == self.retry_policy.max_attempts:
                    break
                self._sleeper(self.retry_policy.delay_seconds(attempt))
                continue

            if response.status_code in {401, 403}:
                if not rebootstrap_attempted and attempt < self.retry_policy.max_attempts:
                    rebootstrap_attempted = True
                    self.bootstrap_session(force=True)
                    continue
                raise ProviderBlockedError(f"NSE request blocked with HTTP {response.status_code}.")

            if _looks_like_block_response(response):
                raise ProviderBlockedError("NSE returned an anti-bot HTML response.")

            if _is_retryable_status(response.status_code):
                if attempt == self.retry_policy.max_attempts:
                    raise ProviderRequestError(
                        f"NSE request failed with HTTP {response.status_code}."
                    )
                self._sleeper(self.retry_policy.delay_seconds(attempt))
                continue

            if response.status_code >= 400:
                raise ProviderRequestError(f"NSE request failed with HTTP {response.status_code}.")

            try:
                return response.json()
            except ValueError as exc:
                raise ProviderRequestError("NSE response was not valid JSON.") from exc

        raise ProviderRequestError("NSE request failed after retry attempts.") from last_error

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _absolute_url(self, url: str) -> str:
        if url.startswith("http://") or url.startswith("https://"):
            return url
        return urljoin(f"{self.settings.nse_base_url.rstrip('/')}/", url.lstrip("/"))


class AsyncNSEHttpClient(AsyncSessionClient):
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: Any | None = None,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleeper: Callable[[float], Any] | None = None,
    ) -> None:
        self.settings = settings if settings is not None else load_settings()
        self.retry_policy = retry_policy or RetryPolicy.from_settings(self.settings)
        self.circuit_breaker = circuit_breaker or CircuitBreaker.from_settings(self.settings)
        self._sleeper = sleeper
        self._owns_client = client is None
        self._client: AsyncTransport = (
            build_async_transport(self.settings) if client is None else wrap_async_transport(client)
        )
        self.session_initialized = False

    async def bootstrap_session(self, *, force: bool = False) -> None:
        if self.session_initialized and not force:
            return

        last_error: Exception | None = None
        for attempt in range(1, self.retry_policy.max_attempts + 1):
            try:
                response = await self._client.get(self.settings.nse_homepage_url)
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                last_error = exc
                if attempt == self.retry_policy.max_attempts:
                    break
                await self._sleep(attempt)
                continue

            if _is_retryable_status(response.status_code):
                if attempt == self.retry_policy.max_attempts:
                    raise SessionInitializationError(
                        f"NSE homepage bootstrap failed with HTTP {response.status_code}."
                    )
                await self._sleep(attempt)
                continue

            if response.status_code >= 400:
                raise SessionInitializationError(
                    f"NSE homepage bootstrap failed with HTTP {response.status_code}."
                )
            if len(self._client.cookies) == 0:
                raise SessionInitializationError("NSE homepage did not provide session cookies.")

            self.session_initialized = True
            return

        raise SessionInitializationError("Failed to initialize NSE session.") from last_error

    async def request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        self.circuit_breaker.check()
        try:
            result = await self._request_json(method, url, **kwargs)
        except ProviderBlockedError as exc:
            self.circuit_breaker.record_block(str(exc))
            raise
        except ProviderRequestError as exc:
            if isinstance(exc, CircuitBreakerOpenError):
                raise
            self.circuit_breaker.record_failure(str(exc))
            raise
        except SessionInitializationError as exc:
            self.circuit_breaker.record_failure(str(exc))
            raise
        self.circuit_breaker.record_success()
        return result

    async def _request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        await self.bootstrap_session()
        rebootstrap_attempted = False
        last_error: Exception | None = None

        for attempt in range(1, self.retry_policy.max_attempts + 1):
            try:
                response = await self._client.request(method, self._absolute_url(url), **kwargs)
            except Exception as exc:
                if not is_transport_error(exc):
                    raise
                last_error = exc
                if attempt == self.retry_policy.max_attempts:
                    break
                await self._sleep(attempt)
                continue

            if response.status_code in {401, 403}:
                if not rebootstrap_attempted and attempt < self.retry_policy.max_attempts:
                    rebootstrap_attempted = True
                    await self.bootstrap_session(force=True)
                    continue
                raise ProviderBlockedError(f"NSE request blocked with HTTP {response.status_code}.")

            if _looks_like_block_response(response):
                raise ProviderBlockedError("NSE returned an anti-bot HTML response.")

            if _is_retryable_status(response.status_code):
                if attempt == self.retry_policy.max_attempts:
                    raise ProviderRequestError(
                        f"NSE request failed with HTTP {response.status_code}."
                    )
                await self._sleep(attempt)
                continue

            if response.status_code >= 400:
                raise ProviderRequestError(f"NSE request failed with HTTP {response.status_code}.")

            try:
                return response.json()
            except ValueError as exc:
                raise ProviderRequestError("NSE response was not valid JSON.") from exc

        raise ProviderRequestError("NSE request failed after retry attempts.") from last_error

    async def _sleep(self, attempt: int) -> None:
        delay = self.retry_policy.delay_seconds(attempt)
        if self._sleeper is not None:
            result = self._sleeper(delay)
            if asyncio.iscoroutine(result):
                await result
            return
        await asyncio.sleep(delay)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _absolute_url(self, url: str) -> str:
        if url.startswith("http://") or url.startswith("https://"):
            return url
        return urljoin(f"{self.settings.nse_base_url.rstrip('/')}/", url.lstrip("/"))
