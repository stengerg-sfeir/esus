"""Application errors, one class per registered failure."""



from __future__ import annotations

class BookingNotFoundError(LookupError):
    """Raised when a booking is requested but not found in the system."""


class ClassCapacityExceededError(ValueError):
    """Raised when a workout class has reached its maximum capacity and cannot accept new bookings."""


class InvalidBookingDateError(ValueError):
    """Raised when a booking date is provided that is invalid or outside acceptable range."""


class MemberNotFoundError(LookupError):
    """Raised when a member is looked up by ID but not found in the system."""


class SubscriptionExpiredError(ValueError):
    """Raised when a member's subscription is expired and they attempt to book a class."""


class WorkoutClassNotFoundError(LookupError):
    """Raised when a workout class is looked up by ID but not found in the system."""
