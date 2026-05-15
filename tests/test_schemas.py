from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from nsefetch.schemas import (
    BulkStockQuoteItem,
    BulkStockQuoteResult,
    DeliverySnapshot,
    DepthLevel,
    FuturesContract,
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


def test_response_envelope_supports_single_payload() -> None:
    quote = StockQuote(symbol="RELIANCE", last_price=Decimal("2500.50"))
    envelope = ResponseEnvelope[StockQuote](
        provider="nse",
        request_id="req-1",
        fetched_at=datetime.now(UTC),
        data=quote,
    )

    assert envelope.data.symbol == "RELIANCE"
    assert envelope.success is True


def test_response_envelope_supports_list_payloads() -> None:
    payload = [
        SectorSnapshot(
            sector_name="IT",
            index_name="NIFTY IT",
            timestamp=datetime.now(UTC),
            percent_change=Decimal("1.2"),
        )
    ]
    envelope = ResponseEnvelope[list[SectorSnapshot]](
        provider="nse",
        request_id="req-2",
        fetched_at=datetime.now(UTC),
        data=payload,
    )

    assert envelope.data[0].sector_name == "IT"


def test_response_envelope_supports_optional_data() -> None:
    envelope = ResponseEnvelope[MarketDepthSnapshot | None](
        provider="nse",
        request_id="req-3",
        fetched_at=datetime.now(UTC),
        data=None,
        warnings=[WarningInfo(code="DEPTH_UNAVAILABLE", message="Depth not present")],
    )

    assert envelope.data is None
    assert envelope.warnings[0].code == "DEPTH_UNAVAILABLE"


def test_domain_models_validate_decimal_and_timezone_aware_fields() -> None:
    timestamp = datetime.now(UTC)
    index_snapshot = IndexSnapshot(
        index_name="NIFTY 50",
        timestamp=timestamp,
        last_price=Decimal("22450.25"),
        constituents=[StockQuote(symbol="TCS", percent_change=Decimal("0.25"))],
    )
    option_snapshot = OptionChainSnapshot(
        symbol="NIFTY",
        timestamp=timestamp,
        entries=[
            OptionChainEntry(
                strike_price=Decimal("22500"),
                expiry_date=date(2026, 4, 30),
                option_type="CE",
                implied_volatility=Decimal("12.5"),
            )
        ],
    )
    futures_snapshot = FuturesSnapshot(
        symbol="NIFTY",
        timestamp=timestamp,
        contracts=[
            FuturesContract(
                symbol="NIFTY",
                expiry_date=date(2026, 4, 30),
                last_price=Decimal("22480"),
            )
        ],
    )
    delivery_snapshot = DeliverySnapshot(
        symbol="RELIANCE",
        timestamp=timestamp,
        traded_quantity=1000,
        delivery_percentage=Decimal("45.5"),
    )
    market_depth_snapshot = MarketDepthSnapshot(
        symbol="RELIANCE",
        timestamp=timestamp,
        bids=[DepthLevel(price=Decimal("2500"), quantity=10)],
        asks=[DepthLevel(price=Decimal("2501"), quantity=12)],
    )
    bulk_result = BulkStockQuoteResult(
        requested_symbols=["RELIANCE"],
        resolved_symbols=["RELIANCE"],
        items=[
            BulkStockQuoteItem(
                symbol="RELIANCE",
                success=True,
                quote=StockQuote(symbol="RELIANCE"),
            )
        ],
    )

    assert index_snapshot.timestamp == timestamp
    assert option_snapshot.entries[0].implied_volatility == Decimal("12.5")
    assert futures_snapshot.contracts[0].last_price == Decimal("22480")
    assert delivery_snapshot.delivery_percentage == Decimal("45.5")
    assert market_depth_snapshot.bids[0].price == Decimal("2500")
    assert bulk_result.items[0].quote is not None


def test_aware_datetime_is_enforced() -> None:
    naive_now = datetime.now()

    with pytest.raises(ValidationError):
        ResponseEnvelope[StockQuote](
            provider="nse",
            request_id="req-4",
            fetched_at=naive_now,
            data=StockQuote(symbol="INFY"),
        )
