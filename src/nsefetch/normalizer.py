from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .config import normalize_index_name
from .exceptions import NormalizationError
from .schemas import (
    DeliverySnapshot,
    DepthLevel,
    FuturesContract,
    FuturesSnapshot,
    IndexSnapshot,
    MarketDepthSnapshot,
    OperationName,
    OptionChainEntry,
    OptionChainSnapshot,
    SectorSnapshot,
    StockQuote,
)


class MarketDataNormalizer(ABC):
    @abstractmethod
    def normalize(self, operation: OperationName, payload: Mapping[str, Any]) -> Any:
        raise NotImplementedError


class NSEMarketDataNormalizer(MarketDataNormalizer):
    def normalize(self, operation: OperationName, payload: Mapping[str, Any]) -> Any:
        if operation in {OperationName.GET_NIFTY50, OperationName.GET_INDEX}:
            return self.normalize_index(payload)
        if operation == OperationName.GET_STOCK:
            return self.normalize_stock(payload)
        if operation == OperationName.GET_OPTION_CHAIN:
            return self.normalize_option_chain(payload)
        if operation == OperationName.GET_OPTION_CHAIN_EXPIRIES:
            return self.normalize_option_chain_expiries(payload)
        if operation == OperationName.GET_FUTURES_DATA:
            return self.normalize_futures_data(payload)
        if operation == OperationName.GET_DELIVERY_DATA:
            return self.normalize_delivery_data(payload)
        if operation == OperationName.GET_MARKET_DEPTH:
            return self.normalize_market_depth(payload)
        if operation == OperationName.GET_SECTOR_DATA:
            return self.normalize_sector_data(payload)
        raise NormalizationError(f"{operation.value} normalization is not implemented.")

    def normalize_index(self, payload: Mapping[str, Any]) -> IndexSnapshot:
        rows = _as_list(payload.get("data") or payload.get("constituents"))
        metadata = _mapping(payload.get("metadata"))
        index_name = _first_text(
            payload,
            "index_name",
            "indexName",
            "name",
            ("metadata", "indexName"),
            default="NIFTY 50",
        )
        summary_row = _index_summary_row(rows, index_name)
        index_sources = (payload, metadata, summary_row)
        timestamp = _timestamp(
            _first_from_sources(
                index_sources,
                "timestamp",
                "asOnDate",
                "lastUpdateTime",
                "timeVal",
            )
        )
        advance = payload.get("advance") if isinstance(payload.get("advance"), Mapping) else {}

        return IndexSnapshot(
            index_name=normalize_index_name(index_name),
            timestamp=timestamp,
            last_price=_decimal(
                _first_from_sources(index_sources, "last", "lastPrice", "last_price")
            ),
            change=_decimal(_first_from_sources(index_sources, "change")),
            percent_change=_decimal(
                _first_from_sources(
                    index_sources,
                    "percentChange",
                    "pChange",
                    "percChange",
                    "percent_change",
                )
            ),
            open_price=_decimal(_first_from_sources(index_sources, "open", "openPrice")),
            high_price=_decimal(_first_from_sources(index_sources, "high", "dayHigh")),
            low_price=_decimal(_first_from_sources(index_sources, "low", "dayLow")),
            previous_close=_decimal(
                _first_from_sources(index_sources, "previousClose", "previous_close")
            ),
            advance_count=_integer(_first_value(advance, "advances", "advance")),
            decline_count=_integer(_first_value(advance, "declines", "decline")),
            unchanged_count=_integer(_first_value(advance, "unchanged")),
            constituents=[
                self._stock_from_row(row, timestamp=timestamp)
                for row in rows
                if row is not summary_row
            ],
        )

    def normalize_stock(self, payload: Mapping[str, Any]) -> StockQuote:
        timestamp = _timestamp(
            _first_value(payload, "timestamp", "lastUpdateTime", ("metadata", "lastUpdateTime"))
        )
        return self._stock_from_row(payload, timestamp=timestamp)

    def normalize_option_chain(self, payload: Mapping[str, Any]) -> OptionChainSnapshot:
        records = _mapping(payload.get("records"))
        filtered = _mapping(payload.get("filtered"))
        rows = _strict_mapping_list(
            _first_value(payload, ("records", "data"), ("filtered", "data"), "data") or [],
            field_name="option_chain.data",
        )
        symbol = _first_text(
            payload,
            "symbol",
            "underlying",
            ("records", "underlying"),
            ("filtered", "underlying"),
            default=None,
        ).upper()
        timestamp = _timestamp(
            _first_value(payload, "timestamp", ("records", "timestamp"), ("filtered", "timestamp"))
        )

        expiry_dates = [
            _required_date(item, field_name="expiryDates")
            for item in _scalar_list(
                records.get("expiryDates")
                or filtered.get("expiryDates")
                or payload.get("expiryDates")
                or []
            )
        ]
        entries: list[OptionChainEntry] = []
        for row in rows:
            strike_price = _required_decimal(
                _first_value(row, "strikePrice", "strike_price"),
                field_name="strikePrice",
            )
            expiry_date = _required_date(
                _first_value(row, "expiryDate", "expiry_date", "expiryDates"),
                field_name="expiryDate",
            )
            row_entries = 0

            for option_type in ("CE", "PE"):
                if option_type not in row:
                    continue
                leg = row[option_type]
                if not isinstance(leg, Mapping):
                    raise NormalizationError(
                        f"Expected option leg '{option_type}' to be an object."
                    )
                entries.append(
                    self._option_chain_entry(
                        leg,
                        strike_price=strike_price,
                        expiry_date=expiry_date,
                        option_type=option_type,
                    )
                )
                row_entries += 1

            if "CE" not in row and "PE" not in row:
                option_type = _first_text(row, "optionType", "option_type", default=None).upper()
                entries.append(
                    self._option_chain_entry(
                        row,
                        strike_price=strike_price,
                        expiry_date=expiry_date,
                        option_type=option_type,
                    )
                )
                row_entries += 1

            if row_entries == 0:
                raise NormalizationError(
                    "Option chain row did not contain any valid option entries."
                )

        return OptionChainSnapshot(
            symbol=symbol,
            timestamp=timestamp,
            underlying_price=_decimal(
                _first_value(
                    payload,
                    "underlyingValue",
                    ("records", "underlyingValue"),
                    ("filtered", "underlyingValue"),
                )
            ),
            expiry_dates=expiry_dates,
            entries=entries,
        )

    def normalize_option_chain_expiries(self, payload: Mapping[str, Any]) -> list[date]:
        records = _mapping(payload.get("records"))
        filtered = _mapping(payload.get("filtered"))
        return [
            _required_date(item, field_name="expiryDates")
            for item in _scalar_list(
                records.get("expiryDates")
                or filtered.get("expiryDates")
                or payload.get("expiryDates")
                or []
            )
        ]

    def normalize_futures_data(self, payload: Mapping[str, Any]) -> FuturesSnapshot:
        rows = _strict_mapping_list(
            payload.get("data") or payload.get("stocks") or payload.get("contracts"),
            field_name="futures.data",
        )
        symbol = _first_text(
            payload,
            "symbol",
            ("info", "symbol"),
            ("metadata", "symbol"),
            default=None,
        ).upper()
        timestamp = _timestamp(_first_value(payload, "timestamp", ("metadata", "lastUpdateTime")))

        contracts: list[FuturesContract] = []
        for row in rows:
            market_book = _mapping(row.get("marketDeptOrderBook"))
            bid_levels = _mapping_list(market_book.get("buy"), field_name="buy")
            ask_levels = _mapping_list(market_book.get("sell"), field_name="sell")
            contracts.append(
                FuturesContract(
                    symbol=_first_text(
                        row,
                        "symbol",
                        ("metadata", "symbol"),
                        default=symbol,
                    ).upper(),
                    expiry_date=_required_date(
                        _first_value(row, "expiryDate", ("metadata", "expiryDate")),
                        field_name="expiryDate",
                    ),
                    last_price=_decimal(_first_value(row, "lastPrice", ("priceInfo", "lastPrice"))),
                    open_interest=_integer(
                        _first_value(
                            row,
                            "openInterest",
                            ("marketDeptOrderBook", "tradeInfo", "openInterest"),
                        )
                    ),
                    change_in_open_interest=_integer(
                        _first_value(
                            row,
                            "changeinOpenInterest",
                            "changeInOpenInterest",
                            ("marketDeptOrderBook", "tradeInfo", "changeinOpenInterest"),
                        )
                    ),
                    volume=_integer(
                        _first_value(
                            row,
                            "numberOfContractsTraded",
                            "volume",
                            ("marketDeptOrderBook", "tradeInfo", "tradedVolume"),
                        )
                    ),
                    bid_price=_decimal(
                        _first_value(_first_or_empty(bid_levels), "price", "bidPrice")
                    ),
                    ask_price=_decimal(
                        _first_value(_first_or_empty(ask_levels), "price", "askPrice")
                    ),
                )
            )

        return FuturesSnapshot(symbol=symbol, timestamp=timestamp, contracts=contracts)

    def normalize_delivery_data(self, payload: Mapping[str, Any]) -> DeliverySnapshot:
        row = _mapping(payload.get("securityWiseDP")) or _pick_single_row(
            payload,
            "data",
            "rows",
            "deliveries",
        )
        symbol = _first_text(row, "symbol", ("info", "symbol")) or _first_text(
            payload,
            "symbol",
            ("info", "symbol"),
            default=None,
        )
        return DeliverySnapshot(
            symbol=symbol.upper(),
            timestamp=_timestamp(
                _first_value(
                    row,
                    "timestamp",
                    "asOnDate",
                    "secDate",
                    "secWiseDelPosDate",
                    ("metadata", "lastUpdateTime"),
                    default=_first_value(payload, "timestamp"),
                )
            ),
            traded_quantity=_integer(
                _first_value(
                    row,
                    "quantityTraded",
                    "tradedQuantity",
                    "tradedQty",
                    "totalTradedVolume",
                )
            ),
            delivery_quantity=_integer(
                _first_value(row, "deliveryQuantity", "deliverableQty", "deliverableQuantity")
            ),
            delivery_percentage=_decimal(
                _first_value(
                    row,
                    "deliveryToTradedQuantity",
                    "pDeliveryToTradedQuantity",
                    "deliveryPercentage",
                )
            ),
        )

    def normalize_market_depth(self, payload: Mapping[str, Any]) -> MarketDepthSnapshot | None:
        market_book = _mapping(payload.get("marketDeptOrderBook"))
        if not market_book:
            return None

        bids_raw = market_book.get("buy") or market_book.get("bid")
        asks_raw = market_book.get("sell") or market_book.get("ask")
        if bids_raw is None and asks_raw is None:
            return None

        bids = self._depth_levels(bids_raw, side="buy")
        asks = self._depth_levels(asks_raw, side="sell")
        if not bids and not asks:
            return None

        return MarketDepthSnapshot(
            symbol=_first_text(payload, "symbol", ("info", "symbol"), default=None).upper(),
            timestamp=_timestamp(
                _first_value(payload, "timestamp", "lastUpdateTime", ("metadata", "lastUpdateTime"))
            ),
            bids=bids,
            asks=asks,
        )

    def normalize_sector_data(self, payload: Mapping[str, Any]) -> list[SectorSnapshot]:
        rows = _as_list(payload.get("data") or payload.get("indices"))
        fallback_timestamp = _timestamp(_first_value(payload, "timestamp", "asOnDate"))
        sectors: list[SectorSnapshot] = []
        for row in rows:
            name = _first_text(row, "sector", "sectorName", "index", "indexName", "name")
            sectors.append(
                SectorSnapshot(
                    sector_name=name,
                    index_name=_first_text(row, "index", "indexName", "name", default=name),
                    timestamp=_timestamp(
                        _first_value(row, "timestamp", "lastUpdateTime", "asOnDate"),
                        default=fallback_timestamp,
                    ),
                    last_price=_decimal(_first_value(row, "last", "lastPrice", "last_price")),
                    change=_decimal(_first_value(row, "change")),
                    percent_change=_decimal(
                        _first_value(row, "percentChange", "pChange", "percent_change")
                    ),
                    constituent_count=_integer(
                        _first_value(row, "constituents", "constituentCount", "stockCount")
                    ),
                )
            )
        return sectors

    def _option_chain_entry(
        self,
        row: Mapping[str, Any],
        *,
        strike_price: Decimal,
        expiry_date: date,
        option_type: str,
    ) -> OptionChainEntry:
        return OptionChainEntry(
            strike_price=strike_price,
            expiry_date=expiry_date,
            option_type=option_type.upper(),
            last_price=_decimal(_first_value(row, "lastPrice", "ltp")),
            open_interest=_integer(_first_value(row, "openInterest", "open_interest")),
            change_in_open_interest=_integer(
                _first_value(row, "changeinOpenInterest", "changeInOpenInterest")
            ),
            implied_volatility=_decimal(
                _first_value(row, "impliedVolatility", "implied_volatility", "iv")
            ),
            volume=_integer(_first_value(row, "totalTradedVolume", "volume", "tradedVolume")),
            bid_price=_decimal(_first_value(row, "bidprice", "bidPrice", "buyPrice1")),
            bid_quantity=_integer(
                _first_value(row, "bidQty", "bidquantity", "bidQuantity", "buyQuantity1")
            ),
            ask_price=_decimal(_first_value(row, "askPrice", "askprice", "sellPrice1")),
            ask_quantity=_integer(
                _first_value(row, "askQty", "askQuantity", "askquantity", "sellQuantity1")
            ),
        )

    def _depth_levels(self, value: Any, *, side: str) -> list[DepthLevel]:
        levels = _strict_mapping_list(value, field_name=side)
        return [
            DepthLevel(
                price=_required_decimal(
                    _first_value(level, "price", "bidPrice", "askPrice"),
                    field_name=f"{side}.price",
                ),
                quantity=_required_integer(
                    _first_value(level, "quantity", "qty"),
                    field_name=f"{side}.quantity",
                ),
                order_count=_integer(_first_value(level, "orders", "orderCount")),
            )
            for level in levels
        ]

    def _stock_from_row(self, row: Mapping[str, Any], *, timestamp: datetime) -> StockQuote:
        market_book = _mapping(row.get("marketDeptOrderBook"))
        return StockQuote(
            symbol=_first_text(row, "symbol", ("info", "symbol"), default=None).upper(),
            company_name=_first_text(
                row,
                "companyName",
                "company_name",
                ("info", "companyName"),
            )
            or None,
            last_price=_decimal(
                _first_value(row, "lastPrice", "last_price", "last", ("priceInfo", "lastPrice"))
            ),
            change=_decimal(_first_value(row, "change", ("priceInfo", "change"))),
            percent_change=_decimal(
                _first_value(row, "pChange", "percentChange", ("priceInfo", "pChange"))
            ),
            open_price=_decimal(_first_value(row, "open", "openPrice", ("priceInfo", "open"))),
            high_price=_decimal(
                _first_value(row, "dayHigh", "high", ("priceInfo", "intraDayHighLow", "max"))
            ),
            low_price=_decimal(
                _first_value(row, "dayLow", "low", ("priceInfo", "intraDayHighLow", "min"))
            ),
            previous_close=_decimal(
                _first_value(row, "previousClose", "previous_close", ("priceInfo", "previousClose"))
            ),
            volume=_integer(
                _first_value(
                    row,
                    "totalTradedVolume",
                    "volume",
                    ("securityWiseDP", "quantityTraded"),
                )
            ),
            traded_value=_decimal(_first_value(row, "totalTradedValue", "tradedValue")),
            market_cap=_decimal(_first_value(row, "ffmc", "marketCap", "market_cap")),
            market_depth_available=bool(market_book.get("buy") or market_book.get("sell")),
            last_trade_time=_timestamp(
                _first_value(
                    row, "lastUpdateTime", "lastTradeTime", ("priceInfo", "lastUpdateTime")
                ),
                default=timestamp,
            ),
        )


