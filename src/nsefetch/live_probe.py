from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from .client import NSEHttpClient
from .config import Settings, load_settings
from .exceptions import (
    CircuitBreakerOpenError,
    ConfigurationError,
    NSEEngineError,
    ProviderBlockedError,
)
from .services.market import MarketService


class ProbeSessionClient(Protocol):
    session_initialized: bool

    def bootstrap_session(self, *, force: bool = False) -> None:
        raise NotImplementedError

    def request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class ProbeMarketService(Protocol):
    def get_nifty50(self) -> Any:
        raise NotImplementedError

    def get_index(self, index_name: str) -> Any:
        raise NotImplementedError

    def get_stock(self, symbol: str) -> Any:
        raise NotImplementedError

    def get_bulk_stocks(self, symbols: list[str]) -> Any:
        raise NotImplementedError

    def get_option_chain(self, symbol: str, expiry: str | date | None = None) -> Any:
        raise NotImplementedError

    def get_option_chain_expiries(self, symbol: str) -> Any:
        raise NotImplementedError

    def get_futures_data(self, symbol: str) -> Any:
        raise NotImplementedError

    def get_delivery_data(self, symbol: str) -> Any:
        raise NotImplementedError

    def get_market_depth(self, symbol: str) -> Any:
        raise NotImplementedError

    def get_sector_data(self) -> Any:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class ProbeStepResult:
    name: str
    ok: bool
    duration_ms: int
    detail: dict[str, Any] = field(default_factory=dict)
    error_type: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class LiveProbeReport:
    ok: bool
    gate_enabled: bool
    transport: str
    base_url: str
    homepage_url: str
    stock_symbol: str
    index_name: str
    steps: list[ProbeStepResult]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ServiceLiveProbeReport:
    ok: bool
    gate_enabled: bool
    stock_symbol: str
    index_name: str
    option_symbol: str
    secondary_index_name: str
    bulk_symbols: list[str]
    steps: list[ProbeStepResult]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return _jsonable(asdict(self))


@dataclass(frozen=True)
class _ProbeTarget:
    name: str
    url: str
    params: dict[str, str]


@dataclass(frozen=True)
class _ServiceProbeTarget:
    name: str
    operation: Callable[[ProbeMarketService], Any]


_DEFAULT_SERVICE_OPTION_SYMBOL = "NIFTY"
_DEFAULT_SERVICE_SECONDARY_INDEX_NAME = "NIFTY IT"
_DEFAULT_SERVICE_BULK_SYMBOLS = ["RELIANCE", "TCS", "INFY"]


def _default_probe_client_factory(settings: Settings) -> ProbeSessionClient:
    return NSEHttpClient(settings=settings)


def _default_probe_service_factory(settings: Settings) -> ProbeMarketService:
    return MarketService(settings=settings)


def run_live_probe(
    *,
    settings: Settings | None = None,
    client: ProbeSessionClient | None = None,
    client_factory: Callable[[Settings], ProbeSessionClient] = _default_probe_client_factory,
) -> LiveProbeReport:
    resolved_settings = settings if settings is not None else load_settings()
    warnings = [
        "This probe exercises the configured sync transport against live NSE endpoints.",
        "Run the probe from the intended always-on VPS or VM so the result reflects that machine's egress path.",
    ]

    if not resolved_settings.live_probe_enabled:
        return LiveProbeReport(
            ok=False,
            gate_enabled=False,
            transport=_transport_label(resolved_settings),
            base_url=resolved_settings.nse_base_url,
            homepage_url=resolved_settings.nse_homepage_url,
            stock_symbol=resolved_settings.live_probe_stock_symbol,
            index_name=resolved_settings.live_probe_index_name,
            steps=[
                ProbeStepResult(
                    name="gate",
                    ok=False,
                    duration_ms=0,
                    error_type="ConfigurationError",
                    error_message=(
                        "Live probing is disabled. Set NSEFETCH_LIVE_PROBE_ENABLED=1 "
                        "to run the Phase 0 VPS viability gate."
                    ),
                )
            ],
            warnings=warnings,
        )

    owns_client = client is None
    probe_client = client if client is not None else client_factory(resolved_settings)
    steps: list[ProbeStepResult] = []

    try:
        bootstrap_step = _run_bootstrap_step(probe_client)
        steps.append(bootstrap_step)
        if not bootstrap_step.ok:
            return _build_report(resolved_settings, steps, warnings)

        for target in _probe_targets(resolved_settings):
            step = _run_request_step(probe_client, target)
            steps.append(step)
            if not step.ok:
                break

        return _build_report(resolved_settings, steps, warnings)
    finally:
        if owns_client:
            probe_client.close()


