import pytest

from nsefetch.circuit_breaker import CircuitBreaker, CircuitBreakerState
from nsefetch.exceptions import CircuitBreakerOpenError


def test_circuit_breaker_opens_after_failure_threshold() -> None:
    now = 1_000.0
    breaker = CircuitBreaker(
        failure_threshold=2,
        block_threshold=2,
        window_seconds=60,
        cooldown_seconds=30,
        clock=lambda: now,
    )

    breaker.record_failure("timeout")
    breaker.check()
    breaker.record_failure("500")

    snapshot = breaker.snapshot()
    assert snapshot.state == CircuitBreakerState.OPEN
    assert snapshot.failure_count == 2
    with pytest.raises(CircuitBreakerOpenError):
        breaker.check()


def test_circuit_breaker_opens_after_block_threshold() -> None:
    now = 1_000.0
    breaker = CircuitBreaker(
        failure_threshold=10,
        block_threshold=1,
        window_seconds=60,
        cooldown_seconds=30,
        clock=lambda: now,
    )

    breaker.record_block("403")

    assert breaker.snapshot().state == CircuitBreakerState.OPEN
    with pytest.raises(CircuitBreakerOpenError):
        breaker.check()


def test_circuit_breaker_half_open_probe_closes_on_success() -> None:
    now = 1_000.0
    breaker = CircuitBreaker(
        failure_threshold=1,
        block_threshold=1,
        window_seconds=60,
        cooldown_seconds=30,
        clock=lambda: now,
    )
    breaker.record_failure("timeout")
    now = 1_031.0

    breaker.check()
    assert breaker.snapshot().state == CircuitBreakerState.HALF_OPEN
    breaker.record_success()

    assert breaker.snapshot().state == CircuitBreakerState.CLOSED
    breaker.check()


def test_circuit_breaker_half_open_probe_failure_reopens() -> None:
    now = 1_000.0
    breaker = CircuitBreaker(
        failure_threshold=1,
        block_threshold=1,
        window_seconds=60,
        cooldown_seconds=30,
        clock=lambda: now,
    )
    breaker.record_failure("timeout")
    now = 1_031.0

    breaker.check()
    breaker.record_failure("still failing")

    assert breaker.snapshot().state == CircuitBreakerState.OPEN
    with pytest.raises(CircuitBreakerOpenError):
        breaker.check()
