"""Application errors, one class per registered failure."""



from __future__ import annotations

class DuplicateWineNameError(KeyError):
    """Raised when attempting to add a wine with a name that already exists in the system."""


class InvalidPricingException(ValueError):
    """Raised when a wine's selling price is not strictly greater than its cost price."""


class LocationCannotBeRemovedError(RuntimeError):
    """Raised when an attempt is made to remove a storage location that currently has assigned wine bottles."""


class LocationOverCapacityException(ValueError):
    """Raised when assigning a wine to a storage location would exceed that location's maximum bottle capacity."""


class NegativeStockError(ValueError):
    """Raised when a wine's stock quantity is set to a value less than zero."""


class StorageLocationNotFoundError(LookupError):
    """Raised when a storage location is referenced but not found in the system."""


class WineNotFoundError(LookupError):
    """Raised when a wine is referenced but not found in the system."""