def run_service_live_probe(
    *,
    settings: Settings | None = None,
    service: ProbeMarketService | None = None,
    service_factory: Callable[[Settings], ProbeMarketService] = _default_probe_service_factory,
) -> ServiceLiveProbeReport:
    resolved_settings = settings if settings is not None else load_settings()
    warnings = [
        "This probe exercises public MarketService methods against live NSE endpoints.",
        "Futures data may be partial when NSE returns an empty derivative payload.",
        "Run this only when NSEFETCH_LIVE_PROBE_ENABLED=1 is set.",
    ]

    if not resolved_settings.live_probe_enabled:
        return ServiceLiveProbeReport(
            ok=False,
            gate_enabled=False,
            stock_symbol=resolved_settings.live_probe_stock_symbol,
            index_name=resolved_settings.live_probe_index_name,
            option_symbol=_DEFAULT_SERVICE_OPTION_SYMBOL,
            secondary_index_name=_DEFAULT_SERVICE_SECONDARY_INDEX_NAME,
            bulk_symbols=list(_DEFAULT_SERVICE_BULK_SYMBOLS),
            steps=[
                ProbeStepResult(
                    name="gate",
                    ok=False,
                    duration_ms=0,
                    error_type="ConfigurationError",
                    error_message=(
                        "Live probing is disabled. Set NSEFETCH_LIVE_PROBE_ENABLED=1 "
                        "to run the service live probe."
                    ),
                )
            ],
            warnings=warnings,
        )

    owns_service = service is None
    probe_service = service if service is not None else service_factory(resolved_settings)
    steps: list[ProbeStepResult] = []

    try:
        for target in _service_probe_targets(resolved_settings):
            step = _run_service_step(probe_service, target)
            steps.append(step)
            if _should_stop_service_probe(step):
                break
        return _build_service_report(resolved_settings, steps, warnings)
    finally:
        if owns_service:
            probe_service.close()


