"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised when a customer is requested but not found in the system by customer_id."""


class OverlappingReservationError(ValueError):
    """Raised when attempting to create a reservation that overlaps with an existing reservation in the same room."""


class ReservationNotFoundError(LookupError):
    """Raised when a reservation is requested but not found in the system by reservation_id."""


class RoomNotFoundError(LookupError):
    """Raised when a room is requested but not found in the system by room_id."""
