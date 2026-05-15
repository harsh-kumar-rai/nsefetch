from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .exceptions import ConfigurationError

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9",
    "Connection": "keep-alive",
    "Referer": "https://www.nseindia.com/",
}

DEFAULT_SUPPORTED_INDEX_NAMES: tuple[str, ...] = (
    "NIFTY 50",
    "NIFTY BANK",
    "NIFTY AUTO",
    "NIFTY FMCG",
    "NIFTY FINANCIAL SERVICES",
    "NIFTY IT",
    "NIFTY METAL",
    "NIFTY PHARMA",
    "NIFTY PSU BANK",
    "NIFTY REALTY",
)


def normalize_index_name(value: str) -> str:
    return " ".join(value.strip().upper().split())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NSEFETCH_",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "nsefetch"
    app_environment: str = "development"
    nse_base_url: str = "https://www.nseindia.com"
    nse_homepage_url: str = "https://www.nseindia.com/"
    sync_transport_backend: Literal["curl_cffi", "httpx"] = "curl_cffi"
    async_transport_backend: Literal["curl_cffi", "httpx"] = "curl_cffi"
    browser_impersonate: str = "chrome"
    request_timeout_seconds: float = Field(default=10.0, gt=0)
    connect_timeout_seconds: float = Field(default=5.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_backoff_base_ms: int = Field(default=250, gt=0)
    retry_backoff_cap_ms: int = Field(default=2_000, gt=0)
    cache_ttl_seconds: int = Field(default=10, gt=0)
    index_cache_ttl_seconds: int = Field(default=10, gt=0)
    stock_cache_ttl_seconds: int = Field(default=15, gt=0)
    bulk_stocks_cache_ttl_seconds: int = Field(default=15, gt=0)
    option_chain_cache_ttl_seconds: int = Field(default=60, gt=0)
    option_chain_expiries_cache_ttl_seconds: int = Field(default=21_600, gt=0)
    futures_cache_ttl_seconds: int = Field(default=60, gt=0)
    delivery_cache_ttl_seconds: int = Field(default=900, gt=0)
    market_depth_cache_ttl_seconds: int = Field(default=30, gt=0)
    sector_cache_ttl_seconds: int = Field(default=120, gt=0)
    stale_window_seconds: int = Field(default=300, gt=0)
    degraded_stale_window_seconds: int = Field(default=30, gt=0)
    circuit_breaker_failure_threshold: int = Field(default=5, gt=0)
    circuit_breaker_block_threshold: int = Field(default=3, gt=0)
    circuit_breaker_window_seconds: int = Field(default=60, gt=0)
    circuit_breaker_cooldown_seconds: int = Field(default=30, gt=0)
    redis_cache_url: str = "redis://localhost:6379/0"
    redis_limiter_url: str = "redis://localhost:6379/1"
    global_rate_limit_rps: float = Field(default=0.8, gt=0)
    live_probe_enabled: bool = False
    live_probe_stock_symbol: str = "RELIANCE"
    live_probe_index_name: str = "NIFTY 50"
    cache_key_prefix: str = "nsefetch:cache"
    rate_limiter_key_prefix: str = "nsefetch:rate"
    schema_version: str = "v1"
    default_headers: dict[str, str] = Field(default_factory=lambda: DEFAULT_HEADERS.copy())
    supported_index_names: Annotated[tuple[str, ...], NoDecode] = Field(
        default_factory=lambda: DEFAULT_SUPPORTED_INDEX_NAMES
    )

    @field_validator("default_headers")
    @classmethod
    def validate_default_headers(cls, value: dict[str, str]) -> dict[str, str]:
        required = {"User-Agent", "Accept", "Accept-Language", "Referer"}
        missing = {key for key in required if not value.get(key)}
        if missing:
            raise ValueError(
                f"default_headers is missing required entries: {', '.join(sorted(missing))}"
            )
        return value

    @field_validator("live_probe_stock_symbol")
    @classmethod
    def normalize_live_probe_stock_symbol(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise ValueError("live_probe_stock_symbol must not be empty")
        return normalized

    @field_validator("live_probe_index_name")
    @classmethod
    def normalize_live_probe_index_name(cls, value: str) -> str:
        normalized = normalize_index_name(value)
        if not normalized:
            raise ValueError("live_probe_index_name must not be empty")
        return normalized

    @field_validator("supported_index_names", mode="before")
    @classmethod
    def normalize_supported_index_names(cls, value: Iterable[str] | str) -> tuple[str, ...]:
        if isinstance(value, str):
            items = cls._parse_index_string(value)
        else:
            items = tuple(value)

        normalized: list[str] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, str):
                raise ValueError("supported_index_names must contain only strings")
            normalized_item = normalize_index_name(item)
            if normalized_item and normalized_item not in seen:
                normalized.append(normalized_item)
                seen.add(normalized_item)

        if not normalized:
            raise ValueError("supported_index_names must include at least one index")
        return tuple(normalized)

    @staticmethod
    def _parse_index_string(value: str) -> tuple[str, ...]:
        stripped = value.strip()
        if not stripped:
            return ()

        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if not isinstance(parsed, list):
                raise ValueError("supported_index_names JSON input must be a list")
            return tuple(parsed)

        return tuple(part.strip() for part in stripped.split(",") if part.strip())

    @model_validator(mode="after")
    def validate_consistency(self) -> Settings:
        if self.retry_backoff_cap_ms < self.retry_backoff_base_ms:
            raise ValueError("retry_backoff_cap_ms must be >= retry_backoff_base_ms")
        if self.stale_window_seconds < self.cache_ttl_seconds:
            raise ValueError("stale_window_seconds must be >= cache_ttl_seconds")
        return self

    def is_supported_index(self, index_name: str) -> bool:
        return normalize_index_name(index_name) in self.supported_index_names


def load_settings(**overrides: Any) -> Settings:
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        raise ConfigurationError("Invalid nsefetch configuration.") from exc