def _pick_single_row(payload: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    for key in keys:
        rows = payload.get(key)
        if rows is None:
            continue
        row_list = _as_list(rows)
        if row_list:
            return row_list[0]
    return payload


def _index_summary_row(
    rows: list[Mapping[str, Any]],
    index_name: str,
) -> Mapping[str, Any]:
    normalized_index_name = normalize_index_name(index_name)
    for row in rows:
        row_name = _first_text(row, "symbol", "identifier", "index", "indexName")
        if normalize_index_name(row_name) == normalized_index_name:
            return row
    return {}


def _as_list(value: Any) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise NormalizationError("Expected a list in NSE payload.")
    return [item for item in value if isinstance(item, Mapping)]


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mapping_list(value: Any, *, field_name: str) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise NormalizationError(f"Expected {field_name} to be a list.")
    return [item for item in value if isinstance(item, Mapping)]


def _strict_mapping_list(value: Any, *, field_name: str) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise NormalizationError(f"Expected {field_name} to be a list.")
    levels: list[Mapping[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise NormalizationError(f"Expected every entry in {field_name} to be an object.")
        levels.append(item)
    return levels


def _scalar_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise NormalizationError("Expected a list in NSE payload.")
    return value


def _first_or_empty(rows: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    return rows[0] if rows else {}


def _first_text(
    source: Mapping[str, Any],
    *keys: str | tuple[str, ...],
    default: str | None = "",
) -> str:
    value = _first_value(source, *keys)
    if value is None:
        if default is None:
            raise NormalizationError("Required text value is missing.")
        return default
    text = str(value).strip()
    if not text and default is None:
        raise NormalizationError("Required text value is empty.")
    return text or (default or "")


def _first_value(
    source: Mapping[str, Any],
    *keys: str | tuple[str, ...],
    default: Any = None,
) -> Any:
    for key in keys:
        value = _nested_value(source, key)
        if value is not None and value != "":
            return value
    return default


def _first_from_sources(
    sources: tuple[Mapping[str, Any], ...],
    *keys: str | tuple[str, ...],
    default: Any = None,
) -> Any:
    for source in sources:
        value = _first_value(source, *keys)
        if value is not None and value != "":
            return value
    return default


def _nested_value(source: Mapping[str, Any], key: str | tuple[str, ...]) -> Any:
    if isinstance(key, str):
        return source.get(key)
    current: Any = source
    for part in key:
        if not isinstance(current, Mapping):
            return None
        current = current.get(part)
    return current


def _timestamp(value: Any, *, default: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if value in {None, ""}:
        return default or datetime.now(UTC)

    text = str(value).strip()
    for fmt in (
        "%d-%b-%Y EOD",
        "%d-%b-%Y %H:%M:%S",
        "%d-%b-%Y %H:%M",
        "%d-%m-%Y EOD",
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%d-%b-%Y",
        "%d-%m-%Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return default or datetime.now(UTC)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value in {None, ""}:
        return None

    text = str(value).strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _decimal(value: Any) -> Decimal | None:
    if value in {None, "", "-"}:
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _required_decimal(value: Any, *, field_name: str) -> Decimal:
    parsed = _decimal(value)
    if parsed is None:
        raise NormalizationError(f"Required decimal field '{field_name}' is missing or invalid.")
    return parsed


def _integer(value: Any) -> int | None:
    if value in {None, "", "-"}:
        return None
    try:
        return int(Decimal(str(value).replace(",", "")))
    except (InvalidOperation, ValueError):
        return None


def _required_integer(value: Any, *, field_name: str) -> int:
    parsed = _integer(value)
    if parsed is None:
        raise NormalizationError(f"Required integer field '{field_name}' is missing or invalid.")
    return parsed


def _required_date(value: Any, *, field_name: str) -> date:
    parsed = _parse_date(value)
    if parsed is None:
        raise NormalizationError(f"Required date field '{field_name}' is missing or invalid.")
    return parsed
