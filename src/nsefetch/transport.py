from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any, Protocol

import httpx

from .config import Settings
from .exceptions import ConfigurationError


class ResponseLike(Protocol):
    status_code: int
    headers: Mapping[str, str]
    text: str

    def json(self) -> Any:
        raise NotImplementedError


class SyncTransport(Protocol):
    cookies: Any

    def get(self, url: str, **kwargs: Any) -> ResponseLike:
        raise NotImplementedError

    def request(self, method: str, url: str, **kwargs: Any) -> ResponseLike:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class AsyncTransport(Protocol):
    cookies: Any

    async def get(self, url: str, **kwargs: Any) -> ResponseLike:
        raise NotImplementedError

    async def request(self, method: str, url: str, **kwargs: Any) -> ResponseLike:
        raise NotImplementedError

    async def aclose(self) -> None:
        raise NotImplementedError


class _SyncTransportAdapter:
    def __init__(self, client: Any) -> None:
        self._client = client

    @property
    def cookies(self) -> Any:
        return self._client.cookies

    def get(self, url: str, **kwargs: Any) -> ResponseLike:
        return self._client.get(url, **kwargs)

    def request(self, method: str, url: str, **kwargs: Any) -> ResponseLike:
        return self._client.request(method, url, **kwargs)

    def close(self) -> None:
        self._client.close()


class _AsyncTransportAdapter:
    def __init__(self, client: Any, *, close_method_name: str) -> None:
        self._client = client
        self._close_method_name = close_method_name

    @property
    def cookies(self) -> Any:
        return self._client.cookies

    async def get(self, url: str, **kwargs: Any) -> ResponseLike:
        return await self._client.get(url, **kwargs)

    async def request(self, method: str, url: str, **kwargs: Any) -> ResponseLike:
        return await self._client.request(method, url, **kwargs)

    async def aclose(self) -> None:
        close_method = getattr(self._client, self._close_method_name)
        result = close_method()
        if inspect.isawaitable(result):
            await result


def build_sync_transport(settings: Settings) -> SyncTransport:
    if settings.sync_transport_backend == "httpx":
        return _SyncTransportAdapter(
            httpx.Client(
                headers=settings.default_headers,
                timeout=_httpx_timeout(settings),
                follow_redirects=True,
            )
        )

    session_class = _load_curl_cffi_sync_session()
    return _SyncTransportAdapter(
        session_class(
            headers=settings.default_headers,
            timeout=settings.request_timeout_seconds,
            impersonate=settings.browser_impersonate,
        )
    )


def build_async_transport(settings: Settings) -> AsyncTransport:
    if settings.async_transport_backend == "httpx":
        return _AsyncTransportAdapter(
            httpx.AsyncClient(
                headers=settings.default_headers,
                timeout=_httpx_timeout(settings),
                follow_redirects=True,
            ),
            close_method_name="aclose",
        )

    session_class = _load_curl_cffi_async_session()
    return _AsyncTransportAdapter(
        session_class(
            headers=settings.default_headers,
            timeout=settings.request_timeout_seconds,
            impersonate=settings.browser_impersonate,
        ),
        close_method_name="close",
    )


def wrap_sync_transport(client: Any) -> SyncTransport:
    if all(hasattr(client, attribute) for attribute in ("get", "request", "close", "cookies")):
        return _SyncTransportAdapter(client)
    raise TypeError("Injected sync transport must expose get(), request(), close(), and cookies.")


def wrap_async_transport(client: Any) -> AsyncTransport:
    if all(hasattr(client, attribute) for attribute in ("get", "request", "aclose", "cookies")):
        return _AsyncTransportAdapter(client, close_method_name="aclose")
    if all(hasattr(client, attribute) for attribute in ("get", "request", "close", "cookies")):
        return _AsyncTransportAdapter(client, close_method_name="close")
    raise TypeError(
        "Injected async transport must expose get(), request(), cookies, and either aclose() or close()."
    )


def is_transport_error(exc: Exception) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True

    request_exception = _load_curl_cffi_request_exception()
    return request_exception is not None and isinstance(exc, request_exception)


def _httpx_timeout(settings: Settings) -> httpx.Timeout:
    return httpx.Timeout(
        timeout=settings.request_timeout_seconds,
        connect=settings.connect_timeout_seconds,
    )


def _load_curl_cffi_sync_session() -> type[Any]:
    try:
        from curl_cffi.requests import Session
    except ImportError as exc:
        raise ConfigurationError(
            "curl_cffi is required for the configured sync transport backend."
        ) from exc
    return Session


def _load_curl_cffi_async_session() -> type[Any]:
    try:
        from curl_cffi.requests import AsyncSession
    except ImportError as exc:
        raise ConfigurationError(
            "curl_cffi is required for the configured async transport backend."
        ) from exc
    return AsyncSession


def _load_curl_cffi_request_exception() -> type[Exception] | None:
    try:
        from curl_cffi.requests.exceptions import RequestException
    except ImportError:
        return None
    return RequestException
