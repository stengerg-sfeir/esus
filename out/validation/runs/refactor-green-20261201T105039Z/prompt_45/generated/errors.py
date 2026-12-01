"""Application errors, one class per registered failure."""



from __future__ import annotations

class BookingNotFoundError(LookupError):
    """Raised when a requested booking is not found in the system."""


class DuplicateBookingError(RuntimeError):
    """Raised when the same room is booked for the same period, indicating a conflict in the booking schedule."""


class GuestNotFoundError(LookupError):
    """Raised when a requested guest is not found in the system."""


class InvalidDateError(ValueError):
    """Raised when check-in or check-out dates are invalid or improperly formatted."""


class RoomNotFoundError(LookupError):
    """Raised when a requested room is not found in the system."""


class RoomOccupiedError(ValueError):
    """Raised when attempting to book a room during a period when it is already occupied."""
