# Phase 4 Advanced Methods

Phase 4 extends the market services and raw NSE fetcher support to cover:

- `get_option_chain(symbol, expiry=None)`
- `get_option_chain_expiries(symbol)`
- `get_futures_data(symbol)`
- `get_delivery_data(symbol)`
- `get_market_depth(symbol)`

## Service Behavior

Sync and async services expose the same advanced methods and route them through the same cache-first execution path used by the Phase 3 methods. When cache or rate-limiter backends report degraded state, that degraded metadata continues to flow through `ResponseEnvelope[T]`.

`MarketService.close()` and `AsyncMarketService.aclose()` now passthrough to the configured provider so callers can explicitly release owned HTTP clients without reaching into provider internals.

## Fetcher Routing

`NSEMarketDataProvider` now supports mocked raw fetches for the advanced operations:

- option-chain expiries: `/api/option-chain-contract-info`
- option chain: `/api/option-chain-contract-info` to resolve expiries, then `/api/option-chain-v3` with `type`, `symbol`, and `expiry`
- futures data: `/api/quote-derivative`
- delivery data: `/api/quote-equity` with `section=trade_info`
- market depth: `/api/quote-equity`

These routes are covered only by mocked provider/client tests in this repository.

## Normalization Contract

`NSEMarketDataNormalizer` converts NSE-style payloads into:

- `OptionChainSnapshot`
- `list[date]` for option-chain expiries
- `FuturesSnapshot`
- `DeliverySnapshot`
- `MarketDepthSnapshot | None`

Option chain normalization flattens `CE` and `PE` legs into canonical `OptionChainEntry` rows. `get_option_chain()` defaults to the nearest expiry; callers can discover available expiries with `get_option_chain_expiries()` and pass a later expiry explicitly. Futures normalization extracts contract-level trade and best bid/ask data. Delivery normalization accepts a single-row delivery summary payload. Market depth normalization returns `None` when the payload omits buy/sell ladders entirely, and the service adds a `MARKET_DEPTH_UNAVAILABLE` warning to the envelope in that case.

Malformed advanced payloads still raise `NormalizationError`.
