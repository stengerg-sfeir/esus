"""Application errors, one class per registered failure."""



from __future__ import annotations

class InvalidWeightError(ValueError):
    """Raised when the weight of a parcel is not strictly positive."""


class ParcelNotFoundError(LookupError):
    """Raised when a parcel with a given tracking_code is not found in the database."""


class ParcelStatusTransitionError(RuntimeError):
    """Raised when attempting to transition a delivered parcel back to received or in_transit."""
