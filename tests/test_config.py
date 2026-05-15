import pytest
from pydantic import ValidationError

from nsefetch.config import Settings, load_settings
from nsefetch.exceptions import ConfigurationError


def test_settings_load_with_defaults() -> None:
    settings = Settings()

    assert settings.app_name == "nsefetch"
    assert settings.sync_transport_backend == "curl_cffi"
    assert settings.async_transport_backend == "curl_cffi"
    assert settings.browser_impersonate == "chrome"
    assert settings.max_retries == 3
    assert settings.cache_ttl_seconds == 10
    assert settings.stock_cache_ttl_seconds == 15
    assert settings.option_chain_cache_ttl_seconds == 60
    assert settings.option_chain_expiries_cache_ttl_seconds == 21600
    assert settings.delivery_cache_ttl_seconds == 900
    assert settings.global_rate_limit_rps == 0.8
    assert "User-Agent" in settings.default_headers


def test_supported_indices_are_normalized_and_deduplicated() -> None:
    settings = Settings(
        supported_index_names=(" nifty 50 ", "NIFTY BANK", "nifty 50", "nifty bank")
    )

    assert settings.supported_index_names == ("NIFTY 50", "NIFTY BANK")
    assert settings.is_supported_index("nifty 50")


def test_supported_indices_parse_comma_separated_strings() -> None:
    settings = Settings(supported_index_names="NIFTY 50, nifty bank, ,NIFTY 50")

    assert settings.supported_index_names == ("NIFTY 50", "NIFTY BANK")


def test_supported_indices_parse_json_list_strings() -> None:
    settings = Settings(supported_index_names='["NIFTY 50", "nifty bank"]')

    assert settings.supported_index_names == ("NIFTY 50", "NIFTY BANK")


def test_supported_indices_parse_comma_separated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NSEFETCH_SUPPORTED_INDEX_NAMES", "NIFTY 50,NIFTY BANK")

    settings = Settings()

    assert settings.supported_index_names == ("NIFTY 50", "NIFTY BANK")


def test_transport_settings_parse_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NSEFETCH_SYNC_TRANSPORT_BACKEND", "httpx")
    monkeypatch.setenv("NSEFETCH_ASYNC_TRANSPORT_BACKEND", "curl_cffi")
    monkeypatch.setenv("NSEFETCH_BROWSER_IMPERSONATE", "chrome124")

    settings = Settings()

    assert settings.sync_transport_backend == "httpx"
    assert settings.async_transport_backend == "curl_cffi"
    assert settings.browser_impersonate == "chrome124"


def test_live_probe_settings_default_to_safe_disabled_values() -> None:
    settings = Settings()

    assert settings.live_probe_enabled is False
    assert settings.live_probe_stock_symbol == "RELIANCE"
    assert settings.live_probe_index_name == "NIFTY 50"


def test_live_probe_settings_normalize_env_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NSEFETCH_LIVE_PROBE_ENABLED", "true")
    monkeypatch.setenv("NSEFETCH_LIVE_PROBE_STOCK_SYMBOL", " reliance ")
    monkeypatch.setenv("NSEFETCH_LIVE_PROBE_INDEX_NAME", " nifty bank ")

    settings = Settings()

    assert settings.live_probe_enabled is True
    assert settings.live_probe_stock_symbol == "RELIANCE"
    assert settings.live_probe_index_name == "NIFTY BANK"


def test_runtime_cache_and_limit_settings_parse_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NSEFETCH_STOCK_CACHE_TTL_SECONDS", "20")
    monkeypatch.setenv("NSEFETCH_OPTION_CHAIN_CACHE_TTL_SECONDS", "75")
    monkeypatch.setenv("NSEFETCH_OPTION_CHAIN_EXPIRIES_CACHE_TTL_SECONDS", "3600")
    monkeypatch.setenv("NSEFETCH_GLOBAL_RATE_LIMIT_RPS", "0.5")

    settings = Settings()

    assert settings.stock_cache_ttl_seconds == 20
    assert settings.option_chain_cache_ttl_seconds == 75
    assert settings.option_chain_expiries_cache_ttl_seconds == 3600
    assert settings.global_rate_limit_rps == 0.5


def test_invalid_settings_raise_validation_error() -> None:
    with pytest.raises(ValidationError):
        Settings(max_retries=-1)


def test_load_settings_wraps_validation_error() -> None:
    with pytest.raises(ConfigurationError):
        load_settings(retry_backoff_base_ms=1_000, retry_backoff_cap_ms=250)
