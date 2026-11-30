"""Application errors, one class per registered failure."""



from __future__ import annotations

class DuplicateRoomError(ValueError):
    """Raised when trying to add a room with a number that already exists in the system."""


class ReservationNotFoundError(LookupError):
    """Raised when attempting to check out a reservation using a reservation ID that does not exist in the system."""


class RoomOccupiedError(RuntimeError):
    """Raised when attempting to reserve a room that is currently occupied by an active reservation."""
