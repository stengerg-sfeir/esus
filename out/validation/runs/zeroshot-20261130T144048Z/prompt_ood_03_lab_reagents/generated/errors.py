"""Application errors, one class per registered failure."""



from __future__ import annotations

class InsufficientReagentError(ValueError):
    """Raised when attempting to allocate vials to a batch that would result in the vial count dropping below zero after approval."""


class InvalidTransferPricingError(ValueError):
    """Raised when the internal transfer price of a reagent batch is not strictly greater than its unit cost."""


class StorageCapacityExceededError(RuntimeError):
    """Raised when the total vials across all reagent batches stored in a storage unit exceeds its max_vials limit."""


class TemperatureIncompatibleError(LookupError):
    """Raised when a reagent batch is assigned to a storage unit whose target temperature is outside the range defined by the batch's min and max temperature requirements."""
