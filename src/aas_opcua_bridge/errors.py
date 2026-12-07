"""Bridge-specific exception types."""


class BridgeError(RuntimeError):
    """Base class for expected bridge failures."""


class ConfigurationError(BridgeError):
    """Raised when runtime configuration is invalid."""


class RepositoryError(BridgeError):
    """Raised when the BaSyx repository cannot be accessed."""


class AasModelError(BridgeError):
    """Raised when an AAS or Submodel does not match the expected model."""


class MappingError(BridgeError):
    """Raised when an OperationalInterface mapping is invalid."""


class OpcUaRuntimeError(BridgeError):
    """Raised when OPC UA validation or invocation fails."""


class ModuleNotFoundError(BridgeError):
    """Raised when a requested module is not registered."""
