from nsefetch.fetcher import ENDPOINT_CAPABILITY_MATRIX, get_endpoint_capability
from nsefetch.schemas import FallbackPolicy, OperationName


def test_every_public_operation_exists_in_capability_matrix() -> None:
    assert set(ENDPOINT_CAPABILITY_MATRIX) == set(OperationName)


def test_bulk_and_single_symbol_flags_match_phase_one_contract() -> None:
    assert get_endpoint_capability(OperationName.GET_NIFTY50).supports_bulk is True
    assert get_endpoint_capability(OperationName.GET_INDEX).supports_bulk is True
    assert get_endpoint_capability(OperationName.GET_SECTOR_DATA).supports_bulk is True
    assert get_endpoint_capability(OperationName.GET_STOCK).supports_bulk is False
    assert get_endpoint_capability(OperationName.GET_OPTION_CHAIN).supports_bulk is False
    assert get_endpoint_capability(OperationName.GET_OPTION_CHAIN_EXPIRIES).supports_bulk is False
    assert get_endpoint_capability(OperationName.GET_FUTURES_DATA).supports_bulk is False
    assert get_endpoint_capability(OperationName.GET_DELIVERY_DATA).supports_bulk is False
    assert get_endpoint_capability(OperationName.GET_MARKET_DEPTH).supports_bulk is False


def test_speculative_bulk_lookup_is_disabled() -> None:
    for operation, capability in ENDPOINT_CAPABILITY_MATRIX.items():
        assert capability.allows_speculative_bulk_lookup is False, operation.value

    assert (
        get_endpoint_capability(OperationName.GET_BULK_STOCKS).fallback_policy
        == FallbackPolicy.REGISTRY_GUIDED_BULK_THEN_SINGLE
    )
