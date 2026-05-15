import pytest

from nsefetch.config import Settings
from nsefetch.exceptions import ConfigurationError
from nsefetch.transport import build_async_transport, build_sync_transport, wrap_async_transport


class FakeCurlSyncSession:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.cookies = {}

    def get(self, url: str, **kwargs: object) -> object:
        raise AssertionError(f"unexpected get call: {url} {kwargs}")

    def request(self, method: str, url: str, **kwargs: object) -> object:
        raise AssertionError(f"unexpected request call: {method} {url} {kwargs}")

    def close(self) -> None:
        return None


class FakeCurlAsyncSession:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.cookies = {}
        self.closed = False

    async def get(self, url: str, **kwargs: object) -> object:
        raise AssertionError(f"unexpected get call: {url} {kwargs}")

    async def request(self, method: str, url: str, **kwargs: object) -> object:
        raise AssertionError(f"unexpected request call: {method} {url} {kwargs}")

    async def close(self) -> None:
        self.closed = True


def test_build_sync_transport_uses_curl_cffi_backend_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "nsefetch.transport._load_curl_cffi_sync_session", lambda: FakeCurlSyncSession
    )
    settings = Settings()

    transport = build_sync_transport(settings)

    assert transport.cookies == {}
    assert transport._client.kwargs["impersonate"] == "chrome"
    assert transport._client.kwargs["timeout"] == settings.request_timeout_seconds


@pytest.mark.asyncio
async def test_wrap_async_transport_supports_close_only_clients() -> None:
    session = FakeCurlAsyncSession()
    transport = wrap_async_transport(session)

    await transport.aclose()

    assert session.closed is True


def test_build_sync_transport_raises_when_curl_cffi_backend_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing() -> type[object]:
        raise ConfigurationError("curl_cffi is required for the configured sync transport backend.")

    monkeypatch.setattr("nsefetch.transport._load_curl_cffi_sync_session", missing)

    with pytest.raises(ConfigurationError):
        build_sync_transport(Settings())


@pytest.mark.asyncio
async def test_build_async_transport_uses_curl_cffi_backend_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "nsefetch.transport._load_curl_cffi_async_session", lambda: FakeCurlAsyncSession
    )
    settings = Settings()

    transport = build_async_transport(settings)

    assert transport.cookies == {}
    assert transport._client.kwargs["impersonate"] == "chrome"
    await transport.aclose()
