# Phase 5 Reliability

Phase 5 hardens the existing market APIs without adding new endpoint surface area.

## Stale-aware cache records

Services now store cache records with:

- provider
- fetched-at timestamp
- fresh-until timestamp
- stale-until timestamp
- schema version
- normalized payload

Fresh cache hits return immediately and preserve the original provider fetch timestamp in `ResponseEnvelope.fetched_at`.

Fresh TTLs are now operation-specific rather than relying only on the legacy global `cache_ttl_seconds` value. This keeps high-churn data such as stock quotes fresher while allowing slower-moving data such as delivery/trade information to remain fresh longer.

## Stale serving

When a cached record is stale, services attempt a live fetch first. If that live fetch fails with a provider/request/normalization-style error, the stale entry may still be served within the configured degraded stale window.

Stale responses are marked with:

- `stale=True`
- `cache_hit=True`
- `degraded=True`
- `warnings` containing `STALE_CACHE_SERVED`

If the degraded stale window has expired, the live failure is raised instead of serving stale data.

## Degraded propagation and observability

Redis cache and Redis rate-limiter failures continue to degrade to local fallbacks where supported, and their degraded reasons propagate into response envelopes.

The NSE HTTP clients now include a circuit breaker. Repeated provider failures or block responses open the circuit so callers fail fast instead of continuing to hit NSE during a likely block or outage. Services with stale cache can still serve stale data because `CircuitBreakerOpenError` is treated as a provider request failure.

The runtime now also logs:

- Redis cache degraded transitions
- Redis rate-limiter degraded transitions
- corrupt cache entry eviction
- stale-cache fallbacks after live fetch failures

## Lifecycle cleanup

`MarketService` supports `with`.
`AsyncMarketService` supports `async with`.

Both still expose explicit `close()` / `aclose()` passthroughs for callers that prefer direct lifecycle management.

## Runtime factories

Standalone constructors are intentionally unchanged:

- `MarketService()`
- `AsyncMarketService()`

They do direct live fetches unless the caller injects cache or limiter components.

The cache-first runtime helpers are:

- `create_cached_market_service()`
- `create_production_market_service()`
- `create_async_cached_market_service()`
- `create_async_production_market_service()`

Cached helpers are intended for repeated polling, local scripts, and dashboard backends. Production helpers use Redis-backed cache and rate limiting with in-memory degraded fallbacks.
