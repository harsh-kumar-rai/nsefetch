# Phase 6 Cache-First Runtime

Phase 6 keeps `nsefetch` as an NSE-only Python library while adding safer runtime helpers for repeated polling and dashboard backends.

## Decision record

- NSE remains the only authoritative data source.
- BSE, Yahoo Finance, and other fallback sources are not used for NSE-priced fields.
- `MarketService()` and `AsyncMarketService()` remain standalone direct-fetch constructors.
- Cache and rate limiting are available through explicit factories or injected components.

## Runtime helpers

Use direct mode for one-off scripts:

```python
from nsefetch import MarketService

service = MarketService()
quote = service.get_stock("RELIANCE")
service.close()
```

Use cached mode for local repeated polling:

```python
from nsefetch import create_cached_market_service

service = create_cached_market_service()
quote = service.get_stock("RELIANCE")
```

Use production mode when a shared Redis cache is available:

```python
from nsefetch import create_production_market_service

service = create_production_market_service()
snapshot = service.get_nifty50()
```

Async equivalents are available through `create_async_cached_market_service()` and `create_async_production_market_service()`.

## Cache TTL policy

Default fresh TTLs:

| Operation | TTL |
| --- | ---: |
| `get_nifty50`, `get_index` | 10 seconds |
| `get_stock`, `get_bulk_stocks` | 15 seconds |
| `get_option_chain` | 60 seconds |
| `get_option_chain_expiries` | 21600 seconds |
| `get_futures_data` | 60 seconds |
| `get_delivery_data` | 900 seconds |
| `get_market_depth` | 30 seconds |
| `get_sector_data` | 120 seconds |

The stale storage window is automatically extended to at least `fresh_ttl + degraded_stale_window_seconds`, while preserving the global stale window when it is longer.

## Rate-limit policy

The default configured limiter rate is `0.8` requests per second. Direct constructors do not automatically enable a limiter; cached and production factories do.

The HTTP clients also include a circuit breaker. When repeated provider failures or block responses occur, the breaker opens and calls fail fast with `CircuitBreakerOpenError` until the cooldown window allows a half-open recovery probe.

The production pattern for dashboards should be:

```text
background worker -> NSE -> cache
dashboard/API -> cache-backed service calls
```

The library should not let each frontend user trigger fresh NSE requests independently.

## Request coalescing

Cached services coalesce duplicate in-flight requests inside a single process. When concurrent callers request the same operation and parameters, one live NSE request is allowed to populate the cache and the waiting callers reuse the fresh cached result.

This reduces unnecessary bursts without changing public response envelopes.

## Validation before dashboard use

Before using the library in a dashboard backend, run:

```bash
NSEFETCH_LIVE_PROBE_ENABLED=1 python -m nsefetch.live_probe --all
```

The service probe verifies normalized public methods, while the raw transport probe verifies session bootstrap and core endpoint reachability.
