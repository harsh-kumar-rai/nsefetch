# Known Limitations

`nsefetch` is an NSE-only library that reads public NSE web endpoints. It is suitable for guarded internal tooling and cache-first dashboard backends, but it is not a licensed exchange data feed.

## Source of truth

The library does not silently replace NSE prices with BSE, Yahoo Finance, or other sources. This preserves exchange accuracy, but it also means NSE endpoint availability controls live fetch availability.

## Option chain scope

`get_option_chain("NIFTY")` fetches the nearest available expiry by default. The response includes the expiry date list exposed by NSE, and `get_option_chain_expiries("NIFTY")` returns that list directly as `date` values.

Later expiries are fetched with an explicit request, for example:

```python
expiries = service.get_option_chain_expiries("NIFTY")
service.get_option_chain("NIFTY", expiry="12-May-2026")
service.get_option_chain("NIFTY", expiry="2026-05-12")
```

Fetching every expiry's option chain by default is intentionally avoided because option chains are heavy and would multiply NSE request volume.

## Futures availability

`get_futures_data()` may return a valid response envelope with an empty `contracts` list and a `FUTURES_DATA_UNAVAILABLE` warning. This reflects the current NSE `quote-derivative` response behavior observed during live testing.

Callers should check:

```python
response.warnings
response.data.contracts
```

before treating futures data as available.

## Stock volume

`get_stock().volume` may be `None` because the basic live `quote-equity` endpoint does not expose a reliable full-session traded-volume field in the same shape as index constituent rows.

Volume is available from some NSE payloads, such as index constituent rows and delivery/trade-info payloads, but the library avoids mapping pre-open volume as normal-session stock volume because that would be misleading.

## Public endpoint reliability

Public NSE endpoints can return:

- `403` or `401` responses
- anti-bot HTML pages
- timeouts
- empty or partial payloads
- changed JSON shapes

The runtime includes retries, cache fallback, rate-limit helpers, request coalescing, and a circuit breaker, but no free public endpoint can be made ban-proof.

## Dashboard usage

Do not let each frontend user trigger fresh NSE requests. Use:

```text
background worker -> NSE -> cache
dashboard/API -> cache-backed service calls
```

For repeated polling, prefer `create_cached_market_service()` or `create_production_market_service()` over direct `MarketService()`.
