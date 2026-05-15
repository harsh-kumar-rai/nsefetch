# Phase 0 VPS Viability Gate

Phase 0 is a narrow go or no-go check for the current transport from the exact VPS or VM you plan to keep running. It is intentionally smaller than Phase 1: no transport rewrite, no service refactor, and no production hardening.

## What the probe checks

The probe uses the existing `NSEHttpClient` and performs three steps:

1. bootstrap the NSE homepage session and confirm cookies were received
2. hit `/api/equity-stockIndices` for one configured index
3. hit `/api/quote-equity` for one configured stock symbol

If all three pass from the target VPS, you have a Phase 0 signal that the current long-lived process can at least talk to NSE from that machine and egress path.

## Safety gate

Live probing is disabled by default. You must explicitly enable it:

```powershell
$env:NSEFETCH_LIVE_PROBE_ENABLED="1"
```

Linux shells:

```bash
export NSEFETCH_LIVE_PROBE_ENABLED=1
```

Optional probe target overrides:

```bash
export NSEFETCH_LIVE_PROBE_INDEX_NAME="NIFTY 50"
export NSEFETCH_LIVE_PROBE_STOCK_SYMBOL="RELIANCE"
```

## Run on the VPS

From the repo root:

```bash
python -m pip install -e .[dev]
python -m nsefetch.live_probe
```

The command prints a JSON report and exits with:

- `0` when bootstrap plus both API probes succeed
- `1` when the gate is disabled or a probe step fails
- `2` when configuration is invalid

## Read the result

Successful output should show:

- `ok: true`
- a successful `bootstrap` step
- successful `index_probe` and `stock_probe` steps

Failed output will include the first error type and message, for example `SessionInitializationError` or `ProviderBlockedError`.

## Important limits

- This is still the current `httpx` transport path, so a pass does not remove the need for Phase 1 transport replacement.
- A fail from the VPS is still useful because it confirms the current egress IP or TLS fingerprint is not viable enough to proceed unchanged.
- Run it from the actual always-on host you intend to keep alive, not from a local laptop, so the result reflects the real egress path.
