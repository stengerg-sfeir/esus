"""Application errors, one class per registered failure."""



from __future__ import annotations

class AppointmentTimeInvalidError(ValueError):
    """Raised when an appointment's end time is not after or equal to its start time."""
