import httpx
import pytest

import nsefetch.client as client_module
from nsefetch.client import AsyncNSEHttpClient, NSEHttpClient, RetryPolicy
from nsefetch.config import Settings
from nsefetch.exceptions import CircuitBreakerOpenError, ProviderBlockedError, ProviderRequestError


def _settings(*, max_retries: int = 3) -> Settings:
    return Settings(
        nse_base_url="https://www.nseindia.com",
        nse_homepage_url="https://www.nseindia.com/",
        max_retries=max_retries,
    )


def test_sync_client_bootstraps_before_api_request() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(settings=_settings(), client=http_client, sleeper=lambda _: None)

    assert client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert seen == ["https://www.nseindia.com/", "https://www.nseindia.com/api/test"]


def test_sync_client_resolves_relative_urls_for_backend_requests() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(settings=_settings(), client=http_client, sleeper=lambda _: None)

    assert client.request_json("GET", "/api/test") == {"ok": True}
    assert seen == ["https://www.nseindia.com/", "https://www.nseindia.com/api/test"]


def test_sync_client_retries_transient_failures_three_times() -> None:
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(500, json={"error": "temporary"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(
        settings=_settings(),
        client=http_client,
        retry_policy=RetryPolicy(max_attempts=3, backoff_base_ms=1, backoff_cap_ms=1),
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderRequestError):
        client.request_json("GET", "https://www.nseindia.com/api/test")

    assert api_calls == 3


def test_sync_client_zero_retries_still_makes_initial_attempt() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(
        settings=_settings(max_retries=0),
        client=http_client,
        sleeper=lambda _: None,
    )

    assert client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert seen == ["https://www.nseindia.com/", "https://www.nseindia.com/api/test"]


def test_sync_client_one_retry_allows_two_api_attempts() -> None:
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        if api_calls == 1:
            return httpx.Response(500, json={"error": "temporary"})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(
        settings=_settings(max_retries=1),
        client=http_client,
        sleeper=lambda _: None,
    )

    assert client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert api_calls == 2


@pytest.mark.parametrize("status_code", [401, 403])
def test_sync_client_raises_blocked_on_auth_status_final_attempt(status_code: int) -> None:
    api_calls = 0
    bootstrap_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls, bootstrap_calls
        if request.url.path == "/":
            bootstrap_calls += 1
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(status_code, json={"blocked": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(
        settings=_settings(max_retries=0),
        client=http_client,
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderBlockedError):
        client.request_json("GET", "https://www.nseindia.com/api/test")

    assert bootstrap_calls == 1
    assert api_calls == 1


@pytest.mark.parametrize("bootstrap_failure", ["timeout", 429, 500])
def test_sync_client_retries_bootstrap_transient_failures(bootstrap_failure: object) -> None:
    bootstrap_calls = 0
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bootstrap_calls, api_calls
        if request.url.path == "/":
            bootstrap_calls += 1
            if bootstrap_calls == 1:
                if bootstrap_failure == "timeout":
                    raise httpx.ConnectTimeout("bootstrap timed out", request=request)
                return httpx.Response(int(bootstrap_failure), json={"error": "temporary"})
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(
        settings=_settings(max_retries=1),
        client=http_client,
        sleeper=lambda _: None,
    )

    assert client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert bootstrap_calls == 2
    assert api_calls == 1


def test_sync_client_rebootstraps_once_on_forbidden() -> None:
    api_calls = 0
    bootstrap_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls, bootstrap_calls
        if request.url.path == "/":
            bootstrap_calls += 1
            return httpx.Response(200, headers={"set-cookie": f"nse={bootstrap_calls}; Path=/"})
        api_calls += 1
        if api_calls == 1:
            return httpx.Response(403, json={"blocked": True})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(settings=_settings(), client=http_client, sleeper=lambda _: None)

    assert client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert bootstrap_calls == 2
    assert api_calls == 2


def test_sync_client_detects_antibot_html() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        return httpx.Response(
            200, text="<html>blocked</html>", headers={"content-type": "text/html"}
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(settings=_settings(), client=http_client, sleeper=lambda _: None)

    with pytest.raises(ProviderBlockedError):
        client.request_json("GET", "https://www.nseindia.com/api/test")


def test_sync_client_circuit_breaker_blocks_calls_after_failures() -> None:
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(500, json={"error": "temporary"})

    settings = Settings(
        max_retries=0,
        circuit_breaker_failure_threshold=1,
        circuit_breaker_block_threshold=1,
        circuit_breaker_cooldown_seconds=60,
    )
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = NSEHttpClient(settings=settings, client=http_client, sleeper=lambda _: None)

    with pytest.raises(ProviderRequestError):
        client.request_json("GET", "/api/test")
    with pytest.raises(CircuitBreakerOpenError):
        client.request_json("GET", "/api/test")

    assert api_calls == 1


def test_sync_client_default_construction_uses_transport_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Settings] = []

    class FakeTransport:
        def __init__(self) -> None:
            self.cookies = {"nse": "1"}
            self.closed = False
            self.calls: list[tuple[str, str]] = []

        def get(self, url: str, **kwargs: object) -> httpx.Response:
            del kwargs
            self.calls.append(("GET", url))
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})

        def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
            del kwargs
            self.calls.append((method, url))
            return httpx.Response(200, json={"ok": True})

        def close(self) -> None:
            self.closed = True

    fake_transport = FakeTransport()

    def factory(settings: Settings) -> FakeTransport:
        created.append(settings)
        return fake_transport

    monkeypatch.setattr(client_module, "build_sync_transport", factory)
    settings = _settings()
    client = NSEHttpClient(settings=settings, sleeper=lambda _: None)

    assert client.request_json("GET", "/api/test") == {"ok": True}
    client.close()

    assert created == [settings]
    assert fake_transport.calls == [
        ("GET", "https://www.nseindia.com/"),
        ("GET", "https://www.nseindia.com/api/test"),
    ]
    assert fake_transport.closed is True


@pytest.mark.asyncio
async def test_async_client_bootstraps_before_api_request() -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncNSEHttpClient(
        settings=_settings(),
        client=http_client,
        sleeper=lambda _: None,
    )

    assert await client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert seen == ["https://www.nseindia.com/", "https://www.nseindia.com/api/test"]
    await client.aclose()


@pytest.mark.asyncio
async def test_async_client_zero_retries_still_makes_initial_attempt() -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncNSEHttpClient(
        settings=_settings(max_retries=0),
        client=http_client,
        sleeper=lambda _: None,
    )

    assert await client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert seen == ["https://www.nseindia.com/", "https://www.nseindia.com/api/test"]
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("bootstrap_failure", ["timeout", 429, 500])
async def test_async_client_retries_bootstrap_transient_failures(
    bootstrap_failure: object,
) -> None:
    bootstrap_calls = 0
    api_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bootstrap_calls, api_calls
        if request.url.path == "/":
            bootstrap_calls += 1
            if bootstrap_calls == 1:
                if bootstrap_failure == "timeout":
                    raise httpx.ConnectTimeout("bootstrap timed out", request=request)
                return httpx.Response(int(bootstrap_failure), json={"error": "temporary"})
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncNSEHttpClient(
        settings=_settings(max_retries=1),
        client=http_client,
        sleeper=lambda _: None,
    )

    assert await client.request_json("GET", "https://www.nseindia.com/api/test") == {"ok": True}
    assert bootstrap_calls == 2
    assert api_calls == 1
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403])
async def test_async_client_raises_blocked_on_auth_status_final_attempt(
    status_code: int,
) -> None:
    api_calls = 0
    bootstrap_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls, bootstrap_calls
        if request.url.path == "/":
            bootstrap_calls += 1
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(status_code, json={"blocked": True})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncNSEHttpClient(
        settings=_settings(max_retries=0),
        client=http_client,
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderBlockedError):
        await client.request_json("GET", "https://www.nseindia.com/api/test")

    assert bootstrap_calls == 1
    assert api_calls == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_async_client_circuit_breaker_blocks_calls_after_failures() -> None:
    api_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_calls
        if request.url.path == "/":
            return httpx.Response(200, headers={"set-cookie": "nse=1; Path=/"})
        api_calls += 1
        return httpx.Response(500, json={"error": "temporary"})

    settings = Settings(
        max_retries=0,
        circuit_breaker_failure_threshold=1,
        circuit_breaker_block_threshold=1,
        circuit_breaker_cooldown_seconds=60,
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncNSEHttpClient(settings=settings, client=http_client, sleeper=lambda _: None)

    with pytest.raises(ProviderRequestError):
        await client.request_json("GET", "/api/test")
    with pytest.raises(CircuitBreakerOpenError):
        await client.request_json("GET", "/api/test")

    assert api_calls == 1
    await client.aclose()
