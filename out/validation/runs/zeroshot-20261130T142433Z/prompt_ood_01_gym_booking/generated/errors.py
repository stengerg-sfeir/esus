"""Application errors, one class per registered failure."""



from __future__ import annotations

class BookingNotFoundError(LookupError):
    """Raised when a booking is requested but not found in the system."""


class ClassCapacityExceededError(ValueError):
    """Raised when a member attempts to book a class that has reached its maximum capacity."""


class InvalidBookingDateError(ValueError):
    """Raised when a booking date is provided that is invalid or outside acceptable range."""


class MemberNotFoundError(LookupError):
    """Raised when a member is looked up by ID but not found in the system."""


class SubscriptionExpiredError(ValueError):
    """Raised when a member tries to book a class but their subscription has expired."""


class WorkoutClassNotFoundError(LookupError):
    """Raised when a workout class is looked up by ID but not found in the system."""
