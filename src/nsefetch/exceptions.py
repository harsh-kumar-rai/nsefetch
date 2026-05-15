class NSEEngineError(Exception):
    """Base exception for all nsefetch errors."""


class ConfigurationError(NSEEngineError):
    """Raised when settings are invalid or incomplete."""


class SessionInitializationError(NSEEngineError):
    """Raised when a provider session cannot be prepared."""


class ProviderRequestError(NSEEngineError):
    """Raised when a provider request fails."""


class ProviderBlockedError(ProviderRequestError):
    """Raised when a provider appears to block or challenge requests."""


class CircuitBreakerOpenError(ProviderRequestError):
    """Raised when provider calls are paused by the circuit breaker."""


class RateLimiterError(NSEEngineError):
    """Raised when rate limiting coordination fails."""


class CacheError(NSEEngineError):
    """Raised when cache access or storage fails."""


class NormalizationError(NSEEngineError):
    """Raised when raw provider data cannot be normalized safely."""


class DataUnavailableError(NSEEngineError):
    """Raised when requested data cannot be served."""


class UnsupportedIndexError(NSEEngineError):
    """Raised when a requested index is not configured for support."""

    def __init__(self, index_name: str, supported_index_names: tuple[str, ...]) -> None:
        self.index_name = index_name
        self.supported_index_names = supported_index_names
        message = (
            f"Unsupported index '{index_name}'. "
            f"Supported indices: {', '.join(supported_index_names)}"
        )
        super().__init__(message)
