from collections.abc import Mapping
from typing import Any

from nsefetch.providers.base import MarketDataProvider
from nsefetch.schemas import CoverageLevel, OperationName


class DummyProvider(MarketDataProvider):
    @property
    def provider_name(self) -> str:
        return "dummy"

    def supports(self, operation: OperationName) -> bool:
        return operation in {
            OperationName.GET_STOCK,
            OperationName.GET_INDEX,
        }

    def coverage(self, operation: OperationName) -> CoverageLevel:
        return CoverageLevel.FULL if self.supports(operation) else CoverageLevel.NONE

    def fetch_raw(self, operation: OperationName, params: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"operation": operation.value, "params": dict(params)}

    async def fetch_raw_async(
        self, operation: OperationName, params: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return {"operation": operation.value, "params": dict(params)}


def test_dummy_provider_implements_contract() -> None:
    provider = DummyProvider()

    assert provider.provider_name == "dummy"
    assert provider.supports(OperationName.GET_STOCK) is True
    assert provider.fetch_raw(OperationName.GET_STOCK, {"symbol": "INFY"})["params"] == {
        "symbol": "INFY"
    }


def test_unsupported_operation_reports_none_coverage() -> None:
    provider = DummyProvider()

    assert provider.supports(OperationName.GET_OPTION_CHAIN) is False
    assert provider.coverage(OperationName.GET_OPTION_CHAIN) is CoverageLevel.NONE