def main(argv: list[str] | None = None) -> int:
    args = list(argv or [])
    try:
        if "--service" in args:
            report = run_service_live_probe()
        elif "--all" in args:
            transport_report = run_live_probe()
            service_report = run_service_live_probe()
            payload = {
                "ok": transport_report.ok and service_report.ok,
                "transport": transport_report.to_dict(),
                "service": service_report.to_dict(),
            }
            json.dump(payload, sys.stdout, indent=2)
            sys.stdout.write("\n")
            return 0 if payload["ok"] else 1
        else:
            report = run_live_probe()
    except ConfigurationError as exc:
        payload = {
            "ok": False,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
        }
        json.dump(payload, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 2

    json.dump(report.to_dict(), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if report.ok else 1


def _probe_targets(settings: Settings) -> tuple[_ProbeTarget, ...]:
    return (
        _ProbeTarget(
            name="index_probe",
            url="/api/equity-stockIndices",
            params={"index": settings.live_probe_index_name},
        ),
        _ProbeTarget(
            name="stock_probe",
            url="/api/quote-equity",
            params={"symbol": settings.live_probe_stock_symbol},
        ),
    )


def _service_probe_targets(settings: Settings) -> tuple[_ServiceProbeTarget, ...]:
    stock_symbol = settings.live_probe_stock_symbol
    option_symbol = _DEFAULT_SERVICE_OPTION_SYMBOL
    secondary_index_name = _DEFAULT_SERVICE_SECONDARY_INDEX_NAME
    bulk_symbols = list(_DEFAULT_SERVICE_BULK_SYMBOLS)
    return (
        _ServiceProbeTarget("get_nifty50", lambda service: service.get_nifty50()),
        _ServiceProbeTarget("get_index", lambda service: service.get_index(secondary_index_name)),
        _ServiceProbeTarget("get_stock", lambda service: service.get_stock(stock_symbol)),
        _ServiceProbeTarget(
            "get_bulk_stocks", lambda service: service.get_bulk_stocks(bulk_symbols)
        ),
        _ServiceProbeTarget(
            "get_option_chain", lambda service: service.get_option_chain(option_symbol)
        ),
        _ServiceProbeTarget(
            "get_option_chain_expiries",
            lambda service: service.get_option_chain_expiries(option_symbol),
        ),
        _ServiceProbeTarget(
            "get_futures_data", lambda service: service.get_futures_data(option_symbol)
        ),
        _ServiceProbeTarget(
            "get_delivery_data", lambda service: service.get_delivery_data(stock_symbol)
        ),
        _ServiceProbeTarget(
            "get_market_depth", lambda service: service.get_market_depth(stock_symbol)
        ),
        _ServiceProbeTarget("get_sector_data", lambda service: service.get_sector_data()),
    )


def _run_bootstrap_step(client: ProbeSessionClient) -> ProbeStepResult:
    started_at = time.perf_counter()
    try:
        client.bootstrap_session()
        return ProbeStepResult(
            name="bootstrap",
            ok=True,
            duration_ms=_duration_ms(started_at),
            detail={
                "session_initialized": client.session_initialized,
                "cookie_count": _cookie_count(client),
            },
        )
    except NSEEngineError as exc:
        return ProbeStepResult(
            name="bootstrap",
            ok=False,
            duration_ms=_duration_ms(started_at),
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


def _run_request_step(client: ProbeSessionClient, target: _ProbeTarget) -> ProbeStepResult:
    started_at = time.perf_counter()
    try:
        payload = client.request_json("GET", target.url, params=target.params)
        return ProbeStepResult(
            name=target.name,
            ok=True,
            duration_ms=_duration_ms(started_at),
            detail={
                "url": target.url,
                "params": target.params,
                "payload_type": type(payload).__name__,
                "top_level_keys": _top_level_keys(payload),
            },
        )
    except NSEEngineError as exc:
        return ProbeStepResult(
            name=target.name,
            ok=False,
            duration_ms=_duration_ms(started_at),
            detail={
                "url": target.url,
                "params": target.params,
            },
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


def _run_service_step(service: ProbeMarketService, target: _ServiceProbeTarget) -> ProbeStepResult:
    started_at = time.perf_counter()
    try:
        envelope = target.operation(service)
        return ProbeStepResult(
            name=target.name,
            ok=True,
            duration_ms=_duration_ms(started_at),
            detail=_service_step_detail(target.name, envelope),
        )
    except NSEEngineError as exc:
        return ProbeStepResult(
            name=target.name,
            ok=False,
            duration_ms=_duration_ms(started_at),
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


def _build_report(
    settings: Settings,
    steps: list[ProbeStepResult],
    warnings: list[str],
) -> LiveProbeReport:
    return LiveProbeReport(
        ok=all(step.ok for step in steps),
        gate_enabled=settings.live_probe_enabled,
        transport=_transport_label(settings),
        base_url=settings.nse_base_url,
        homepage_url=settings.nse_homepage_url,
        stock_symbol=settings.live_probe_stock_symbol,
        index_name=settings.live_probe_index_name,
        steps=steps,
        warnings=warnings,
    )


def _build_service_report(
    settings: Settings,
    steps: list[ProbeStepResult],
    warnings: list[str],
) -> ServiceLiveProbeReport:
    return ServiceLiveProbeReport(
        ok=all(step.ok for step in steps),
        gate_enabled=settings.live_probe_enabled,
        stock_symbol=settings.live_probe_stock_symbol,
        index_name=settings.live_probe_index_name,
        option_symbol=_DEFAULT_SERVICE_OPTION_SYMBOL,
        secondary_index_name=_DEFAULT_SERVICE_SECONDARY_INDEX_NAME,
        bulk_symbols=list(_DEFAULT_SERVICE_BULK_SYMBOLS),
        steps=steps,
        warnings=warnings,
    )


def _duration_ms(started_at: float) -> int:
    return int((time.perf_counter() - started_at) * 1000)


def _transport_label(settings: Settings) -> str:
    if settings.sync_transport_backend == "curl_cffi":
        return f"curl_cffi:{settings.browser_impersonate}"
    return settings.sync_transport_backend


def _cookie_count(client: ProbeSessionClient) -> int:
    raw_client = getattr(client, "_client", None)
    cookies = getattr(raw_client, "cookies", None)
    if cookies is None:
        return 0
    try:
        return len(cookies)
    except TypeError:
        return 0


def _top_level_keys(payload: Any) -> list[str]:
    if isinstance(payload, dict):
        return list(payload.keys())[:8]
    return []


def _service_step_detail(step_name: str, envelope: Any) -> dict[str, Any]:
    data = getattr(envelope, "data", None)
    detail: dict[str, Any] = {
        "success": getattr(envelope, "success", None),
        "cache_hit": getattr(envelope, "cache_hit", None),
        "stale": getattr(envelope, "stale", None),
        "degraded": getattr(envelope, "degraded", None),
        "warning_codes": _warning_codes(getattr(envelope, "warnings", [])),
    }

    if step_name in {"get_nifty50", "get_index"}:
        detail.update(
            {
                "index_name": getattr(data, "index_name", None),
                "timestamp": getattr(data, "timestamp", None),
                "last_price": getattr(data, "last_price", None),
                "constituents_count": len(getattr(data, "constituents", []) or []),
            }
        )
    elif step_name == "get_stock":
        detail.update(
            {
                "symbol": getattr(data, "symbol", None),
                "company_name": getattr(data, "company_name", None),
                "last_price": getattr(data, "last_price", None),
                "percent_change": getattr(data, "percent_change", None),
                "volume_present": getattr(data, "volume", None) is not None,
                "last_trade_time": getattr(data, "last_trade_time", None),
            }
        )
    elif step_name == "get_bulk_stocks":
        detail.update(
            {
                "requested_count": len(getattr(data, "requested_symbols", []) or []),
                "resolved_count": len(getattr(data, "resolved_symbols", []) or []),
                "unresolved_count": len(getattr(data, "unresolved_symbols", []) or []),
            }
        )
    elif step_name == "get_option_chain":
        expiry_dates = getattr(data, "expiry_dates", []) or []
        detail.update(
            {
                "symbol": getattr(data, "symbol", None),
                "timestamp": getattr(data, "timestamp", None),
                "underlying_price": getattr(data, "underlying_price", None),
                "expiry_count": len(expiry_dates),
                "first_expiry": expiry_dates[0] if expiry_dates else None,
                "entry_count": len(getattr(data, "entries", []) or []),
            }
        )
    elif step_name == "get_option_chain_expiries":
        expiries = data or []
        detail.update(
            {
                "expiry_count": len(expiries),
                "first_expiry": expiries[0] if expiries else None,
                "last_expiry": expiries[-1] if expiries else None,
            }
        )
    elif step_name == "get_futures_data":
        contracts = getattr(data, "contracts", []) or []
        detail.update(
            {
                "symbol": getattr(data, "symbol", None),
                "timestamp": getattr(data, "timestamp", None),
                "contracts_count": len(contracts),
                "partial": len(contracts) == 0
                or "FUTURES_DATA_UNAVAILABLE" in detail["warning_codes"],
            }
        )
    elif step_name == "get_delivery_data":
        detail.update(
            {
                "symbol": getattr(data, "symbol", None),
                "timestamp": getattr(data, "timestamp", None),
                "traded_quantity_present": getattr(data, "traded_quantity", None) is not None,
                "delivery_quantity_present": getattr(data, "delivery_quantity", None) is not None,
                "delivery_percentage_present": getattr(data, "delivery_percentage", None)
                is not None,
            }
        )
    elif step_name == "get_market_depth":
        detail.update(
            {
                "depth_available": data is not None,
                "symbol": getattr(data, "symbol", None) if data is not None else None,
                "bids_count": len(getattr(data, "bids", []) or []) if data is not None else 0,
                "asks_count": len(getattr(data, "asks", []) or []) if data is not None else 0,
            }
        )
    elif step_name == "get_sector_data":
        sectors = data or []
        detail.update(
            {
                "sector_count": len(sectors),
                "first_sector": getattr(sectors[0], "sector_name", None) if sectors else None,
            }
        )

    return _jsonable(detail)


def _warning_codes(warnings: Any) -> list[str]:
    return [str(getattr(warning, "code", warning)) for warning in warnings]


def _should_stop_service_probe(step: ProbeStepResult) -> bool:
    return step.error_type in {
        ProviderBlockedError.__name__,
        CircuitBreakerOpenError.__name__,
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
