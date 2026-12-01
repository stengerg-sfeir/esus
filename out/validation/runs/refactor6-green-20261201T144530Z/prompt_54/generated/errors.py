"""Application errors, one class per registered failure."""



from __future__ import annotations

class AppointmentNotFoundError(LookupError):
    """Raised when an attempt is made to retrieve an appointment by ID that does not exist in the system."""


class AppointmentTimeConflictError(RuntimeError):
    """Raised when an appointment is scheduled during a time that conflicts with an existing appointment."""
