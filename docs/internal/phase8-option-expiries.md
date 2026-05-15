# Phase 8 Option Expiry Support

Phase 8 keeps option-chain fetching NSE-only while adding explicit expiry control.

## Public API

- `get_option_chain(symbol, expiry=None)`
- `get_option_chain_expiries(symbol)`

Sync and async services expose the same methods. `expiry` accepts:

- `date`
- `YYYY-MM-DD`
- `DD-Mon-YYYY`
- `DD-MM-YYYY`

## Behavior

`get_option_chain("NIFTY")` preserves the previous behavior and fetches the nearest available expiry.

For later expiries, callers should first discover valid expiries:

```python
expiries = service.get_option_chain_expiries("NIFTY")
later_chain = service.get_option_chain("NIFTY", expiry=expiries.data[1])
```

The provider validates a requested expiry against NSE's `option-chain-contract-info` response before calling `option-chain-v3`. This avoids sending clearly unavailable expiry values to NSE.

## Cache Policy

Option-chain payloads keep the short `60` second TTL because prices, open interest, and volume move quickly.

Expiry lists use `option_chain_expiries_cache_ttl_seconds`, defaulting to `21600` seconds, because expiry metadata changes much more slowly than live option-chain rows.

## Deliberate Non-Goals

The library does not fetch every expiry in one call. Full expiry sweeps should be orchestrated by the caller with a cache-backed service and rate limiter, because each expiry requires a separate NSE option-chain request.

Phase 9 dashboard helpers are skipped for now. The production-facing contract is the library API plus the cache-first runtime factories.
