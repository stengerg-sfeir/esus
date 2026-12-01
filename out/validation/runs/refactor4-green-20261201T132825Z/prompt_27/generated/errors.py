"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised when a customer is referenced in a reservation but does not exist in the system."""


class ReservationOverlapError(ValueError):
    """Raised when attempting to create a reservation that overlaps with an existing reservation for the same room."""


class RoomNotFoundError(LookupError):
    """Raised when a room is referenced in a reservation but does not exist in the system."""
