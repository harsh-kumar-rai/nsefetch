import json
from datetime import UTC, date, datetime
from decimal import Decimal

import nsefetch.live_probe as live_probe_module
from nsefetch.config import Settings
from nsefetch.exceptions import ProviderBlockedError
from nsefetch.live_probe import main, run_live_probe, run_service_live_probe
from nsefetch.schemas import (
    BulkStockQuoteItem,
    BulkStockQuoteResult,
    DeliverySnapshot,
    DepthLevel,
    FuturesSnapshot,
    IndexSnapshot,
    MarketDepthSnapshot,
    OptionChainEntry,
    OptionChainSnapshot,
    ResponseEnvelope,
    SectorSnapshot,
    StockQuote,
    WarningInfo,
)


class FakeProbeClient:
    def __init__(
        self,
        *,
        responses: list[dict[str, object]] | None = None,
        bootstrap_error: Exception | None = None,
        request_error: Exception | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.bootstrap_error = bootstrap_error
        self.request_error = request_error
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self.session_initialized = False
        self.closed = False

    def bootstrap_session(self, *, force: bool = False) -> None:
        assert force is False
        if self.bootstrap_error is not None:
            raise self.bootstrap_error
        self.session_initialized = True

    def request_json(self, method: str, url: str, **kwargs: object) -> dict[str, object]:
        self.calls.append((method, url, kwargs))
        if self.request_error is not None:
            raise self.request_error
        return self.responses.pop(0)

    def close(self) -> None:
        self.closed = True


class DefaultPathProbeClient(FakeProbeClient):
    instances: list["DefaultPathProbeClient"] = []

    def __init__(self, *, settings: Settings | None = None) -> None:
        super().__init__(
            responses=[
                {"data": [], "timestamp": "2026-04-29T00:00:00Z"},
                {"info": {"symbol": "RELIANCE"}, "priceInfo": {"lastPrice": 1}},
            ]
        )
        self.settings = settings
        self.instances.append(self)


class FakeMarketService:
    def __init__(self, *, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.calls: list[str] = []
        self.closed = False

    def get_nifty50(self) -> ResponseEnvelope[IndexSnapshot]:
        return self._call(
            "get_nifty50",
            IndexSnapshot(
                index_name="NIFTY 50",
                timestamp=_now(),
                last_price=Decimal("24000"),
                constituents=[StockQuote(symbol="RELIANCE")],
            ),
        )

    def get_index(self, index_name: str) -> ResponseEnvelope[IndexSnapshot]:
        assert index_name == "NIFTY IT"
        return self._call(
            "get_index",
            IndexSnapshot(
                index_name="NIFTY IT",
                timestamp=_now(),
                last_price=Decimal("29000"),
                constituents=[StockQuote(symbol="INFY")],
            ),
        )

    def get_stock(self, symbol: str) -> ResponseEnvelope[StockQuote]:
        assert symbol == "RELIANCE"
        return self._call(
            "get_stock",
            StockQuote(
                symbol="RELIANCE",
                company_name="Reliance Industries Limited",
                last_price=Decimal("1436"),
                percent_change=Decimal("0.5"),
                last_trade_time=_now(),
            ),
        )

    def get_bulk_stocks(self, symbols: list[str]) -> ResponseEnvelope[BulkStockQuoteResult]:
        assert symbols == ["RELIANCE", "TCS", "INFY"]
        return self._call(
            "get_bulk_stocks",
            BulkStockQuoteResult(
                requested_symbols=symbols,
                resolved_symbols=symbols,
                items=[
                    BulkStockQuoteItem(symbol=symbol, success=True, quote=StockQuote(symbol=symbol))
                    for symbol in symbols
                ],
            ),
        )

    def get_option_chain(
        self,
        symbol: str,
        expiry: str | date | None = None,
    ) -> ResponseEnvelope[OptionChainSnapshot]:
        assert symbol == "NIFTY"
        assert expiry is None
        return self._call(
            "get_option_chain",
            OptionChainSnapshot(
                symbol="NIFTY",
                timestamp=_now(),
                underlying_price=Decimal("24000"),
                expiry_dates=[date(2026, 5, 5)],
                entries=[
                    OptionChainEntry(
                        strike_price=Decimal("24000"),
                        expiry_date=date(2026, 5, 5),
                        option_type="CE",
                    )
                ],
            ),
        )

    def get_option_chain_expiries(self, symbol: str) -> ResponseEnvelope[list[date]]:
        assert symbol == "NIFTY"
        return self._call(
            "get_option_chain_expiries",
            [date(2026, 5, 5), date(2026, 5, 12)],
        )

    def get_futures_data(self, symbol: str) -> ResponseEnvelope[FuturesSnapshot]:
        assert symbol == "NIFTY"
        return self._call(
            "get_futures_data",
            FuturesSnapshot(symbol="NIFTY", timestamp=_now(), contracts=[]),
            warnings=[
                WarningInfo(
                    code="FUTURES_DATA_UNAVAILABLE",
                    message="Futures contracts are not available for this symbol.",
                    field="contracts",
                )
            ],
        )

    def get_delivery_data(self, symbol: str) -> ResponseEnvelope[DeliverySnapshot]:
        assert symbol == "RELIANCE"
        return self._call(
            "get_delivery_data",
            DeliverySnapshot(
                symbol="RELIANCE",
                timestamp=_now(),
                traded_quantity=100,
                delivery_quantity=50,
                delivery_percentage=Decimal("50"),
            ),
        )

    def get_market_depth(self, symbol: str) -> ResponseEnvelope[MarketDepthSnapshot]:
        assert symbol == "RELIANCE"
        return self._call(
            "get_market_depth",
            MarketDepthSnapshot(
                symbol="RELIANCE",
                timestamp=_now(),
                bids=[DepthLevel(price=Decimal("1435"), quantity=10)],
                asks=[DepthLevel(price=Decimal("1436"), quantity=12)],
            ),
        )

    def get_sector_data(self) -> ResponseEnvelope[list[SectorSnapshot]]:
        return self._call(
            "get_sector_data",
            [
                SectorSnapshot(
                    sector_name="NIFTY IT",
                    timestamp=_now(),
                    last_price=Decimal("29000"),
                )
            ],
        )

    def close(self) -> None:
        self.closed = True

    def _call(
        self,
        name: str,
        data: object,
        *,
        warnings: list[WarningInfo] | None = None,
    ) -> ResponseEnvelope[object]:
        self.calls.append(name)
        if self.fail_on == name:
            raise ProviderBlockedError("NSE request blocked with HTTP 403.")
        return ResponseEnvelope(
            provider="fake",
            request_id=f"req-{name}",
            fetched_at=_now(),
            warnings=warnings or [],
            data=data,
        )


def _now() -> datetime:
    return datetime(2026, 5, 8, 12, 0, tzinfo=UTC)


def test_live_probe_returns_disabled_gate_report_by_default() -> None:
    report = run_live_probe(settings=Settings())

    assert report.ok is False
    assert report.gate_enabled is False
    assert report.transport == "curl_cffi:chrome"
    assert report.steps[0].name == "gate"
    assert report.steps[0].error_type == "ConfigurationError"


def test_live_probe_runs_bootstrap_and_two_http_checks() -> None:
    client = FakeProbeClient(
        responses=[
            {"data": [], "timestamp": "2026-04-29T00:00:00Z"},
            {"info": {"symbol": "RELIANCE"}, "priceInfo": {"lastPrice": 1}},
        ]
    )

    report = run_live_probe(
        settings=Settings(live_probe_enabled=True),
        client_factory=lambda _: client,
    )

    assert report.ok is True
    assert [step.name for step in report.steps] == ["bootstrap", "index_probe", "stock_probe"]
    assert client.closed is True
    assert client.calls == [
        ("GET", "/api/equity-stockIndices", {"params": {"index": "NIFTY 50"}}),
        ("GET", "/api/quote-equity", {"params": {"symbol": "RELIANCE"}}),
    ]
    assert report.steps[1].detail["top_level_keys"] == ["data", "timestamp"]


def test_live_probe_default_factory_constructs_keyword_only_client(
    monkeypatch,
) -> None:
    DefaultPathProbeClient.instances = []
    monkeypatch.setattr(live_probe_module, "NSEHttpClient", DefaultPathProbeClient)
    settings = Settings(live_probe_enabled=True)

    report = run_live_probe(settings=settings)

    assert report.ok is True
    assert len(DefaultPathProbeClient.instances) == 1
    assert DefaultPathProbeClient.instances[0].settings is settings
    assert DefaultPathProbeClient.instances[0].closed is True


def test_live_probe_stops_after_first_request_failure() -> None:
    client = FakeProbeClient(
        request_error=ProviderBlockedError("NSE request blocked with HTTP 403.")
    )

    report = run_live_probe(
        settings=Settings(live_probe_enabled=True),
        client_factory=lambda _: client,
    )

    assert report.ok is False
    assert [step.name for step in report.steps] == ["bootstrap", "index_probe"]
    assert report.steps[-1].error_type == "ProviderBlockedError"
    assert client.closed is True


def test_probe_main_prints_json_report_for_disabled_gate(
    capsys,
    monkeypatch,
) -> None:
    monkeypatch.delenv("NSEFETCH_LIVE_PROBE_ENABLED", raising=False)

    exit_code = main()

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 1
    assert payload["ok"] is False
    assert payload["steps"][0]["name"] == "gate"


def test_service_live_probe_returns_disabled_gate_report_by_default() -> None:
    report = run_service_live_probe(settings=Settings())

    assert report.ok is False
    assert report.gate_enabled is False
    assert report.steps[0].name == "gate"
    assert report.steps[0].error_type == "ConfigurationError"


def test_service_live_probe_runs_all_service_checks() -> None:
    service = FakeMarketService()

    report = run_service_live_probe(
        settings=Settings(live_probe_enabled=True),
        service_factory=lambda _: service,
    )

    assert report.ok is True
    assert service.closed is True
    assert service.calls == [
        "get_nifty50",
        "get_index",
        "get_stock",
        "get_bulk_stocks",
        "get_option_chain",
        "get_option_chain_expiries",
        "get_futures_data",
        "get_delivery_data",
        "get_market_depth",
        "get_sector_data",
    ]
    futures_step = next(step for step in report.steps if step.name == "get_futures_data")
    assert futures_step.ok is True
    assert futures_step.detail["partial"] is True
    assert futures_step.detail["warning_codes"] == ["FUTURES_DATA_UNAVAILABLE"]
    option_step = next(step for step in report.steps if step.name == "get_option_chain")
    assert option_step.detail["entry_count"] == 1
    assert option_step.detail["first_expiry"] == "2026-05-05"
    expiry_step = next(step for step in report.steps if step.name == "get_option_chain_expiries")
    assert expiry_step.detail["expiry_count"] == 2
    assert expiry_step.detail["last_expiry"] == "2026-05-12"


def test_service_live_probe_stops_on_provider_block() -> None:
    service = FakeMarketService(fail_on="get_stock")

    report = run_service_live_probe(
        settings=Settings(live_probe_enabled=True),
        service_factory=lambda _: service,
    )

    assert report.ok is False
    assert [step.name for step in report.steps] == ["get_nifty50", "get_index", "get_stock"]
    assert report.steps[-1].error_type == "ProviderBlockedError"
    assert service.closed is True


def test_probe_main_prints_service_report(capsys, monkeypatch) -> None:
    monkeypatch.setenv("NSEFETCH_LIVE_PROBE_ENABLED", "false")

    exit_code = main(["--service"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 1
    assert payload["ok"] is False
    assert payload["steps"][0]["name"] == "gate"
