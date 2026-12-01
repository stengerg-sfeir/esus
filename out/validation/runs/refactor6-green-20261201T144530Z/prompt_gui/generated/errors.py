"""Application errors, one class per registered failure."""



from __future__ import annotations

class DuplicateWineNameError(KeyError):
    """Raised when attempting to add a wine with a name that already exists in the system."""


class InvalidPricingException(ValueError):
    """Raised when a wine's selling price is not strictly greater than its cost price."""


class LocationCannotBeDeletedError(RuntimeError):
    """Raised when an attempt is made to delete a storage location that currently has assigned wine bottles."""


class LocationOverCapacityException(ValueError):
    """Raised when the total number of bottles assigned to a storage location exceeds its defined maximum capacity."""


class NegativeStockError(ValueError):
    """Raised when a wine's stock quantity is set to a negative value or below zero."""


class StorageLocationNotFoundError(LookupError):
    """Raised when a wine is attempted to be assigned to a storage location that does not exist in the system."""


class WineNotFoundError(LookupError):
    """Raised when a wine is referenced or attempted to be retrieved by an invalid or missing identifier."""
