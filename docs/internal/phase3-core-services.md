# Phase 3 Core Services

Phase 3 wires the core market service methods to provider, normalization, cache, and rate-limiter foundations. It does not implement Phase 4 derivatives, delivery, or market-depth behavior.

## Implemented Methods

- `get_nifty50()` fetches and normalizes the `NIFTY 50` index snapshot.
- `get_index(index_name)` fetches configured index snapshots only and still rejects unknown index names.
- `get_sector_data()` normalizes sector/index summary rows.
- `get_stock(symbol)` fetches and normalizes a single equity quote.
- `get_bulk_stocks(symbols)` returns ordered quote results with per-symbol success markers.

## Fetcher Foundation

`NSEMarketDataProvider` maps core operations onto NSE HTTP endpoints through `NSEHttpClient` and `AsyncNSEHttpClient`. Tests use mocked clients and providers; the test suite does not perform live NSE network calls.

## Normalization

`NSEMarketDataNormalizer` maps common NSE-style raw payloads into canonical schemas:

- `IndexSnapshot`
- `SectorSnapshot`
- `StockQuote`
- `BulkStockQuoteResult`

The service layer returns `ResponseEnvelope[T]` and never exposes raw provider payloads.

## Caching And Bulk Registry

When a cache manager is provided, services check cache before fetching live data and write normalized results after successful fetches. Redis degraded state is copied into response envelopes when exposed by the Phase 2 cache infrastructure.

Successful index snapshots populate an in-memory symbol-to-index registry. `get_bulk_stocks` uses that registry for non-speculative batching and falls back to single-symbol quote requests for unknown symbols.
