# Runtime Foundations

Phase 5 builds on the original Phase 2 runtime foundations with stale-aware cache records, service-level degraded propagation, and response-level reliability metadata.

## Configuration boundary

`load_settings()` is the only default configuration-loading boundary. Public service constructors and factories use it when no explicit `Settings` object is provided, so invalid environment input is reported as `ConfigurationError`.

`supported_index_names` accepts native Python iterables, JSON list strings, and comma-separated environment-style strings such as `NIFTY 50,NIFTY BANK`.

## HTTP session bootstrap

`NSEHttpClient` and `AsyncNSEHttpClient` now sit on top of a small swappable transport boundary. The sync and async backends are selected through `sync_transport_backend` and `async_transport_backend`, both of which currently default to `curl_cffi` with `browser_impersonate="chrome"`.

Before the first API request the clients hit the NSE homepage and require a cookie-bearing response before marking the session initialized.

`401` and `403` responses trigger one forced re-bootstrap followed by one retry. Transient transport errors, `429`, and `5xx` responses use the configured retry policy.

## Circuit breaker

`NSEHttpClient` and `AsyncNSEHttpClient` now include a client-side circuit breaker. It tracks provider request failures and block-style responses inside a sliding window and moves through:

- `closed`: requests pass normally
- `open`: requests fail fast with `CircuitBreakerOpenError`
- `half_open`: one recovery probe is allowed after cooldown

The breaker records:

- transport/retry exhaustion and invalid JSON as provider failures
- `401`, `403`, and anti-bot HTML responses as provider blocks
- successful JSON responses as recovery success

The default thresholds come from settings:

- `circuit_breaker_failure_threshold=5`
- `circuit_breaker_block_threshold=3`
- `circuit_breaker_window_seconds=60`
- `circuit_breaker_cooldown_seconds=30`

Because `CircuitBreakerOpenError` is a `ProviderRequestError`, services with stale cache can serve stale data while the circuit is open.

## Retry semantics

The retry policy treats `max_retries` as retries after the initial attempt. With the default `max_retries=3`, a request can make up to four total attempts with exponential backoff and full jitter. Blocking-style HTML responses are mapped to `ProviderBlockedError`; repeated transport failures are mapped to `ProviderRequestError`.

## Cache and limiter foundations

Cache keys are deterministic and include operation, normalized params, schema version, and namespace prefix. Cache records now store:

- provider name
- original provider fetch timestamp
- fresh-until timestamp
- stale-until timestamp
- schema version

Redis cache managers fall back to in-memory storage when Redis is unavailable and expose degraded state.

The rate limiter includes memory and Redis-backed sync/async implementations. Redis failures degrade to per-process memory limiting and mark the limiter state as degraded.

The default service constructors remain direct-fetch and standalone. Cache and limiter components are wired by the runtime factories:

- `create_cached_market_service()` uses `MemoryCacheManager` and `MemoryRateLimiter`
- `create_production_market_service()` uses `RedisCacheManager` and `RedisRateLimiter`
- `create_async_cached_market_service()` uses async memory-backed components
- `create_async_production_market_service()` uses async Redis-backed components

Cached services coalesce duplicate in-flight requests inside a process. If two callers ask for the same operation and parameters while the first live fetch is still running, the second caller waits for the first fetch and then reads the fresh cache entry instead of issuing another NSE request.

Fresh cache TTLs are operation-specific:

- index and NIFTY 50 snapshots: `10` seconds
- stock quotes and bulk stock quotes: `15` seconds
- option-chain payloads and futures data: `60` seconds
- option-chain expiry lists: `21600` seconds
- delivery/trade information: `900` seconds
- market depth: `30` seconds
- sector/all-index data: `120` seconds

The storage stale window is automatically extended when needed so a long fresh TTL, such as delivery data, is not evicted before it can be served as fresh data.

## Degraded state

`DegradedModeState` captures whether degraded mode is active, why it happened, which backend caused it, and when the transition occurred. Services now copy cache and limiter degraded context into `ResponseEnvelope.degraded` and `ResponseEnvelope.degraded_reason`.

## Stale fallback semantics

Services use a fresh-cache-first flow:

1. return fresh cached data when available
2. attempt a live fetch when the cached entry is stale
3. if the live fetch fails with a provider/request/normalization-style error, serve stale data only while it is still inside the configured degraded stale window

When stale data is served:

- `ResponseEnvelope.stale` is `True`
- `ResponseEnvelope.cache_hit` is `True`
- `ResponseEnvelope.degraded` is `True`
- `warnings` includes `STALE_CACHE_SERVED`
- `fetched_at` stays pinned to the original provider fetch time rather than the current request time

Malformed or corrupt cache entries are evicted where possible and treated as cache misses so live fetches can continue.

## Live validation

`python -m nsefetch.live_probe` runs the raw transport probe when `NSEFETCH_LIVE_PROBE_ENABLED=1`.

`python -m nsefetch.live_probe --service` runs public `MarketService` methods against live NSE data and summarizes normalized response envelopes.

`python -m nsefetch.live_probe --all` runs both reports in one command.

The service probe currently checks:

- `get_nifty50`
- `get_index("NIFTY IT")`
- `get_stock`
- `get_bulk_stocks`
- `get_option_chain("NIFTY")`
- `get_option_chain_expiries("NIFTY")`
- `get_futures_data("NIFTY")`
- `get_delivery_data`
- `get_market_depth`
- `get_sector_data`

Futures data can be reported as partial when NSE returns no contracts.
